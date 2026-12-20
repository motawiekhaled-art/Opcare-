"""PL.2 – the Gate 4 rehearsal on the packing line: its maintenance run from the platform for a month.

The line runs 31 days in its twin. The supervisor codes the stops from the tally sheet. Then the month is replayed on
the platform (pilots/common/maintenance_replay.py):
- the maintenance plans (weekly lubrication of four machines, the filler's service every 60 running hours, the case
  packer's monthly belts) open their work orders by themselves, and the technician closes them, a few late;
- every breakdown gets a work order opened from its stop by the operator and closed when the line runs again.

The monthly maintenance report goes to the maintenance manager, who accepts it from his link.

Checks:
- Gate 4 passes for the plant: PM compliance at least 90 %, every breakdown with its work order, the work orders
  closed in the platform, and the report accepted.
- MTTR equals the tally sheet's mean breakdown time.
- MTBF equals the tally's run time divided by the number of breakdowns.

Run from the repository root:  python -m pytest pilots -q
"""
import asyncio
import json
import pathlib
import sys
import urllib.parse
import urllib.request

HERE = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(HERE))


def call(base, method, path, body=None, form=None, token="pl-eng"):
    data = json.dumps(body).encode() if body is not None else urllib.parse.urlencode(form).encode() if form is not None else None
    req = urllib.request.Request(base + path, method=method, data=data, headers={"Authorization": f"Bearer {token}",
                                 "Content-Type": "application/json" if body is not None else "application/x-www-form-urlencoded"})
    with urllib.request.urlopen(req, timeout=120) as r:
        raw = r.read()
        return r.status, json.loads(raw) if r.headers.get_content_type() == "application/json" else raw.decode()


def test_the_line_runs_its_maintenance_from_the_platform_for_a_month():
    from line_pilot import Pilot

    async def run():
        async with Pilot(days=31, tokens={"pl-eng": {"user": "eng", "role": "engineer"}}) as p:
            c = lambda *a, **k: asyncio.to_thread(call, p.base, *a, **k)            # noqa: E731
            await p.code_from_sheet()
            stats = await p.maintenance_month()
            assert stats["pm_opened"] >= 18 and stats["breakdown_wos"] >= 10, stats
            f, t = p.first.isoformat(), p.last.isoformat()
            st, g = await c("GET", f"/api/maintenance/gate4?from={f}&to={t}&asset=pl")
            chk = {x["check"]: x for x in g["checks"]}
            assert all(chk[k]["passed"] for k in ("period", "pm_compliance", "breakdown_coverage", "closed_in_platform", "mttr_mtbf")), g["checks"]
            assert not chk["report_accepted"]["passed"] and not g["passed"]
            # MTTR and MTBF against the tally sheet
            sheet = [s for s in p.line.sheet() if s["code"].startswith("breakdown")]
            rel = g["reliability"]
            assert rel["breakdowns"] == len(sheet) and rel["covered"] == len(sheet)
            assert abs(rel["mttr_min"] - sum(s["minutes"] for s in sheet) / len(sheet)) < 0.1
            tally = p.line.tally()["total"]
            assert abs(rel["mtbf_h"] - (tally["planned_s"] - tally["downtime_s"]) / 3600 / len(sheet)) < 0.01
            assert g["pm"]["due"] >= 15 and g["pm"]["compliance"] >= 0.9 and g["pm"]["late"] + g["pm"]["overdue"] <= stats["pm_late"]
            services = [r for r in g["pm"]["rows"] if r["plan_id"] == "pl-filler-service"]
            assert len(services) >= 3                                   # every 60 running hours: about four a month
            # the monthly report, accepted by the maintenance manager
            assert (await c("POST", "/api/notify/people", {"person_id": "maint-manager", "name": "Hany Saleh", "name_ar": "هاني صالح",
                                                           "email": "hany@plant.example", "language": "ar"}))[0] == 201
            assert (await c("POST", "/api/reports", {"report_id": "monthly-maintenance", "name": "Monthly maintenance report", "name_ar": "تقرير الصيانة الشهري",
                                                     "period": "month", "send_at": "08:00", "sections": [{"type": "maintenance", "asset": "pl", "title": "Maintenance", "title_ar": "الصيانة"}],
                                                     "delivery": {"people": [], "channels": ["email"], "formats": ["pdf"]}}))[0] in (200, 201)
            pr = p.platform.production
            rp = await p.platform.reports.run("monthly-maintenance", pr.local(p.first), pr.local(p.last), None, "manual")
            st, req = await c("POST", f"/api/report-runs/{rp['run_id']}/acceptance", {"people": ["maint-manager"]})
            page = (await asyncio.to_thread(lambda: urllib.request.urlopen(p.base + req["links"][0]["path"], timeout=60).read().decode()))
            assert "تقرير الصيانة الشهري" in page and "متوسط زمن الإصلاح" in page
            assert (await asyncio.to_thread(lambda: urllib.request.urlopen(urllib.request.Request(p.base + req["links"][0]["path"], method="POST",
                    data=b"decision=accept", headers={"Content-Type": "application/x-www-form-urlencoded"}), timeout=60).status)) == 200
            st, g = await c("GET", f"/api/maintenance/gate4?from={f}&to={t}&asset=pl")
            assert g["passed"], [x for x in g["checks"] if not x["passed"]]
            assert {x["check"]: x for x in g["checks"]}["report_accepted"]["detail"]["by"] == "Hany Saleh"
            p.gate4 = g
    asyncio.run(run())
