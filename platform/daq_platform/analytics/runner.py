"""Running the 6.1 models over a period, and scoring them against the truth (the backtest).

Site configuration (`analytics.settings` → "site"): which tags each use case looks at, as glob patterns on tag ids.

    {"pattern":  {"include": ["gc.*"], "exclude": ["gc.zone-*"]},              numeric tags; counters are left out
     "water":    {"villa_registers": "gc.zone-*.water-m3", "outflow": "gc.ps1.outflow", "subtract": ["gc.irrigation.main-meter.flow"]},
     "energy":   {"targets": ["gc.mv.intake.p-total"], "temperature": "gc.clubhouse.weather.outdoor-temp"},
     "limits":   {"tanks": ["gc.ps1.tank-*.level"],
                  "bearings": [{"tag": "gc.ps1.p1.bearing-temp", "running": "gc.ps1.p1.running"}], "outdoor": "gc.clubhouse.weather.outdoor-temp",
                  "bins": "gc.waste.bin-*.fill"}}

Scoring (event based, per use case):
- an alert is right when it overlaps a true event on the same target (from 1 h before it starts to 24 h after it
  ends); for "pattern", also when it falls in a window where a process fault (burst, supply cut, a wearing bearing)
  makes plant values abnormal: then it is right but not counted towards that fault's recall;
- an event is found when at least one alert is right about it;
- precision = right alerts / alerts, recall = found events / events.
For the limits use case the events are crossings (a tank below its low level, a bearing above its limit, a bin
over full); an alert is right when the crossing follows within its horizon (+3 h), and a crossing is found when an
alert came at least 1 h (bearings: a day) before it.
Forecasts are scored by the mean absolute percentage error of each day's energy (MAPE), and of the hourly values.
"""
from __future__ import annotations

import fnmatch
import time

import numpy as np

from . import core
from .core import H, Episode

COUNTER_UNITS = {"kwh", "mwh", "m3", "h", "kvarh", "wh"}
COUNTER_ENDS = ("energy", "energy-import", "energy-export", "run-hours", "-today", "pumped-total")


def is_counter(tag: str, unit: str | None) -> bool:
    """Registers that only count up (energy, volume, hours): their rate is watched elsewhere (power, flow)."""
    seg = tag.split(".")[-1]
    return (unit or "").lower() in COUNTER_UNITS or seg == "total" or seg.endswith(COUNTER_ENDS)


def match(tags: list[str], include, exclude=()) -> list[str]:
    inc = [include] if isinstance(include, str) else list(include or [])
    exc = [exclude] if isinstance(exclude, str) else list(exclude or [])
    return [t for t in tags if any(fnmatch.fnmatchcase(t, p) for p in inc) and not any(fnmatch.fnmatchcase(t, p) for p in exc)]


class Data:
    """Hourly history of the tags the use cases need, loaded once from the rollups."""

    def __init__(self, store, site: dict, t0: int, t1: int, tz):
        self.store, self.site, self.t0, self.t1, self.tz = store, site, t0, t1, tz
        info = store.list_tags(limit=100000)
        self.types = {i["tag_id"]: (i["data_type"], i["unit"]) for i in info}
        all_tags = sorted(self.types)
        p = site.get("pattern") or {}
        self.pattern = [t for t in match(all_tags, p.get("include", "*"), p.get("exclude", ()))
                        if self.types[t][0] in ("float", "int") and not is_counter(t, self.types[t][1])] if p else []
        # on/off signals that explain a jump in their equipment's other signals (pumps running, valves open)
        self.state_tags = [t for t in match(all_tags, p.get("include", "*"), ()) if self.types[t][0] in ("bool", "enum")] if p else []
        w = site.get("water") or {}
        self.villas = match(all_tags, w.get("villa_registers", ())) if w else []
        e = site.get("energy") or {}
        lim = site.get("limits") or {}
        self.tanks = match(all_tags, lim.get("tanks", ()))
        self.bins = match(all_tags, lim.get("bins", ()))
        self.bearings = [b for b in lim.get("bearings", []) if b.get("tag") in self.types]
        need = set(self.pattern) | set(self.state_tags) | set(self.villas) | set(self.tanks) | set(self.bins) | set(e.get("targets", []))
        need |= {x for x in (w.get("outflow"), e.get("temperature"), lim.get("outdoor")) if x}
        need |= set(w.get("subtract", [])) | {b["tag"] for b in self.bearings} | {b["running"] for b in self.bearings if b.get("running")}
        self.tags = sorted(t for t in need if t in self.types)
        rows = store.rollups("rollup_1h", self.tags, t0, t1)
        self.times, self.m, self.lo, self.hi = core.hourly_matrix(rows, self.tags, t0, t1, extremes=True)
        self.row = {t: i for i, t in enumerate(self.tags)}
        self.hod, self.how, self.off = core.local_clock(self.times, tz)

    def x(self, tag: str) -> np.ndarray:
        i = self.row.get(tag)
        return self.m[i] if i is not None else np.full(len(self.times), np.nan)

    def extremes(self, tag: str) -> tuple[np.ndarray | None, np.ndarray | None]:
        i = self.row.get(tag)
        return (self.lo[i], self.hi[i]) if i is not None and getattr(self, "lo", None) is not None else (None, None)


