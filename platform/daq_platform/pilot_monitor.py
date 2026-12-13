"""Pilot monitoring (roadmap Gate 2): is the platform up, and is it used every day?

Gate 2 is a 30-day pilot at a customer: uptime of at least 99.5 % and the platform used daily. The platform measures
both itself, always on, so a pilot needs no extra tool:

    up minute     the platform was running and wrote its minute (a minute with no row: it was down)
    good minute   up, values arrived in that minute, and at least 90 % (setting) of the enabled sources were connected
    uptime        good minutes / minutes of the window (what the customer sees: the platform and its data)
    used          a person (signed in with a user name, not a machine token) opened the platform that day;
                  "acted": the same, with at least one change (acknowledge, comment, work order, report, setting…)

Settings (PUT /api/pilot): {"start": "YYYY-MM-DD" (the pilot's first day; default: the first minute recorded),
"days": 30, "target": 99.5, "source_share": 90}. GET /api/pilot gives the verdict, each day and the outages (two
minutes or more that were not good, with what went wrong: the platform down, no data, sources disconnected).
"""
from __future__ import annotations

import asyncio
import logging
from datetime import date, datetime, timedelta

from .services import ApiError
from .store import ms_to_iso, now_ms

log = logging.getLogger("daq_platform.pilot")
MINUTE = 60_000
UP_STATES = ("running", "degraded")
DEFAULTS = {"start": None, "days": 30, "target": 99.5, "source_share": 90}


