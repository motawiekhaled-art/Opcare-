"""GC.31 – Gate 9 on the twin: a full day of Opcare Gardens with everything of Phase 9 together, then the gate signed.

Morning: the data key seals every stored key (9.0); Opcare Gardens reports to the FM company's portfolio and keeps its
daily snapshot (9.1). The compound's 300 residents are in the app (9.2): C-012 reports a leak and is alerted, a
resident asks for a repair that the engineer picks up, a visitor's pass is checked at the gate. Afternoon: zone C loses
its power, the burst is triaged and acknowledged; the evening handover goes into the control room's logbook (9.3).
Then the two pieces of evidence: the 300 residents use the app at the same moment (tools/loadtest/residents_load.py,
its own process, recording the result itself), and the security review of the new surfaces (security/pentest,
Phase 9 checks and the general route checks). Gate 9 passes, Opcare signs it, and the report comes out in English and
Arabic.

Run from the repository root:  python -m pytest pilots -q
"""
import asyncio
import json
import os
import pathlib
import subprocess
import sys
import time
import urllib.request

HERE = pathlib.Path(__file__).resolve().parents[1]
ROOT = HERE.parents[1]
for p in (HERE, ROOT / "platform" / "tests", ROOT / "platform", ROOT / "tools" / "loadtest", ROOT / "security" / "pentest"):
    sys.path.insert(0, str(p))


