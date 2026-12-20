"""A packing line's twin for OEE (roadmap step 4.2): filler, capper, labeller and case packer as one line.

The line is simulated second by second as events:
- Two shifts: Morning 06:00-14:00 and Evening 14:00-22:00, Sunday to Thursday.
- A 30-minute break four hours into each shift. Cleaning takes the last 15 minutes of the evening shift.
- A changeover on most mornings.
- Breakdowns, mechanical or electrical, at random.
- Material shortages.
- Minor stops of 10-100 s (jams at the capper, a label splice).
- Slow cycles: speed changes every 10 minutes, between 82 % and 98 % of the 120 bottles a minute nameplate.
- Rejects: 0.4 % to 1.8 %.

It keeps the PLC's history: the running bit on every change, and the bottle and reject counters every minute and on
every change.

It also keeps a tally sheet, the way a shift supervisor fills one in by hand:
- every stop of two minutes or more, with its reason;
- the counters read at each handover.

`tally()` works out OEE from that sheet with its own arithmetic. It shares no code with the platform.
"""
from __future__ import annotations

import math
import random
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from zoneinfo import ZoneInfo

SITE = "pl"
TAGS = {"running": f"{SITE}.line1.running", "count": f"{SITE}.line1.bottles", "rejects": f"{SITE}.line1.rejects"}
IDEAL = 120.0                                   # bottles a minute at nameplate speed
SHIFTS = [("Morning", "الصباحية", 6, 14), ("Evening", "المسائية", 14, 22)]
WORKDAYS = [6, 0, 1, 2, 3]                      # Sunday to Thursday (Monday = 0)
PLANNED = {"break", "cleaning"}
TALLY_MIN_S = 120                               # the tally sheet lists stops of two minutes or more


@dataclass
class Stop:
    a: float                                    # epoch seconds
    b: float
    reason: str

    @property
    def seconds(self) -> float:
        return self.b - self.a


@dataclass
class Shift:
    day: date
    name: str
    a: float
    b: float
    stops: list[Stop] = field(default_factory=list)
    count_a: int = 0                            # the counters read at the start and at the end (the handover)
    count_b: int = 0
    rej_a: int = 0
    rej_b: int = 0


