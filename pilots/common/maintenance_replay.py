"""A month of maintenance replayed on the platform, for the Gate 4 rehearsals.

The platform's own services do all the work:
- the maintenance plans' check opens the work orders;
- operators open work orders from the line's breakdown stops;
- technicians close the work orders in the technician app's way: done, what was done, by whom.

What the replay supplies is the passing of time. It holds a clock that the store (which stamps the work orders), the
field work, the maintenance and the production services share, and moves that clock hour by hour through the month.

The technicians' behaviour is the only thing simulated:
- a planned job is done some hours into its due window;
- about 1 in 25 is done a little late;
- a breakdown's work order is opened a few minutes after the stop begins and closed when the line runs again;
- other failures (a lift, a valve) are given as (time, asset, title, hours to repair).

Every work order, with its times, is written by the platform's ordinary code, so the scorecard reads them exactly as it
would read a real plant's.
"""
from __future__ import annotations

import heapq
import random

HOUR, MIN, DAY = 3_600_000, 60_000, 86_400_000
RESULTS = {"lube": "Greased all points, topped up the oil.", "default": "Done as per the checklist; no defects found."}


class MonthReplay:
    def __init__(self, platform, seed: int = 7, late_every: int = 25, check_every_h: int = 6, tech: str = "tech.ali"):
        self.p, self.rng, self.late_every, self.check_every_h, self.tech = platform, random.Random(seed), late_every, check_every_h, tech
        self.now = 0
        self.log: list[str] = []
        self.stats = {"checks": 0, "pm_opened": 0, "pm_done": 0, "pm_late": 0, "breakdown_wos": 0, "corrective_wos": 0}

    def _clock(self) -> int:
        return self.now

    def _hold(self):
        p = self.p
        self._saved = (p.store.clock, p.field.clock, p.maintenance.clock, p.production.clock)
        p.store.clock = p.field.clock = p.maintenance.clock = p.production.clock = self._clock

    def _release(self):
        p = self.p
        p.store.clock, p.field.clock, p.maintenance.clock, p.production.clock = self._saved

    async def run(self, start: int, end: int, breakdowns: list[dict] | None = None, failures: list[dict] | None = None, line_id: str | None = None) -> dict:
        """breakdowns: [{start_ms, end_ms}] on line_id (the stops the operators coded as breakdowns);
        failures: [{at_ms, asset_id, title, hours, priority}] reported by people (no line stop)."""
        q: list[tuple] = []
        n = 0

        def push(t, kind, data=None):
            nonlocal n
            n += 1
            heapq.heappush(q, (t, n, kind, data))

        for h in range(0, (end - start) // HOUR + 1, self.check_every_h):
            push(start + h * HOUR, "check")
        for b in breakdowns or []:
            push(b["start_ms"] + self.rng.randint(2, 8) * MIN, "bd_open", b)
        for fl in failures or []:
            push(fl["at_ms"], "fail_open", fl)
        self._hold()
        try:
            while q:
                t, _, kind, d = heapq.heappop(q)
                if t >= end:
                    break
                self.now = t
                if kind == "check":
                    r = await self.p.maintenance.check()
                    self.stats["checks"] += 1
                    for wo_id in r["opened"]:
                        w = await self.p.field.get(wo_id)
                        due_h = (w["maintenance"].get("due_days") or 7) * 24
                        self.stats["pm_opened"] += 1
                        if self.rng.randrange(self.late_every) == 0:
                            delay = due_h * self.rng.uniform(1.05, 1.4)
                            self.stats["pm_late"] += 1
                        else:
                            delay = due_h * self.rng.uniform(0.1, 0.85)
                        push(t + int(delay * HOUR), "pm_done", wo_id)
                elif kind == "pm_done":
                    w = await self.p.field.get(d)
                    if w["state"] in ("open", "in_progress"):
                        await self.p.field.update(d, {"state": "in_progress"}, self.tech)
                        key = "lube" if "lubric" in (w.get("title") or "").lower() else "default"
                        await self.p.field.update(d, {"state": "done", "result": RESULTS[key]}, self.tech)
                        self.stats["pm_done"] += 1
                elif kind == "bd_open":
                    wo = await self.p.production.stop_work_order(line_id, d["start_ms"], {"description": "Opened by the line operator from the stop."}, "op.sara")
                    self.stats["breakdown_wos"] += 1
                    push(max(d["end_ms"], t + MIN) + self.rng.randint(0, 10) * MIN, "close", (wo["wo_id"], "Repaired; line restarted and checked."))
                elif kind == "fail_open":
                    wo = await self.p.field.create({"title": d["title"], "asset_id": d["asset_id"], "priority": d.get("priority", "high"),
                                                    "description": "Reported by the site team."}, d.get("by", "supervisor"))
                    self.stats["corrective_wos"] += 1
                    push(t + int(d["hours"] * HOUR), "close", (wo["wo_id"], d.get("result") or "Repaired and tested."))
                elif kind == "close":
                    wo_id, text = d
                    await self.p.field.update(wo_id, {"state": "in_progress"}, self.tech)
                    await self.p.field.update(wo_id, {"state": "done", "result": text}, self.tech)
            # whatever closed in the last hours: let the plans reset
            self.now = end - 1
            await self.p.maintenance.check()
        finally:
            self._release()
        return self.stats