def run_pattern(d: Data, model: str = "stat", cfg: dict | None = None, adjust: dict | None = None) -> list[Episode]:
    out = []
    onoff = [t for t in d.pattern if is_onoff(d.x(t))]
    temp_tag = (d.site.get("pattern") or {}).get("weather") or (d.site.get("energy") or {}).get("temperature")
    weather = d.x(temp_tag) if temp_tag and temp_tag in d.row else None
    changes = {t: core.state_changes(d.x(t), t in onoff, d.off) for t in d.state_tags + onoff}
    for t in d.pattern:
        x = d.x(t)
        if np.sum(~np.isnan(x)) < 4 * core.WEEK or np.nanstd(x) == 0:
            continue
        sib = core.siblings(t, list(changes))
        switched = np.any(np.vstack([changes[s] for s in sib]), axis=0) if sib else None
        kw = dict(adjust=(adjust or {}).get(t, 1.0), unit=d.types[t][1], off=d.off, switched=switched, weather=weather if t != temp_tag else None)
        if model == "ml":
            out += core.pattern_ml(t, d.times, x, cfg, **kw)
        else:
            lo, hi = d.extremes(t)
            out += core.pattern_stat(t, d.times, x, cfg, lo=lo, hi=hi, **kw)
    return core.group_by_area(out)


def is_onoff(x: np.ndarray) -> bool:
    """Mostly zero or well above it: a pump's current, a valve's flow."""
    ok = x[~np.isnan(x)]
    if len(ok) < 48:
        return False
    hi = np.max(ok)
    return bool(hi > 0 and 0.15 <= np.mean(ok <= 0.02 * hi) <= 0.9)


def run_water(d: Data, model: str = "stat", cfg: dict | None = None, adjust: dict | None = None) -> list[Episode]:
    w = d.site.get("water") or {}
    out = []
    if d.villas:
        regs = np.vstack([d.x(v) for v in d.villas])
        lph = core.villa_flows(d.times, regs)
        names = [v.split(".")[-2] if v.count(".") >= 2 else v for v in d.villas]
        out += core.leaks(names, d.times, d.hod, lph, cfg, {n: (adjust or {}).get(n, 1.0) for n in names})
        if w.get("outflow") and w["outflow"] in d.row:
            loss = d.x(w["outflow"]) - np.nansum(lph, axis=0) / 1000.0
            for s in w.get("subtract", []):
                loss = loss - np.nan_to_num(d.x(s))
            out += core.losses(d.times, loss, cfg, (adjust or {}).get("network", 1.0), off=d.off)
    return out


def run_limits(d: Data, cfg: dict | None = None) -> list[Episode]:
    lim = d.site.get("limits") or {}
    out = []
    for t in d.tanks:
        out += core.tank_alerts(t, d.times, d.x(t), cfg)
    outdoor = d.x(lim["outdoor"]) if lim.get("outdoor") else np.zeros(len(d.times))
    for b in d.bearings:
        out += core.bearing_alerts(b["tag"], d.times, d.x(b["tag"]), outdoor, d.x(b["running"]) if b.get("running") else np.ones(len(d.times)), cfg)
    for t in d.bins:
        out += core.bin_alerts(t, d.times, d.hod, d.x(t), cfg)
    return out


def energy_forecasts(d: Data, model: str, origins: list[int], horizon: int = 24) -> dict[str, list[tuple[int, np.ndarray]]]:
    """{target: [(origin index, forecast)]} for day-ahead forecasts made at each origin (an index at local midnight)."""
    e = d.site.get("energy") or {}
    temp = d.x(e.get("temperature")) if e.get("temperature") else np.zeros(len(d.times))
    out = {}
    for t in e.get("targets", []):
        y = d.x(t)
        gb = core.GBForecaster() if model == "ml" else None
        fc = []
        for o in origins:
            if o + horizon > len(y):
                continue
            if model == "naive":
                f = core.forecast_naive(y, o, horizon)
            elif model == "ml":
                f = gb.forecast(y, temp, d.how, d.hod, o, horizon)
            else:
                f = core.forecast_stat(y, temp, d.how, d.hod, o, horizon)
            fc.append((o, f))
        out[t] = fc
    return out


