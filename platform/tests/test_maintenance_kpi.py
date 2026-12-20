"""The maintenance scorecard and Gate 4, worked out by hand.

The packing line of test_production.py, as a plant asset with its filler, and work orders stamped with their own times
(the store's clock is set as a technician's day would run):

Planned maintenance:
- PM-1 is due 3 days before the shift's day and done 2 days early: on time.
- PM-2 is due 2 days before and done 1 day late: late.
- PM-3 is due the day before and still open: overdue.
- PM-4 is opened today and due next week: not yet counted.
PM compliance is therefore 1 / 3.

Breakdowns:
- The 08:00 breakdown (20 min) gets a work order opened from the stop, closed at 08:25.
- The 13:30 stop (30 min) is coded as an electrical breakdown. It has no work order until one is opened on the filler
  at 13:40.
- MTTR = (20 + 30) / 2 = 25 min; MTBF = run time / 2.
- A corrective work order on another site is left out of the plant's scorecard.

Gate 4 fails on the period (11 days), on PM compliance, and on a report nobody has accepted. Over 30 days with PM-2 and
PM-3 done on time and the monthly maintenance report accepted by the maintenance manager, it passes.

Run from the repository root:  python -m pytest platform/tests/test_maintenance_kpi.py -q
"""
import asyncio
import urllib.parse
import urllib.request
from datetime import datetime, timedelta

from test_production import LINE, STOPS, Stack, shift  # noqa: F401  (puts platform/ on sys.path)

from daq_platform.assets import AssetService  # noqa: E402

DAY, MIN = 86_400_000, 60_000


def post_form(url, data):
    req = urllib.request.Request(url, method="POST", data=urllib.parse.urlencode(data).encode(), headers={"Content-Type": "application/x-www-form-urlencoded"})
    with urllib.request.urlopen(req, timeout=30) as r:
        return r.status


async def plant(s):
    await AssetService(s.store).import_({"assets": [
        {"asset_id": "pl", "kind": "site", "name": "Packing plant", "name_ar": "مصنع التعبئة"},
        {"asset_id": "l1", "kind": "area", "name": "Packing line 1", "name_ar": "خط التعبئة 1", "parent_id": "pl"},
        {"asset_id": "l1-filler", "kind": "equipment", "name": "Filler", "name_ar": "ماكينة التعبئة", "parent_id": "l1"},
        {"asset_id": "office", "kind": "site", "name": "Head office", "name_ar": "المكتب الرئيسي"}]}, "t")


