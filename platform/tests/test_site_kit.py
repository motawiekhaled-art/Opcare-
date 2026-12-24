"""The real pilot site kit (roadmap step 8.2): tag lists from the site's own exports, suggestions, map and rename, the
commissioning checklist, Gate 8 over a replayed month, and remote support between a site and Opcare's desk.

Run from the repository root:  python -m pytest platform/tests/test_site_kit.py -q
"""
import asyncio
import base64
import io
import json
import pathlib
import sys
import time
import urllib.request
import zipfile

ROOT = pathlib.Path(__file__).resolve().parents[2]
for p in ("platform", "edge", "connectors/sdk-python"):
    sys.path.insert(0, str(ROOT / p))

import pytest  # noqa: E402

from daq_platform.industry import IndustryPacks  # noqa: E402
from daq_platform.services import ApiError  # noqa: E402
from daq_platform.sitekit import DAY, Equipment, idents, parse_tag_list, suggest_row  # noqa: E402
from daq_platform.support import redact  # noqa: E402
from daq_platform.templates import load_packs  # noqa: E402
from test_industry_packs import Stack  # noqa: E402

MINUTE = 60_000


# ------------------------------------------------------------------------------------------------ reading lists
def test_tag_lists_from_csv_excel_and_json():
    rows = parse_tag_list("csv", "\ufeffDevice;Object Name;Description;Units;Object Type\nclub;CH-01 Run Status;Chiller 1 running;;binary-input\n"
                                 "club;CH-01 CHWS Temp;Chiller 1 supply;degC;analog-input\n;;;;\n")
    assert [r["name"] for r in rows] == ["CH-01 Run Status", "CH-01 CHWS Temp"]
    assert rows[0]["data_type"] == "bool" and rows[1]["data_type"] == "float" and rows[1]["unit"] == "degC" and rows[0]["device"] == "club"
    import xlsxwriter
    buf = io.BytesIO()
    wb = xlsxwriter.Workbook(buf)
    ws = wb.add_worksheet()
    for i, r in enumerate([["Tag Name", "Comment", "Units"], ["PS1_P01_TRIP", "Pump 1 trip", ""], ["PS1_P01_FLOW", "Pump 1 flow", "m3/h"]]):
        ws.write_row(i, 0, r)
    ws.write_number(3, 0, 42)                                        # a number as a name
    wb.close()
    rows = parse_tag_list("xlsx", base64.b64encode(buf.getvalue()).decode())
    assert [r["name"] for r in rows] == ["PS1_P01_TRIP", "PS1_P01_FLOW", "42"] and rows[1]["unit"] == "m3/h"
    bomb = io.BytesIO()
    with zipfile.ZipFile(bomb, "w") as z:
        z.writestr("xl/worksheets/sheet1.xml", '<?xml version="1.0"?><!DOCTYPE x [<!ENTITY a "aaaaaaaaaa"><!ENTITY b "&a;&a;&a;&a;">]><worksheet>&b;</worksheet>')
    with pytest.raises(ApiError) as e:
        parse_tag_list("xlsx", base64.b64encode(bomb.getvalue()).decode())
    assert "entities" in e.value.message
    rows = parse_tag_list("json", json.dumps([{"name": "AHU-03 SAT", "unit": "°C"}, "LIFT2_FAULT"]))
    assert [r["name"] for r in rows] == ["AHU-03 SAT", "LIFT2_FAULT"]
    for fmt, content, why in (("csv", "Value;Unit\n1;2\n", "no column"), ("csv", "", "empty"), ("xlsx", "bm90IGEgemlw", "not an Excel"), ("pdf", "x", "format")):
        with pytest.raises(ApiError) as e:
            parse_tag_list(fmt, content)
        assert why in e.value.message, (fmt, e.value.message)