class PilotMonitor:
    def __init__(self, store, platform=None, clock=now_ms):
        self.store, self.platform, self.clock = store, platform, clock
        self.usage: dict[tuple[str, str], list] = {}
        self._task: asyncio.Task | None = None
        self._last_values = None
        self.settings = dict(DEFAULTS)

    async def load(self) -> None:
        self.settings = {**DEFAULTS, **(await self.store.run(self.store.get_setting, "pilot.gate") or {})}

    async def save_settings(self, doc: dict, user: str) -> dict:
        if not isinstance(doc, dict):
            raise ApiError(400, "BAD_REQUEST", "body must be an object")
        s = dict(self.settings)
        if "start" in doc:
            if doc["start"] in (None, ""):
                s["start"] = None
            else:
                try:
                    s["start"] = date.fromisoformat(str(doc["start"])).isoformat()
                except ValueError:
                    raise ApiError(400, "BAD_REQUEST", "start: a date YYYY-MM-DD") from None
        for k, lo, hi in (("days", 1, 366), ("target", 50, 100), ("source_share", 0, 100)):
            if k in doc:
                try:
                    v = float(doc[k])
                except (TypeError, ValueError):
                    raise ApiError(400, "BAD_REQUEST", f"{k}: a number") from None
                if not lo <= v <= hi:
                    raise ApiError(400, "BAD_REQUEST", f"{k}: from {lo} to {hi}")
                s[k] = int(v) if k == "days" else v
        await self.store.run(self.store.set_setting, "pilot.gate", s, user)
        self.settings = s
        return s

    # -------------------------------------------------------------- what is recorded
    def seen(self, who: dict, method: str) -> None:
        """A request by a person (from the API's sign-in check). Machine tokens are not use."""
        if who.get("kind") != "session":
            return
        t = self.clock()
        day = self._day(t)
        u = self.usage.setdefault((day, who["user"]), [0, 0, t, t])
        u[0] += 1
        u[1] += method in ("POST", "PUT", "PATCH", "DELETE")
        u[3] = t

    async def sample(self) -> None:
        """The minute's row: sources connected and values received since the last sample; and the use so far."""
        t = self.clock()
        minute = t - t % MINUTE
        sources = await self.store.run(self.store.list_sources)
        enabled = [s for s in sources if s["enabled"]]
        up = sum(1 for s in enabled if s["state"] in UP_STATES)
        total_values = (self.platform.stats["values"] if self.platform else 0)
        n = 0 if self._last_values is None else max(0, total_values - self._last_values)
        if self._last_values is None and self.platform:
            n = total_values                                           # values since start, in the first minute
        self._last_values = total_values
        await self.store.run(self.store.save_minute, minute, len(enabled), up, n)
        await self.flush()

    async def flush(self) -> None:
        if not self.usage:
            return
        rows = [(d, u, c[0], c[1], c[2], c[3]) for (d, u), c in self.usage.items()]
        self.usage = {}
        await self.store.run(self.store.add_usage, rows)

    def _day(self, ms: int) -> str:
        return datetime.fromtimestamp(ms / 1000, self.store.tz).date().isoformat()

    def _local(self, ms: int) -> str:
        return datetime.fromtimestamp(ms / 1000, self.store.tz).strftime("%Y-%m-%d %H:%M")

    def _midnight(self, d: date) -> int:
        return int(datetime(d.year, d.month, d.day, tzinfo=self.store.tz).timestamp() * 1000)

    # -------------------------------------------------------------- the verdict
    async def report(self, until_ms: int | None = None) -> dict:
        await self.flush()
        s = self.settings
        now = until_ms or self.clock()
        now_minute = now - now % MINUTE
        first = await self.store.run(self.store.first_minute)
        if s.get("start"):
            start = self._midnight(date.fromisoformat(s["start"]))
        elif first is not None:
            start = first
        else:
            return {"settings": s, "started": False, "days": [], "outages": [], "verdict": None}
        end = start + int(s["days"]) * 86400_000 if s.get("start") else self._midnight(datetime.fromtimestamp(start / 1000, self.store.tz).date()) + int(s["days"]) * 86400_000
        until = min(now_minute, end)                                   # minutes measured so far (the current one is not over)
        rows = {m: (tot, up, n) for m, tot, up, n in await self.store.run(self.store.minutes, start, until)} if until > start else {}
        share = float(s["source_share"]) / 100

        def state(m):
            r = rows.get(m)
            if r is None:
                return "down"
            tot, up, n = r
            if n <= 0:
                return "no_data"
            if tot and up / tot < share:
                return "sources"
            return "good"

        days, outages, cur = [], [], None
        d0 = datetime.fromtimestamp(start / 1000, self.store.tz).date()
        usage = await self.store.run(self.store.usage, d0.isoformat(), (datetime.fromtimestamp((end - 1) / 1000, self.store.tz).date()).isoformat())
        by_day: dict[str, list] = {}
        for u in usage:
            by_day.setdefault(u["day"], []).append(u)
        d = d0
        totals = {"minutes": 0, "up": 0, "good": 0}
        while self._midnight(d) < end:
            ds, de = max(self._midnight(d), start), min(self._midnight(d + timedelta(days=1)), end)
            mm = list(range(ds, min(de, until), MINUTE)) if ds < until else []
            st = [state(m) for m in mm]
            up = sum(1 for x in st if x != "down")
            good = sum(1 for x in st if x == "good")
            people = by_day.get(d.isoformat(), [])
            day = {"day": d.isoformat(), "minutes": len(mm), "up_minutes": up, "good_minutes": good,
                   "uptime": round(100 * good / len(mm), 3) if mm else None, "platform_up": round(100 * up / len(mm), 3) if mm else None,
                   "people": [p["username"] for p in people], "acted": [p["username"] for p in people if p["actions"]],
                   "requests": sum(p["requests"] for p in people), "actions": sum(p["actions"] for p in people),
                   "complete": de <= until, "future": ds >= until}
            day["used"] = bool(people)
            days.append(day)
            totals["minutes"] += len(mm)
            totals["up"] += up
            totals["good"] += good
            for m, x in zip(mm, st):
                if x != "good":
                    if cur and cur["end_ms"] == m and cur["kind"] == x:
                        cur["end_ms"] = m + MINUTE
                    else:
                        cur = {"kind": x, "start_ms": m, "end_ms": m + MINUTE}
                        outages.append(cur)
                else:
                    cur = None
            d += timedelta(days=1)
        # an outage: two minutes or more of the same kind (a single bad minute is counted in the uptime, not listed)
        outages = [{**o, "start": ms_to_iso(o["start_ms"]), "end": ms_to_iso(o["end_ms"]), "local": self._local(o["start_ms"]),
                    "minutes": (o["end_ms"] - o["start_ms"]) // MINUTE}
                   for o in outages if o["end_ms"] - o["start_ms"] >= 2 * MINUTE]
        measured = [x for x in days if not x["future"] and x["minutes"]]
        uptime = round(100 * totals["good"] / totals["minutes"], 3) if totals["minutes"] else None
        used_days = sum(1 for x in measured if x["used"])
        complete = until >= end
        target = float(s["target"])
        verdict = {
            "uptime": uptime, "platform_up": round(100 * totals["up"] / totals["minutes"], 3) if totals["minutes"] else None,
            "target": target, "uptime_ok": uptime is not None and uptime >= target,
            "days_measured": len(measured), "days_used": used_days, "days_total": len(days),
            "used_daily": bool(measured) and used_days == len(measured),
            "downtime_minutes": totals["minutes"] - totals["good"],
            "allowed_downtime_minutes": int(round((1 - target / 100) * int(s["days"]) * 1440)),
            "complete": complete,
        }
        verdict["passed"] = complete and verdict["uptime_ok"] and verdict["used_daily"]
        # on track: the downtime so far still fits the whole pilot's allowance (99.5 % of 30 days: 216 minutes), used every day
        verdict["on_track"] = verdict["downtime_minutes"] <= verdict["allowed_downtime_minutes"] and verdict["used_daily"]
        return {"settings": s, "started": True, "from": ms_to_iso(start), "to": ms_to_iso(end), "measured_until": ms_to_iso(until),
                "verdict": verdict, "days": days, "outages": outages[-200:]}

    async def window(self, f: int, t: int) -> dict:
        """Uptime and use over any period (a report section): good and up minutes, outages, people."""
        await self.flush()
        until = min(t, self.clock() - self.clock() % MINUTE)
        rows = {m: (tot, up, n) for m, tot, up, n in await self.store.run(self.store.minutes, f, until)} if until > f else {}
        share = float(self.settings["source_share"]) / 100
        mm = range(f - f % MINUTE, until, MINUTE)
        good = up = 0
        outages, cur = [], None
        for m in mm:
            r = rows.get(m)
            k = "down" if r is None else "no_data" if r[2] <= 0 else "sources" if r[0] and r[1] / r[0] < share else "good"
            up += k != "down"
            good += k == "good"
            if k == "good":
                cur = None
            elif cur and cur["kind"] == k and cur["end_ms"] == m:
                cur["end_ms"] = m + MINUTE
            else:
                cur = {"kind": k, "start_ms": m, "end_ms": m + MINUTE}
                outages.append(cur)
        n = len(mm)
        usage = await self.store.run(self.store.usage, self._day(f), self._day(t - 1))
        return {"minutes": n, "uptime": round(100 * good / n, 3) if n else None, "platform_up": round(100 * up / n, 3) if n else None,
                "downtime_minutes": n - good, "target": float(self.settings["target"]),
                "outages": [{"kind": o["kind"], "start": ms_to_iso(o["start_ms"]), "local": self._local(o["start_ms"]), "minutes": (o["end_ms"] - o["start_ms"]) // MINUTE}
                            for o in outages if o["end_ms"] - o["start_ms"] >= 2 * MINUTE][:50],
                "people": sorted({u["username"] for u in usage}), "days_used": len({u["day"] for u in usage}),
                "actions": sum(u["actions"] for u in usage)}

    # -------------------------------------------------------------- loop
    def start(self) -> None:
        self._task = asyncio.get_running_loop().create_task(self._loop())

    async def stop(self) -> None:
        if self._task:
            self._task.cancel()
            try:
                await self._task
            except asyncio.CancelledError:
                pass
        try:
            await self.flush()
        except Exception:                                              # pragma: no cover
            pass

    async def _loop(self) -> None:
        while True:
            try:
                await self.sample()
            except Exception as exc:                                   # pragma: no cover
                log.warning("pilot monitoring: %s", exc)
            t = self.clock()
            await asyncio.sleep((MINUTE - t % MINUTE) / 1000 + 0.05)     # at the start of each minute
