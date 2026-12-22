"""The fault plan of the 6.1 backtest: what goes wrong in the compound over the backtest's months, written down
before the models see any of it, so their alerts can be scored (precision, recall) against the truth.

Sensor faults (use case "pattern"), applied to what the sensor reports, not to the plant. Each is sized against the
tag's own variability (its spread around the same hour of the day over 3 weeks of the model before the backtest), as
detectors are benchmarked: a fault smaller than the signal's normal swing is noise, not something to alarm on.
  stuck   the reading freezes for 1-3 days            spike  1-3 hours off by 8 spreads
  shift   offset by 5 spreads for 1-3 days            drift  creeps away, up to 8 spreads over 5-10 days
Process faults, through the twin's incidents:
  villa_leak  one villa at a time, 3-8 days (12 l/min)     burst       the network, 6-30 h (60 m3/h)
  supply_cut  the bulk supply stops and is not restored in time: back 3 h after the tanks fall below 22 % (96 h at most)
  bearing wear  pump 2 from week 8 and pump 3 from week 17, until the bearing passes 80 °C and is replaced 3 days later
Known from the start (also the truth): the community's hidden leaks (villas with leak_lpm > 0).
Crossings (a tank below 25 %, a bearing above 80 °C, a bin above 90 %) are read from the data written, not planned.

The first 6 weeks are fault-free: the models' warm-up.
"""
from __future__ import annotations

import random

import community as C

DAY = 86400.0
SENSOR_TAGS = ["ps1.header-pressure", "ps1.chlorine", "ps1.turbidity", "water.inlet.pressure", "ss1.t1.oil-temp", "ss1.t1.winding-temp",
               "ss2.t2.oil-temp", "ss2.t2.winding-temp", "ss1.t1-meter.voltage-l1-l2", "ss2.t2-meter.voltage-l1-l2", "ss1.t1-meter.p-total",
               "ss2.t2-meter.p-total", "clubhouse.meter.p-total", "school.meter.p-total", "mosque.meter.p-total", "clubhouse.pool.water-temp",
               "clubhouse.chiller-1.chws-temp", "clubhouse.chiller-2.chwr-temp", "clubhouse.ahu-1.supply-air-temp", "clubhouse.ahu-3.return-air-temp",
               "mosque.hall-temp", "school.hall-temp", "irrigation.soil-03.temp", "irrigation.soil-07.temp", "irrigation.soil-11.temp",
               "sl1.wet-well-level", "ps1.station-power", "ss1.t1-meter.current-l1", "ss2.t2-meter.current-l1", "mv.intake.q-total"]
KINDS = ["stuck", "spike", "shift", "drift"]


