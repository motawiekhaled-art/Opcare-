"""GC.8 – condition-based maintenance on the twin (roadmap step 4.1): triggers fire on simulated wear.

45 days of history. In the twin, booster pump P-1's bearing has been wearing for 40 days (its vibration grows 0.15 mm/s
a day) and P-2's too (0.11 mm/s a day); P-3's is sound.

Checked on the platform's own figures:
- the vibration limit (7.1 mm/s) is crossed on P-1;
- P-2's trend projects the limit within the 14-day warning;
- P-3 is fine;
- the pumps' run hours since their last service equal the hours counted from the history API;
- the fire panels' monthly test is overdue, and the lifts' half-yearly inspection is not;
- the check opens the work orders, once, with the reasons.

Then the technician replaces P-1's bearing (the wear stops) and closes the work order: the plan starts afresh, P-1's
vibration is back to normal, and no new work order opens for it. Run from the repository root:
python -m pytest pilots -q
"""
import asyncio
import json
import pathlib
import sys
import time
import urllib.request

HERE = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(HERE))


def call(base, method, path, token="gc-eng", body=None):
    req = urllib.request.Request(base + path, method=method, data=None if body is None else json.dumps(body).encode(),
                                 headers={"Authorization": f"Bearer {token}", "Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=120) as r:
        return json.loads(r.read() or b"null")


def test_triggers_fire_on_simulated_wear():
    from pilot import Pilot

    async def run():
        async with Pilot(history_days=45, cameras=False, chargers=False, screens=False, wear={0: (40, 0.15), 1: (40, 0.11)},
                         tokens={"gc-eng": {"user": "eng", "role": "engineer"}, "gc-tech": {"user": "ahmed", "role": "operator"}}) as p:
            due = (await asyncio.to_thread(call, p.base, "GET", "/api/maintenance/due"))["due"]
            rows = {(r["plan_id"], r["asset_id"]): r for r in due}
            pumps = sorted(a for (pl, a) in rows if pl == "bearing-watch")
            assert len(pumps) == 3, pumps
            b = {a: rows[("bearing-watch", a)]["triggers"][0] for a in pumps}
            p1, p2, p3 = pumps
            assert b[p1]["status"] == "due" and b[p1]["reason"] == "limit" and b[p1]["value"] > 7.1, b[p1]
            assert b[p2]["status"] == "due" and b[p2]["reason"] == "trend" and 0 < b[p2]["days_to_limit"] <= 14 and abs(b[p2]["slope_per_day"] - 0.11) < 0.03, b[p2]
            assert b[p3]["status"] == "ok" and b[p3]["value"] < 4, b[p3]
            # run hours since the last service, against the history API's hourly averages of the running status
            r = rows[("pump-service", p1)]
            rh = next(t for t in r["triggers"] if t["kind"] == "run_hours")
            since, now = r["since"], time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
            import urllib.parse as _up
            q = _up.urlencode({"tags": rh["tag"], "from": since, "to": now, "interval": "1h", "agg": "avg", "max_points": 5000})
            hist = await asyncio.to_thread(call, p.base, "GET", f"/api/history?{q}")
            hours = sum(pt.get("avg") or 0 for pt in hist["series"][0]["points"])
            assert abs(rh["used"] - hours) < 0.02 * max(hours, 1) + 1.0, (rh["used"], hours)
            fire = [r for (pl, a), r in rows.items() if pl == "fire-panel-monthly"]
            assert fire and all(r["status"] == "overdue" for r in fire)
            assert all(r["status"] == "ok" for (pl, a), r in rows.items() if pl == "lift-half-yearly")
            # the check opens the work orders, once
            chk = await asyncio.to_thread(call, p.base, "POST", "/api/maintenance/check")
            assert len(chk["opened"]) >= 2 + len(fire)
            assert (await asyncio.to_thread(call, p.base, "POST", "/api/maintenance/check"))["opened"] == []
            wos = await asyncio.to_thread(call, p.base, "GET", "/api/work-orders?state=open", "gc-tech")
            wos = wos.get("work_orders", wos) if isinstance(wos, dict) else wos
            mine = {(w["maintenance"]["plan_id"], w["asset_id"]): w for w in wos if w.get("maintenance")}
            w1 = mine[("bearing-watch", p1)]
            assert w1["priority"] == "high" and "vibration" in w1["description"]
            assert "trend reaches 7.1" in mine[("bearing-watch", p2)]["description"]
            # the bearing replaced: the wear stops, the technician closes the work order
            p.twin.model.wear.pop(0, None)
            await asyncio.to_thread(call, p.base, "PATCH", f"/api/work-orders/{w1['wo_id']}", "gc-tech", {"result": "Bearing replaced, vibration 2.4 mm/s.", "state": "done"})
            chk = await asyncio.to_thread(call, p.base, "POST", "/api/maintenance/check")
            assert f"bearing-watch|{p1}" in chk["reset"] and not any(True for _ in chk["opened"])
            due = (await asyncio.to_thread(call, p.base, "GET", f"/api/maintenance/due?plan=bearing-watch&asset={p1}"))["due"][0]
            assert due["status"] == "ok" and due["done_by"] == "ahmed"
    asyncio.run(run())
