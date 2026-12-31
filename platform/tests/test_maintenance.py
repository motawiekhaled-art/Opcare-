"""Condition-based maintenance (roadmap step 4.1): plans, triggers, the due list and work orders opened by themselves.

The step's test: triggers fire on simulated wear. Two pumps, with a day of known running (P-1 runs 8 h with 2
starts, P-2 runs 6 h with 1 start) and their energy counters. On top of that, ten days of bearing vibration: P-1's
rises 0.3 mm/s a day towards the 7.1 mm/s limit, and P-2's jumps to 8 mm/s in the last hours.

Checked:
- run hours, starts and usage are counted against hand counts;
- a calendar plan goes overdue;
- P-1's trend projects the limit in under a week, and P-2's limit is crossed now;
- work orders open once for what is due, with the reasons;
- closing a work order starts the next interval;
- roles, checks, and what a restart keeps.

Run from the repository root:  python -m pytest platform/tests/test_maintenance.py -q
"""
import asyncio
from datetime import datetime, timedelta

from test_reports import Stack, iso, setup  # noqa: F401  (puts platform/ on sys.path)

PLANS = [
    {"plan_id": "pump-service", "name": "Pump service", "name_ar": "صيانة المضخة", "applies_to": {"template": "centrifugal-pump"},
     "task": {"title": "Pump service: bearings, seal, coupling", "title_ar": "صيانة المضخة", "priority": "medium", "assignee": "maintenance",
              "checklist": ["Grease the bearings", "Check the mechanical seal", "Check coupling alignment"]},
     "triggers": [{"kind": "run_hours", "role": "running", "every": 7}, {"kind": "starts", "role": "running", "every": 2},
                  {"kind": "usage", "role": "energy", "every": 300, "unit": "kWh"}]},
    {"plan_id": "bearing-watch", "name": "Bearing condition", "name_ar": "حالة رولمان البلي", "applies_to": {"template": "centrifugal-pump"},
     "task": {"title": "Check the bearing: vibration rising", "priority": "high"},
     "triggers": [{"kind": "condition", "role": "vibration", "op": ">", "limit": 7.1, "agg": "max", "window_hours": 2, "trend_days": 10, "lead_days": 7, "ignore_below": 0.5}]},
    {"plan_id": "monthly-inspection", "name": "Monthly inspection", "name_ar": "الفحص الشهري", "applies_to": {"assets": ["p2"]}, "task": {"title": "Monthly walk-round"},
     "triggers": [{"kind": "calendar", "every_days": 30}]},
]


async def wear(s):
    """Ten days of vibration, hourly: P-1 rising 0.3 mm/s a day, P-2 flat at 2.5 then 8 mm/s in the last 2 hours."""
    now = int(datetime.now().timestamp() * 1000)
    rows = []
    for h in range(10 * 24, 0, -1):
        ts = now - h * 3_600_000
        day = (10 * 24 - h) / 24
        rows.append({"t": "ps.p1.vibration", "v": 3.0 + 0.3 * day, "q": 192, "ts": iso(ts), "rx": iso(ts)})
        rows.append({"t": "ps.p2.vibration", "v": 8.0 if h <= 2 else 2.5, "q": 192, "ts": iso(ts), "rx": iso(ts)})
    await s.store.run(s.store.write_values, rows)
    await s.store.run(s.store.flush_rollups)


async def scenario_setup(s):
    for t in ("ps.p1.vibration", "ps.p2.vibration"):
        await s.store.run(s.store._x, "INSERT INTO tags (tag_id, source_id, site_id, data_type, unit) VALUES (?, 'plc', 'ps', 'float', 'mm/s') ON CONFLICT (tag_id) DO NOTHING", (t,))
    d = await setup(s)
    await wear(s)
    for p in PLANS:
        st, b = await s.call("PUT", f"/api/maintenance/plans/{p['plan_id']}", body=p)
        assert st == 200, b
    # the starting point: each plan last done at the start of the day of readings (the inspection 35 days ago)
    day_start = datetime.fromisoformat(d["day"]).replace(tzinfo=s.store.tz)
    for pid, when in (("pump-service", day_start), ("bearing-watch", datetime.now(s.store.tz) - timedelta(days=12))):     # the bearings: before the wear began
        for aid in ("p1", "p2"):
            st, r = await s.call("POST", f"/api/maintenance/plans/{pid}/assets/{aid}/done", token="t-op", body={"when": when.isoformat()})
            assert st == 200, r
    old = (datetime.now(s.store.tz) - timedelta(days=35)).isoformat()
    assert (await s.call("POST", "/api/maintenance/plans/monthly-inspection/assets/p2/done", token="t-op", body={"when": old}))[0] == 200
    return d