def test_gate9_on_the_twin(tmp_path, monkeypatch):
    from daq_platform.vault import new_key
    monkeypatch.setenv("OPCARE_DATA_KEY", new_key())
    from pentest import HttpPentest, Phase9Pentest, Report
    from pilot import Pilot
    from test_config_screens import http
    import residents_load as rl

    async def run():
        async with Pilot(cameras=False, chargers=False, login_hint=False, history_days=2, screens=False) as p:
            pf, rs, al, ao = p.platform.portfolio, p.platform.residents, p.platform.alarms, p.platform.aiops
            ao.settings["auto"] = False
            call = lambda m, path, tok=None, body=None: asyncio.to_thread(http, m, p.base + path, tok, body)   # noqa: E731
            st, r = await call("POST", "/api/login", None, {"username": "admin", "password": p.admin_password})
            tok = r["token"]
            # -- morning: the portfolio (the platform reports to itself, as an FM company's portfolio would receive it)
            st, m = await call("POST", "/api/portfolio/members", tok, {"name": "Opcare Gardens"})
            assert st == 201, m
            st, ln = await call("PUT", "/api/portfolio/links", tok, {"url": p.base, "key_id": m["member_id"], "key": m["key"], "name": "Delta FM portfolio"})
            assert st == 200, ln
            st, r = await call("POST", "/api/portfolio/links/send", tok)
            assert r["links"][0]["last_ok"], r
            await pf.keep_local_days()
            # -- the residents: 300 of them, one per villa
            accounts = await asyncio.to_thread(rl.setup, p.base, tok, 300, lambda *a: None)
            assert len(accounts) == 300
            st, s1 = await call("POST", "/api/resident/login/password", None, {"email": accounts[0]["email"], "password": accounts[0]["password"]})
            rt = s1["token"]
            villa = s1["resident"]["villa"]
            st, w = await call("POST", "/api/resident/requests", rt, {"title": "The garden irrigation valve is stuck", "text": "Front lawn"})
            assert st == 201, w
            st, r = await call("PATCH", f"/api/work-orders/{w['wo_id']}", tok, {"state": "open", "note": "Plumber at 11:00"})
            assert st == 200, r
            st, pas = await call("POST", "/api/resident/passes", rt, {"visitor": "Ahmed (plumber)", "hours": 4})
            st, chk = await call("POST", "/api/gate/passes/check", tok, {"code": pas["code"]})
            assert chk["valid"] and chk["villa"] == villa
            leak_villa = next(a for a in accounts if a.get("resident_id"))       # the twin's C-012 leak alerts its residents
            p.twin.model.incident("villa_leak", villa="c012")
            for _ in range(60):
                b = (await p.store.run(p.store.asset_tags, ["villa-c012"]))["villa-c012"]
                if any(x["role"] == "water_leak" and x.get("v") for x in b):
                    break
                await asyncio.sleep(1)
            assert await rs.scan_leaks() >= 1 and leak_villa
            p.twin.model.clear("villa_leak")
            # -- afternoon: zone C loses its power; the burst is triaged and acknowledged by the operator
            zone_c = p.twin.community.zone("c")
            p.twin.model.incident("power_cut", zone="c")
            t0 = time.time()
            while sum(1 for a in al.alarms.values() if a["rule_id"] == "villa-power-off" and a["active"]) < len(zone_c):
                assert time.time() - t0 < 60, "zone C never raised its alarms"
                await asyncio.sleep(1)
            ao.settings["auto"] = True
            tri = [d for d in await ao.scan() if d["kind"] == "triage"]
            ao.settings["auto"] = False
            assert len(tri) == 1 and tri[0]["facts"]["cause"]["kind"] == "power"
            st, r = await call("POST", f"/api/aiops/drafts/{tri[0]['draft_id']}/approve", tok, {"ack": True})
            assert st == 200, r
            p.twin.model.clear("power_cut")
            # -- evening: the handover into the control room's logbook
            st, h = await call("POST", "/api/aiops/drafts", tok, {"kind": "handover", "area": "control-room"})
            st, r = await call("POST", f"/api/aiops/drafts/{h['draft_id']}/approve", tok, {"text": h["text"] + "\nZone C restored by the utility at 16:40."})
            assert st == 200 and r["result"]["area"] == "control-room", r
            st, g = await call("GET", "/api/gate9", tok)
            day = {c["id"]: c for c in g["criteria"]}
            for cid in ("secrets", "portfolio", "residents", "drafts"):
                assert day[cid]["passed"], (cid, day[cid]["detail"])
            assert not g["ready"] and day["load"]["detail"] == "not recorded yet"
            assert day["residents"]["facts"]["leak_alerts"] >= 1 and day["residents"]["facts"]["passes_used"] == 1
            assert day["secrets"]["facts"]["keys"] >= 2 and not day["secrets"]["facts"]["in_plain"]
            # -- evidence 1: 300 residents at the same moment, from the load tool's own process, recorded by the tool
            pw_file = tmp_path / "admin_password"
            pw_file.write_text(p.admin_password)
            acc_file = tmp_path / "accounts.json"
            acc_file.write_text(json.dumps(accounts))
            out = tmp_path / "load.json"
            proc = await asyncio.create_subprocess_exec(sys.executable, str(ROOT / "tools/loadtest/residents_load.py"), "--url", p.base,
                                                        "--accounts", str(acc_file), "--admin-password-file", str(pw_file), "--gate9",
                                                        "--out", str(out), "--ramp", "30", stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
            text = (await proc.communicate())[0].decode()
            print(text)
            assert proc.returncode == 0, text
            res = json.loads(out.read_text())
            assert res["concurrency"] == 300 and res["errors"] == 0 and res["p95_ms"] <= 1000 and res["signin_p95_ms"] <= 3000, res
            # -- evidence 2: the security review (the general route checks without the brute force, then Phase 9's)
            rep = Report()
            hp = HttpPentest(rep, p.base, "admin", p.admin_password, brute_force=False)

            def general():
                st, r = hp.login("admin", p.admin_password)
                hp.tokens["admin"] = r["token"]
                try:
                    hp.accounts()
                    hp.unauthenticated()
                    hp.privilege_escalation()
                    hp.token_transport()
                    hp.headers()
                finally:
                    hp.cleanup()
            await asyncio.to_thread(general)
            await asyncio.to_thread(Phase9Pentest(rep, p.base, "admin", p.admin_password, code_reader=lambda: getattr(rs, "last_code", None)).run)
            failed = [(r.id, r.detail) for r in rep.results if r.status != "PASS"]
            assert not failed, failed
            st, g = await call("POST", "/api/gate9/evidence", tok, {"kind": "security", "results": json.loads(rep.json())})
            assert st == 200, g
            # -- Gate 9: ready, signed, the report in English and Arabic
            assert g["ready"], [(c["id"], c["passed"], c["detail"]) for c in g["criteria"]]
            st, g = await call("POST", "/api/gate9/sign", tok, {"name": "Khaled Motawie", "title": "CEO, Opcare Smart Services", "comment": "Phase 9 done on the twin"})
            assert st == 200 and g["signed"], g
            for lang in ("en", "ar"):
                req = urllib.request.Request(p.base + f"/api/gate9/report?lang={lang}", headers={"Authorization": f"Bearer {tok}"})
                pdf = await asyncio.to_thread(lambda: urllib.request.urlopen(req, timeout=60).read())
                assert pdf[:4] == b"%PDF" and len(pdf) > 5000
                if os.environ.get("OPCARE_GATE9_REPORT_DIR"):
                    pathlib.Path(os.environ["OPCARE_GATE9_REPORT_DIR"], f"gate9-twin-{lang}.pdf").write_bytes(pdf)
            load = next(c for c in g["criteria"] if c["id"] == "load")
            assert load["facts"]["server_seen"] >= 300, load
    asyncio.run(run())