def test_contractor_names_find_their_equipment_and_value():
    pl = IndustryPacks(None, None).plan("compound", {"site_id": "gc", "name": "Gardens"})
    H = {h["asset_id"]: h for h in pl["hierarchy"]}
    eqs = [Equipment({"asset_id": e["asset_id"], "template": e["template"], "name": e["name"], "attrs": e["attrs"]}, "gc",
                     [H[e["parent"]]] if e["parent"] in H else [], e["prefix"]) for e in pl["equipment"]]
    tpls = load_packs()
    assert idents("PS1_P01_TRIP") == ["ps1", "p1"] and idents("Villa A-001") == ["a1"] and idents("AHU-03 SAT") == ["ahu3"]
    cases = [("PS1.Pump2.Trip", "gc-ps1-p2", "fault"), ("PS1_P03_RUN", "gc-ps1-p3", "running"), ("PS1 Pump 1 Motor Current", "gc-ps1-p1", "motor_current"),
             ("PS1.Tank2.Level", "gc-ps1-tank-2", "level"), ("Villa A-017 water leak", "gc-villa-a017", "water_leak"),
             ("SS2 TX2 winding temp", "gc-ss2-t2", "winding_temperature")]
    for name, asset, role in cases:
        s = suggest_row({"name": name, "description": "", "unit": None, "data_type": None}, eqs, tpls, "gc")
        assert (s["asset_id"], s["role"]) == (asset, role), (name, s)
        assert s["confidence"] in ("high", "medium") and s["target"] == f"{next(e.prefix for e in eqs if e.asset_id == asset)}{role.replace('_', '-')}"
    s = suggest_row({"name": "SPARE_DI_17", "description": ""}, eqs, tpls, "gc")
    assert s["confidence"] in ("none", "low")


# ------------------------------------------------------------------------------------------------ through the API
async def _source(s, sid, points):
    cfg = {"site": "tw1", "source_id": sid, "name": sid, "type": "modbus", "enabled": False,
           "connection": {"transport": "tcp", "host": "127.0.0.1", "port": 1502, "devices": [{"id": "plc", "unit_id": 1}]},
           "acquisition": {"default_scan_ms": 1000, "batch_max_ms": 200, "integrity_s": 0, "request_timeout_ms": 2000},
           "points": [{"tag_id": t, "address": {"device": "plc", "table": "coil" if dt == "bool" else "holding_register", "address": i * 2,
                                                "encoding": "bool" if dt == "bool" else "float32"}, "data_type": dt} for i, (t, dt) in enumerate(points)]}
    st, r = await s.call("POST", "/api/sources", body=cfg)
    assert st in (200, 201), r


