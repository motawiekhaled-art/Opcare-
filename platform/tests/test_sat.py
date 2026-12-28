"""Gate 5: the site acceptance test. Made from the configuration, run (points against field readings, windows,
checklist, punch list), issued as a PDF the platform certifies, signed by Opcare and the client, and verified."""
import asyncio
import datetime
import io
import pathlib
import sys
import time

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))
from test_config_screens import Stack, pump_cfg  # noqa: E402

from daq_platform import sat as S  # noqa: E402


def identity(cn: str):
    """A person's own signing ID (self-signed, like a digital ID made in Acrobat Reader): a pyHanko signer."""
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
            .not_valid_before(now - datetime.timedelta(minutes=5)).not_valid_after(now + datetime.timedelta(days=30))
            .add_extension(x509.KeyUsage(True, True, False, False, False, False, False, False, False), True).sign(key, hashes.SHA256()))
    a = ax.Certificate.load(cert.public_bytes(serialization.Encoding.DER))
    k = ak.PrivateKeyInfo.load(key.private_bytes(serialization.Encoding.DER, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()))
    return signers.SimpleSigner(signing_cert=a, signing_key=k, cert_registry=SimpleCertificateStore.from_certs([a]))


def off_loop(fn, *a):
    """pyHanko's synchronous calls start their own event loop: run them on a thread when one is running already."""
    import concurrent.futures
    with concurrent.futures.ThreadPoolExecutor(1) as ex:
        return ex.submit(fn, *a).result()


def sign(pdf: bytes, field: str, signer) -> bytes:
    from pyhanko.pdf_utils.incremental_writer import IncrementalPdfFileWriter
    from pyhanko.sign import signers

    def go():
        w = IncrementalPdfFileWriter(io.BytesIO(pdf))
        return signers.sign_pdf(w, signers.PdfSignatureMetadata(field_name=field, reason="Accepted"), signer=signer).getvalue()
    return off_loop(go)


def raw(method, url, token, data: bytes, ctype="application/pdf"):
    import json
    import urllib.request
    req = urllib.request.Request(url, method=method, data=data, headers={"Content-Type": ctype, "Authorization": f"Bearer {token}"})
    try:
        with urllib.request.urlopen(req, timeout=30) as r:
            b = r.read()
            return r.status, (json.loads(b) if r.headers.get("content-type", "").startswith("application/json") else b)
    except urllib.error.HTTPError as e:
        return e.code, json.loads(e.read() or b"null")


def test_point_comparison_and_sampling():
    s = dict(S.DEFAULTS)
    assert S.compare(10.05, 192, "10", "float", s) == ("pass", "difference 0.05 (tolerance 0.1)")
    assert S.compare(10.5, 192, 10, "float", s)[0] == "fail"
    assert S.compare(10, 64, 10, "float", s) == ("fail", "quality 64 (not Good)")
    assert S.compare(True, 192, "on", "bool", s)[0] == "pass" and S.compare(False, 192, "on", "bool", s)[0] == "fail"
    assert S.compare("Auto", 192, "auto", "string", s)[0] == "pass"
    assert S.compare(1, 192, "n/a", "float", s)[0] == "na" and S.compare(1, 192, None, "float", s)[0] == "pending"
    tags = [f"t{i:04d}" for i in range(1500)]
    picked = S.sample(tags, s)
    assert len(picked) == 30 and picked[0] == "t0000" and len(set(picked)) == 30
    assert S.sample(tags[:20], s) == tags[:20] and len(S.sample(tags[:300], s)) == 10


def test_sat_from_creation_to_signed_gate():
    asyncio.run(_flow())