# ---------------------------------------------------------------------------------------------- scoring
def score(eps: list[Episode], labels: list[dict], use_case: str, explained: list[tuple] = (), before: int = H, after: int = 24 * H) -> dict:
    """explained: (from_ms, to_ms, tag prefixes) of process faults that make those tags abnormal."""
    eps = [e for e in eps if e.use_case == use_case]
    labs = [lb for lb in labels if lb["use_case"] == use_case]
    found = set()
    right, wrong = [], []
    for e in eps:
        on = set((e.extra or {}).get("members") or [e.target])
        hit = [i for i, lb in enumerate(labs) if lb["target"] in on and e.start < lb["end_ms"] + after and e.end > lb["start_ms"] - before]
        if hit:
            found.update(hit)
            right.append(e)
        elif any(e.start < w[1] and e.end > w[0] and (e.target + ".").startswith(tuple(w[2])) for w in explained):
            right.append(e)
        else:
            wrong.append(e)
    n_e, n_l = len(eps), len(labs)
    return {"alerts": n_e, "right": len(right), "wrong": len(wrong), "events": n_l, "found": len(found),
            "precision": round(len(right) / n_e, 4) if n_e else None, "recall": round(len(found) / n_l, 4) if n_l else None,
            "missed": [labs[i] for i in range(n_l) if i not in found], "false": [e.as_dict() for e in wrong][:2000]}


def crossings(d: Data) -> list[dict]:
    """The limit events in the data: a tank below its low level, a bearing above its limit (while running), a bin over full."""
    lim = d.site.get("limits") or {}
    cfg = {**core.LIMITS, **(lim.get("cfg") or {})}
    out = []

    def cross(tag, x, below, limit, ok=None, quiet_h=12):
        """quiet_h: a crossing within that many hours of the last one of the same target is the same event (a hot
        bearing dips below its limit every night until it is replaced)."""
        prev, last = None, None
        for i, v in enumerate(x):
            if np.isnan(v) or (ok is not None and not ok[i]):
                continue
            hit = bool(v < limit) if below else bool(v >= limit)
            if hit and prev is False and (last is None or d.times[i] - last > quiet_h * H):
                out.append({"use_case": "limits", "target": tag, "at_ms": int(d.times[i])})
            if hit:
                last = d.times[i]
            prev = hit
    for t in d.tanks:
        cross(t, d.x(t), True, cfg["tank_low"])
    for b in d.bearings:
        cross(b["tag"], d.x(b["tag"]), False, cfg["bearing_limit"], np.nan_to_num(d.x(b["running"])) > 0.5 if b.get("running") else None, quiet_h=7 * 24)
    for t in d.bins:
        cross(t, d.x(t), False, cfg["bin_full"])
    return out


def score_limits(eps: list[Episode], events: list[dict]) -> dict:
    eps = [e for e in eps if e.use_case == "limits"]
    horizon = {"tank_low_soon": 12 * H + 3 * H, "bearing_limit_soon": 24 * H * 24, "bin_full_soon": 24 * H}
    lead = {"tank_low_soon": H, "bearing_limit_soon": 24 * H, "bin_full_soon": H}
    right, found = [], set()
    for e in eps:
        hits = [i for i, c in enumerate(events) if c["target"] == e.target and e.start <= c["at_ms"] <= e.end + horizon[e.kind]]
        if hits:
            right.append(e)
        for i, c in enumerate(events):          # warned at least `lead` ahead, and the alert was still on (or just ended)
            if c["target"] == e.target and e.start <= c["at_ms"] - lead[e.kind] and c["at_ms"] <= e.end + horizon[e.kind]:
                found.add(i)
    by = {}
    for i, c in enumerate(events):
        k = "tank" if ".tank" in c["target"] else "bearing" if "bearing" in c["target"] else "bin"
        by.setdefault(k, [0, 0])
        by[k][0] += 1
        by[k][1] += i in found
    n_e, n_l = len(eps), len(events)
    return {"alerts": n_e, "right": len(right), "wrong": n_e - len(right), "events": n_l, "found": len(found),
            "precision": round(len(right) / n_e, 4) if n_e else None, "recall": round(len(found) / n_l, 4) if n_l else None,
            "by_kind": {k: {"events": v[0], "found": v[1]} for k, v in by.items()},
            "missed": [events[i] for i in range(n_l) if i not in found], "false": [e.as_dict() for e in eps if e not in right][:50]}


