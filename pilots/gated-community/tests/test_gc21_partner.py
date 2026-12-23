"""GC.21 – the compound handed to a partner (step 7.3).

The full twin runs. Opcare makes the compound's developer a customer (site gc, the compound's asset tree) and gives it
to a partner, Nile Integrators, with an admin and an engineer. The partner's admin sees the customer in the portal:
the site's tags and its 17 sources, most connected. They add the developer's water operator, on the pump station only.
The running booster pump trips and the gate is forced: the operator sees the pump trip, not the gate, and opens the
operator manual in Arabic from the help, and its PDF. The partner's engineer reads the integrator manual, passes the
commissioning engineer exam, and anyone can check the certificate. The partner asks for the compound's licence;
Opcare issues it (a file signed offline); the partner downloads it and it installs: the compound is licensed.
Through all of it the partner's people see nothing of the compound's values and nothing of Opcare's configuration.

Run from the repository root:  python -m pytest pilots -q
"""
import asyncio
import pathlib
import sys
import time
import urllib.request

HERE = pathlib.Path(__file__).resolve().parents[1]
ROOT = HERE.parents[1]
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(ROOT / "platform" / "tests"))

DEV_KEY = (ROOT / "tools" / "licensing" / "development-signing-key.pem").read_bytes()
PW = "Gc21-partner-2026"