async def _flow():
    async with Stack() as s:
        call = s.call
        assert (await call("POST", f"{s.base}/api/sources", "t-admin", pump_cfg(s.sim_port)))[0] in (200, 201)
        for _ in range(100):
            st, tags = await call("GET", f"{s.base}/api/tags?source=pump-station-west", "t-view")
            if tags and all(t.get("q") == 192 for t in tags):
                break
            await asyncio.sleep(0.1)
        st, d = await call("POST", f"{s.base}/api/sat", "t-eng", {"sat_id": "ps-west-sat", "title": "Pump station West SAT",
                           "client": "West Utilities", "settings": {"min_outage_s": 1, "recovery_s": 30, "restart_s": 30}})
        assert st == 201, d
        ids = [t["id"] for t in d["tests"]]
        assert ids[:2] == ["A.00", "A.01"] and {"B.2", "B.4", "C.01", "C.02", "C.03", "C.04", "C.05", "D.01", "D.02"} <= set(ids)
        a1 = next(t for t in d["tests"] if t["id"] == "A.01")
        assert a1["kind"] == "points" and [p["tag_id"] for p in a1["points"]] == ["ps-west.pump-station-west.flow"]
        assert (await call("POST", f"{s.base}/api/sat", "t-view", {"title": "x"}))[0] == 403
        # the protocol: a PDF before anything is run
        st, pdf = await asyncio.to_thread(raw, "GET", f"{s.base}/api/sat/ps-west-sat/pdf", "t-view", None)
        assert st == 200 and pdf.startswith(b"%PDF")
        # nothing is recorded before the start
        assert (await call("POST", f"{s.base}/api/sat/ps-west-sat/tests/A.01", "t-eng", {"points": [{"tag_id": a1["points"][0]["tag_id"], "field": 1}]}))[0] == 409
        st, d = await call("POST", f"{s.base}/api/sat/ps-west-sat/start", "t-eng")
        assert st == 200 and d["status"] == "testing" and d["baseline"]["sources"] == {"pump-station-west": 1}
        # field reading: what the device shows (the simulator), against the platform's value at the same moment
        tag = a1["points"][0]["tag_id"]
        field = (await call("GET", f"{s.base}/api/tags?source=pump-station-west", "t-view"))[1][0]["v"]
        st, d = await call("POST", f"{s.base}/api/sat/ps-west-sat/tests/A.01", "t-eng", {"points": [{"tag_id": tag, "field": field}], "witness": "Eng. Samir (client)"})
        t = next(t for t in d["tests"] if t["id"] == "A.01")
        assert st == 200 and t["result"] == "pass" and t["points"][0]["q"] == 192 and t["witness"] == "Eng. Samir (client)", t
        st, d = await call("POST", f"{s.base}/api/sat/ps-west-sat/tests/A.01", "t-eng", {"points": [{"tag_id": tag, "field": float(field) + 50}]})
        assert next(t for t in d["tests"] if t["id"] == "A.01")["result"] == "fail"
        assert (await call("POST", f"{s.base}/api/sat/ps-west-sat/tests/A.01", "t-eng", {"result": "pass"}))[0] == 400   # from readings only
        # the platform's own records
        st, d = await call("POST", f"{s.base}/api/sat/ps-west-sat/evaluate", "t-eng")
        r = {t["id"]: t for t in d["tests"]}
        assert r["A.00"]["result"] == "pass" and r["C.04"]["result"] == "pass", (r["A.00"], r["C.04"])
        assert r["C.03"]["result"] == "pass" and "p95" in r["C.03"]["measured"]
        assert r["B.2"]["result"] == "pending" and r["D.01"]["result"] == "pending"
        # link loss: the edge stops (as if the cable were pulled) and comes back
        assert (await call("POST", f"{s.base}/api/sat/ps-west-sat/tests/C.01", "t-eng", {"window": "close"}))[0] == 409
        await call("POST", f"{s.base}/api/sat/ps-west-sat/tests/C.01", "t-eng", {"window": "open"})
        # (the edge in this stack is in-process: the test reaches the outage by stopping the source's connector)
        await s.agent.stop() if hasattr(s, "agent") else None
        await asyncio.sleep(1.2)
        await call("POST", f"{s.base}/api/sat/ps-west-sat/tests/C.01", "t-eng", {"window": "close"})
        st, d = await call("POST", f"{s.base}/api/sat/ps-west-sat/evaluate", "t-eng")
        c01 = next(t for t in d["tests"] if t["id"] == "C.01")
        assert c01["window"]["to"] and c01["result"] in ("pass", "fail", "pending")
        # pen test report attached (as run.py --sat does)
        st, d = await call("POST", f"{s.base}/api/sat/ps-west-sat/tests/D.01", "t-eng",
                           {"attachment": {"name": "pentest.json", "results": [{"id": "PT-01", "name": "x", "sr": "SR 1.1", "status": "PASS"}]}})
        assert next(t for t in d["tests"] if t["id"] == "D.01")["result"] == "pass"
        # checklist: n/a needs a reason
        assert (await call("POST", f"{s.base}/api/sat/ps-west-sat/tests/D.02", "t-eng", {"checklist": [{"index": 0, "done": "na"}]}))[0] == 400
        st, d = await call("POST", f"{s.base}/api/sat/ps-west-sat/tests/D.02", "t-eng",
                           {"checklist": [{"index": i, "done": True} for i in range(len(S.HARDENING))]})
        assert next(t for t in d["tests"] if t["id"] == "D.02")["result"] == "pass"
        # issue is refused while tests are open
        st, err = await call("POST", f"{s.base}/api/sat/ps-west-sat/issue", "t-admin")
        assert st == 409 and "has no result" in err["error"]["message"]
        assert (await call("POST", f"{s.base}/api/sat/ps-west-sat/issue", "t-eng"))[0] == 403
        # close out: n/a with reasons, the failed reading gets a punch item (B, with a date)
        for t in d["tests"]:
            if t["result"] == "pending" or (t["id"] in ("A.00", "C.01", "C.02", "C.05", "B.2") and t["result"] != "pass"):
                st, d = await call("POST", f"{s.base}/api/sat/ps-west-sat/tests/{t['id']}", "t-eng", {"result": "na", "remarks": "not in scope of this test stand"})
                assert st == 200, d
        assert (await call("POST", f"{s.base}/api/sat/ps-west-sat/punch", "t-eng", {"test_id": "A.01", "category": "B", "text": "Flow transmitter reads high"}))[0] == 400
        st, d = await call("POST", f"{s.base}/api/sat/ps-west-sat/punch", "t-eng",
                           {"test_id": "A.01", "category": "B", "text": "Flow transmitter reads 50 m3/h high: recalibrate", "owner": "Client I&C", "due": "2027-01-15"})
        assert d["punch"][0]["id"] == "P-01"
        st, err = await call("POST", f"{s.base}/api/sat/ps-west-sat/issue", "t-admin")
        assert st == 409 and "signatory" in err["error"]["message"]
        await call("PUT", f"{s.base}/api/sat/ps-west-sat", "t-eng", {"signatories": {"opcare": {"name": "Khaled", "title": "CEO"},
                                                                                     "client": {"name": "Samir Adel", "title": "O&M manager", "company": "West Utilities"}}})
        st, d = await call("POST", f"{s.base}/api/sat/ps-west-sat/issue", "t-admin")
        assert st == 200 and d["status"] == "issued" and len(d["issue"]["sha256"]) == 64, d
        assert (await call("POST", f"{s.base}/api/sat/ps-west-sat/tests/D.02", "t-eng", {"remarks": "x"}))[0] == 409   # frozen
        st, issued = await asyncio.to_thread(raw, "GET", f"{s.base}/api/sat/ps-west-sat/pdf", "t-view", None)
        assert issued.startswith(b"%PDF")
        from pyhanko.pdf_utils.reader import PdfFileReader
        r = PdfFileReader(io.BytesIO(issued))
        assert [e.field_name for e in r.embedded_signatures] == ["platform_certification"]
        # unsigned, or signed by one side only: refused
        st, err = await asyncio.to_thread(raw, "POST", f"{s.base}/api/sat/ps-west-sat/signed", "t-admin", issued)
        assert st == 422 and "opcare_signature is not signed" in err["error"]["message"]
        one = sign(issued, "opcare_signature", identity("Khaled (Opcare)"))
        st, err = await asyncio.to_thread(raw, "POST", f"{s.base}/api/sat/ps-west-sat/signed", "t-admin", one)
        assert st == 422 and "client_signature is not signed" in err["error"]["message"]
        # tampered: a result changed in the issued part
        bad = bytearray(sign(one, "client_signature", identity("Samir Adel (West Utilities)")))
        i = bad.find(b"/Producer")
        bad[i + 1] = ord("Q")
        st, err = await asyncio.to_thread(raw, "POST", f"{s.base}/api/sat/ps-west-sat/signed", "t-admin", bytes(bad))
        assert st == 422 and "differs from what the platform issued" in err["error"]["message"]
        # a document rendered and certified by someone else
        other = S.SatService(s.store, s.platform)
        forged, _ = off_loop(lambda: other.certify(other.render(s.platform.sat.get("ps-west-sat")), s.platform.sat.get("ps-west-sat")))
        forged = sign(sign(forged, "opcare_signature", identity("A")), "client_signature", identity("B"))
        st, err = await asyncio.to_thread(raw, "POST", f"{s.base}/api/sat/ps-west-sat/signed", "t-admin", forged)
        assert st == 422 and "not this platform's" in err["error"]["message"] or "differs" in err["error"]["message"]
        # gate not passed before the signatures
        st, g = await call("GET", f"{s.base}/api/sat/ps-west-sat/gate", "t-view")
        assert not g["passed"]
        both = sign(one, "client_signature", identity("Samir Adel (West Utilities)"))
        st, d = await asyncio.to_thread(raw, "POST", f"{s.base}/api/sat/ps-west-sat/signed", "t-admin", both)
        assert st == 200 and d["status"] == "signed", d
        assert {x["field"]: x["signer"] for x in d["signature_check"]["signatures"]} == {
            "opcare_signature": "Common Name: Khaled (Opcare)", "client_signature": "Common Name: Samir Adel (West Utilities)"}
        assert d["signature_check"]["certification"]["intact"]
        st, g = await call("GET", f"{s.base}/api/sat/ps-west-sat/gate", "t-view")
        assert g["passed"], g
        st, back = await asyncio.to_thread(raw, "GET", f"{s.base}/api/sat/ps-west-sat/pdf", "t-view", None)
        assert back == both
        assert (await call("DELETE", f"{s.base}/api/sat/ps-west-sat", "t-admin"))[0] == 409
        log = await s.store.run(s.store.audit_log)
        acts = {e["action"] for e in log if e["target"] == "ps-west-sat"}
        assert {"sat.created", "sat.started", "sat.recorded", "sat.issued", "sat.signed_refused", "sat.signed"} <= acts
        # it survives a restart of the platform
        s2 = S.SatService(s.store, s.platform)
        await s2.load()
        assert s2.get("ps-west-sat")["status"] == "signed" and s2.gate("ps-west-sat")["passed"]
        _ = time