def spreads(start: float, days: int = 21) -> dict:
    """Each sensor tag's normal spread: the median absolute deviation (x 1.4826) around its median for the same hour of
    the day, over `days` days of the model run just before `start` (hourly)."""
    import statistics
    from model import Model
    import twin as T
    m = Model(now=start - days * DAY)
    pts = {p.tag: p for s in T.Twin.points_only(model=m).systems.values() for p in s.points if p.tag in SENSOR_TAGS}
    vals: dict = {t: {} for t in pts}
    t = m.t
    while t < start:
        t += 3600
        v = m.step(t, max_dt=3600)
        hour = int((t // 3600) % 24)
        for tag, p in pts.items():
            try:
                vals[tag].setdefault(hour, []).append(float(p.get(v)))
            except (TypeError, ValueError):
                pass
    out = {}
    for tag, by_h in vals.items():
        dev = [abs(x - statistics.median(xs)) for xs in by_h.values() for x in xs]
        mad = 1.4826 * statistics.median(dev) if dev else 0.0
        level = statistics.median([abs(x) for xs in by_h.values() for x in xs] or [1.0])
        out[tag] = max(mad, 0.005 * level, 1e-3)
    return out


class FaultPlan:
    def __init__(self, start: float, until: float, seed: int = 61, community=None, scales: dict | None = None):
        """scales: {tag (without the site): its spread}, see spreads()."""
        self.scales = scales or {}
        self.rng = random.Random(seed)
        self.start, self.until = start, until
        self.c = community or C.build()
        self.sensor: list[dict] = []
        self.process: list[dict] = []
        self.frozen: dict[str, float] = {}
        warm = start + 42 * DAY
        span = until - warm - 2 * DAY
        rng = self.rng
        # sensor faults: about 1.5 a week, spread evenly, each on a tag not busy with another fault
        n = max(8, int(span / DAY / 7 * 1.5))
        for k in range(n):
            t0 = warm + span * (k + rng.uniform(0.1, 0.9)) / n
            kind = KINDS[k % 4]
            dur = {"stuck": rng.uniform(1, 3) * DAY, "spike": rng.choice([1, 2, 3]) * 3600.0, "shift": rng.uniform(1, 3) * DAY,
                   "drift": rng.uniform(5, 10) * DAY}[kind]
            tag = rng.choice([t for t in SENSOR_TAGS if not any(f["tag"] == t and f["start"] < t0 + dur + DAY and f["end"] > t0 - DAY for f in self.sensor)])
            self.sensor.append({"use_case": "pattern", "kind": kind, "tag": f"{C.SITE}.{tag}", "_tag": tag, "start": t0, "end": t0 + dur,
                                "sign": rng.choice([-1, 1]), "size": {"stuck": 0, "spike": 8.0, "shift": 5.0, "drift": 8.0}[kind]})
        # leaks: one villa at a time
        t = warm + 2 * DAY
        villas = [v.id for v in self.c.villas if v.occupied and not v.leak_lpm]
        for v in rng.sample(villas, 40):
            if t > until - 6 * DAY:
                break
            dur = rng.uniform(3, 8) * DAY
            self.process.append({"use_case": "water", "kind": "leak", "incident": "villa_leak", "args": {"villa": v}, "target": v,
                                 "start": t, "end": t + dur})
            t += dur + rng.uniform(4, 9) * DAY
        # bursts and supply cuts, spread out
        for k in range(6):
            t0 = warm + span * (k + rng.uniform(0.2, 0.8)) / 6
            self.process.append({"use_case": "water", "kind": "network_loss", "incident": "burst", "args": {}, "target": "network",
                                 "start": t0, "end": t0 + rng.uniform(6, 30) * 3600})
        for k in range(4):
            t0 = warm + span * (k + rng.uniform(0.3, 0.7)) / 4 + 3 * DAY
            self.process.append({"use_case": "limits", "kind": "supply_cut", "incident": "supply_cut", "args": {}, "target": "tanks",
                                 "start": t0, "end": t0 + 96 * 3600, "until_low": True})
        # bearing wear (Model.wear: {pump index: (since, mm/s a day)}), replaced 3 days after it passes 80 °C
        self.wear = [{"pump": 1, "start": start + 56 * DAY, "rate": 0.35}, {"pump": 2, "start": start + 119 * DAY, "rate": 0.3}]
        self.wear = [w for w in self.wear if w["start"] < until - 20 * DAY]
        self.replaced: dict[int, float] = {}
        self.hidden = [{"use_case": "water", "kind": "leak", "target": v.id, "start": start, "end": until, "known": True, "rate_lph": v.leak_lpm * 60}
                       for v in self.c.villas if v.leak_lpm > 0]

    # ------------------------------------------------------------------ hooks for backfill()
    def before_step(self, t: float, model) -> None:
        for p in self.process:
            if p.get("until_low") and p["start"] <= t < p["end"] and min(model.tank) < 0.22:
                p["end"], p["until_low"] = t + 3 * 3600, False
            on = p["start"] <= t < p["end"]
            if on and p["incident"] not in model.incidents:
                model.incident(p["incident"], **p["args"])
            elif not on and p["incident"] in model.incidents and not any(q["incident"] == p["incident"] and q["start"] <= t < q["end"] for q in self.process):
                model.clear(p["incident"])
        for w in self.wear:
            if w["start"] <= t and w["pump"] not in self.replaced:
                model.wear[w["pump"]] = (w["start"], w["rate"])
            elif w["pump"] in self.replaced and t >= self.replaced[w["pump"]]:
                model.wear.pop(w["pump"], None)
        if t >= self.until:
            model.clear()

    def bearing_seen(self, t: float, pump: int, value: float) -> None:
        """The written bearing temperature: past 80 °C, the bearing is replaced 3 days later."""
        if value >= 80 and pump not in self.replaced and any(w["pump"] == pump for w in self.wear):
            self.replaced[pump] = t + 3 * DAY

    def alter(self, t: float, tag: str, value):
        if tag.startswith("ps1.p") and tag.endswith(".bearing-temp"):
            self.bearing_seen(t, int(tag[5]) - 1, value)
        for k, f in enumerate(self.sensor):
            if f["_tag"] != tag or not (f["start"] <= t < f["end"]) or not isinstance(value, (int, float)) or isinstance(value, bool):
                continue
            if f["kind"] == "stuck":
                return self.frozen.setdefault(k, value)
            scale = self.scales.get(tag) or 0.05 * abs(value) or 1.0
            if f["kind"] in ("spike", "shift"):
                return round(value + f["sign"] * f["size"] * scale, 4)
            frac = (t - f["start"]) / (f["end"] - f["start"])
            return round(value + f["sign"] * f["size"] * scale * frac, 4)
        return value

    # ------------------------------------------------------------------ the truth, for scoring
    def labels(self) -> list[dict]:
        ms = lambda s: int(s * 1000)                                    # noqa: E731
        out = [{"use_case": f["use_case"], "kind": f["kind"], "target": f["tag"], "start_ms": ms(f["start"]), "end_ms": ms(f["end"])} for f in self.sensor]
        out += [{"use_case": p["use_case"], "kind": p["kind"], "target": p["target"], "start_ms": ms(p["start"]), "end_ms": ms(p["end"]),
                 **({"rate_lph": 720.0} if p["incident"] == "villa_leak" else {})} for p in self.process]          # model.py: 12 l/min
        out += [{"use_case": "water", "kind": "leak", "target": h["target"], "start_ms": ms(h["start"]), "end_ms": ms(h["end"]), "known": True,
                 "rate_lph": h["rate_lph"]} for h in self.hidden]
        return out

    def windows(self) -> list[tuple[int, int, list[str]]]:
        """Process faults as (from, to, tag prefixes): the tags they make abnormal. An alert there is explained (right),
        not a false alarm, but it does not count towards a sensor fault's recall."""
        s = C.SITE
        w = [(int(p["start"] * 1000), int(p["end"] * 1000) + (36 if p["incident"] == "supply_cut" else 12) * 3600_000, [f"{s}.ps1.", f"{s}.water.", f"{s}.ss1.", f"{s}.mv."])
             for p in self.process if p["incident"] in ("burst", "supply_cut")]                 # the pumps hang on T1 (SS-1)
        w += [(int(x["start"] * 1000), int(self.replaced.get(x["pump"], self.until) * 1000) + 86400_000, [f"{s}.ps1.p{x['pump'] + 1}."]) for x in self.wear]
        return w
