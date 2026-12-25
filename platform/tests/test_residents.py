"""The residents' app (roadmap step 9.2): residents of a villa see their villa only; sign-in by phone code or e-mail and
password; meters, leak alerts, service requests that become work orders, notices, visitor passes checked at the gate;
the licence's villa count.

Run from the repository root:  python -m pytest platform/tests/test_residents.py -q
"""
import asyncio
import base64
import json
import pathlib
import sys
import time
import urllib.request

ROOT = pathlib.Path(__file__).resolve().parents[2]
for p in ("platform", "edge", "connectors/sdk-python"):
    sys.path.insert(0, str(ROOT / p))

import pytest  # noqa: E402

from daq_platform.services import ApiError  # noqa: E402
from test_config_screens import http  # noqa: E402
from test_industry_packs import Stack  # noqa: E402

SMALL = {"neighbourhoods": 1, "villas_per_neighbourhood": 4, "substations": 1, "perimeter_zones": 1, "light_pillars": 1}
PNG = base64.b64encode(b"\x89PNG\r\n\x1a\n" + b"\x00" * 64).decode()


def test_residents_of_a_villa_see_their_villa_and_nothing_else():
    async def run():
        async with Stack() as s:
            rs = s.platform.residents
            st, r = await s.call("POST", "/api/industry-packs/buildings/compound/apply", body={"site_id": "c1", "name": "Palm Gardens", "answers": SMALL})
            assert st == 200, r
            villas = sorted(a["asset_id"] for a in await s.store.run(s.store.list_assets) if a.get("template") == "villa")
            v1, v2 = villas[0], villas[1]
            # the association adds residents (an engineer may not)
            assert (await s.call("POST", "/api/residents", "t-eng", {"villa": v1, "name": "Mona", "phone": "+201001112233"}))[0] == 403
            st, mona = await s.call("POST", "/api/residents", "t-admin", {"villa": v1, "name": "Mona Adel", "phone": "+20 100 111 2233", "email": "mona@example.com"})
            assert st == 201 and mona["phone"] == "+201001112233" and mona["site"] == "c1", mona
            st, r = await s.call("POST", "/api/residents/import", "t-admin", {"csv": f"villa,name,phone,email,language\n{v2},Karim Samy,+201002223344,,en\nnope,X Y,+201005556677,,\n"})
            assert r["saved"] == 1 and r["failed"][0]["line"] == 3
            assert (await s.call("POST", "/api/residents", "t-admin", {"villa": v2, "name": "Dup", "phone": "+201001112233"}))[0] == 409
            # sign-in by phone code: the same answer for an unknown number; wrong codes; five codes an hour
            st, r = await s.call("POST", "/api/resident/login/code", None, {"phone": "+201009999999"})
            assert st == 200 and r["sent"]
            st, r = await s.call("POST", "/api/resident/login/code", None, {"phone": "+201001112233"})
            assert st == 200
            code = rs.last_code
            assert (await s.call("POST", "/api/resident/login/verify", None, {"phone": "+201001112233", "code": "000000" if code != "000000" else "111111"}))[0] == 401
            st, ses = await s.call("POST", "/api/resident/login/verify", None, {"phone": "+201001112233", "code": code})
            assert st == 200 and ses["token"].startswith("rs_") and ses["resident"]["villa"] == v1
            assert (await s.call("POST", "/api/resident/login/verify", None, {"phone": "+201001112233", "code": code}))[0] == 401    # used up
            tok = ses["token"]
            for _ in range(4):                                                # five codes an hour, the sixth refused
                await s.call("POST", "/api/resident/login/code", None, {"phone": "+201001112233"})
            assert (await s.call("POST", "/api/resident/login/code", None, {"phone": "+201001112233"}))[0] == 429
            # a resident's token opens nothing of the platform, and a platform token opens nothing of a resident
            assert (await s.call("GET", "/api/assets", tok))[0] == 401
            assert (await s.call("GET", "/api/resident/me", "t-admin"))[0] == 401
            st, me = await s.call("GET", "/api/resident/me", tok)
            assert me["villa"] == v1 and me["site_name"] == "Palm Gardens"
            st, m = await s.call("GET", "/api/resident/meters", tok)
            assert st == 200 and m["villa"] == v1 and "meters" in m
            # a service request with a photo becomes a requested work order on the villa
            st, w = await s.call("POST", "/api/resident/requests", tok, {"title": "The garden light is broken", "text": "Near the gate", "photo": PNG})
            assert st == 201 and w["state"] == "requested" and w["photos"] == 1, w
            st, wo = await s.call("GET", f"/api/work-orders/{w['wo_id']}", "t-eng")
            assert wo["asset_id"] == v1 and wo["resident"]["name"] == "Mona Adel" and wo["state"] == "requested"
            st, r = await s.call("PATCH", f"/api/work-orders/{w['wo_id']}", "t-eng", {"state": "open", "note": "Electrician tomorrow"})
            assert st == 200
            st, mine = await s.call("GET", "/api/resident/requests", tok)
            assert mine["requests"][0]["state"] == "open"
            # Karim (another villa) sees none of Mona's
            await s.call("POST", "/api/resident/login/code", None, {"phone": "+201002223344"})
            st, k = await s.call("POST", "/api/resident/login/verify", None, {"phone": "+201002223344", "code": rs.last_code})
            ktok = k["token"]
            st, r = await s.call("GET", "/api/resident/requests", ktok)
            assert r["requests"] == []
            # visitor passes: made, shown as QR, checked once at the gate, not another villa's to cancel
            st, p = await s.call("POST", "/api/resident/passes", tok, {"visitor": "Ahmed Fathy", "plate": "abc 123", "hours": 4})
            assert st == 201 and len(p["code"]) == 14 and p["plate"] == "ABC 123"
            req = urllib.request.Request(s.base + f"/api/resident/passes/{p['code']}", headers={"Authorization": f"Bearer {tok}"})
            svg = await asyncio.to_thread(lambda: urllib.request.urlopen(req).read())
            assert svg.startswith(b"<?xml") or b"<svg" in svg[:200]
            assert (await s.call("GET", f"/api/resident/passes/{p['code']}", ktok))[0] == 404
            assert (await s.call("DELETE", f"/api/resident/passes/{p['code']}", ktok))[0] == 404
            st, g = await s.call("POST", "/api/gate/passes/check", "t-op", {"code": p["code"].lower()})
            assert g["valid"] and g["visitor"] == "Ahmed Fathy" and g["villa"] == v1
            st, g = await s.call("POST", "/api/gate/passes/check", "t-op", {"code": p["code"]})
            assert not g["valid"] and g["why"] == "already used"
            assert (await s.call("POST", "/api/gate/passes/check", "t-view", {"code": p["code"]}))[0] == 403
            st, g = await s.call("POST", "/api/gate/passes/check", "t-op", {"code": "AAAA-BBBB-CCCC"})
            assert not g["valid"]
            assert (await s.call("POST", "/api/resident/passes", tok, {"visitor": "X Y", "day": "2020-01-01"}))[0] == 400
            # notices for the compound
            st, n = await s.call("POST", "/api/resident-notices", "t-admin", {"site": "c1", "title": "Water cut on Friday", "title_ar": "انقطاع المياه الجمعة",
                                                                                "text": "From 9 to 12 for pump maintenance."})
            assert st == 201
            st, r = await s.call("GET", "/api/resident/notices", tok)
            assert r["notices"][0]["title_ar"] == "انقطاع المياه الجمعة"
            # a leak on Mona's villa (the meter's leak flag): one alert for her villa, none for Karim's
            leak_tag = f"c1.{v1}.water-leak"
            now = int(time.time() * 1000)
            await s.store.run(s.store._x, "INSERT INTO tags (tag_id, site_id, source_id, data_type) VALUES (?, 'c1', 'twin', 'bool') ON CONFLICT (tag_id) DO NOTHING", (leak_tag,))
            await s.store.run(s.store._x, "INSERT INTO asset_tags (asset_id, role, tag_id) VALUES (?, 'water_leak', ?)", (v1, leak_tag))
            await s.store.run(s.store._x, "INSERT INTO latest (tag_id, v, q, ts_ms, rx_ms) VALUES (?, ?, 192, ?, ?) ON CONFLICT (tag_id) DO UPDATE SET v = excluded.v, ts_ms = excluded.ts_ms",
                              (leak_tag, json.dumps(True), now, now))
            assert await rs.scan_leaks() == 1 and await rs.scan_leaks() == 0
            st, a = await s.call("GET", "/api/resident/alerts", tok)
            assert len(a["alerts"]) == 1 and a["alerts"][0]["kind"] == "leak" and not a["alerts"][0]["read"] and a["alerts"][0].get("read_by") is None
            await s.call("POST", f"/api/resident/alerts/{a['alerts'][0]['alert_id']}/read", tok)
            st, a = await s.call("GET", "/api/resident/alerts", tok)
            assert a["alerts"][0]["read"]
            assert (await s.call("GET", "/api/resident/alerts", ktok))[1]["alerts"] == []
            assert (await s.call("POST", f"/api/resident/alerts/{a['alerts'][0]['alert_id']}/read", ktok))[0] == 404
            # e-mail and password: invitation, set the password, sign in; a deactivated account is signed out
            st, inv = await s.call("POST", f"/api/residents/{mona['resident_id']}/invite", "t-admin")
            assert st == 200
            invite_tok = (inv.get("link") or "").split("invite=")[-1]
            assert invite_tok
            assert (await s.call("POST", "/api/resident/invite", None, {"token": invite_tok, "password": "short"}))[0] == 400
            st, ses2 = await s.call("POST", "/api/resident/invite", None, {"token": invite_tok, "password": "Villa-Garden-2027!"})
            assert st == 200
            assert (await s.call("GET", "/api/resident/me", tok))[0] == 401                   # a new password ends the old sessions
            assert (await s.call("POST", "/api/resident/login/password", None, {"email": "MONA@example.com", "password": "wrong-one-1"}))[0] == 401
            st, ses3 = await s.call("POST", "/api/resident/login/password", None, {"email": "MONA@example.com", "password": "Villa-Garden-2027!"})
            assert st == 200
            st, r = await s.call("PUT", f"/api/residents/{mona['resident_id']}", "t-admin", {"active": False})
            assert st == 200 and not r["active"]
            assert (await s.call("GET", "/api/resident/me", ses3["token"]))[0] == 401
            # the association's list holds no secrets
            st, lst = await s.call("GET", "/api/residents", "t-admin")
            assert len(lst["residents"]) == 2 and "scrypt$" not in json.dumps(lst) and lst["residents"][0].get("password_set") is not None
            audit = {a["action"] for a in await s.store.run(s.store.audit_log, 200)}
            assert {"resident.save", "resident.request", "resident.pass", "resident.pass-used", "resident.notice", "resident.invite"} <= audit
    asyncio.run(run())