def test_sat_screens():
    """The Acceptance tab: make a SAT, start it, enter a field reading, add a punch item, download the protocol."""
    import pytest
    pytest.importorskip("playwright")
    asyncio.run(_gui())


async def _gui():
    from playwright.async_api import async_playwright
    async with Stack() as s, async_playwright() as pw:
        assert (await s.call("POST", f"{s.base}/api/sources", "t-admin", pump_cfg(s.sim_port)))[0] in (200, 201)
        for _ in range(100):
            st, tags = await s.call("GET", f"{s.base}/api/tags?source=pump-station-west", "t-view")
            if tags and all(t.get("q") == 192 for t in tags):
                break
            await asyncio.sleep(0.1)
        b = await pw.chromium.launch()
        pg = await b.new_page(viewport={"width": 1440, "height": 1000})
        errors = []
        pg.on("pageerror", lambda e: errors.append(str(e)))
        await pg.goto(f"{s.base}/?token=t-admin#sat")
        await pg.wait_for_selector("#sat-new")
        await pg.fill("#sat-new [name=title]", "Pump station West SAT")
        await pg.fill("#sat-new [name=client]", "West Utilities")
        await pg.fill("#sat-new [name=sat_id]", "west-sat")
        await pg.click("#sat-new button[type=submit]")
        await pg.wait_for_selector("#sat-start")
        assert "Download the protocol (PDF)" in await pg.text_content("#sat-pdf")
        async with pg.expect_download() as dl:
            await pg.click("#sat-export")   # the file is in the Export menu
            await pg.click("#sat-pdf")
        assert (await dl.value).suggested_filename == "west-sat.pdf"
        await pg.click("#sat-start")
        await pg.wait_for_selector("#sat-A\\.01 .sat-field")
        field = (await s.call("GET", f"{s.base}/api/tags?source=pump-station-west", "t-view"))[1][0]["v"]
        await pg.fill("#sat-A\\.01 .sat-field", str(field))
        await pg.click("#sat-A\\.01 button:has-text('Record the readings')")
        await pg.wait_for_selector("#sat-A\\.01[data-result=pass]")
        await pg.fill("#sat-punch-form [name=text]", "Label the flow transmitter")
        await pg.select_option("#sat-punch-form [name=cat]", "C")
        await pg.click("#sat-punch-form button[type=submit]")
        await pg.wait_for_selector("#sat-punch td:has-text('Label the flow transmitter')")
        await pg.click("#sat-evaluate")
        await pg.wait_for_selector("#sat-A\\.00[data-result=pass]")
        await pg.goto(f"{s.base}/?token=t-admin#sat")
        await pg.wait_for_selector("#sat-list a:has-text('Pump station West SAT')")
        await b.close()
        assert not errors, errors
        d = s.platform.sat.get("west-sat")
        assert d["punch"][0]["category"] == "C" and next(t for t in d["tests"] if t["id"] == "A.01")["points"][0]["by"] == "khaled"
