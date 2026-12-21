"""Equipment wearing out and failing, put into the twin's history for the 6.2 predictive-maintenance backtest.

Seventeen pieces of equipment can wear (model.py `deg`):

    pump-0..2         booster pump bearing: vibration and bearing temperature rise while it runs
    sewage-0..1       sewage pump impeller clogging: more current, less flow (longer runs)
    chiller-0..1      chiller condenser fouling: more power for the same load, warmer chilled water
    ahu-0..3          AHU fan belt slipping: warmer, staler room air; then the belt breaks (fan off)
    tx-t1, tx-t2      transformer cooling going: hotter windings for the same load
    lift-0..1         lift door operator: door faults more and more often; then the lift is out of service
    barrier-gate-1/2  barrier motor: slower cycles and faults; then the barrier is stuck

Each wears from as new to failure over 20–50 days (wear = (days in / days to failure) ** 1.6), fails, is out for 1–3
days, is repaired (as new) and runs healthy for 40–120 days before it may wear again. About one failure in ten is
sudden: no wear before it (a broken coupling, a burnt contactor), which no condition indicator can see coming.

Every failure is recorded as the plant records it: a breakdown work order on the asset, opened at the failure and
closed at the repair (write_work_orders). Those are the failures the model must have flagged at least 7 days before.
"""
from __future__ import annotations

import random

DAY = 86400.0

# model key -> (asset id in pilot.py, what fails, what was done)
EQUIPMENT = {
    **{f"pump-{i}": (f"ps1-p{i + 1}", "bearing failed: high vibration trip", "bearing replaced") for i in range(3)},
    **{f"sewage-{i}": (f"sl1-p{i + 1}", "motor overload trip: impeller clogged", "impeller cleared, pump lifted and cleaned") for i in range(2)},
    **{f"chiller-{i}": (f"club-ch{i + 1}", "high condenser pressure trip", "condenser tubes cleaned") for i in range(2)},
    **{f"ahu-{i}": (f"club-ahu-{i + 1}", "fan belt broken", "belt and pulleys replaced") for i in range(4)},
    "tx-t1": ("ss1-t1", "winding temperature alarm: cooling fans failed", "fans and radiator cleaned, fan motor replaced"),
    "tx-t2": ("ss2-t2", "winding temperature alarm: cooling fans failed", "fans and radiator cleaned, fan motor replaced"),
    **{f"lift-{i}": (f"club-lift-{i + 1}", "lift out of service: door operator failed", "door operator and rollers replaced") for i in range(2)},
    "barrier-gate-1": ("gate-1", "barrier stuck: motor failed", "barrier motor and gearbox replaced"),
    "barrier-gate-2": ("gate-2", "barrier stuck: motor failed", "barrier motor and gearbox replaced"),
}


class WearPlan:
    def __init__(self, start: float, until: float, seed: int = 71, first_after_days: float = 60, sudden_share: float = 0.10):
        self.start, self.until, self.seed = start, until, seed
        rnd = random.Random(seed)
        self.cycles: list[dict] = []          # {key, asset, wear_from, fail_at, back_at, sudden, what, done}
        for key, (asset, what, done) in EQUIPMENT.items():
            t = start + (first_after_days + rnd.uniform(0, 100)) * DAY
            while True:
                days = rnd.uniform(20, 50)
                fail = t + days * DAY
                back = fail + rnd.uniform(1, 3) * DAY
                if back > until:
                    break
                sudden = rnd.random() < sudden_share
                self.cycles.append({"key": key, "asset": asset, "wear_from": t, "fail_at": fail, "back_at": back, "sudden": sudden,
                                    "what": "sudden failure: " + ("coupling broken" if key.startswith(("pump", "sewage")) else "contactor burnt")
                                    if sudden else what, "done": done})
                t = back + rnd.uniform(40, 120) * DAY
        self.cycles.sort(key=lambda c: c["fail_at"])

    def before_step(self, t: float, model) -> None:
        """backfill.py calls this before each hour: set every piece of equipment's wear and whether it is out."""
        model.deg.clear()
        model.failed.clear()
        for c in self.cycles:
            if c["wear_from"] <= t < c["fail_at"] and not c["sudden"]:
                model.deg[c["key"]] = ((t - c["wear_from"]) / (c["fail_at"] - c["wear_from"])) ** 1.6
            elif c["fail_at"] <= t < c["back_at"]:
                model.failed.add(c["key"])
                model.deg[c["key"]] = 1.0 if not c["sudden"] else 0.0

    def failures(self) -> list[dict]:
        return [{"asset": c["asset"], "key": c["key"], "at_ms": int(c["fail_at"] * 1000), "back_ms": int(c["back_at"] * 1000),
                 "sudden": c["sudden"], "what": c["what"]} for c in self.cycles]

    def write_work_orders(self, store) -> int:
        """The breakdowns as the plant records them: a corrective work order per failure, opened then closed."""
        clock = store.clock
        n = 0
        try:
            for c in self.cycles:
                store.clock = lambda c=c: int(c["fail_at"] * 1000)
                doc = {"title": f"Breakdown: {c['what']}", "asset_id": c["asset"], "alarm_id": None, "priority": "high", "state": "open",
                       "assignee": "maintenance", "created_by": "operator", "description": c["what"], "result": "", "photos": [],
                       "log": [{"ts": _iso(c["fail_at"]), "by": "operator", "kind": "created", "text": c["what"]}]}
                wo = store.create_work_order(doc)
                store.clock = lambda c=c: int(c["back_at"] * 1000)
                doc.update(state="done", result=c["done"])
                doc["log"].append({"ts": _iso(c["back_at"]), "by": "technician", "kind": "state", "text": "done"})
                store.update_work_order(wo, doc)
                n += 1
        finally:
            store.clock = clock
        return n


def _iso(t: float) -> str:
    from datetime import datetime, timezone
    return datetime.fromtimestamp(t, timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z")