def test_the_licence_counts_villas_with_resident_accounts():
    async def run():
        async with Stack() as s:
            st, r = await s.call("POST", "/api/industry-packs/buildings/compound/apply", body={"site_id": "c1", "name": "Palm Gardens", "answers": SMALL})
            villas = sorted(a["asset_id"] for a in await s.store.run(s.store.list_assets) if a.get("template") == "villa")
            lic = s.platform.licensing
            lic.resident_villas = lambda: 1                                  # a licence for one villa
            assert (await s.call("POST", "/api/residents", "t-admin", {"villa": villas[0], "name": "A B", "phone": "+201001000001"}))[0] == 201
            assert (await s.call("POST", "/api/residents", "t-admin", {"villa": villas[0], "name": "C D", "phone": "+201001000002"}))[0] == 201   # same villa
            st, r = await s.call("POST", "/api/residents", "t-admin", {"villa": villas[1], "name": "E F", "phone": "+201001000003"})
            assert st == 403 and r["error"]["code"] == "LICENCE_LIMIT"
            lic.allows = lambda add_on: add_on != "residents"                 # no residents' add-on at all
            assert (await s.call("POST", "/api/residents", "t-admin", {"villa": villas[2], "name": "G H", "phone": "+201001000004"}))[0] == 403
    asyncio.run(run())