def score_forecasts(d: Data, fc: dict[str, list[tuple[int, np.ndarray]]]) -> dict:
    out = {}
    for t, items in fc.items():
        y = d.x(t)
        day_err, hour_err, peak_err = [], [], []
        for o, f in items:
            a = y[o:o + len(f)]
            ok = ~np.isnan(a) & ~np.isnan(f)
            if ok.sum() < 20 or np.nansum(a[ok]) == 0:
                continue
            day_err.append(abs(np.sum(f[ok]) - np.sum(a[ok])) / abs(np.sum(a[ok])))
            hour_err.append(float(np.mean(np.abs(f[ok] - a[ok]) / np.maximum(np.abs(a[ok]), 1e-9))))
            peak_err.append(abs(np.max(f[ok]) - np.max(a[ok])) / abs(np.max(a[ok])))
        out[t] = {"days": len(day_err), "mape_day": round(float(np.mean(day_err)), 4) if day_err else None,
                  "mape_hour": round(float(np.mean(hour_err)), 4) if hour_err else None,
                  "peak_error": round(float(np.mean(peak_err)), 4) if peak_err else None}
    return out


def f1(s: dict) -> float:
    p, r = s.get("precision") or 0.0, s.get("recall") or 0.0
    return 2 * p * r / (p + r) if p + r else 0.0


def backtest(d: Data, labels: list[dict], explained: list[tuple[int, int]], targets: dict, eval_from_ms: int, log=print) -> dict:
    """Every candidate of every use case over [eval_from, end): scores, and the model chosen for each use case
    (statistics unless a machine-learning candidate does clearly better: F1 + 0.02, or MAPE - 0.5 point)."""
    res = {"period": {"from_ms": int(eval_from_ms), "to_ms": int(d.times[-1]) + H, "hours": int(np.sum(d.times >= eval_from_ms))},
           "targets": targets, "use_cases": {}, "ml_available": core.ml_available()}
    labels = [lb for lb in labels if lb["end_ms"] > eval_from_ms]
    cut = lambda eps: [e for e in eps if e.end > eval_from_ms]                   # noqa: E731
    for uc, runner in (("pattern", run_pattern), ("water", run_water)):
        cands = {}
        for m in (["stat", "ml"] if core.ml_available() and uc == "pattern" else ["stat"]):
            t = time.perf_counter()
            eps = cut(runner(d, m))
            s = score(eps, labels, uc, explained if uc == "pattern" else ())
            s["seconds"] = round(time.perf_counter() - t, 1)
            s["episodes"] = [e.as_dict() for e in eps][:400]
            cands[m] = s
            log(f"  {uc:8} {m:5} precision {s['precision']}, recall {s['recall']} ({s['found']}/{s['events']} events, {s['alerts']} alerts, {s['seconds']} s)")
        chosen = "ml" if "ml" in cands and f1(cands["ml"]) >= f1(cands["stat"]) + 0.02 else "stat"
        res["use_cases"][uc] = {"candidates": cands, "chosen": chosen}
    eps = cut(run_limits(d))
    ev = [c for c in crossings(d) if c["at_ms"] >= eval_from_ms]
    s = score_limits(eps, ev)
    s["episodes"] = [e.as_dict() for e in eps][:400]
    log(f"  limits   stat  precision {s['precision']}, recall {s['recall']} ({s['found']}/{s['events']} crossings {s['by_kind']}, {s['alerts']} alerts)")
    res["use_cases"]["limits"] = {"candidates": {"stat": s}, "chosen": "stat"}
    origins = [i for i in range(len(d.times)) if d.hod[i] == 0 and d.times[i] >= eval_from_ms and i + 24 <= len(d.times)]
    cands = {}
    for m in (["naive", "stat", "ml"] if core.ml_available() else ["naive", "stat"]):
        t = time.perf_counter()
        sc = score_forecasts(d, energy_forecasts(d, m, origins))
        mean = np.mean([v["mape_day"] for v in sc.values() if v["mape_day"] is not None]) if sc else None
        cands[m] = {"targets": sc, "mape_day": round(float(mean), 4) if mean is not None else None, "seconds": round(time.perf_counter() - t, 1)}
        log(f"  energy   {m:5} day-ahead MAPE {cands[m]['mape_day']} {sc}")
    best_stat = min(("naive", "stat"), key=lambda m: cands[m]["mape_day"] if cands[m]["mape_day"] is not None else 9)
    chosen = "ml" if "ml" in cands and cands["ml"]["mape_day"] is not None and cands["ml"]["mape_day"] <= cands[best_stat]["mape_day"] - 0.005 else best_stat
    res["use_cases"]["energy"] = {"candidates": cands, "chosen": chosen}
    ok = {}
    for uc in ("pattern", "water", "limits"):
        c = res["use_cases"][uc]["candidates"][res["use_cases"][uc]["chosen"]]
        ok[uc] = (c["precision"] or 0) >= targets["precision"] and (c["recall"] or 0) >= targets["recall"]
    ok["energy"] = (res["use_cases"]["energy"]["candidates"][chosen]["mape_day"] or 1) <= targets["mape"]
    res["passed"], res["verdict"] = all(ok.values()), ok
    return res
