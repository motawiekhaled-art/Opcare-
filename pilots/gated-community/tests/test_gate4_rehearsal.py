"""Gate 4 rehearsal on the compound: its maintenance run from the platform for a month (GC.10).

The twin has 65 days of history. The last 30 days are replayed on the platform (pilots/common/maintenance_replay.py):
- the maintenance plans of step 4.1 open their work orders by themselves (the booster pumps' services from run hours
  and starts, the fire panel's monthly test, the lifts' half-yearly inspection) and the technician closes them;
- five failures reported by the site team (two lifts, two irrigation valves, a gate barrier) get corrective work orders,
  closed hours later.

The monthly maintenance report goes to the facility manager, who accepts it from his link in Arabic, and Gate 4
passes for the compound:
- PM compliance at least 90 %;
- the work orders closed in the platform;
- MTTR worked out from the corrective work orders;
- the report accepted.

The compound has no production line, so it has no breakdown stops; the packing line's rehearsal (PL.2) covers those.

Run from the repository root:  python -m pytest pilots -q
"""
import asyncio
import json
import pathlib
import sys
import urllib.parse
import urllib.request
from datetime import datetime, timedelta

HERE = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(HERE.parent / "common"))

H = 3_600_000
FAILURES = [(4, 10, "club-lift-1", "Lift L-1 stopped between floors", 3.5), (9, 7, "irr-zone-03", "Irrigation zone 3 valve leaking", 6.0),
            (15, 22, "gate-2", "Service gate barrier arm bent", 2.0), (22, 14, "club-lift-2", "Lift L-2 door does not close", 5.0),
            (26, 9, "irr-zone-07", "Irrigation zone 7 valve stuck open", 4.0)]


def call(base, method, path, body=None, token="gc-eng"):
    req = urllib.request.Request(base + path, method=method, data=None if body is None else json.dumps(body).encode(),
                                 headers={"Authorization": f"Bearer {token}", "Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=120) as r:
        return r.status, json.loads(r.read() or b"null")


def test_the_compound_runs_its_maintenance_from_the_platform_for_a_month():
    from maintenance_replay import MonthReplay
    from pilot import Pilot

    async def run():
        async with Pilot(history_days=65, cameras=False, chargers=False, screens=False,
                         tokens={"gc-eng": {"user": "eng", "role": "engineer"}}) as p:
            c = lambda *a, **k: asyncio.to_thread(call, p.base, *a, **k)            # noqa: E731
            tz = p.store.tz
            today = datetime.now(tz).date()
            first = today - timedelta(days=30)
            start = int(datetime(first.year, first.month, first.day, tzinfo=tz).timestamp() * 1000)
            end = int(datetime(today.year, today.month, today.day, tzinfo=tz).timestamp() * 1000)
            # where each plan stood when the month began: the pumps serviced 3 to 5 weeks before, the fire panel tested 20 days
            # before, the lifts' half-yearly inspection nearly due
            mnt = p.platform.maintenance
            pumps = [a["asset_id"] for a in await mnt.assets_of(mnt.plans["pump-service"])]
            for i, a in enumerate(sorted(pumps)):
                await mnt.set_done("pump-service", a, start - (35 - 7 * i) * 24 * H, "pilot-setup")
            await mnt.set_done("fire-panel-monthly", "club-fire", start - 20 * 24 * H, "pilot-setup")
            for a in ("club-lift-1", "club-lift-2"):
                await mnt.set_done("lift-half-yearly", a, start - 175 * 24 * H, "pilot-setup")
            fails = [{"at_ms": start + d * 24 * H + h * H, "asset_id": a, "title": t, "hours": hrs, "by": "supervisor"} for d, h, a, t, hrs in FAILURES]
            stats = await MonthReplay(p.platform, seed=11).run(start, end, failures=fails)
            assert stats["pm_opened"] >= 5 and stats["corrective_wos"] == 5, stats
            st, g = await c("GET", f"/api/maintenance/gate4?from={first}&to={today}&asset=gc")
            assert st == 200
            chk = {x["check"]: x for x in g["checks"]}
            assert all(chk[k]["passed"] for k in ("period", "pm_compliance", "breakdown_coverage", "closed_in_platform", "mttr_mtbf")), g["checks"]
            plans = {r["plan_id"] for r in g["pm"]["rows"]}
            assert {"pump-service", "fire-panel-monthly", "lift-half-yearly"} <= plans, plans
            assert g["reliability"]["breakdowns"] == 0 and abs(g["reliability"]["wo_mttr_h"] - sum(f[4] for f in FAILURES) / 5) < 0.3
            assert {a["asset_id"] for a in g["reliability"]["assets"]} == {f[2] for f in FAILURES}
            # the facility manager accepts the monthly maintenance report
            assert (await c("POST", "/api/notify/people", {"person_id": "facility-manager", "name": "Tarek Mansour", "name_ar": "طارق منصور",
                                                           "email": "tarek@compound.example", "language": "ar"}))[0] == 201
            assert (await c("POST", "/api/reports", {"report_id": "monthly-maintenance", "name": "Monthly maintenance report", "name_ar": "تقرير الصيانة الشهري",
                                                     "period": "month", "send_at": "08:00", "sections": [{"type": "maintenance", "asset": "gc", "title": "Maintenance", "title_ar": "الصيانة"}],
                                                     "delivery": {"people": [], "channels": ["email"], "formats": ["pdf"]}}))[0] in (200, 201)
            rp = await p.platform.reports.run("monthly-maintenance", start, end, None, "manual")
            st, req = await c("POST", f"/api/report-runs/{rp['run_id']}/acceptance", {"people": ["facility-manager"]})
            link = p.base + req["links"][0]["path"]
            page = await asyncio.to_thread(lambda: urllib.request.urlopen(link, timeout=60).read().decode())
            assert 'dir="rtl"' in page and "الصيانة المخططة المنفذة في موعدها" in page
            ok = await asyncio.to_thread(lambda: urllib.request.urlopen(urllib.request.Request(link, method="POST", data=urllib.parse.urlencode({"decision": "accept"}).encode(),
                                                                                              headers={"Content-Type": "application/x-www-form-urlencoded"}), timeout=60).status)
            assert ok == 200
            st, g = await c("GET", f"/api/maintenance/gate4?from={first}&to={today}&asset=gc")
            assert g["passed"], [x for x in g["checks"] if not x["passed"]]
    asyncio.run(run())