def test_triggers_fire_on_simulated_wear_and_work_orders_close_the_loop():
    async def scenario():
        async with Stack() as s:
            await scenario_setup(s)
            st, due = await s.call("GET", "/api/maintenance/due", token="t-view")
            assert st == 200, due
            rows = {(r["plan_id"], r["asset_id"]): r for r in due["due"]}
            svc = {t["kind"]: t for t in rows[("pump-service", "p1")]["triggers"]}
            # by hand: P-1 ran 8 h (06-12, 18-20) with 2 starts and 48 × 6.5 = 312 kWh; P-2 6 h, 1 start, 36 × 6.5 = 234 kWh
            assert abs(svc["run_hours"]["used"] - 8) < 0.2 and svc["run_hours"]["status"] == "overdue"
            assert svc["starts"]["used"] == 2 and svc["starts"]["status"] == "due"
            assert abs(svc["usage"]["used"] - 312) < 0.01 and svc["usage"]["status"] == "due"
            svc2 = {t["kind"]: t for t in rows[("pump-service", "p2")]["triggers"]}
            assert abs(svc2["run_hours"]["used"] - 6) < 0.2 and svc2["run_hours"]["status"] == "ok"           # 86 %, under the 90 % warning
            assert svc2["starts"]["used"] == 1 and abs(svc2["usage"]["used"] - 234) < 0.01
            assert rows[("pump-service", "p2")]["status"] == "ok"
            assert svc2["usage"]["status"] == "ok" and svc2["usage"]["pct"] == 78.0
            b1 = rows[("bearing-watch", "p1")]["triggers"][0]
            assert b1["status"] == "due" and b1["reason"] == "trend" and abs(b1["slope_per_day"] - 0.3) < 0.02
            assert 0 < b1["days_to_limit"] < 7 and b1["projected"]
            b2 = rows[("bearing-watch", "p2")]["triggers"][0]
            assert b2["status"] == "due" and b2["reason"] == "limit" and b2["value"] == 8.0
            cal = rows[("monthly-inspection", "p2")]
            assert cal["status"] == "overdue" and abs(cal["triggers"][0]["used"] - 35) < 0.1
            # the check opens one work order per plan and asset that is due, with the reasons and the checklist
            assert (await s.call("POST", "/api/maintenance/check", token="t-op"))[0] == 403
            st, chk = await s.call("POST", "/api/maintenance/check")
            assert st == 200 and len(chk["opened"]) == 4, chk                    # service P-1, bearing P-1 and P-2, inspection P-2
            assert (await s.call("POST", "/api/maintenance/check"))[1]["opened"] == []      # not twice
            wos = {(w["maintenance"]["plan_id"], w["asset_id"]): w for w in await s.store.run(lambda: s.store.work_orders(state="open")) if w.get("maintenance")}
            w = wos[("pump-service", "p1")]
            assert "run hours: 8" in w["description"] and "☐ Grease the bearings" in w["description"] and w["assignee"] == "maintenance"
            assert wos[("bearing-watch", "p1")]["priority"] == "high" and "trend reaches 7.1" in wos[("bearing-watch", "p1")]["description"]
            st, due = await s.call("GET", "/api/maintenance/due", token="t-view")
            assert {(r["plan_id"], r["asset_id"]): r["work_order"] for r in due["due"]}[("pump-service", "p1")] == w["wo_id"]
            # the technician closes it: the next interval starts
            assert (await s.call("PATCH", f"/api/work-orders/{w['wo_id']}", token="t-op", body={"result": "Bearings greased, seal fine.", "state": "done"}))[0] == 200
            st, chk = await s.call("POST", "/api/maintenance/check")
            assert chk["reset"] == ["pump-service|p1"] and chk["opened"] == []
            st, due = await s.call("GET", "/api/maintenance/due?plan=pump-service&asset=p1", token="t-view")
            r = due["due"][0]
            assert r["status"] == "ok" and r["done_by"] == "op.sara" and r["triggers"][0]["used"] < 0.5
            st, hist = await s.call("GET", "/api/maintenance/assets/p1", token="t-view")
            assert any(x["wo_id"] == w["wo_id"] and x["state"] == "done" for x in hist["work_orders"])
            # checks and roles
            for bad in ({**PLANS[0], "triggers": []}, {**PLANS[0], "applies_to": {}}, {**PLANS[1], "triggers": [{**PLANS[1]["triggers"][0], "op": "="}]},
                        {**PLANS[0], "triggers": [{"kind": "run_hours", "role": "running"}]}, {**PLANS[2], "triggers": [{"kind": "weekly"}]}):
                assert (await s.call("PUT", "/api/maintenance/plans/x", body=bad))[0] == 400, bad
            assert (await s.call("PUT", "/api/maintenance/plans/x", token="t-op", body=PLANS[0]))[0] == 403
            assert (await s.call("POST", "/api/maintenance/plans/pump-service/assets/nope/done", token="t-op", body={}))[0] == 404
            # an earlier warning: 80 % makes P-2's service "soon"
            assert (await s.call("PUT", "/api/maintenance/plans/pump-service", body={**PLANS[0], "soon_pct": 80}))[0] == 200
            st, due = await s.call("GET", "/api/maintenance/due?plan=pump-service&asset=p2", token="t-view")
            assert due["due"][0]["status"] == "soon"
            # a restart keeps the plans and when each was done
            await s.platform.maintenance.load()
            assert set(s.platform.maintenance.plans) == {p["plan_id"] for p in PLANS} and s.platform.maintenance.state["pump-service|p1"]["work_order"] == w["wo_id"]
    asyncio.run(scenario())


def test_a_machine_that_hardly_runs_has_no_due_date_instead_of_an_error():
    """A run-hours plan on equipment that barely runs (a standby generator): at its pace the next service is centuries
    away. The due list says no date rather than failing (it used to raise 'year 15546 is out of range')."""
    async def scenario():
        async with Stack() as s:
            await scenario_setup(s)
            plan = {**PLANS[0], "plan_id": "overhaul", "name": "Overhaul", "triggers": [{"kind": "run_hours", "role": "running", "every": 50_000_000}]}
            assert (await s.call("PUT", "/api/maintenance/plans/overhaul", body=plan))[0] == 200
            st, due = await s.call("GET", "/api/maintenance/due", token="t-view")
            assert st == 200, due
            row = next(r for r in due["due"] if (r["plan_id"], r["asset_id"]) == ("overhaul", "p1"))
            assert row["triggers"][0]["status"] == "ok" and row["triggers"][0]["next_due"] is None
            assert (await s.call("POST", "/api/maintenance/check"))[0] == 200
    asyncio.run(scenario())
