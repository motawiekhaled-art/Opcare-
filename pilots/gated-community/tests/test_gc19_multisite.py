"""GC.19 – the compound shared out (step 7.1): the developer is a customer of the platform, with contractors who see
only their part of it, and a second customer on the same platform who sees nothing of the compound.

The full twin runs. Opcare's admin makes the developer a customer (site gc, the compound's asset tree) and a second
customer with a site of its own. The developer's people get roles on parts of the asset tree: the facility manager is
admin of everything; the security contractor operates the gates and the perimeter; the clubhouse operator the
clubhouse; the water engineer the pump station and the network. Then three incidents at once — gate 2 forced, the
running booster pump trips, the clubhouse fire alarm — and each person sees, and may acknowledge, only their own.
The second customer's viewer calls every route of the API: nothing of the compound comes back.

Run from the repository root:  python -m pytest pilots -q
"""
import asyncio
import json
import pathlib
import sys
import time

HERE = pathlib.Path(__file__).resolve().parents[1]
ROOT = HERE.parents[1]
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(ROOT / "security" / "pentest"))
sys.path.insert(0, str(ROOT / "platform" / "tests"))

PW = "Gc19-people-2026"


def test_the_compound_shared_between_customers_and_contractors():
    from pentest import api_routes
    from pilot import Pilot
    from test_config_screens import http

    async def run():
        async with Pilot(cameras=False, chargers=False, screens=False, login_hint=False) as p:
            call = lambda m, path, tok=None, body=None: asyncio.to_thread(http, m, p.base + path, tok, body)   # noqa: E731
            st, r = await call("POST", "/api/login", None, {"username": "admin", "password": p.admin_password})
            staff = r["token"]
            st, r = await call("PUT", "/api/tenants/gc-dev", staff, {"name": "Compound developer", "name_ar": "مطور الكمبوند", "sites": ["gc"], "roots": ["gc"]})
            assert st == 200, r
            st, r = await call("PUT", "/api/tenants/other", staff, {"name": "Another customer", "sites": ["other-site"], "roots": []})
            assert st == 200, r
            people = {"fm.manager": ("gc-dev", [{"asset": "*", "role": "admin"}]),
                      "sec.contractor": ("gc-dev", [{"asset": "security", "role": "operator"}]),
                      "club.operator": ("gc-dev", [{"asset": "clubhouse", "role": "operator"}]),
                      "water.engineer": ("gc-dev", [{"asset": "ps1", "role": "engineer"}, {"asset": "water", "role": "engineer"}])}
            st, r = await call("POST", "/api/users", staff, {"username": "other.view", "name": "Other", "password": PW, "tenant": "other",
                                                             "roles": [{"asset": "*", "role": "viewer"}], "must_change_password": False, "role": "viewer"})
            assert st == 201, r
            tok = {}
            for u, (tid, roles) in people.items():
                st, r = await call("POST", "/api/users", staff if u == "fm.manager" else tok["fm.manager"],
                                   {"username": u, "name": u, "password": PW, "tenant": tid, "roles": roles, "must_change_password": False, "role": "viewer"})
                assert st == 201, (u, r)                                 # the developer's admin adds the contractors himself
                st, r = await call("POST", "/api/login", None, {"username": u, "password": PW})
                tok[u] = r["token"]
            st, r = await call("POST", "/api/login", None, {"username": "other.view", "password": PW})
            tok["other.view"] = r["token"]

            m = p.twin.model
            running = next(i for i, x in enumerate(m.v["ps"]["pumps"]) if x["running"])
            for inc, kw in (("gate_forced", {"gate": "gate-2"}), ("pump_trip", {"pump": running}), ("fire_alarm", {})):
                m.incident(inc, **kw)
            want = {"gate-forced", "pump-trip", "fire"}
            t0 = time.time()
            while time.time() - t0 < 60:
                st, al = await call("GET", "/api/alarms?limit=2000", staff)
                if want <= {a["rule_id"] for a in al["alarms"] if a["active"]}:
                    break
                await asyncio.sleep(1)
            assert want <= {a["rule_id"] for a in al["alarms"] if a["active"]}

            async def rules(u):
                st, al = await call("GET", "/api/alarms?limit=2000", tok[u])
                assert st == 200, al
                return {a["rule_id"] for a in al["alarms"] if a["active"]}, al
            seen = {u: (await rules(u))[0] & want for u in people}
            assert seen == {"fm.manager": want, "sec.contractor": {"gate-forced"}, "club.operator": {"fire"}, "water.engineer": {"pump-trip"}}, seen
            st, r = await call("POST", "/api/alarms-ack", tok["sec.contractor"], {"all": True, "comment": "Guard posted at gate 2"})
            assert st == 200 and r["acknowledged"] >= 1
            _, al = await rules("fm.manager")
            acked = {a["rule_id"]: a["acked"] for a in al["alarms"] if a["rule_id"] in want}
            assert acked == {"gate-forced": True, "pump-trip": False, "fire": False}, acked
            fire = next(a["alarm_id"] for a in al["alarms"] if a["rule_id"] == "fire")
            st, r = await call("POST", "/api/alarms-ack", tok["sec.contractor"], {"ids": [fire]})
            assert r["acknowledged"] == 0                                # not his to acknowledge
            # what each sees of the asset tree and the tags
            st, tree = await call("GET", "/api/assets", tok["water.engineer"])
            full = {a["asset_id"] for a in tree["assets"] if not a.get("context")}
            assert "ps1" in full and "water" in full and "clubhouse" not in full and "security" not in full
            t = time.perf_counter()
            st, tags = await call("GET", "/api/tags?limit=20000", tok["fm.manager"])
            all_tags_s = time.perf_counter() - t
            st, staff_tags = await call("GET", "/api/tags?limit=20000", staff)
            assert len(tags) == len(staff_tags) >= 3000 and all_tags_s < 2, (len(tags), all_tags_s)
            st, tags = await call("GET", "/api/tags?limit=20000", tok["sec.contractor"])
            assert tags and all(t["tag_id"].startswith(("gc.gate-", "gc.perimeter.")) for t in tags), {t["tag_id"] for t in tags if not t["tag_id"].startswith(("gc.gate-", "gc.perimeter."))}
            st, users = await call("GET", "/api/users", tok["fm.manager"])
            assert {u["username"] for u in users["users"]} == set(people)
            # the other customer: every route, nothing of the compound
            leaks, refused = [], 0
            for rt in [r for r in api_routes() if r["method"] == "GET" and r["role"] and r["path"] != "/api/live"]:
                path = rt["path"]
                for k in ("aid", "tag", "area", "wo", "sid", "iid", "pid", "name", "tid", "rid", "line"):
                    path = path.replace("{" + k + "}", {"aid": "ps1", "tag": "gc.ps1.p1.fault", "area": "security", "wo": "1", "sid": "gc-ps1-opcua",
                                                        "name": "fm.manager", "tid": "gc-dev"}.get(k, "gc-x")).replace("{" + k + ":path}", "gc.x")
                st, body = await call("GET", path, tok["other.view"])
                if st == 403 and body and body["error"]["code"] == "TENANT_FORBIDDEN":
                    refused += 1
                    continue
                text = json.dumps(body) if st < 400 else ""
                if '"gc.' in text or '"gc-' in text or "Compound developer" in text:
                    leaks.append((rt["path"], st, text[:200]))
            assert not leaks, leaks
            assert refused >= 60
            print(f"\n  4 people of the developer, each their own alarms; the other customer: {refused} routes refused, the rest empty; "
                  f"all {len(staff_tags):,} tags for the developer's admin in {all_tags_s * 1000:.0f} ms")
    asyncio.run(run())