class PackingLine:
    def __init__(self, tz: str = "Africa/Cairo", seed: int = 42):
        self.tz = ZoneInfo(tz)
        self.rng = random.Random(seed)
        self.shifts: list[Shift] = []
        self.readings: list[dict] = []

    def line_doc(self) -> dict:
        return {"line_id": "line-1", "name": "Packing line 1", "name_ar": "خط التعبئة 1", "unit": "bottles", "asset_id": "pl-line1", "ideal_rate": IDEAL, "micro_stop_s": TALLY_MIN_S,
                "running_tag": TAGS["running"], "total_tag": TAGS["count"], "reject_tag": TAGS["rejects"],
                "shifts": [{"name": n, "name_ar": na, "from": f"{a:02d}:00", "to": f"{b:02d}:00", "days": WORKDAYS} for n, na, a, b in SHIFTS]}

    def assets(self) -> list[dict]:
        """The plant and its line's machines, with the line's running signal bound to the filler (for its run hours)."""
        return [{"asset_id": "pl", "kind": "site", "name": "Packing plant", "name_ar": "مصنع التعبئة"},
                {"asset_id": "pl-line1", "kind": "area", "name": "Packing line 1", "name_ar": "خط التعبئة 1", "parent_id": "pl"},
                {"asset_id": "pl-filler", "kind": "equipment", "name": "Filler", "name_ar": "ماكينة التعبئة", "parent_id": "pl-line1",
                 "tags": [{"role": "running", "tag_id": TAGS["running"]}]},
                {"asset_id": "pl-capper", "kind": "equipment", "name": "Capper", "name_ar": "ماكينة الغطاء", "parent_id": "pl-line1"},
                {"asset_id": "pl-labeller", "kind": "equipment", "name": "Labeller", "name_ar": "ماكينة الملصقات", "parent_id": "pl-line1"},
                {"asset_id": "pl-casepacker", "kind": "equipment", "name": "Case packer", "name_ar": "ماكينة التعبئة في الكراتين", "parent_id": "pl-line1"}]

    @staticmethod
    def plans() -> list[dict]:
        """The line's maintenance plans: weekly lubrication of each machine, the filler's service every 60 running hours,
        the case packer's monthly belt check."""
        machines = ["pl-filler", "pl-capper", "pl-labeller", "pl-casepacker"]
        return [
            {"plan_id": "pl-lube", "name": "Weekly lubrication", "name_ar": "التشحيم الأسبوعي", "applies_to": {"assets": machines},
             "task": {"title": "Weekly lubrication", "title_ar": "التشحيم الأسبوعي", "priority": "medium", "due_days": 2, "assignee": "maintenance"},
             "triggers": [{"kind": "calendar", "every_days": 7}]},
            {"plan_id": "pl-filler-service", "name": "Filler service", "name_ar": "صيانة ماكينة التعبئة", "applies_to": {"assets": ["pl-filler"]},
             "task": {"title": "Filler service: valves, seals, nozzles", "title_ar": "صيانة ماكينة التعبئة: الصمامات والجوانات والفوهات", "priority": "medium", "due_days": 2},
             "triggers": [{"kind": "run_hours", "role": "running", "every": 60}]},
            {"plan_id": "pl-belt", "name": "Case packer belts", "name_ar": "سيور ماكينة الكراتين", "applies_to": {"assets": ["pl-casepacker"]},
             "task": {"title": "Check and tension the case packer belts", "title_ar": "فحص وشد سيور ماكينة الكراتين", "priority": "low", "due_days": 3},
             "triggers": [{"kind": "calendar", "every_days": 30}]},
        ]

    def source(self) -> dict:
        """The line PLC as a source (its history is written here; the connector itself is not run)."""
        return {"source_id": "pl-line1-plc", "site": SITE, "type": "modbus", "name": "Packing line 1 PLC (Modbus TCP)", "enabled": False, "revision": 1,
                "points": [{"tag_id": TAGS["running"], "data_type": "bool", "name": "Line running"},
                           {"tag_id": TAGS["count"], "data_type": "float", "unit": "bottles", "name": "Bottles made (infeed counter)"},
                           {"tag_id": TAGS["rejects"], "data_type": "float", "unit": "bottles", "name": "Rejected bottles"}]}

    def _ts(self, d: date, h: int) -> float:
        return datetime(d.year, d.month, d.day, h, tzinfo=self.tz).timestamp()

    def _plan(self, d: date, name: str, a: float, b: float) -> list[Stop]:
        r = self.rng
        stops = [Stop(a + 4 * 3600, a + 4 * 3600 + 1800, "break")]
        if name == "Evening":
            stops.append(Stop(b - 900, b, "cleaning"))
        if name == "Morning" and r.random() < 0.8:
            t = a + r.uniform(0.5, 3.5) * 3600
            stops.append(Stop(t, t + r.uniform(20, 40) * 60, "changeover"))
        for reason, lam, lo, hi in (("breakdown-mechanical", 0.45, 8, 70), ("breakdown-electrical", 0.2, 8, 45), ("material", 0.3, 10, 25),
                                    ("quality", 0.1, 5, 20)):
            for _ in range(_poisson(r, lam)):
                t = r.uniform(a, b - 600)
                stops.append(Stop(t, t + r.uniform(lo, hi) * 60, reason))
        t = a
        while True:                             # minor stops, about every 15 minutes
            t += r.expovariate(1 / 900)
            if t >= b - 120:
                break
            stops.append(Stop(t, t + r.uniform(10, 100), "minor"))
        stops.sort(key=lambda s: s.a)
        out: list[Stop] = []
        for s in stops:                         # no overlaps: a stop that starts inside another is dropped
            s.a, s.b = round(s.a), round(min(s.b, b))
            if s.b <= s.a or (out and s.a <= out[-1].b):
                continue
            out.append(s)
        return out

    def simulate(self, first: date, days: int) -> "PackingLine":
        """Run the line over [first, first + days) and keep the PLC's history and the tally sheets."""
        r, cum, rej = self.rng, 0.0, 0.0
        rd = self.readings
        running = False

        def put(ts: float, tag: str, v):
            iso = datetime.fromtimestamp(ts, self.tz).isoformat(timespec="milliseconds")
            rd.append({"t": TAGS[tag], "v": v, "q": 192, "ts": iso, "rx": iso})

        def counters(ts: float):
            put(ts, "count", float(math.floor(cum)))
            put(ts, "rejects", float(math.floor(rej)))

        put(self._ts(first, 0) - 60, "running", False)
        counters(self._ts(first, 0) - 60)
        for k in range(days):
            d = first + timedelta(days=k)
            if d.weekday() not in WORKDAYS:
                continue
            for name, _na, h1, h2 in SHIFTS:
                a, b = self._ts(d, h1), self._ts(d, h2)
                sh = Shift(d, name, a, b, self._plan(d, name, a, b))
                sh.count_a, sh.rej_a = math.floor(cum), math.floor(rej)
                counters(a)
                events = sorted([(s.a, False) for s in sh.stops] + [(s.b, True) for s in sh.stops if s.b < b] + [(a, True)], key=lambda e: e[0])
                # a stop at the very start: the line does not start
                if sh.stops and sh.stops[0].a <= a:
                    events = [e for e in events if e != (a, True)]
                t, speed, ratio, next_change = a, 0.0, 0.0, a
                for ev_t, on in events + [(b, False)]:
                    while t < ev_t:              # run (or stand) until the next event, minute by minute
                        if t >= next_change:
                            speed, ratio, next_change = IDEAL * r.uniform(0.82, 0.98) / 60, r.uniform(0.004, 0.018), next_change + 600
                        step = min(ev_t, (math.floor(t / 60) + 1) * 60, next_change) - t
                        if running:
                            made = speed * step
                            cum += made
                            rej += made * ratio
                        t += step
                        if t % 60 == 0 and t < b:
                            counters(t)
                    if on != running and ev_t < b:
                        counters(ev_t)
                        put(ev_t, "running", on)
                        running = on
                counters(b)
                if running and name != "Morning":          # the evening shift hands over to the night: the line stops
                    put(b, "running", False)
                    running = False
                sh.count_b, sh.rej_b = math.floor(cum), math.floor(rej)
                self.shifts.append(sh)
        return self

    def tally(self) -> dict:
        """OEE from the tally sheets, by hand: planned time = the shift less planned stops; downtime = the other stops on the
        sheet (two minutes or more); performance = bottles at nameplate time over run time; quality = good over made."""
        cycle = 60.0 / IDEAL
        rows = []
        for sh in self.shifts:
            listed = [s for s in sh.stops if s.seconds >= TALLY_MIN_S]
            planned = (sh.b - sh.a) - sum(s.seconds for s in listed if s.reason in PLANNED)
            down = sum(s.seconds for s in listed if s.reason not in PLANNED)
            total, rejects = sh.count_b - sh.count_a, sh.rej_b - sh.rej_a
            good = total - rejects
            run = planned - down
            a, p, q = run / planned, cycle * total / run, good / total
            rows.append({"date": str(sh.day), "shift": sh.name, "planned_s": planned, "downtime_s": down, "total": total, "good": good, "reject": rejects,
                         "availability": a, "performance": p, "quality": q, "oee": a * p * q, "stops": len(listed)})
        tp = sum(x["planned_s"] for x in rows)
        td = sum(x["downtime_s"] for x in rows)
        tt, tg = sum(x["total"] for x in rows), sum(x["good"] for x in rows)
        a, p, q = (tp - td) / tp, cycle * tt / (tp - td), tg / tt
        return {"shifts": rows, "total": {"planned_s": tp, "downtime_s": td, "total": tt, "good": tg, "availability": a, "performance": p, "quality": q, "oee": a * p * q}}

    def sheet(self) -> list[dict]:
        """The stops the supervisor wrote down, to be coded on the platform: (start, reason)."""
        return [{"start_ms": int(s.a * 1000), "end_ms": int(s.b * 1000), "code": s.reason, "minutes": round(s.seconds / 60, 1)}
                for sh in self.shifts for s in sh.stops if s.seconds >= TALLY_MIN_S]


def _poisson(r: random.Random, lam: float) -> int:
    k, p, L = 0, 1.0, math.exp(-lam)
    while True:
        p *= r.random()
        if p < L:
            return k
        k += 1