def test_scorecard_by_hand_and_gate4():
    async def scenario():
        async with Stack() as s:
            day, stops = await shift(s)
            await plant(s)
            st, ln = await s.call("PUT", "/api/production/lines/line-1", body={**LINE, "asset_id": "l1"})
            assert st == 200, ln
            tz = s.store.tz
            d0 = int(datetime(day.year, day.month, day.day, tzinfo=tz).timestamp() * 1000)
            fw, real = s.platform.field, s.store.clock

            def at(ms):
                s.store.clock = fw.clock = (lambda: ms)

            async def pm(opened, due_days, done=None, asset="l1-filler", title="Weekly lubrication"):
                at(opened)
                w = await fw.create({"title": title, "asset_id": asset, "priority": "medium",
                                     "maintenance": {"plan_id": "lube", "asset_id": asset, "key": f"lube|{asset}|{opened}", "due_days": due_days,
                                                     "due": datetime.fromtimestamp((opened + due_days * DAY) / 1000, tz).isoformat()}}, "maintenance-plan")
                if done:
                    at(done)
                    await fw.update(w["wo_id"], {"state": "done", "result": "Greased all points."}, "tech.ali")
                return w["wo_id"]

            pm1 = await pm(d0 - 10 * DAY, 7, d0 - 5 * DAY)              # due d0-3, done d0-5: on time
            pm2 = await pm(d0 - 9 * DAY, 7, d0 - 1 * DAY)               # due d0-2, done d0-1: late
            pm3 = await pm(d0 - 8 * DAY, 7)                              # due d0-1: overdue
            await pm(real() - DAY, 7)                                    # due next week: not counted
            # breakdown 1 (coded by the operator): the work order is opened from the stop and closed 25 minutes after it started
            assert (await s.call("PUT", "/api/production/lines/line-1/stops/reason", token="t-op", body={"start_ms": stops[0][0], "code": "breakdown-mechanical"}))[0] == 200
            at(stops[0][0] + 5 * MIN)
            st, wo1 = await s.call("POST", "/api/production/lines/line-1/stops/work-order", token="t-op", body={"start_ms": stops[0][0]})
            assert st == 201 and wo1["link"] == {"kind": "stop", "line_id": "line-1", "start_ms": stops[0][0]} and wo1["asset_id"] == "l1", wo1
            assert (await s.call("POST", "/api/production/lines/line-1/stops/work-order", token="t-op", body={"start_ms": stops[0][0]}))[0] == 409
            assert (await s.call("POST", "/api/production/lines/line-1/stops/work-order", token="t-view", body={"start_ms": stops[1][0]}))[0] == 403
            at(stops[0][0] + 25 * MIN)
            await fw.update(wo1["wo_id"], {"state": "done", "result": "Replaced the capper's torque clutch."}, "tech.ali")
            # breakdown 2: coded, no work order yet
            assert (await s.call("PUT", "/api/production/lines/line-1/stops/reason", token="t-op", body={"start_ms": stops[3][0], "code": "breakdown-electrical"}))[0] == 200
            # a corrective work order elsewhere
            at(d0 - 4 * DAY)
            await fw.create({"title": "Office AC leaking", "asset_id": "office"}, "facility")
            s.store.clock = fw.clock = real

            f, t = (day - timedelta(days=10)).isoformat(), (day + timedelta(days=1)).isoformat()
            st, c = await s.call("GET", f"/api/maintenance/scorecard?from={f}&to={t}&asset=pl", token="t-view")
            assert st == 200, c
            assert {k: c["pm"][k] for k in ("due", "on_time", "late", "overdue", "missed")} == {"due": 3, "on_time": 1, "late": 1, "overdue": 1, "missed": 0}
            assert abs(c["pm"]["compliance"] - 1 / 3) < 1e-3 and [r["wo_id"] for r in c["pm"]["rows"]][-1] == pm1
            rel = c["reliability"]
            assert rel["breakdowns"] == 2 and rel["covered"] == 1 and rel["coverage"] == 0.5 and len(rel["missing"]) == 1
            assert rel["mttr_min"] == 25.0 and rel["downtime_min"] == 50.0
            run_h = rel["lines"][0]["run_h"]
            assert abs(rel["mtbf_h"] - run_h / 2) < 0.01 and rel["lines"][0]["breakdowns"] == 2
            assert all(a["asset_id"] != "office" for a in rel["assets"])
            st, everywhere = await s.call("GET", f"/api/maintenance/scorecard?from={f}&to={t}", token="t-view")
            assert any(a["asset_id"] == "office" for a in everywhere["reliability"]["assets"])
            assert (await s.call("GET", f"/api/maintenance/scorecard?from={f}&to={t}&asset=nowhere", token="t-view"))[0] == 404
            # the filler's work order 10 minutes into the 13:30 breakdown covers it
            at(stops[3][0] + 10 * MIN)
            wo2 = await fw.create({"title": "Filler drive tripped", "asset_id": "l1-filler", "priority": "high"}, "op.sara")
            at(stops[3][0] + 70 * MIN)
            await fw.update(wo2["wo_id"], {"state": "done", "result": "Reset the drive, replaced the fuse."}, "tech.ali")
            s.store.clock = fw.clock = real
            st, g = await s.call("GET", f"/api/maintenance/gate4?from={f}&to={t}&asset=pl", token="t-view")
            chk = {x["check"]: x for x in g["checks"]}
            assert chk["breakdown_coverage"]["passed"] and g["reliability"]["coverage"] == 1.0
            assert not chk["period"]["passed"] and not chk["pm_compliance"]["passed"] and not chk["report_accepted"]["passed"] and not g["passed"]
            assert chk["mttr_mtbf"]["passed"] and chk["closed_in_platform"]["value"] < 1           # PM-3 still open and overdue
            # 30 days: PM-3 done in time, PM-2 as if done on time, the monthly maintenance report accepted
            at(d0 - 1 * DAY - 3_600_000)
            await fw.update(pm3, {"state": "done", "result": "Greased all points."}, "tech.ali")
            s.store.clock = fw.clock = real
            await s.store.run(s.store._x, "UPDATE work_orders SET closed_ms = ? WHERE wo_id = ?", (d0 - 3 * DAY, pm2))       # as if PM-2 had been done on time
            f30, t30 = (day - timedelta(days=29)).isoformat(), (day + timedelta(days=1)).isoformat()
            assert (await s.call("POST", "/api/notify/people", body={"person_id": "mnt-manager", "name": "Hany Saleh", "name_ar": "هاني صالح", "email": "hany@plant.example", "language": "ar"}))[0] == 201
            rep = {"report_id": "mnt", "name": "Monthly maintenance report", "name_ar": "تقرير الصيانة الشهري", "period": "month", "send_at": "08:00",
                   "sections": [{"type": "maintenance", "asset": "pl", "title": "Maintenance", "title_ar": "الصيانة"}],
                   "delivery": {"people": [], "channels": ["email"], "formats": ["pdf"]}}
            assert (await s.call("POST", "/api/reports", body=rep))[0] in (200, 201)
            run = await s.platform.reports.run("mnt", s.platform.production.local(day - timedelta(days=29)), s.platform.production.local(day + timedelta(days=1)), None, "manual")
            sec = run["doc"]["sections"][0]
            assert sec["type"] == "maintenance" and sec["reliability"]["breakdowns"] == 2 and sec["pm"]["due"] == 3
            st, req = await s.call("POST", f"/api/report-runs/{run['run_id']}/acceptance", body={"people": ["mnt-manager"]})
            assert st in (200, 201), req
            st, g = await s.call("GET", f"/api/maintenance/gate4?from={f30}&to={t30}&asset=pl", token="t-view")
            assert not g["passed"] and not {x["check"]: x for x in g["checks"]}["report_accepted"]["passed"]
            assert await asyncio.to_thread(post_form, s.base + req["links"][0]["path"], {"decision": "accept"}) == 200
            st, g = await s.call("GET", f"/api/maintenance/gate4?from={f30}&to={t30}&asset=pl", token="t-view")
            chk = {x["check"]: x for x in g["checks"]}
            assert g["passed"], [x for x in g["checks"] if not x["passed"]]
            assert chk["report_accepted"]["detail"]["by"] == "Hany Saleh" and chk["pm_compliance"]["value"] == 1.0
            # the PDF (Arabic and English), the spreadsheet and the WhatsApp lines carry the section
            from daq_platform import report_files as RF
            for lang in ("en", "ar"):
                assert (await s.platform.reports.file(run["doc"], "pdf", lang))[:5] == b"%PDF-"
                assert (await s.platform.reports.file(run["doc"], "xlsx", lang))[:2] == b"PK"
            assert "MTTR 25" in RF.whatsapp_text(run["doc"], "en", None)
    asyncio.run(scenario())