def test_map_and_rename_through_the_api():
    async def run():
        async with Stack() as s:
            st, r = await s.call("POST", "/api/industry-packs/buildings/tower/apply", body={"site_id": "tw1", "name": "Nile Tower", "answers": {"floors": 2}})
            assert st == 200, r
            await _source(s, "tw-plc", [("tw1.plc.ch1-run", "bool"), ("tw1.plc.ch1-trip", "bool"), ("tw1.plc.ch2-run", "bool"), ("tw1.plc.spare-1", "bool")])
            csv = "Name,Description,Type\nCH1 Run,Chiller 1 running,binary\nCH1 Trip,Chiller 1 alarm,binary\nCH2 Run,Chiller 2 running,binary\nCH9 Flow,,analog\n"
            st, l = await s.call("POST", "/api/site-kit/tag-lists", body={"site": "tw1", "format": "csv", "content": csv, "name": "PLC export"})
            assert st == 201, l
            rows = {r["name"]: r for r in l["rows"]}
            assert rows["CH1 Run"]["tag_id"] is None                       # the export's names are not the tag ids …
            st, l = await s.call("POST", "/api/site-kit/tag-lists", body={"site": "tw1", "source_id": "tw-plc", "name": "From the source"})
            assert st == 201 and l["counts"]["acquired"] == 4               # … the source's points are
            rows = {r["tag_id"]: r for r in l["rows"]}
            sug = rows["tw1.plc.ch1-run"]["suggestion"]
            assert sug["asset_id"] == "tw1-chiller-1" and sug["role"] == "running", sug
            assert rows["tw1.plc.ch2-run"]["suggestion"]["asset_id"] == "tw1-chiller-2"
            lid = l["list_id"]
            todo = [{"i": rows["tw1.plc.ch1-run"]["i"], "asset_id": "tw1-chiller-1", "role": "running", "mode": "map"},
                    {"i": rows["tw1.plc.ch2-run"]["i"], "asset_id": "tw1-chiller-2", "role": "running", "mode": "rename"},
                    {"i": rows["tw1.plc.spare-1"]["i"], "asset_id": "tw1-chiller-1", "role": "running", "mode": "map"},       # the role is taken in this batch …
                    {"i": rows["tw1.plc.ch1-trip"]["i"], "asset_id": "tw1-nope", "role": "alarm", "mode": "map"}]
            st, r = await s.call("POST", f"/api/site-kit/tag-lists/{lid}/apply", body={"rows": todo})
            assert st == 200 and r["renamed"] == 1, r
            assert any("not equipment" in f["why"] for f in r["failed"]) and any("twice" in f["why"] for f in r["failed"])
            st, a = await s.call("GET", "/api/assets/tw1-chiller-2")
            target = next(b["tag_id"] for b in a["tag_bindings"] if b["role"] == "running")
            assert target.startswith("tw1.") and target.endswith(".running") and target != "tw1.plc.ch2-run"
            st, cfg = await s.call("GET", "/api/sources/tw-plc")
            assert target in json.dumps(cfg) and "tw1.plc.ch2-run" not in json.dumps(cfg)          # the source's point was renamed
            st, a = await s.call("GET", "/api/assets/tw1-chiller-1")
            assert {b["role"]: b["tag_id"] for b in a["tag_bindings"]}["running"] == "tw1.plc.ch1-run"
            # the CSV round trip
            req = urllib.request.Request(s.base + f"/api/site-kit/tag-lists/{lid}.csv", headers={"Authorization": "Bearer t-eng"})
            text = (await asyncio.to_thread(lambda: urllib.request.urlopen(req).read())).decode()
            assert text.splitlines()[0].startswith("i,name,description") and "tw1.plc.ch1-trip" in text
            edited = "\n".join(line.replace(",tw1-nope,", ",tw1-ch1,") for line in text.splitlines())
            fixed = [ln for ln in edited.splitlines() if "tw1.plc.ch1-trip" in ln][0].split(",")
            fixed[6], fixed[7], fixed[8] = "tw1-chiller-1", "alarm", "map"
            st, r = await s.call("POST", f"/api/site-kit/tag-lists/{lid}/apply", body={"csv": "i,name,description,unit,tag_id,source_id,asset_id,role,mode,confidence,target\n" + ",".join(fixed)})
            assert st == 200 and r["applied"] == 1, r
            st, lst = await s.call("GET", "/api/site-kit/tag-lists?site=tw1")
            assert {x["name"] for x in lst["lists"]} == {"PLC export", "From the source"}
            for tok in ("t-view", "t-op"):
                assert (await s.call("GET", "/api/site-kit/tag-lists", tok))[0] == 403
            assert (await s.call("DELETE", f"/api/site-kit/tag-lists/{lid}"))[0] == 200
    asyncio.run(run())


def replay(store, kit, site, assets, f, outage=100, late=1):
    """A month at the site, written straight into the records: minutes (with an outage), daily use, hourly data
    samples, ten high alarms (all but `late` acknowledged within 10 minutes), five work orders closed."""
    minutes = [(m, 4, 4, 30) for m in range(f, f + 30 * DAY, MINUTE)]
    for k in range(outage):
        minutes[1000 + k] = (minutes[1000 + k][0], 4, 0, 0)
    store._x("INSERT INTO uptime_minutes (minute_ms, sources_total, sources_up, values_n) VALUES (?, ?, ?, ?)", many=minutes)
    from daq_platform.sitekit import _day
    store.add_usage([(_day(f + d * DAY), "op.one", 40, 3, f + d * DAY, f + d * DAY + 3600_000) for d in range(31)])
    hours = {str(f + h * 3600_000 - (f + h * 3600_000) % 3600_000): 99.4 for h in range(30 * 24)}
    store.save_record("gate8", site, None, {"site": site, "manual": {}, "tested": {}, "went_live": None, "signoffs": [], "hours": hours})
    ev = []
    for k in range(10):
        t = f + (k + 1) * 2 * DAY
        ev.append((t, f"bld-x|{assets[k % len(assets)]}", "bld-x", "x", assets[k % len(assets)], "high", "active", None, None, "x", None))
        ev.append((t + (40 if k < late else 10) * MINUTE, f"bld-x|{assets[k % len(assets)]}", "bld-x", "x", assets[k % len(assets)], "high", "ack", "op.one", None, "x", None))
    store.save_alarm_changes([], [], ev)
    real = store.clock
    for k in range(5):
        store.clock = lambda k=k: f + (k * 5 + 1) * DAY
        wo = store.create_work_order({"state": "open", "asset_id": assets[0], "title": "check"})
        store.clock = lambda k=k: f + (k * 5 + 2) * DAY
        store.update_work_order(wo, {"state": "done", "asset_id": assets[0], "title": "check"})
    store.clock = real


