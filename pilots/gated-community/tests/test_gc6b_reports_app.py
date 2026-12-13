"""GC.6b — reports and the technician app on the compound (roadmap step 2.4 on the Gated Community).

Two days of the compound's history (the twin run hour by hour), then live. The checks:

- every one of the compound's assets, people, rotas and policies has an Arabic name; an alarm in Arabic names the
  pump in Arabic (the staff session's open item);
- the daily facility report for yesterday reconciles with history: every figure equals what /api/history gives for the
  same day, and the villas' electricity total equals the sum of the 300 villa meters read from history one by one;
- the security shift report and the monthly utilities report are made; the daily report comes out as PDF and Excel in
  Arabic and English;
- a technician of the maintenance rota (ahmed) signs in: the pump trip is in his alarms, in Arabic; he opens a work
  order from it, reads the pump's card, types the generator readings; today's report shows the work order and the
  readings; on a phone, the app shows him the same.

Run from the repository root:  python -m pytest pilots -q
"""
import asyncio
import json
import pathlib
import sys
import urllib.request
from datetime import datetime, timedelta

HERE = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(HERE))

import pytest  # noqa: E402

TOKENS = {"gc6b-eng": {"user": "engineer", "role": "engineer"}, "gc6b-view": {"user": "viewer", "role": "viewer"}}


@pytest.fixture(scope="module")
def gc():
    from pilot import Pilot
    loop = asyncio.new_event_loop()
    p = loop.run_until_complete(Pilot(tokens=TOKENS, cameras=False, chargers=False, history_days=2, screens=False).start())
    p.test_loop = loop
    yield p, loop
    loop.run_until_complete(p.stop())
    loop.close()


def call(p, method, path, token="gc6b-eng", body=None, raw=False):
    """An HTTP call while the pilot's loop runs (the pilot only serves inside run_until_complete)."""
    return p.test_loop.run_until_complete(asyncio.to_thread(_call, p, method, path, token, body, raw))


