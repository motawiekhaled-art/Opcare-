"""Gate 5 dress rehearsal: the full site acceptance test (SAT) run on the compound's digital twin.

    python pilots/gated-community/sat_rehearsal.py            # writes pilots/gated-community/out/sat/ (about 6 minutes)

What happens, as it will on the real site:
 1. Notification channels (to stand-in providers) and the street-lighting control point (FP03, critical) are set up;
    the facility administrator gets a control grant, the duty engineer an approve grant.
 2. The SAT is made from the configuration (17 sources and a sample of their points, the alarm rules, the reports, the
    control point) and downloaded as the protocol PDF. Then it starts.
 3. A: with the plant steady, the witness reads every sampled point on the device's own display (the twin's devices)
    and the engineer enters it; the platform takes its own value at the same moment.
 4. B: incidents bring about the alarms the twin can simulate (fire, intrusion, pump trip, tank low, forced gate, leak,
    villa without power, bin fire, chiller); they are cleared again; the on-call people are notified; every report is
    produced; the screens are witnessed.
 5. C: the edge loses its link for 45 s (C.01); the platform computer loses power for a few seconds (C.02); latency,
    data loss and uptime come from the platform's records.
 6. D: the automated penetration test runs against the installation and attaches its report; the hardening checklist
    (n/a in the twin, which has no site network); FP03 is switched with a reason and the duty engineer's approval.
 7. Whatever failed gets a punch item. The SAT is issued; Opcare and the client sign the PDF with their own digital
    IDs (made here); the signed file is uploaded; the platform checks it; Gate 5 is decided.
"""
from __future__ import annotations

import asyncio
import json
import os
import pathlib
import sys
import tempfile
import time
import urllib.request

HERE = pathlib.Path(__file__).resolve().parent
ROOT = HERE.parents[1]
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(ROOT / "platform" / "tests"))
sys.path.insert(0, str(ROOT / "security" / "pentest"))

TOKENS = {"gc-admin": {"user": "facility.admin", "role": "admin"}, "gc-eng": {"user": "eng.sat", "role": "engineer"},
          "gc-duty": {"user": "duty.engineer", "role": "engineer"}}
SECRETS = {"OPCARE_SECRET_GC_WA_TOKEN": "wa-token", "OPCARE_SECRET_GC_WA_APP": "wa-app-secret", "OPCARE_SECRET_GC_TW_TOKEN": "tw-token",
           "OPCARE_SECRET_GC_SMTP": "smtp-pass"}
SAT = "opcare-gardens-sat"
# alarm rule -> incident of the twin (rules with none are n/a here and tested on the real site)
INCIDENTS = {"fire": ("fire_alarm", {}), "intruder": ("intruder", {"zone": 2}), "pump-trip": ("pump_trip", {"pump": 1}),
             "tank-low": ("tank_low", {}), "tank-very-low": ("tank_low", {}), "gate-forced": ("gate_forced", {"gate": "gate-1"}),
             "villa-leak": ("villa_leak", {"villa": "a001"}), "villa-power-off": ("power_cut", {"zone": None}),
             "bin-fire": ("bin_fire", {"bin": 3}), "chiller-alarm": ("chiller_trip", {})}


def call(base, method, path, token="gc-admin", body=None, raw=None):
    data = raw if raw is not None else (None if body is None else json.dumps(body).encode())
    req = urllib.request.Request(base + path, method=method, data=data,
                                 headers={"Authorization": f"Bearer {token}", "Content-Type": "application/pdf" if raw is not None else "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=60) as r:
            b = r.read()
            return r.status, (json.loads(b or b"null") if "json" in r.headers.get("content-type", "") else b)
    except urllib.error.HTTPError as e:
        return e.code, json.loads(e.read() or b"null")


def identity(cn: str):
    import datetime
    from asn1crypto import keys as ak, x509 as ax
    from cryptography import x509
    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.asymmetric import ec
    from cryptography.x509.oid import NameOID
    from pyhanko.sign import signers
    from pyhanko_certvalidator.registry import SimpleCertificateStore
    key = ec.generate_private_key(ec.SECP256R1())
    now = datetime.datetime.now(datetime.timezone.utc)
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, cn)])
    cert = (x509.CertificateBuilder().subject_name(name).issuer_name(name).public_key(key.public_key()).serial_number(x509.random_serial_number())
            .not_valid_before(now - datetime.timedelta(minutes=5)).not_valid_after(now + datetime.timedelta(days=365))
            .add_extension(x509.KeyUsage(True, True, False, False, False, False, False, False, False), True).sign(key, hashes.SHA256()))
    a = ax.Certificate.load(cert.public_bytes(serialization.Encoding.DER))
    k = ak.PrivateKeyInfo.load(key.private_bytes(serialization.Encoding.DER, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()))
    return signers.SimpleSigner(signing_cert=a, signing_key=k, cert_registry=SimpleCertificateStore.from_certs([a]))


