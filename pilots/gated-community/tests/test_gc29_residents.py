"""GC.29 – the residents' app (roadmap step 9.2) on the twin.

The owners' association of Opcare Gardens imports its 300 villas' residents from a CSV. A resident of villa C-012
signs in with the code sent to her phone and sees her own meters. A leak starts in C-012 (the twin's meter flags water
running all night): one alert reaches C-012's resident and nobody else. She reports the dripping outside tap with a
photo; the FM team gets a requested work order on C-012, opens it, closes it with what was done, and she sees it
closed. She gives her visitor a pass; the guard checks it at gate 1 once. The association's notice reaches every
resident's app.

Run from the repository root:  python -m pytest pilots -q
"""
import asyncio
import base64
import pathlib
import sys
import time

HERE = pathlib.Path(__file__).resolve().parents[1]
ROOT = HERE.parents[1]
for p in (HERE, ROOT / "platform" / "tests", ROOT / "platform"):
    sys.path.insert(0, str(p))

PNG = base64.b64encode(b"\x89PNG\r\n\x1a\n" + b"\x00" * 64).decode()


def test_the_residents_app_on_the_twin():
    from pilot import Pilot
    from test_config_screens import http

    async def run():
        async with Pilot(cameras=False, chargers=False, login_hint=False) as p:
            rs = p.platform.residents
            call = lambda m, path, tok=None, body=None: asyncio.to_thread(http, m, p.base + path, tok, body)   # noqa: E731
            st, r = await call("POST", "/api/login", None, {"username": "admin", "password": p.admin_password})
            tok = r["token"]
            villas = [v.id for v in p.twin.community.villas]
            assert len(villas) == 300
            lines = ["villa,name,phone,email,language"] + [f"villa-{v},Owner {v.upper()},+2010{i:08d},,{'ar' if i % 3 else 'en'}" for i, v in enumerate(villas, 1)]
            st, r = await call("POST", "/api/residents/import", tok, {"csv": "\n".join(lines)})
            assert st == 200 and r["saved"] == 300 and not r["failed"], r
            i_c012 = villas.index("c012") + 1
            phone = f"+2010{i_c012:08d}"
            # sign in with the code, her villa only
            st, r = await call("POST", "/api/resident/login/code", None, {"phone": phone})
            assert st == 200
            st, ses = await call("POST", "/api/resident/login/verify", None, {"phone": phone, "code": rs.last_code})
            assert st == 200 and ses["resident"]["villa"] == "villa-c012"
            rt = ses["token"]
            st, m = await call("GET", "/api/resident/meters", rt)
            assert st == 200 and {x["meter"] for x in m["meters"]} >= {"electricity", "water"}, m
            # a leak in C-012: the meter's flag, then one alert, for C-012 only
            p.twin.model.incident("villa_leak", villa="c012")
            t0 = time.time()
            while time.time() - t0 < 60:
                p.twin.publish_all()
                b = (await p.store.run(p.store.asset_tags, ["villa-c012"]))["villa-c012"]
                if any(x["role"] == "water_leak" and x.get("v") for x in b):
                    break
                await asyncio.sleep(1)
            else:
                raise AssertionError("the twin's meter never flagged the leak")
            assert await rs.scan_leaks() == 1
            st, a = await call("GET", "/api/resident/alerts", rt)
            assert len(a["alerts"]) == 1 and a["alerts"][0]["villa"] == "villa-c012"
            await call("POST", "/api/resident/login/code", None, {"phone": "+201000000001"})
            st, other = await call("POST", "/api/resident/login/verify", None, {"phone": "+201000000001", "code": rs.last_code})
            assert (await call("GET", "/api/resident/alerts", other["token"]))[1]["alerts"] == []
            # a request with a photo, handled by the FM team, seen closed
            st, w = await call("POST", "/api/resident/requests", rt, {"title": "Outside tap dripping", "text": "Garden side", "photo": PNG})
            assert st == 201 and w["state"] == "requested"
            st, wo = await call("GET", f"/api/work-orders/{w['wo_id']}", tok)
            assert wo["asset_id"] == "villa-c012" and wo["resident"]["villa"] == "villa-c012"
            await call("PATCH", f"/api/work-orders/{w['wo_id']}", tok, {"state": "open"})
            st, r = await call("PATCH", f"/api/work-orders/{w['wo_id']}", tok, {"state": "done", "result": "Tap washer replaced"})
            assert st == 200, r
            st, mine = await call("GET", "/api/resident/requests", rt)
            assert mine["requests"][0]["state"] == "done" and mine["requests"][0]["result"] == "Tap washer replaced"
            # a visitor pass, checked once at the gate
            st, ps = await call("POST", "/api/resident/passes", rt, {"visitor": "Dina Hassan", "hours": 3})
            assert st == 201
            st, g = await call("POST", "/api/gate/passes/check", tok, {"code": ps["code"]})
            assert g["valid"] and g["villa"] == "villa-c012"
            assert not (await call("POST", "/api/gate/passes/check", tok, {"code": ps["code"]}))[1]["valid"]
            # the association's notice reaches every resident
            st, n = await call("POST", "/api/resident-notices", tok, {"site": "gc", "title": "Pool closed for cleaning on Sunday",
                                                                         "title_ar": "المسبح مغلق للتنظيف يوم الأحد"})
            assert st == 201
            for t in (rt, other["token"]):
                assert (await call("GET", "/api/resident/notices", t))[1]["notices"][0]["title_ar"] == "المسبح مغلق للتنظيف يوم الأحد"
    asyncio.run(run())