def _call(p, method, path, token, body, raw):
    req = urllib.request.Request(p.base + path, method=method, data=json.dumps(body).encode() if body is not None else None,
                                 headers={"Authorization": f"Bearer {token}", "Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=120) as r:
            data = r.read()
            return r.status, (data if raw else json.loads(data) if data else None)
    except urllib.error.HTTPError as e:
        return e.code, json.loads(e.read() or b"{}")


def test_everything_has_an_arabic_name(gc):
    p, loop = gc
    names = loop.run_until_complete(p.store.run(p.store.asset_names))
    missing = [a for a, (n, par, ar) in names.items() if not ar]
    assert len(names) > 450 and missing == []
    assert names["ps1-p2"][2] == "مضخة رفع P-2" and names["villa-c012"][2] == "فيلا C-012" and names["zone-c"][2] == "الحي C"
    n = p.platform.notify
    assert all(x.get("name_ar") for x in (*n.people.values(), *n.rotas.values(), *n.policies.values()))
    p.twin.model.incident("pump_trip", pump=1)
    try:
        for _ in range(120):
            a = p.platform.alarms.alarms.get("pump-trip|gc.ps1.p2.fault")
            if a and a.get("active"):
                break
            loop.run_until_complete(asyncio.sleep(0.25))
        assert "مضخة رفع P-2" in a["message_ar"] and a["asset_name_ar"] == "مضخة رفع P-2" and a["area_ar"] == "محطة الضخ PS-1"
    finally:
        p.twin.model.clear()


def ms(text: str) -> int:
    return int(datetime.fromisoformat(text.replace("Z", "+00:00")).timestamp() * 1000)


def test_daily_report_reconciles_with_history(gc):
    p, loop = gc
    tz = p.store.tz
    day = (datetime.now(tz) - timedelta(days=1)).date()
    f = int(datetime(day.year, day.month, day.day, tzinfo=tz).timestamp() * 1000)
    t = f + 86400_000
    iso = lambda ms: datetime.fromtimestamp(ms / 1000, tz).isoformat()             # noqa: E731
    st, rep = call(p, "GET", f"/api/reports/daily-facility/view?day={day.isoformat()}", "gc6b-view")
    assert st == 200, rep
    figs = {it["tag"] + ":" + it["agg"]: it["value"] for it in rep["sections"][0]["items"]}
    assert sum(v is not None for v in figs.values()) >= 9, figs          # the water balance needs villa flows, not kept hourly
    # each figure = /api/history for the same day (daily buckets; a counter's increase = last of the day minus last of the day before)
    tags = sorted({k.split(":")[0] for k in figs})
    st, h = call(p, "GET", f"/api/history?tags={','.join(tags)}&from={iso(f - 86400_000)}&to={iso(t)}&interval=1d&agg=avg,min,max,last,delta".replace("+", "%2B"), "gc6b-view")
    assert st == 200, h
    hist = {s["tag_id"]: s["points"] for s in h["series"]}
    for key, v in figs.items():
        tag, agg = key.split(":")
        if v is None:                                                   # no figure only where history has nothing for that day
            assert not hist[tag] or ms(hist[tag][-1]["t"]) != f or hist[tag][-1]["avg"] is None, (key, hist[tag][-1:])
            continue
        pt = hist[tag][-1]
        assert ms(pt["t"]) == f, (tag, pt)                              # the bucket of that local day
        expect = {"delta": pt["delta"], "avg": pt["avg"], "min": pt["min"], "max": pt["max"], "energy": (pt["avg"] or 0) * 24}[agg]
        assert v == pytest.approx(expect, rel=1e-9, abs=1e-6), (key, v, expect)
    # the villas: a top-10 table whose total is all 300 villas — equal to the 300 meters added up from history
    villas = next(s for s in rep["sections"] if s["type"] == "table" and s["columns"][0]["role"] == "electricity_energy")
    assert villas["count"] == 300 and len(villas["rows"]) == 10
    assert villas["rows"][0]["values"][0] >= villas["rows"][-1]["values"][0] and villas["rows"][0]["name_ar"].startswith("فيلا ")
    meters = [tg for (a, tg) in loop.run_until_complete(p.store.run(p.store.template_bindings, "villa", "electricity_energy"))]
    st, h = call(p, "GET", f"/api/history?tags={','.join(meters)}&from={iso(f - 86400_000)}&to={iso(t)}&interval=1d&agg=last,delta".replace("+", "%2B"), "gc6b-view")
    by_hand = sum(s["points"][-1]["delta"] for s in h["series"] if s["points"] and ms(s["points"][-1]["t"]) == f)
    assert villas["total"][0] == pytest.approx(by_hand, rel=1e-9) and by_hand > 1000           # 300 villas use well over 1 MWh a day
    pumps = next(s for s in rep["sections"] if s["type"] == "table" and s["columns"][0]["role"] == "running")
    assert [r["asset_id"] for r in pumps["rows"]] == ["ps1-p1", "ps1-p2", "ps1-p3"] and 0 < pumps["total"][0] <= 72


def test_shift_and_monthly_reports_and_files(gc):
    p, loop = gc
    tz = p.store.tz
    yday = (datetime.now(tz) - timedelta(days=1)).date().isoformat()
    st, sr = call(p, "GET", f"/api/reports/security-shift/view?day={yday}&shift=1", "gc6b-view")
    assert st == 200 and sr["period"]["to_ms"] - sr["period"]["from_ms"] == 8 * 3600_000 and "المسائية" in sr["period"]["label_ar"]
    assert sr["sections"][0]["items"][0]["value"] is not None                      # gate entries in the evening shift
    st, mr = call(p, "GET", f"/api/reports/monthly-utilities/view?month={datetime.now(tz).strftime('%Y-%m')}", "gc6b-view")
    assert st == 200 and mr["sections"][1]["count"] == 300 and len(mr["sections"][1]["rows"]) == 300
    for lang in ("ar", "en"):
        st, pdf = call(p, "GET", f"/api/reports/daily-facility/file?format=pdf&lang={lang}&day={yday}", "gc6b-view", raw=True)
        assert st == 200 and pdf[:5] == b"%PDF-" and len(pdf) > 8000
        st, x = call(p, "GET", f"/api/reports/daily-facility/file?format=xlsx&lang={lang}&day={yday}", "gc6b-view", raw=True)
        assert st == 200 and x[:2] == b"PK"
    pathlib.Path("/tmp/gc6b-daily-ar.pdf").write_bytes(call(p, "GET", f"/api/reports/daily-facility/file?format=pdf&lang=ar&day={yday}", "gc6b-view", raw=True)[1])


def test_technician_alarm_work_order_card_and_readings(gc):
    p, loop = gc
    from pilot import TECH_PASSWORD
    st, me = call(p, "POST", "/api/login", None, {"username": "ahmed", "password": TECH_PASSWORD})
    assert st == 200, me
    tok = me["token"]
    p.twin.model.incident("pump_trip", pump=2)
    try:
        aid = "pump-trip|gc.ps1.p3.fault"
        for _ in range(120):
            st, mine = call(p, "GET", "/api/my/alarms", tok)
            if any(a["alarm_id"] == aid for a in mine["alarms"]):
                break
            loop.run_until_complete(asyncio.sleep(0.25))
        a = next(a for a in mine["alarms"] if a["alarm_id"] == aid)
        assert mine["mine"] and "مضخة رفع P-3" in a["message_ar"]
        st, wo = call(p, "POST", "/api/work-orders", tok, {"alarm_id": aid, "lang": "ar"})
        assert st == 201 and wo["asset_id"] == "ps1-p3" and "مضخة رفع P-3" in wo["title"] and wo["assignee"] == "ahmed"
        st, card = call(p, "GET", "/api/assets/ps1-p3/card", tok)
        assert card["name_ar"] == "مضخة رفع P-3" and card["work_orders"][0]["wo_id"] == wo["wo_id"] and any(x["alarm_id"] == aid for x in card["alarms"])
        assert {v["role"] for v in card["values"]} >= {"running", "fault", "flow", "discharge_pressure"}
        st, r = call(p, "POST", "/api/rounds/weekly-plant/readings", tok, {"readings": [
            {"tag_id": "gc.manual.genset-hours", "value": 4120.5, "client_id": "gc6b-1"}, {"tag_id": "gc.manual.genset-fuel", "value": "٧٨", "client_id": "gc6b-2"}]})
        assert r["saved"] == 2
        today = datetime.now(p.store.tz).date().isoformat()
        st, rep = call(p, "GET", f"/api/reports/daily-facility/view?day={today}", "gc6b-view")
        wos = next(s for s in rep["sections"] if s["type"] == "workorders")
        rd = next(s for s in rep["sections"] if s["type"] == "readings")
        assert wos["opened"] >= 1 and any(w["wo_id"] == wo["wo_id"] for w in wos["items"])
        assert {(x["label_ar"], x["value"]) for x in rd["items"]} >= {("عداد ساعات المولد الاحتياطي", 4120.5), ("خزان وقود المولد", 78.0)}
        # the same on his phone
        pw = pytest.importorskip("playwright.async_api")

        async def phone():
            async with pw.async_playwright() as pl:
                b = await pl.chromium.launch()
                ctx = await b.new_context(viewport={"width": 390, "height": 844}, is_mobile=True, has_touch=True, locale="ar-EG")
                pg = await ctx.new_page()
                errors = []
                pg.on("pageerror", lambda e: errors.append(str(e)))
                await pg.goto(p.base + "/app/")
                await pg.fill("#u", "ahmed")
                await pg.fill("#p", TECH_PASSWORD)
                await pg.click("#login-go")
                card = pg.locator(f"[data-alarm='{aid}']")
                await card.wait_for(timeout=20000)
                assert "مضخة رفع P-3" in await card.inner_text() and f"#{wo['wo_id']}" in await card.inner_text()
                await pg.screenshot(path="/tmp/gc6b-app-alarms.png")
                await card.locator(f"a[href='#wo/{wo['wo_id']}']").click()
                await pg.wait_for_selector("#wo-start")
                await pg.goto(p.base + "/app/#asset/ps1-p3")
                await pg.wait_for_selector("[data-asset-card='ps1-p3']")
                assert "محطة الضخ PS-1" in await pg.inner_text("[data-asset-card='ps1-p3']")
                await b.close()
                assert errors == [], errors
        loop.run_until_complete(phone())
    finally:
        p.twin.model.clear()