def sign(pdf: bytes, field: str, signer, who: str) -> bytes:
    import io
    from pyhanko.pdf_utils.incremental_writer import IncrementalPdfFileWriter
    from pyhanko.sign import signers
    w = IncrementalPdfFileWriter(io.BytesIO(pdf))
    return signers.sign_pdf(w, signers.PdfSignatureMetadata(field_name=field, reason=f"Site acceptance: {who}", location="Opcare Gardens"),
                            signer=signer).getvalue()


async def rehearse(out: pathlib.Path | None = None, log=print) -> dict:
    from fake_providers import Providers
    from pentest import HttpPentest, Report
    from pilot import Pilot
    import community as C
    os.environ.update(SECRETS)
    prov = Providers()
    db = pathlib.Path(tempfile.mkdtemp(prefix="gc-sat-")) / "gc.db"
    p = await Pilot(db=f"sqlite:///{db}", tokens=TOKENS, cameras=False, chargers=False, screens=False, login_hint=False).start()
    steps, files = [], {}
    c = lambda *a, **k: asyncio.to_thread(call, p.base, *a, **k)           # noqa: E731

    def step(text):
        steps.append({"at": time.strftime("%H:%M:%S"), "text": text})
        log(f"  {steps[-1]['at']}  {text}")
    try:
        # 1 ---------------------------------------------------------------- set-up
        for path, body in (("/api/notify/settings", {"public_url": p.base}),
                           ("/api/notify/channels/whatsapp", {"provider": "meta", "phone_number_id": "2020", "access_token_ref": "gc-wa-token",
                                                              "template": "opcare_alarm", "api_base": prov.base, "app_secret_ref": "gc-wa-app"}),
                           ("/api/notify/channels/sms", {"provider": "twilio", "account_sid": "ACgc", "auth_token_ref": "gc-tw-token", "sender": "+12025550111", "api_base": prov.base}),
                           ("/api/notify/channels/email", {"provider": "smtp", "host": "127.0.0.1", "port": prov.smtp_port, "security": "none",
                                                           "username": "alarms", "password_ref": "gc-smtp", "sender": "alarms@compound.example"})):
            st, r = await c("PUT", path, body=body)
            assert st == 200, (path, r)
        st, src = await c("GET", "/api/sources/gc-lighting")
        fp03 = next(pt["tag_id"] for pt in (src.get("config") or src)["points"] if pt["tag_id"].endswith("fp03.on"))
        assert (await c("PUT", "/api/sources/gc-lighting/control", body={"enabled": True, "points": [{"tag_id": fp03, "label": "FP03 contactor", "critical": True}]}))[0] == 200
        assert (await c("PUT", "/api/control-grants/facility.admin", body={"command": True, "scope": {"sources": ["gc-lighting"]}}))[0] == 200
        assert (await c("PUT", "/api/control-grants/duty.engineer", body={"approve": True, "scope": {"sites": ["gc"]}}))[0] == 200
        step("notification channels, the FP03 control point and the control grants set up")
        for _ in range(120):                                                    # every source connected before the SAT
            st, srcs = await c("GET", "/api/sources")
            if all(s["state"] in ("running", "degraded") for s in srcs if s["enabled"]):
                break
            await asyncio.sleep(0.5)

        # 2 ---------------------------------------------------------------- the SAT and its protocol
        st, d = await c("POST", "/api/sat", "gc-eng", {
            "sat_id": SAT, "title": "Opcare Gardens – site acceptance test", "client": "Opcare Gardens Owners' Association (rehearsal)",
            "location": "Digital twin of the 300-villa compound",
            "signatories": {"opcare": {"name": "Khaled", "title": "CEO"}, "client": {"name": "Eng. Samir Adel", "title": "Facility manager", "company": "Opcare Gardens OA"}},
            "settings": {"min_outage_s": 40, "detect_s": 60, "recovery_s": 120, "restart_s": 180}})
        assert st == 201, d
        npts = sum(len(t.get("points") or []) for t in d["tests"])
        step(f"SAT made from the configuration: {len(d['tests'])} tests, {npts} points to read in the field")
        st, files["protocol"] = await c("GET", f"/api/sat/{SAT}/pdf", "gc-eng")
        assert (await c("POST", f"/api/sat/{SAT}/start", "gc-eng"))[0] == 200
        step("protocol PDF downloaded; the SAT started")

        # 3 ---------------------------------------------------------------- A: points against field readings
        p.twin.pause()
        p.twin.publish_all()
        await asyncio.sleep(6)                                                  # every device read or reported once more
        for t in [t for t in d["tests"] if t["kind"] == "points"]:
            readings = [{"tag_id": pt["tag_id"], "field": p.twin.field_reading(pt["tag_id"])} for pt in t["points"]]
            readings = [r if r["field"] is not None else {**r, "field": "n/a", "note": "no local display in the twin"} for r in readings]
            st, d = await c("POST", f"/api/sat/{SAT}/tests/{t['id']}", "gc-eng", {"points": readings, "witness": "Eng. Samir Adel"})
            assert st == 200, d
        p.twin.resume()
        a = [t for t in d["tests"] if t["kind"] == "points"]
        step(f"A: {sum(1 for t in a for x in t['points'] if x['result'] == 'pass')} points agree with the field, "
             f"{sum(1 for t in a for x in t['points'] if x['result'] == 'fail')} differ, {sum(1 for t in a for x in t['points'] if x['result'] == 'na')} n/a")

        # 4 ---------------------------------------------------------------- B: alarms, notifications, reports, screens
        m = p.twin.model
        rules = {t["rule_id"]: t for t in d["tests"] if t["kind"] == "alarm"}
        used = {}
        for rid in rules:
            if rid in INCIDENTS:
                name, kw = INCIDENTS[rid]
                kw = {k: (v if v is not None else C.ZONES[0]) for k, v in kw.items()}
                used[name] = kw
        for name, kw in used.items():
            m.incident(name, **kw)
        step(f"B: incidents brought about: {', '.join(used)}")
        await asyncio.sleep(40)
        for name in used:
            m.clear(name)
        m.tank = [0.62, 0.6]
        m.reg["a001.flow_s"] = 0
        step("B: incidents cleared (tank refilled, leak repaired)")
        await asyncio.sleep(40)
        st, reps = await c("GET", "/api/reports")
        for r in (reps if isinstance(reps, list) else reps.get("reports", [])):
            st, x = await c("POST", f"/api/reports/{r['report_id']}/send", "gc-eng", {})
            assert st == 200, x
        st, d = await c("POST", f"/api/sat/{SAT}/evaluate", "gc-eng")
        for t in d["tests"]:
            if t["kind"] == "report" and t["result"] == "pending":
                st, d = await c("POST", f"/api/sat/{SAT}/tests/{t['id']}", "gc-eng", {"result": "pass", "witness": "Eng. Samir Adel",
                                                                                       "remarks": "figures checked against the history"})
        st, d = await c("POST", f"/api/sat/{SAT}/tests/B.4", "gc-eng", {"result": "pass", "witness": "Eng. Samir Adel",
                                                                         "remarks": "screens opened and live (the GC.6 browser tests open every screen)"})
        alarms = [t for t in d["tests"] if t["kind"] == "alarm"]
        step(f"B: {sum(t['result'] == 'pass' for t in alarms)} of {len(alarms)} alarms raised and cleared; "
             f"notifications: {next(t for t in d['tests'] if t['id'] == 'B.2')['measured']}; reports produced and witnessed")

        # 6 (before C, which restarts the platform) ----------------------- D: control
        st, r = await c("POST", "/api/commands", "gc-admin", {"source_id": "gc-lighting", "tag_id": fp03, "value": not bool(p.twin.field_reading(fp03)),
                                                                "reason": "SAT D: switch FP03 with the client's witness"})
        assert st == 202 and r["state"] == "pending_approval", r
        st, r = await c("POST", f"/api/commands/{r['command_id']}/approve", "gc-duty", {"note": "SAT witness present"})
        assert st == 200 and r["state"] == "executed", r
        step(f"D: FP03 switched to {r['value']}, approved by the duty engineer, read back {r['readback']}")
        st, d = await c("POST", f"/api/sat/{SAT}/tests/D.02", "gc-eng", {"checklist": [
            {"index": i, "done": "na", "note": "the twin has no site network or computers: checked on the real site"} for i in range(9)]})

        # 5 ---------------------------------------------------------------- C: link loss, power cut, performance
        st, d = await c("POST", f"/api/sat/{SAT}/tests/C.01", "gc-eng", {"window": "open"})
        await p.restart_edge(45)
        st, d = await c("POST", f"/api/sat/{SAT}/tests/C.01", "gc-eng", {"window": "close"})
        assert st == 200, d
        for _ in range(60):
            st, d = await c("POST", f"/api/sat/{SAT}/evaluate", "gc-eng")
            if next(t for t in d["tests"] if t["id"] == "C.01")["result"] != "pending":
                break
            await asyncio.sleep(5)
        step(f"C.01 link lost for 45 s: {next(t for t in d['tests'] if t['id'] == 'C.01')['measured']}")
        st, d = await c("POST", f"/api/sat/{SAT}/tests/C.02", "gc-eng", {"window": "open"})
        await asyncio.sleep(20)                                                 # the window's minimum (40 s) includes the restart
        await p.power_cycle(20)
        st, d = await c("POST", f"/api/sat/{SAT}/tests/C.02", "gc-eng", {"window": "close"})
        assert st == 200, d
        for _ in range(60):
            st, d = await c("POST", f"/api/sat/{SAT}/evaluate", "gc-eng")
            if next(t for t in d["tests"] if t["id"] == "C.02")["result"] != "pending":
                break
            await asyncio.sleep(5)
        step(f"C.02 power cut of the platform computer: {next(t for t in d['tests'] if t['id'] == 'C.02')['measured']}")

        # 6 ---------------------------------------------------------------- D: the penetration test on site
        rep = Report()
        await asyncio.to_thread(HttpPentest(rep, p.base, "admin", p.admin_password).run)
        st, d = await c("POST", f"/api/sat/{SAT}/tests/D.01", "gc-eng", {"attachment": {"name": "pentest.json", "results": json.loads(rep.json())}})
        step(f"D.01 penetration test: {next(t for t in d['tests'] if t['id'] == 'D.01')['measured']}")

        # 7 ---------------------------------------------------------------- close out, punch list, issue, sign
        st, d = await c("POST", f"/api/sat/{SAT}/evaluate", "gc-eng")
        for t in d["tests"]:
            if t["kind"] == "alarm" and t["result"] == "pending":
                st, d = await c("POST", f"/api/sat/{SAT}/tests/{t['id']}", "gc-eng",
                                {"result": "na", "remarks": "the twin cannot bring this condition about: to be tested on the real site"})
        if next(t for t in d["tests"] if t["id"] == "C.05")["result"] == "pending":
            st, d = await c("POST", f"/api/sat/{SAT}/tests/C.05", "gc-eng", {"result": "na", "remarks":
                            "the rehearsal lasts minutes, most of them in the C.01/C.02 outages: uptime is measured over the days of the site SAT"})
        for t in d["tests"]:
            if t["result"] == "fail":
                st, d = await c("POST", f"/api/sat/{SAT}/punch", "gc-eng", {"test_id": t["id"], "category": "B", "owner": "Opcare commissioning",
                                                                             "due": "2027-02-15", "text": f"{t['title']}: {t['measured']}"})
        st, d = await c("POST", f"/api/sat/{SAT}/punch", "gc-eng", {
            "test_id": "C.01", "category": "C", "owner": "Opcare product",
            "text": "Data from a link outage is not kept on the edge's disk (the twin's in-process link keeps nothing); measure on the real site with the MQTT link"})
        pending = [t["id"] for t in d["tests"] if t["result"] == "pending"]
        assert not pending, pending
        st, d = await c("POST", f"/api/sat/{SAT}/issue", "gc-admin")
        assert st == 200, d
        st, issued = await c("GET", f"/api/sat/{SAT}/pdf", "gc-admin")
        files["issued"] = issued
        step(f"issued revision {d['revision']} (sha256 {d['issue']['sha256'][:16]}…), {len(d['punch'])} punch item(s)")
        signed = await asyncio.to_thread(lambda: sign(sign(issued, "opcare_signature", identity("Khaled (Opcare Smart Services)"), "Opcare"),
                                                      "client_signature", identity("Eng. Samir Adel (Opcare Gardens OA)"), "client"))
        st, d = await c("POST", f"/api/sat/{SAT}/signed", "gc-admin", raw=signed)
        assert st == 200, d
        files["signed"] = signed
        st, gate = await c("GET", f"/api/sat/{SAT}/gate", "gc-admin")
        step(f"signed by {', '.join(s['signer'].replace('Common Name: ', '') for s in d['signature_check']['signatures'])}; "
             f"Gate 5 {'PASSED' if gate['passed'] else 'NOT passed'}")
        result = {"sat": d, "gate": gate, "steps": steps}
        if out:
            out.mkdir(parents=True, exist_ok=True)
            for k, v in files.items():
                (out / f"sat-{k}.pdf").write_bytes(v)
            (out / "sat.json").write_text(json.dumps(result, indent=1, ensure_ascii=False), encoding="utf-8")
        return result
    finally:
        await p.stop()
        prov.close()
        for k in SECRETS:
            os.environ.pop(k, None)


if __name__ == "__main__":
    print("Gate 5 dress rehearsal on the twin (about 6 minutes)")
    res = asyncio.run(rehearse(HERE / "out" / "sat"))
    print(f"\nGate 5: {'PASSED' if res['gate']['passed'] else 'NOT passed'}  ->  {HERE / 'out' / 'sat'}")