def test_commissioning_and_gate8_over_a_month():
    async def run():
        async with Stack() as s:
            st, r = await s.call("POST", "/api/industry-packs/buildings/tower/apply", body={"site_id": "tw1", "name": "Nile Tower", "answers": {"floors": 2}})
            st, c = await s.call("GET", "/api/site-kit/commissioning/tw1")
            assert st == 200 and not c["ready"] and {x["id"] for x in c["checks"]} >= {"sources", "equipment", "values", "alarms", "notify", "people", "licence", "maintenance", "support"}
            assert next(x for x in c["checks"] if x["id"] == "maintenance")["passed"] and c["rules"]
            st, r = await s.call("POST", "/api/site-kit/commissioning/tw1/go-live", "t-admin", {})
            assert st == 409 and "not ready" in r["error"]["message"]
            assert (await s.call("POST", "/api/site-kit/commissioning/tw1/go-live", "t-eng", {"exceptions": "x" * 20}))[0] == 403
            st, c = await s.call("POST", "/api/site-kit/commissioning/tw1/mark", body={"item": "survey", "note": "walked with Eng. Samy"})
            assert next(m for m in c["manual"] if m["id"] == "survey")["done"]
            rid = c["rules"][0]
            st, c = await s.call("POST", "/api/site-kit/commissioning/tw1/mark", body={"rule": rid, "note": "tested on the device"})
            assert rid in c["tested"] and rid not in next(x for x in c["checks"] if x["id"] == "alarms")["items"]
            assert (await s.call("POST", "/api/site-kit/commissioning/tw1/mark", body={"item": "nope"}))[0] == 400
            st, g = await s.call("GET", "/api/site-kit/gate8/tw1")
            assert g["status"] == "not_live" and not g["criteria"]
            # the month, replayed; the site went live 31 days ago with agreed exceptions
            kit = s.platform.sitekit
            f = int(time.time() * 1000) - 31 * DAY
            f -= f % MINUTE
            eq = [a["asset_id"] for a in await s.store.run(s.store.list_assets) if a.get("template") and a["asset_id"].startswith("tw1-")]
            await s.store.run(replay, s.store, kit, "tw1", eq, f)
            await kit.go_live("tw1", {"exceptions": "the licence and the people arrive with the customer's order"}, "platform", at=f)
            st, g = await s.call("GET", "/api/site-kit/gate8/tw1")
            crit = {c["id"]: c for c in g["criteria"]}
            assert all(c["passed"] for c in g["criteria"]), crit
            assert crit["uptime"]["detail"].startswith("99.769") and "29 of 29 whole days" in crit["used"]["detail"] and "9 of 10" in crit["alarms"]["detail"]
            assert g["status"] == "ready" and len(g["weeks"]) == 5 and g["weeks"][0]["work_orders"] == 1 and sum(w["work_orders"] for w in g["weeks"]) == 5
            # one whole calendar day without anyone signed in: 'used every day' fails (24-hour slices, not dates)
            from daq_platform.sitekit import _day
            gone = _day(f + 12 * DAY)
            saved = [u for u in await s.store.run(s.store.usage, gone, gone)]
            await s.store.run(s.store._x, "DELETE FROM usage_daily WHERE day = ?", (gone,))
            st, g2 = await s.call("GET", "/api/site-kit/gate8/tw1")
            assert not {c["id"]: c for c in g2["criteria"]}["used"]["passed"] and g2["status"] != "ready"
            await s.store.run(s.store.add_usage, [(u["day"], u["username"], u["requests"], u["actions"], u["first_ms"], u["last_ms"]) for u in saved])
            assert (await s.call("POST", "/api/site-kit/gate8/tw1/sign", "t-admin", {"name": "Khaled"}))[0] == 400
            assert (await s.call("POST", "/api/site-kit/gate8/tw1/sign", "t-eng", {"name": "Khaled", "customer": "Eng. Mona"}))[0] == 403
            st, g = await s.call("POST", "/api/site-kit/gate8/tw1/sign", "t-admin", {"name": "Khaled", "customer": "Eng. Mona, Nile Tower"})
            assert st == 200 and g["status"] == "passed" and g["signed"]
            st, c = await s.call("GET", "/api/site-kit/commissioning/tw1")
            assert c["went_live"]["exceptions"].startswith("the licence")
            assert (await s.call("POST", "/api/site-kit/commissioning/tw1/go-live", "t-admin", {"exceptions": "x" * 20}))[0] == 409
            # nobody can back-date go-live through the API, whatever their name
            st, r = await s.call("POST", "/api/industry-packs/buildings/hospital/apply", body={"site_id": "hs9", "name": "H9"})
            st, c = await s.call("POST", "/api/site-kit/commissioning/hs9/go-live", "t-admin", {"exceptions": "tested with a back-dated time", "at": f})
            assert st == 200 and c["went_live"]["at"] > int(time.time() * 1000) - 60_000
            # a second site with a longer outage and slow acknowledgements: at risk, cannot be signed
            st, r = await s.call("POST", "/api/industry-packs/buildings/mall/apply", body={"site_id": "ml1", "name": "Mall", "answers": {"floors": 1}})
            assert st == 200, r
            eq2 = [a["asset_id"] for a in await s.store.run(s.store.list_assets) if a.get("template") and a["asset_id"].startswith("ml1-")]
            f2 = int(time.time() * 1000) - 10 * DAY
            f2 -= f2 % MINUTE
            await s.store.run(s.store._x, "DELETE FROM uptime_minutes")
            await s.store.run(replay, s.store, kit, "ml1", eq2, f2, 300, 3)
            await kit.go_live("ml1", {"exceptions": "rehearsal of an at-risk month"}, "platform", at=f2)
            st, g = await s.call("GET", "/api/site-kit/gate8/ml1")
            crit = {c["id"]: c for c in g["criteria"]}
            assert g["status"] == "at_risk" and crit["uptime"]["on_track"] is False and crit["alarms"]["on_track"] is False and not crit["live"]["passed"]
            assert (await s.call("POST", "/api/site-kit/gate8/ml1/sign", "t-admin", {"name": "Khaled", "customer": "x y"}))[0] == 409
    asyncio.run(run())