def test_the_compound_handed_to_a_partner():
    from pilot import Pilot
    from daq_platform.licensing import sign
    from test_config_screens import http
    from test_partners import right_answers

    def raw(url, tok):
        with urllib.request.urlopen(urllib.request.Request(url, headers={"Authorization": f"Bearer {tok}"} if tok else {}), timeout=60) as r:
            return r.status, r.headers.get("Content-Type"), r.read()

    async def run():
        async with Pilot(cameras=False, chargers=False, screens=False, login_hint=False) as p:
            call = lambda m, path, tok=None, body=None: asyncio.to_thread(http, m, p.base + path, tok, body)   # noqa: E731
            st, r = await call("POST", "/api/login", None, {"username": "admin", "password": p.admin_password})
            staff = r["token"]
            st, r = await call("PUT", "/api/tenants/gc-dev", staff, {"name": "Compound developer", "name_ar": "مطور الكمبوند", "sites": ["gc"], "roots": ["gc"]})
            assert st == 200, r
            st, r = await call("PUT", "/api/partners/nile", staff, {"name": "Nile Integrators", "tier": "certified", "country": "Egypt", "tenants": ["gc-dev"]})
            assert st == 200, r
            tok = {}
            for u, role in (("nile.admin", "admin"), ("nile.eng", "engineer")):
                st, r = await call("POST", "/api/partners/nile/people", staff, {"username": u, "name": u.replace(".", " ").title(), "password": PW,
                                                                              "partner_role": role, "must_change_password": False})
                assert st == 201, r
                st, r = await call("POST", "/api/login", None, {"username": u, "password": PW})
                tok[u] = r["token"]
            # the portal: the customer's site, tags and sources (the twin's 12 sources without cameras and chargers)
            t0 = time.time()
            while time.time() - t0 < 45:
                st, r = await call("GET", "/api/partner", tok["nile.admin"])
                assert st == 200, r
                gc = r["customers"][0]["sites"][0]
                if gc["connected"] == gc["sources"]:
                    break
                await asyncio.sleep(1)
            assert gc["site"] == "gc" and 3000 <= gc["tags"] <= 5000 and gc["sources"] == gc["connected"] == 12, gc
            # the partner adds the developer's water operator, on the pump station only
            st, r = await call("POST", "/api/partner/customers/gc-dev/people", tok["nile.admin"],
                               {"username": "water.op", "name": "Water operator", "password": PW, "roles": [{"asset": "ps1", "role": "operator"}],
                                "must_change_password": False})
            assert st == 201, r
            st, r = await call("POST", "/api/login", None, {"username": "water.op", "password": PW})
            tok["water.op"] = r["token"]
            m = p.twin.model
            running = next(i for i, x in enumerate(m.v["ps"]["pumps"]) if x["running"])
            m.incident("pump_trip", pump=running)
            m.incident("gate_forced", gate="gate-2")
            want = {"pump-trip", "gate-forced"}
            t0 = time.time()
            while time.time() - t0 < 60:
                st, al = await call("GET", "/api/alarms?limit=2000", staff)
                if want <= {a["rule_id"] for a in al["alarms"] if a["active"]}:
                    break
                await asyncio.sleep(1)
            st, al = await call("GET", "/api/alarms?limit=2000", tok["water.op"])
            seen = {a["rule_id"] for a in al["alarms"] if a["active"]} & want
            assert seen == {"pump-trip"}, seen
            # the partner's people see none of the compound's values or alarms, and none of Opcare's configuration
            for u in ("nile.admin", "nile.eng"):
                st, al = await call("GET", "/api/alarms?limit=2000", tok[u])
                assert st == 200 and not al["alarms"]
                st, tg = await call("GET", "/api/tags", tok[u])
                assert st == 200 and not (tg if isinstance(tg, list) else [v for v in tg.values() if isinstance(v, list) and v]), tg
                for path in ("/api/tenants", "/api/licence", "/api/audit", "/api/partners", "/api/control-grants"):
                    st, _ = await call("GET", path, tok[u])
                    assert st == 403, (u, path, st)
            # the operator's help and the Arabic manual
            st, r = await call("GET", "/api/docs/operator/ar/03-alarms", tok["water.op"])
            assert st == 200 and r["title"] == "الإنذارات"
            st, ct, pdf = await asyncio.to_thread(raw, p.base + "/api/docs-pdf/operator/ar", tok["water.op"])
            assert st == 200 and pdf.startswith(b"%PDF")
            st, r = await call("GET", "/api/docs/integrator/en/04-commissioning-a-site", tok["water.op"])
            assert st == 404                                              # customers: operator and administrator manuals only
            st, r = await call("GET", "/api/docs/integrator/en/04-commissioning-a-site", tok["nile.eng"])
            assert st == 200
            # the partner's engineer certifies
            st, paper = await call("POST", "/api/training/exams/engineer/start", tok["nile.eng"])
            assert st == 201 and len(paper["questions"]) == 20
            answers = await p.store.run(right_answers, p.store, paper["attempt_id"])
            st, r = await call("POST", f"/api/training/attempts/{paper['attempt_id']}/submit", tok["nile.eng"], {"answers": answers})
            assert st == 200 and r["state"] == "passed", r
            cid = r["certificate"]["cert_id"]
            st, v = await call("GET", f"/api/certificates/{cid}/verify")
            assert st == 200 and v["valid"] and v["organisation"] == "Nile Integrators" and v["title"] == "Certified commissioning engineer"
            # the compound's licence, asked for by the partner and issued by Opcare
            st, req = await call("POST", "/api/partner/licence-requests", tok["nile.eng"],
                                 {"tenant": "gc-dev", "sites": [{"site": "gc", "tier": "5k"}], "add_ons": ["analytics", "predictive", "assistant", "multisite"], "months": 2})
            assert st == 201, req
            lic = sign({"format": 1, "licence_id": "OPC-GC-2", "customer": "Compound developer", "issued": "2026-12-23", "valid_from": "2026-12-23",
                        "valid_until": "2027-02-20", "sites": [{"site": "gc", "tier": "5k"}], "add_ons": ["analytics", "predictive", "assistant", "multisite"],
                        "grace_days": 30}, DEV_KEY, "opcare-dev-1")
            st, r = await call("POST", f"/api/licence-requests/{req['request_id']}/decide", staff, {"action": "issue", "licence": lic})
            assert st == 200 and r["state"] == "issued", r
            st, f = await call("GET", f"/api/partner/licence-requests/{req['request_id']}/file", tok["nile.admin"])
            assert st == 200
            st, state = await call("PUT", "/api/licence", staff, f)        # the partner hands the file to the installation's admin
            assert st == 200 and state["licence"]["licence_id"] == "OPC-GC-2" and state["state"] in ("ok", "warning") and not state["problems"], state
            print(f"\n  partner portal: gc {gc['tags']:,} tags, {gc['connected']}/{gc['sources']} sources connected; "
                  f"operator sees only the pump trip; certificate {cid}; licence OPC-GC-2 issued through the portal")
    asyncio.run(run())