def test_remote_support_between_a_site_and_the_desk():
    async def run():
        async with Stack() as s:
            st, reg = await s.call("POST", "/api/support/sites", "t-admin", {"name": "Opcare Gardens", "customer": "Developer"})
            assert st == 201 and len(reg["key"]) > 30
            assert (await s.call("POST", "/api/support/sites", "t-eng", {"name": "x y"}))[0] == 403
            st, r = await s.call("PUT", "/api/support/link", "t-admin", {"enabled": True, "url": s.base})
            assert st == 422                                              # no key yet
            st, r = await s.call("PUT", "/api/support/link", "t-admin", {"url": "ftp://x"})
            assert st == 400
            st, r = await s.call("PUT", "/api/support/link", "t-admin", {"enabled": True, "url": s.base, "key_id": reg["key_id"], "key": reg["key"], "bundles": "ask"})
            assert st == 200 and r["settings"]["key_set"] and "key" not in r["settings"]
            # a heartbeat with a wrong signature is refused
            req = urllib.request.Request(s.base + "/api/support/heartbeat", data=b'{"health": {}}', method="POST",
                                         headers={"Content-Type": "application/json", "X-Opcare-Key": reg["key_id"], "X-Opcare-Signature": "00"})
            with pytest.raises(urllib.error.HTTPError) as e:
                await asyncio.to_thread(urllib.request.urlopen, req)
            assert e.value.code == 401
            # capture what the site sends, then replay it: refused (signed time and a per-site counter)
            import urllib.request as ur
            sent = []
            real = ur.urlopen
            def spy(req, *a, **k):
                sent.append((req.full_url, req.data, dict(req.header_items())))
                return real(req, *a, **k)
            ur.urlopen = spy
            try:
                st, r = await s.call("POST", "/api/support/link/send", "t-admin")
            finally:
                ur.urlopen = real
            assert st == 200 and r["ok"] and r["last_ok"]
            url, data, hdr = next(x for x in sent if x[0].endswith("/api/support/heartbeat"))
            replay = ur.Request(url, data=data, method="POST", headers=hdr)
            with pytest.raises(urllib.error.HTTPError) as e:
                await asyncio.to_thread(ur.urlopen, replay)
            assert e.value.code == 401
            st, d = await s.call("GET", "/api/support/sites", "t-admin")
            site = d["sites"][0]
            assert site["last"]["health"]["version"] and "sources" in site["last"]["health"] and site["state"] in ("ok", "warning")
            # Opcare asks for a bundle; the site's admin sends it; Opcare downloads it
            st, p = await s.call("POST", f"/api/support/sites/{reg['key_id']}/request-bundle", "t-admin", {"note": "the chillers trip at night"})
            st, r = await s.call("POST", "/api/support/link/send", "t-admin")
            assert r["pending"]["note"] == "the chillers trip at night"
            st, r = await s.call("POST", "/api/support/link/bundle", "t-admin")
            assert st == 200 and r["pending"] is None and r["bundles_sent"]
            st, d = await s.call("GET", "/api/support/sites", "t-admin")
            b = d["sites"][0]["bundles"][0]
            req = urllib.request.Request(s.base + f"/api/support/sites/{reg['key_id']}/bundles/{b['bundle_id']}", headers={"Authorization": "Bearer t-admin"})
            data = await asyncio.to_thread(lambda: urllib.request.urlopen(req).read())
            z = zipfile.ZipFile(io.BytesIO(data))
            assert {"health.json", "sources.json", "alarm-rules.json", "log.txt", "audit.json"} <= set(z.namelist())
            assert (await s.call("POST", "/api/support/link/bundle", "t-admin"))[0] == 409            # nothing asked any more
            # the site goes silent: Opcare's alarm
            sup = s.platform.support
            sup.clock = lambda: int(time.time() * 1000) + 20 * 60_000
            await sup.desk_check()
            active = [a for a in s.platform.alarms.alarms.values() if a["rule_id"] == "support.site-silent" and a["active"]]
            assert active and "Opcare Gardens" in active[0]["message"]
            sup.clock = lambda: int(time.time() * 1000)
            st, r = await s.call("POST", "/api/support/link/send", "t-admin")
            assert not [a for a in s.platform.alarms.alarms.values() if a["rule_id"] == "support.site-silent" and a["active"]]
            assert (await s.call("DELETE", f"/api/support/sites/{reg['key_id']}", "t-admin"))[0] == 200
    asyncio.run(run())


def test_review_findings_stay_fixed():
    """From the independent review (8.2/8.3): each of these was proved before it was fixed."""
    import zipfile as zf
    from daq_platform.sitekit import SiteKit, _cell, _fresh
    # an .xlsx whose header understates the unpacked size: cut at 32 MB while reading, not trusted
    buf = io.BytesIO()
    with zf.ZipFile(buf, "w", zf.ZIP_DEFLATED) as z:
        z.writestr("xl/worksheets/sheet1.xml", b"<worksheet>" + b" " * (65 * 1024 * 1024) + b"</worksheet>")
    with pytest.raises(ApiError) as e:
        parse_tag_list("xlsx", base64.b64encode(buf.getvalue()).decode())
    assert "32 MB" in e.value.message
    buf = io.BytesIO()
    with zf.ZipFile(buf, "w") as z:                                     # UTF-16 could hide a DOCTYPE from a byte check
        z.writestr("xl/worksheets/sheet1.xml", '<?xml version="1.0" encoding="UTF-16"?><worksheet/>'.encode("utf-16"))
    with pytest.raises(ApiError) as e:
        parse_tag_list("xlsx", base64.b64encode(buf.getvalue()).decode())
    assert "UTF-8" in e.value.message
    # CSV cells Excel would run as formulas
    assert _cell('=HYPERLINK("http://x")') == "'=HYPERLINK(\"http://x\")" and _cell("@SUM(1)").startswith("'") and _cell("PS1 P1") == "PS1 P1"
    assert SiteKit._from_csv("i,name,description,unit,tag_id,source_id,asset_id,role,mode,confidence,target\n3,'=x,,,t,s,a1,fault,map,high,\n")[0]["i"] == 3
    # a value held through a connected source counts for a day, not for ever
    now = int(time.time() * 1000)
    assert _fresh({"ts_ms": now - 3600_000, "q": None, "source_up": True}, now, 15 * 60_000)
    assert not _fresh({"ts_ms": now - 2 * DAY, "q": None, "source_up": True}, now, 15 * 60_000)
    assert not _fresh({"ts_ms": now, "q": 0, "source_up": True}, now, 15 * 60_000)


def test_bundles_never_carry_secrets():
    cfg = {"connection": {"host": "10.0.0.5", "password": "hunter2", "password_ref": "plc-pass", "tls": {"client_cert": "-----BEGIN", "ca": "x"},
                          "api_key": "k", "token": "t", "username": "opcare", "rtsp_url": "rtsp://admin:camPass1@10.0.0.9/stream",
                          "broker": "mqtts://edge:brokerPw2@broker:8883", "community": "public7", "psk": "pskValue",
                          "headers": {"Cookie": "sid=cookie9", "Ocp-Apim-Subscription-Key": "subKey8"}, "args": ["--password", "argPw3", "-v"],
                          "note": "connect with password=inlinePw4 please"},
           "points": [{"tag_id": "a.b", "key": "s3"}]}
    out = json.dumps(redact(cfg))
    for secret in ("hunter2", "plc-pass", "BEGIN", '"k"', '"t"', "s3", "camPass1", "brokerPw2", "public7", "pskValue", "cookie9", "subKey8",
                   "argPw3", "inlinePw4"):
        assert secret not in out, secret
    assert "10.0.0.5" in out and "opcare" in out and "a.b" in out and "10.0.0.9/stream" in out and '"-v"' in out


def test_recheck_findings_stay_fixed():
    """From the reviewer's re-check of the fixes (M1, M2, M6, N3, N4): each was proved before it was fixed."""
    import gc
    import tracemalloc
    import zipfile as zf
    from daq_platform.sitekit import MAX_ROWS, _day, _whole_days
    from daq_platform.support import redact_text, sign
    # M1: a real-looking sheet far past the row cap, small to upload, is read in constant memory and stops at the cap
    rows = "".join(f'<row r="{i}"><c r="A{i}" t="inlineStr"><is><t>PS1_P{i}_TRIP</t></is></c><c r="B{i}" t="inlineStr"><is><t>Pump {i} trip</t></is></c></row>'
                   for i in range(2, 60_002))
    buf = io.BytesIO()
    with zf.ZipFile(buf, "w", zf.ZIP_DEFLATED) as z:
        z.writestr("xl/worksheets/sheet1.xml", '<worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main"><sheetData>'
                   '<row r="1"><c r="A1" t="inlineStr"><is><t>Name</t></is></c><c r="B1" t="inlineStr"><is><t>Description</t></is></c></row>' + rows + "</sheetData></worksheet>")
    data = base64.b64encode(buf.getvalue()).decode()
    del rows
    gc.collect()
    tracemalloc.start()
    with pytest.raises(ApiError) as e:
        parse_tag_list("xlsx", data)
    peak = tracemalloc.get_traced_memory()[1]
    tracemalloc.stop()
    assert e.value.status == 413 and f"{MAX_ROWS:,}" in e.value.message
    assert peak < 40 * 2**20, f"{peak / 2**20:.0f} MB"         # the whole tree took about 100 MB
    # M2: secrets in log lines and audit details, as Python, JSON, headers and free text
    for line, secret in [("{'password': 'hunter2'}", "hunter2"), ('{"password": "hunter3"}', "hunter3"), ("Authorization: Bearer abcdefghijkl", "abcdefghijkl"),
                         ("GET /x?key=abc123secret", "abc123secret"), ("apikey hunter2xx", "hunter2xx"), ('{"token":"tok-998877"}', "tok-998877")]:
        assert secret not in redact_text(line), line
    assert redact_text("user=bob count=3 tags=12") == "user=bob count=3 tags=12"
    # ... and the second re-check: prefixed names, PEM, Digest, ';' and raw '@' in URL passwords; ordinary words kept
    for line, secret in [("db_password=s3cr3t", "s3cr3t"), ("MQTT_PASSWORD=mq77", "mq77"), ("client_secret=cs99", "cs99"), ("auth_token=at11", "at11"),
                         ("access_token: tk22", "tk22"), ("credentials=cr33", "cr33"), ("{'db_password': 'dbp44'}", "dbp44"),
                         ("-----BEGIN PRIVATE KEY-----\nMIIsecretbody\n-----END PRIVATE KEY-----", "MIIsecretbody"),
                         ('Authorization: Digest username="u", response="abcdef0123"', "abcdef0123"), ("password=abc;def host=x", "def"),
                         ("rtsp://admin:p@ss/w@cam1/stream", "ss/w"), ("Server=x;Password=pw55;Database=y", "pw55")]:
        assert secret not in redact_text(line), line
    for line in ("auth succeeded for user admin", "token refreshed at 10:00", "response=200 in 12 ms", "keyboard layout us"):
        assert redact_text(line) == line
    # M1 again: millions of junk elements in a tiny upload stay out of memory
    junk = (b'<worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main"><sheetData><row r="1"><c r="A1" t="inlineStr"><is><t>Name</t>'
            b'</is></c></row>' + b"<x/>" * 2_000_000 + b'<row r="2"><c r="A2" t="inlineStr"><is><t>P1</t></is></c></row></sheetData></worksheet>')
    buf = io.BytesIO()
    with zf.ZipFile(buf, "w", zf.ZIP_DEFLATED) as z:
        z.writestr("xl/worksheets/sheet1.xml", junk)
    data = base64.b64encode(buf.getvalue()).decode()
    del junk
    gc.collect()
    tracemalloc.start()
    assert [r["name"] for r in parse_tag_list("xlsx", data)] == ["P1"]
    peak = tracemalloc.get_traced_memory()[1]
    tracemalloc.stop()
    assert peak < 40 * 2**20, f"{peak / 2**20:.0f} MB"                    # every element kept took about 180 MB
    # M6: used every other day (twice a day, early and late) is not "used every day"
    f = 1_767_225_600_000 + 10 * 3600_000                     # 1 Jan 2026 10:00 UTC
    whole = _whole_days(f, f + 30 * DAY)
    assert len(whole) == 29 and whole[0] == "2026-01-02"

    class FakeStore:
        def __init__(self, used):
            self.rows = [{"day": d, "username": "op.one", "requests": 9, "first_ms": 1} for d in used]

        async def run(self, fn, *a):
            return fn(*a)

        def usage(self, a, b):
            return [r for r in self.rows if a <= r["day"] <= b]

    from daq_platform.sitekit import SiteKit
    kit = SiteKit.__new__(SiteKit)
    kit.store = FakeStore([_day(f + k * DAY) for k in range(0, 31, 2)] + [_day(f + k * DAY + 12 * 3600_000) for k in range(0, 31, 2)])
    assert asyncio.run(kit._days_used(whole)) < 29
    kit.store = FakeStore(whole)
    assert asyncio.run(kit._days_used(whole)) == 29

    async def desk():
        async with Stack() as s:
            sup = s.platform.support
            st, reg = await s.call("POST", "/api/support/sites", "t-admin", {"name": "Slow site"})
            kid, key = reg["key_id"], reg["key"]
            # N3: junk key ids leave no lock behind
            for i in range(2000):
                with pytest.raises(ApiError):
                    await sup.desk_heartbeat(f"junk{i}", "00", b"{}", "1")
            gc.collect()
            assert len(getattr(sup, "_locks", {})) < 10
            # N4: a bundle signed when a slow upload started is still accepted, and a heartbeat signed later
            # that arrived first does not make it look replayed
            st, p = await s.call("POST", f"/api/support/sites/{kid}/request-bundle", "t-admin", {"note": "x"})
            zb = io.BytesIO()
            with zf.ZipFile(zb, "w", zf.ZIP_STORED) as z:
                z.writestr("log.txt", "x" * (2 * 2**20))
            bundle = zb.getvalue()
            now = int(time.time() * 1000)
            started = now - 10 * MINUTE                                   # 2 MB at ~16 kbit/s takes over 10 minutes
            body = b'{"health": {}}'
            await sup.desk_heartbeat(kid, sign(key, body, now - MINUTE, ""), body, str(now - MINUTE))
            r = await sup.desk_bundle(kid, sign(key, bundle, started, p["request_id"]), p["request_id"], bundle, str(started))
            assert r["ok"]
            # but a small bundle signed long ago is refused, and a heartbeat replay still is
            st, p = await s.call("POST", f"/api/support/sites/{kid}/request-bundle", "t-admin", {"note": "y"})
            old = now - 3 * 3600_000
            with pytest.raises(ApiError) as e:
                await sup.desk_bundle(kid, sign(key, b"PK", old, p["request_id"]), p["request_id"], b"PK", str(old))
            assert e.value.status == 401
            with pytest.raises(ApiError) as e:
                await sup.desk_heartbeat(kid, sign(key, body, now - MINUTE, ""), body, str(now - MINUTE))
            assert e.value.status == 401
    asyncio.run(desk())
