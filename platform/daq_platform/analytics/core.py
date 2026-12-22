"""Anomaly detection and forecasting on hourly history (roadmap step 6.1): the models.

Everything here works on hourly series (one value per hour, NaN where there is none) and is causal: the value
judged at hour t uses only hours before t. So the same code scores live data (the last hours) and a backtest (every
hour of a year, in order) with no peeking at the future. NumPy only; scikit-learn is imported by the machine-learning
candidates alone, and their absence just removes them from the choice.

Use cases and their models (each "stat" model explains itself in words; "ml" models are chosen only where the
backtest shows they do better, see runner.py):

  pattern   any numeric tag behaving unlike its own week
            stat: baseline = median of the same hour of the week over the previous `weeks` weeks; spread = the
                  deviation of those weeks around it (at least `floor`); z = (value - baseline) / spread.
                  out of pattern: |z| >= k.  stuck: the value has not moved for `flat_h` hours although it normally
                  moves every hour.  drift: the 24-hour average of z stays beyond `drift_z`.
            ml:   isolation forest on (z, change of z, 24-h mean of z, hours unchanged), trained per tag on the first
                  weeks, threshold from the training scores.
  water     leaks in villas: water running all night (the night's lowest hourly use >= `leak_lph`) on two nights in
            a row; network losses: station outflow - villa use - irrigation, against its own week (z >= `burst_z`
            for 2 hours or more).
  energy    day-ahead hourly demand of a meter: seasonal naive (same hour last week), stat (the hour-of-week
            profile of the last 4 weeks adjusted by temperature, one slope per hour of the day) or ml (gradient
            boosting on hour, weekday, temperature, last week and yesterday).
  limits    when a tank will run low, a bearing reach its limit or a bin be full: the recent trend projected to
            the limit, only when the value is outside its usual range (tanks), or on the part not explained by
            the weather (bearings).
"""
from __future__ import annotations

import math
from dataclasses import dataclass, field

import numpy as np

H = 3_600_000
WEEK = 168


# ---------------------------------------------------------------------------------------------- series helpers
def hourly_matrix(rows, tags: list[str], t0: int, t1: int, extremes: bool = False):
    """(times [n], values [len(tags), n]) from rollup_1h rows (tag, bucket, n, sum, min, max, ...); mean per hour, NaN
    if none. With extremes: (times, mean, min, max)."""
    times = np.arange(t0 - t0 % H, t1, H, dtype=np.int64)
    idx = {t: i for i, t in enumerate(tags)}
    m = np.full((len(tags), len(times)), np.nan)
    lo, hi = (np.full_like(m, np.nan), np.full_like(m, np.nan)) if extremes else (None, None)
    for r in rows:
        i = idx.get(r[0])
        j = (r[1] - times[0]) // H
        if i is not None and 0 <= j < len(times) and r[2]:
            m[i, j] = r[3] / r[2]
            if extremes and r[4] is not None and r[5] is not None:
                lo[i, j], hi[i, j] = r[4], r[5]
    return (times, m, lo, hi) if extremes else (times, m)


def local_hours(times: np.ndarray, tz) -> tuple[np.ndarray, np.ndarray]:
    """(hour of day 0..23, hour of week 0..167, Monday 00:00 = 0) in the site's time zone."""
    h, w, _ = local_clock(times, tz)
    return h, w


def local_clock(times: np.ndarray, tz) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    """(hour of day, hour of week, UTC offset in whole hours) in the site's time zone."""
    from datetime import datetime, timezone
    out_h = np.empty(len(times), dtype=np.int16)
    out_w = np.empty(len(times), dtype=np.int16)
    out_o = np.empty(len(times), dtype=np.int16)
    for k, t in enumerate(times):
        d = datetime.fromtimestamp(int(t) / 1000, tz or timezone.utc)
        out_h[k] = d.hour
        out_w[k] = d.weekday() * 24 + d.hour
        out_o[k] = int(d.utcoffset().total_seconds() // 3600)
    return out_h, out_w, out_o


def shifted(x: np.ndarray, lag: int, off: np.ndarray | None = None) -> np.ndarray:
    """x `lag` hours earlier; with the UTC offsets `off`, the same local hour `lag` hours earlier (across a change of
    daylight-saving time the plant still runs by the clock on the wall)."""
    out = np.full_like(x, np.nan, dtype=float)
    if off is None:
        if lag < len(x):
            out[lag:] = x[:len(x) - lag]
        return out
    i = np.arange(len(x))
    j = i - lag
    ok = j >= 0
    j2 = j.copy()
    j2[ok] = j[ok] + (off[i[ok]] - off[j[ok]])
    ok &= (j2 >= 0) & (j2 < len(x))
    out[i[ok]] = x[j2[ok]]
    return out


def ewm(x: np.ndarray, span: float) -> np.ndarray:
    a, out, s = 2 / (span + 1), np.empty_like(x, dtype=float), np.nan
    for i, v in enumerate(x):
        if not np.isnan(v):
            s = v if np.isnan(s) else a * v + (1 - a) * s
        out[i] = s
    return out


def flat_run(x: np.ndarray, eps: float) -> np.ndarray:
    """Hours the value has not changed (by more than eps), ending at each hour."""
    out = np.zeros(len(x), dtype=np.int32)
    for i in range(1, len(x)):
        if not np.isnan(x[i]) and not np.isnan(x[i - 1]) and abs(x[i] - x[i - 1]) <= eps:
            out[i] = out[i - 1] + 1
    return out


@dataclass
class Episode:
    """One anomaly or alert: a target over consecutive flagged hours (gaps up to `gap` hours bridged)."""
    use_case: str
    kind: str
    target: str
    start: int                     # ms
    end: int                       # ms (last flagged hour + 1 h)
    score: float
    why: str
    model: str
    extra: dict = field(default_factory=dict)

    def as_dict(self) -> dict:
        return {"use_case": self.use_case, "kind": self.kind, "target": self.target, "start_ms": int(self.start), "end_ms": int(self.end),
                "score": round(float(self.score), 2), "why": self.why, "model": self.model, **({"extra": self.extra} if self.extra else {})}


def episodes(flags: np.ndarray, times: np.ndarray, score: np.ndarray, make, gap: int = 6, min_h: int = 1) -> list[Episode]:
    out, i, n = [], 0, len(flags)
    while i < n:
        if not flags[i]:
            i += 1
            continue
        j, last = i, i
        while j < n and (flags[j] or j - last <= gap):
            if flags[j]:
                last = j
            j += 1
        if last - i + 1 >= min_h:
            seg = score[i:last + 1]
            peak = int(i + np.nanargmax(np.abs(seg))) if np.any(~np.isnan(seg)) else i
            out.append(make(int(times[i]), int(times[last]) + H, peak))
        i = last + 1
    return out


# ---------------------------------------------------------------------------------------------- pattern (stat)
PATTERN = {"weeks": 6, "k": 5.0, "flat_h": 8, "drift_z": 2.5, "drift_h": 24, "min_weeks": 3}     # tuned on the 6.1 backtest


def baseline(x: np.ndarray, weeks: int, period: int = WEEK, off: np.ndarray | None = None) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    """(baseline, spread, number of periods used) at each hour from the same (local) hour of the previous `weeks`
    periods (a week by default; period=24 gives the same hour of the previous days)."""
    stack = np.vstack([shifted(x, period * k, off) for k in range(1, weeks + 1)])
    with np.errstate(all="ignore"):
        import warnings
        with warnings.catch_warnings():
            warnings.simplefilter("ignore", RuntimeWarning)
            b = np.nanmedian(stack, axis=0)
            dev = np.abs(stack - b)
            mad = 1.4826 * np.nanmedian(dev, axis=0)
            mean_ad = 1.2533 * np.nanmean(dev, axis=0)
    n = np.sum(~np.isnan(stack), axis=0)
    return b, np.fmax(mad, mean_ad), n


def _z(x, b, spread, floor):
    sp = np.convolve(np.nan_to_num(spread, nan=0.0), np.ones(5) / 5, mode="same")     # a slot of identical weeks still varies
    scale = np.fmax(np.fmax(sp, spread), floor)
    with np.errstate(all="ignore"):
        return (x - b) / scale, scale


def rolling_beta(r: np.ndarray, rt: np.ndarray, w: int = 672) -> tuple[np.ndarray, np.ndarray]:
    """(slope, correlation) of r on rt over the previous `w` hours (causal), NaNs left out."""
    ok = ~np.isnan(r) & ~np.isnan(rt)
    a, b = np.where(ok, r, 0.0), np.where(ok, rt, 0.0)

    def roll(v):
        c = np.concatenate([[0.0], np.cumsum(v)])
        i = np.arange(len(v))
        lo = np.maximum(0, i - w)
        return c[i] - c[lo]                                          # sum over [i-w, i): the hours before i
    n, sa, sb, sab, sbb, saa = roll(ok.astype(float)), roll(a), roll(b), roll(a * b), roll(b * b), roll(a * a)
    with np.errstate(all="ignore"):
        cov = sab / n - sa / n * sb / n
        vb = sbb / n - (sb / n) ** 2
        va = saa / n - (sa / n) ** 2
        beta = np.where((n > 168) & (vb > 1e-9), cov / vb, 0.0)
        corr = np.where((n > 168) & (vb > 1e-9) & (va > 1e-12), cov / np.sqrt(vb * va), 0.0)
    return np.nan_to_num(beta), np.nan_to_num(corr)


def pattern_scores(x: np.ndarray, cfg: dict, off: np.ndarray | None = None, weather: np.ndarray | None = None) -> dict:
    """z-scores and the evidence for one tag (see the module's docstring). Two baselines: the same hour of the
    previous weeks, and the same hour of the previous 7 days (which follows the season and a new routine); an hour
    is only as unusual as it is against the closer of the two."""
    level = np.nanmedian(np.abs(x[~np.isnan(x)])) if np.any(~np.isnan(x)) else 1.0
    floor = max(1e-6, 0.002 * (level if level and not np.isnan(level) else 1.0))
    bw, sw, n = baseline(x, cfg["weeks"], off=off)
    bd, sd, nd = baseline(x, 7, 24, off=off)
    if weather is not None and cfg.get("weather_adjust"):
        # weather-normalised (off by default: it cost recall in the backtest): for a signal that moves with the outdoor temperature (|correlation| >= 0.5 over the last
        # 4 weeks, comparing each one's deviation from its own pattern), the part of its deviation the temperature's
        # deviation explains goes into the baseline: a hot afternoon's air-conditioning load is not a fault.
        for which in ("w", "d"):
            tb = baseline(weather, cfg["weeks"], off=off)[0] if which == "w" else baseline(weather, 7, 24, off=off)[0]
            rt = weather - tb
            base = bw if which == "w" else bd
            beta, corr = rolling_beta(x - base, rt)
            adj = np.where(np.abs(corr) >= 0.5, beta * np.nan_to_num(rt), 0.0)
            if which == "w":
                bw = bw + adj
            else:
                bd = bd + adj
    zw, scw = _z(x, bw, sw, floor)
    zd, scd = _z(x, bd, sd, floor)
    # the same hour of the last days, give or take an hour: a switch time that moves with the season (lights at
    # sunset, a timer) is not a fault
    for dh in ((-1, 1) if cfg.get("hour_tolerance") else ()):
        b2, s2, _ = baseline(shifted(x, dh, off) if dh > 0 else np.concatenate([x[1:], [np.nan]]), 7, 24, off=off)
        z2, sc2 = _z(x, b2, s2, floor)
        closer = np.abs(np.nan_to_num(z2, nan=np.inf)) < np.abs(np.nan_to_num(zd, nan=np.inf))
        zd, scd, bd = np.where(closer, z2, zd), np.where(closer, sc2, scd), np.where(closer, b2, bd)
    use_d = np.abs(np.nan_to_num(zd, nan=np.inf)) < np.abs(np.nan_to_num(zw, nan=np.inf))
    z = np.where(use_d, zd, zw)
    b = np.where(use_d, bd, bw)
    scale = np.where(use_d, scd, scw)
    z[(n < cfg["min_weeks"]) | (nd < 5)] = np.nan
    # a new routine (a winter timetable, a changed schedule) repeats: an hour like the same hour of the last two days
    # is not a fault, however unlike the weeks before it is
    rk = cfg.get("routine_k", 1.0)
    with np.errstate(all="ignore"):
        same = (np.abs(x - shifted(x, 24, off)) <= rk * scd) & (np.abs(x - shifted(x, 48, off)) <= rk * scd) & \
            (np.abs(shifted(zw, 24, off)) >= cfg["k"] / 2) & (np.abs(shifted(zw, 48, off)) >= cfg["k"] / 2)
    z = np.where(same, 0.0, z)
    # a value this tag often has at this time of day (within the spread, at the same hour +/- 1 on 5 % or more of the
    # last 28 days) is an operating state, not a fault: a pressure that drops whenever the inflow opens, a chiller's
    # return when it is staged off, the number of pumps running. Stuck and drift are still judged.
    seen = np.zeros(len(x))
    tol = np.fmax(scale, floor)
    for dd in range(1, 29):
        for dh in (-1, 0, 1):
            with np.errstate(all="ignore"):
                seen += np.abs(shifted(x, 24 * dd + dh, off) - x) <= tol
    common = seen / 84 >= cfg.get("common", 0.05)
    d = np.diff(x, prepend=np.nan)
    moving = ~np.isnan(d) & (np.abs(d) > floor * 0.01)
    flat = flat_run(x, floor * 0.01)
    # how often this tag normally moves from one hour to the next (over the past 4 weeks, causal)
    mv = np.convolve(moving.astype(float), np.ones(672), mode="full")[:len(x)] / np.maximum(1, np.minimum(np.arange(1, len(x) + 1), 672))
    mv = shifted(mv, 1)
    # on/off signals (a pump's current, a valve's flow): often at zero, often well above it. When they
    # run is an event, not a pattern; only a stuck reading counts. Judged on the 4 weeks before each hour.
    lo = np.nanmin(x) if np.any(~np.isnan(x)) else 0.0
    at_lo = (np.abs(x - lo) <= max(floor, 0.02 * (np.nanmax(x) - lo if np.any(~np.isnan(x)) else 0))).astype(float)
    share = shifted(np.convolve(at_lo, np.ones(672), mode="full")[:len(x)] / np.maximum(1, np.minimum(np.arange(1, len(x) + 1), 672)), 1)
    hi = np.nanmax(x) if np.any(~np.isnan(x)) else 0.0
    onoff = (np.nan_to_num(share) >= 0.15) & (np.nan_to_num(share) <= 0.9) & (abs(lo) <= 0.02 * abs(hi))     # off = zero
    # hour-to-hour: how far this hour moved from the last one, beyond what the pattern itself moves (a spike or a step
    # stands out against the signal's own hour-to-hour noise, which is far smaller than its day-to-day spread)
    step = np.full(len(x), np.nan)
    if cfg.get("steps", False):
        bb = np.where(use_d, bd, bw)
        r = (x - np.concatenate([[np.nan], x[:-1]])) - (bb - np.concatenate([[np.nan], bb[:-1]]))
        ar = np.abs(r)
        sc = np.full(len(x), np.nan)
        for t0 in range(0, len(x), 24):                      # the scale of the 4 weeks before each day (causal)
            w = ar[max(0, t0 - 672):t0]
            w = w[~np.isnan(w)]
            if len(w) >= 336:
                sc[t0:t0 + 24] = max(1.4826 * np.median(w), floor)
        step = r / sc
    return {"common": common, "onoff": onoff, "z": z, "step": step, "base": b, "scale": scale, "flat": flat, "moves": mv, "drift": ewm(np.nan_to_num(zw, nan=0.0), cfg["drift_h"]),
            "daily": use_d, "drift_d": ewm(np.nan_to_num(zd, nan=0.0), cfg["drift_h"])}


def pattern_stat(tag: str, times: np.ndarray, x: np.ndarray, cfg: dict | None = None, adjust: float = 1.0, unit: str | None = None,
                 off: np.ndarray | None = None, switched: np.ndarray | None = None, weather: np.ndarray | None = None,
                 lo: np.ndarray | None = None, hi: np.ndarray | None = None) -> list[Episode]:
    """switched: hours in which an on/off signal of the same equipment changed state (a pump started, a valve opened):
    a jump then is the plant changing state, not a fault. lo, hi: each hour's lowest and highest reading: a spike of
    minutes hardly moves the hour's mean but stands out in its extreme, judged against the same hour's extremes."""
    cfg = {**PATTERN, **(cfg or {})}
    s = pattern_scores(x, cfg, off, weather)
    z, k = s["z"], cfg["k"] * adjust
    out_f = (np.abs(np.nan_to_num(z)) >= k) & ~s["onoff"] & ~s["common"]
    # a sudden jump, far beyond the hour-to-hour noise, to a value already unusual for the hour
    step_f = (np.abs(np.nan_to_num(s["step"])) >= cfg.get("k_step", 8.0) * adjust) & \
        (np.abs(np.nan_to_num(z)) >= cfg.get("step_gate", 0.5) * k) & ~s["onoff"] & ~s["common"]
    if cfg.get("steps", False):
        out_f |= step_f
    peak = {}
    if cfg.get("extremes", True) and lo is not None and hi is not None:
        ke = cfg.get("k_extreme", cfg["k"]) * adjust
        for name, e in (("highest", hi), ("lowest", lo)):
            if np.sum(~np.isnan(e)) < 4 * WEEK:
                continue
            se = pattern_scores(e, cfg, off)
            ze = np.nan_to_num(se["z"])
            # the extreme in the direction it is extreme (a high hour's highest reading, a low hour's lowest)
            ze = np.where(ze > 0, ze, 0.0) if name == "highest" else np.where(ze < 0, ze, 0.0)
            f = (np.abs(ze) >= ke) & ~se["onoff"] & ~se["common"] & ~s["onoff"]
            peak[name] = (f, ze, se, e)
            out_f |= f
    if switched is not None:
        out_f &= ~switched
    stuck_f = (s["flat"] >= cfg["flat_h"]) & (np.nan_to_num(s["moves"]) >= 0.9)
    # drift: away from both the weeks before and the last days (a schedule change catches up with the daily baseline)
    drift_f = (np.abs(s["drift"]) >= cfg["drift_z"] * adjust) & (np.abs(s["drift_d"]) >= cfg["drift_z"] * adjust / 2) & \
        (np.sign(s["drift"]) == np.sign(s["drift_d"])) & ~np.isnan(s["drift"]) & ~s["onoff"] & ~s["common"]
    u = f" {unit}" if unit else ""

    def mk(kind, flags, score, gap, min_h):
        def make(a, b_, p):
            if kind == "stuck":
                why = f"stuck at {x[p]:.4g}{u} for {int(s['flat'][p])} h, although it normally changes every hour"
            elif kind == "drift":
                why = f"drifting: over the last day it ran {abs(s['drift'][p]):.1f} spreads {'above' if s['drift'][p] > 0 else 'below'} its usual week"
            else:
                ref = "the same hour of the last 7 days" if s["daily"][p] else f"the same hour of the last {cfg['weeks']} weeks"
                ext = [(nm, v) for nm, v in peak.items() if v[0][p] and abs(v[1][p]) > abs(np.nan_to_num(z[p]))]
                if step_f[p] and abs(np.nan_to_num(z[p])) < k:
                    why = (f"jumped to {x[p]:.4g}{u} within the hour ({s['step'][p]:+.0f} times its usual hour-to-hour change), "
                           f"where {ref} gives {s['base'][p]:.4g}{u} ± {s['scale'][p]:.3g}")
                elif ext:
                    nm, (_, ze, se, e) = max(ext, key=lambda kv: abs(kv[1][1][p]))
                    ref = "the same hour of the last 7 days" if se["daily"][p] else f"the same hour of the last {cfg['weeks']} weeks"
                    why = (f"its {nm} reading this hour was {e[p]:.4g}{u} where {ref} gives {se['base'][p]:.4g}{u} ± {se['scale'][p]:.3g} "
                           f"(z = {ze[p]:+.1f}): a short excursion the hour's average ({x[p]:.4g}{u}) hides")
                else:
                    why = (f"{x[p]:.4g}{u} where {ref} gives {s['base'][p]:.4g}{u} ± {s['scale'][p]:.3g} (z = {z[p]:+.1f}; "
                           f"unusual against both the weekly and the daily pattern)")
            return Episode("pattern", kind, tag, a, b_, float(abs(score[p])), why, "stat")
        return episodes(flags, times, score, make, gap, min_h)
    score = np.where(step_f & (np.abs(np.nan_to_num(z)) < k), np.sign(np.nan_to_num(z)) * k, np.nan_to_num(z))
    for f, ze, _, _ in peak.values():
        score = np.where(f & (np.abs(ze) > np.abs(score)), ze, score)
    eps = mk("out_of_pattern", out_f, score, 6, 1) + mk("stuck", stuck_f, s["flat"].astype(float), 2, 1) + \
        mk("drift", drift_f, s["drift"], 6, cfg["drift_h"] // 2)
    return merge(eps)


def state_changes(x: np.ndarray, numeric: bool, off: np.ndarray | None = None) -> np.ndarray:
    """Hours in which an on/off signal changed state (or the hour after: hourly values lag the moment), or is in the
    state it is seldom in at this time of day (on most of the last 28 days it was in the other one)."""
    if numeric:
        hi = np.nanmax(x) if np.any(~np.isnan(x)) else 0.0
        st = np.where(np.isnan(x), np.nan, (x > 0.1 * hi).astype(float))
    else:
        st = np.where(np.isnan(x), np.nan, np.round(x))
    ch = np.nan_to_num(np.abs(np.diff(st, prepend=np.nan))) > 0
    with np.errstate(all="ignore"):
        import warnings
        with warnings.catch_warnings():
            warnings.simplefilter("ignore", RuntimeWarning)
            usual = np.nanmean(np.vstack([shifted(st, 24 * dd, off) for dd in range(1, 29)]), axis=0)
    rare = ~np.isnan(usual) & ~np.isnan(st) & (np.abs(st - usual) > 0.75)
    return ch | np.concatenate([[False], ch[:-1]]) | rare


def siblings(tag: str, states: list[str]) -> list[str]:
    """On/off signals that belong with a tag: those of the same equipment (the tag without its last part), and for a
    tag of a whole area (site.area.signal: a station's power, its outflow), or of equipment without on/off signals of
    its own, every on/off signal of the area."""
    parts = tag.split(".")
    eq = ".".join(parts[:-1]) + "."
    area = ".".join(parts[:2]) + "."
    own = [t for t in states if t != tag and t.startswith(eq)]
    # equipment with no on/off signal of its own (a soil probe) follows its area's (the irrigation valves)
    return own if own and len(parts) > 3 else [t for t in states if t != tag and (t.startswith(eq) or t.startswith(area))]


def area_of(tag: str) -> str:
    parts = tag.split(".")
    return ".".join(parts[:2]) if len(parts) > 2 else tag


def group_by_area(eps: list[Episode], min_tags: int = 2, within_ms: int = 2 * H) -> list[Episode]:
    """Episodes starting within `within_ms` of each other on `min_tags` or more tags of one area (the second part of the
    tag id: clubhouse, irrigation, ps1 ...) are one event of that area (a changed timetable, a process upset, two
    meters of the same feeder), not so many faults: one area-wide episode lists its tags."""
    out, used = [], set()
    by_area: dict[str, list[int]] = {}
    for i, e in enumerate(eps):
        by_area.setdefault(area_of(e.target), []).append(i)
    for area, idx in by_area.items():
        idx.sort(key=lambda i: eps[i].start)
        k = 0
        while k < len(idx):
            j = k
            while j + 1 < len(idx) and eps[idx[j + 1]].start - eps[idx[k]].start <= within_ms:
                j += 1
            group = idx[k:j + 1]
            tags = sorted({eps[i].target for i in group})
            if len(tags) >= min_tags:
                es = [eps[i] for i in group]
                top = max(es, key=lambda e: e.score)
                out.append(Episode(top.use_case, "area_change", area, min(e.start for e in es), max(e.end for e in es), top.score,
                                   f"{len(tags)} signals of {area.split('.')[-1]} left their usual pattern together (a changed timetable or a "
                                   f"process upset rather than a sensor fault); strongest: {top.target.split('.', 1)[-1]}: {top.why}", top.model,
                                   {"members": tags}))
                used.update(group)
            k = j + 1
    return out + [e for i, e in enumerate(eps) if i not in used]


def merge(eps: list[Episode], gap_ms: int = 6 * H) -> list[Episode]:
    """Overlapping episodes of one target become one (the strongest kind gives the words)."""
    out: list[Episode] = []
    for e in sorted(eps, key=lambda e: (e.target, e.start)):
        if out and out[-1].target == e.target and e.start <= out[-1].end + gap_ms:
            o = out[-1]
            if e.score > o.score and e.kind != "drift":
                o.kind, o.why, o.score = e.kind, e.why, e.score
            o.end = max(o.end, e.end)
        else:
            out.append(e)
    return out


# ---------------------------------------------------------------------------------------------- pattern (ml)
def ml_available() -> bool:
    try:
        import sklearn  # noqa: F401
        return True
    except ImportError:
        return False


def pattern_ml(tag: str, times: np.ndarray, x: np.ndarray, cfg: dict | None = None, train_weeks: int = 6, adjust: float = 1.0,
               unit: str | None = None, off: np.ndarray | None = None, switched: np.ndarray | None = None,
               weather: np.ndarray | None = None) -> list[Episode]:
    from sklearn.ensemble import IsolationForest
    cfg = {**PATTERN, **(cfg or {})}
    s = pattern_scores(x, cfg, off, weather)
    z = np.nan_to_num(s["z"])
    feats = np.column_stack([z, np.abs(z), np.diff(z, prepend=0.0), s["drift"], np.minimum(s["flat"], 48) * np.nan_to_num(s["moves"])])
    ok = ~np.isnan(s["z"])
    start = np.argmax(ok) if ok.any() else len(x)
    train = np.arange(start, min(len(x), start + train_weeks * WEEK))
    if len(train) < WEEK:
        return []
    f = IsolationForest(n_estimators=100, contamination="auto", random_state=7).fit(feats[train])
    sc = -f.score_samples(feats)
    thr = np.quantile(sc[train], 0.999) * (1.0 + 0.15 * (adjust - 1))
    flags = ok & (sc > thr)
    flags[: train[-1] + 1] = False
    if switched is not None:
        flags &= ~switched
    u = f" {unit}" if unit else ""

    def make(a, b_, p):
        return Episode("pattern", "out_of_pattern", tag, a, b_, float(sc[p] / thr),
                       f"unusual combination of value {x[p]:.4g}{u}, change and trend for this hour of the week (isolation score {sc[p] / thr:.2f})", "ml")
    return merge(episodes(flags, times, sc, make, 6, 1))


# ---------------------------------------------------------------------------------------------- water
WATER = {"leak_lph": 12.0, "nights": 2, "night_from": 1, "night_to": 5, "burst_z": 5.0, "burst_h": 2}


def villa_flows(times: np.ndarray, registers: np.ndarray) -> np.ndarray:
    """l/h per hour from m3 registers (a falling register, a reset, gives NaN)."""
    d = np.diff(registers, axis=1, prepend=np.nan) * 1000.0
    d[d < 0] = np.nan
    return d


def leaks(villas: list[str], times: np.ndarray, hod: np.ndarray, lph: np.ndarray, cfg: dict | None = None, adjust: dict | None = None) -> list[Episode]:
    """A villa whose water ran all night on `nights` nights in a row."""
    cfg = {**WATER, **(cfg or {})}
    night = (hod >= cfg["night_from"]) & (hod < cfg["night_to"])
    # nights: consecutive night hours; the night's minimum
    out = []
    starts = [i for i in range(len(times)) if night[i] and (i == 0 or not night[i - 1])]
    for vi, villa in enumerate(villas):
        thr = cfg["leak_lph"] * (adjust or {}).get(villa, 1.0)
        mins = []
        for s0 in starts:
            seg = lph[vi, s0:s0 + (cfg["night_to"] - cfg["night_from"])]
            mins.append(np.nanmin(seg) if np.any(~np.isnan(seg)) else np.nan)
        mins = np.array(mins)
        wet = np.nan_to_num(mins) >= thr
        run = 0
        cur = None
        for k, w in enumerate(wet):
            run = run + 1 if w else 0
            if run >= cfg["nights"] and cur is None:
                first = starts[k - cfg["nights"] + 1]
                cur = Episode("water", "leak", villa, int(times[first]), int(times[starts[k]]) + 4 * H, float(mins[k] / thr),
                              f"water ran all night on {cfg['nights']} nights in a row: lowest use {mins[k]:.0f} l/h at night "
                              f"(a closed house uses close to 0; threshold {thr:.0f} l/h)", "stat",
                              {"found_ms": int(times[starts[k]]) + 4 * H, "lph": round(float(mins[k]), 1)})     # known at the end of that night
                out.append(cur)
            elif cur is not None and w:
                cur.end = int(times[starts[k]]) + 4 * H
                cur.score = max(cur.score, float(mins[k] / thr))
                cur.extra["lph"] = round(max(cur.extra["lph"], float(mins[k])), 1)
            elif cur is not None and not w:
                cur = None
    return out


def losses(times: np.ndarray, loss_m3h: np.ndarray, cfg: dict | None = None, adjust: float = 1.0, target: str = "network",
           off: np.ndarray | None = None) -> list[Episode]:
    """Network losses (outflow not accounted for by the meters) against their own week."""
    cfg = {**WATER, **(cfg or {})}
    b, spread, n = baseline(loss_m3h, 4, off=off)
    with np.errstate(all="ignore"):
        z = (loss_m3h - b) / np.fmax(spread, 0.5)
    z[n < 2] = np.nan
    flags = np.nan_to_num(z) >= cfg["burst_z"] * adjust

    def make(a, b_, p):
        return Episode("water", "network_loss", target, a, b_, float(z[p]),
                       f"{loss_m3h[p]:.0f} m3/h unaccounted for (outflow - villa meters - irrigation), the same hour usually {b[p]:.0f} m3/h "
                       f"(z = {z[p]:+.1f}): a burst or an unmetered draw", "stat")
    return episodes(flags, times, np.nan_to_num(z), make, 3, cfg["burst_h"])


# ---------------------------------------------------------------------------------------------- energy forecast
def forecast_naive(y: np.ndarray, origin: int, horizon: int = 24) -> np.ndarray:
    return np.array([y[origin + h - WEEK] if origin + h - WEEK >= 0 else np.nan for h in range(horizon)])


def forecast_stat(y: np.ndarray, temp: np.ndarray, how: np.ndarray, hod: np.ndarray, origin: int, horizon: int = 24, weeks: int = 4) -> np.ndarray:
    """Hour-of-week profile of the last `weeks` weeks, adjusted by temperature (one slope per hour of the day, fitted
    on the last 8 weeks). Tomorrow's temperature: the same hour yesterday (no weather service needed)."""
    lo = max(0, origin - weeks * WEEK)
    hist_y, hist_t, hist_w = y[lo:origin], temp[lo:origin], how[lo:origin]
    prof_y = np.full(WEEK, np.nan)
    prof_t = np.full(WEEK, np.nan)
    for w in range(WEEK):
        sel = hist_w == w
        if sel.any():
            prof_y[w] = np.nanmedian(hist_y[sel])
            prof_t[w] = np.nanmedian(hist_t[sel])
    lo2 = max(0, origin - 8 * WEEK)
    slopes = np.zeros(24)
    ry = y[lo2:origin] - prof_y[how[lo2:origin]]
    rt = temp[lo2:origin] - prof_t[how[lo2:origin]]
    for hh in range(24):
        sel = (hod[lo2:origin] == hh) & ~np.isnan(ry) & ~np.isnan(rt)
        if sel.sum() > 10 and np.var(rt[sel]) > 1e-6:
            slopes[hh] = float(np.dot(rt[sel], ry[sel]) / np.dot(rt[sel], rt[sel]))
    out = np.empty(horizon)
    for h in range(horizon):
        i = origin + h
        t_fc = temp[i - 24] if i - 24 >= 0 else np.nan
        base = prof_y[how[i]]
        out[h] = base + (slopes[hod[i]] * (t_fc - prof_t[how[i]]) if not np.isnan(t_fc) and not np.isnan(prof_t[how[i]]) else 0.0)
    return out


class GBForecaster:
    """Gradient boosting (scikit-learn) on hour, weekday, temperature (same hour yesterday), last week and yesterday;
    retrained every `every` days on all history up to the origin."""

    def __init__(self, every: int = 7):
        self.every, self.model, self.trained_at = every, None, None

    @staticmethod
    def feats(y, temp, how, hod, idx):
        return np.column_stack([hod[idx], how[idx] // 24, np.array([temp[i - 24] if i >= 24 else np.nan for i in idx]),
                                np.array([y[i - WEEK] if i >= WEEK else np.nan for i in idx]),
                                np.array([y[i - 24 - (i % 24)] if i >= 48 else np.nan for i in idx])])

    def forecast(self, y, temp, how, hod, origin, horizon=24) -> np.ndarray:
        # one thread: OpenMP threads competing with other work on the same cores (the platform, a second run) slow
        # the fit down by orders of magnitude, and one thread fits a year of hours in about a second
        from threadpoolctl import threadpool_limits
        with threadpool_limits(1):
            return self._forecast(y, temp, how, hod, origin, horizon)

    def _forecast(self, y, temp, how, hod, origin, horizon) -> np.ndarray:
        from sklearn.ensemble import HistGradientBoostingRegressor
        if self.model is None or origin - self.trained_at >= self.every * 24:
            idx = np.arange(WEEK + 48, origin)
            idx = idx[~np.isnan(y[idx])]
            if len(idx) < 2 * WEEK:
                return np.full(horizon, np.nan)
            self.model = HistGradientBoostingRegressor(max_iter=200, learning_rate=0.08, random_state=7).fit(self.feats(y, temp, how, hod, idx), y[idx])
            self.trained_at = origin
        idx = np.arange(origin, origin + horizon)
        return self.model.predict(self.feats(y, temp, how, hod, idx))


# ---------------------------------------------------------------------------------------------- limits
LIMITS = {"tank_low": 25.0, "tank_horizon_h": 12, "tank_trend_h": 6, "bearing_limit": 80.0, "bearing_horizon_d": 21, "bearing_trend_d": 14,
          "bin_full": 90.0}


def slope(y: np.ndarray) -> float:
    ok = ~np.isnan(y)
    if ok.sum() < 3:
        return np.nan
    t = np.arange(len(y))[ok]
    return float(np.polyfit(t, y[ok], 1)[0])


def tank_alerts(tag: str, times: np.ndarray, level: np.ndarray, cfg: dict | None = None) -> list[Episode]:
    """Falling towards the low limit while below its usual range (the 5th percentile of the previous 4 weeks)."""
    cfg = {**LIMITS, **(cfg or {})}
    n, w = len(level), cfg["tank_trend_h"]
    hours_to = np.full(n, np.nan)
    flags = np.zeros(n, dtype=bool)
    for i in range(max(w, 2 * WEEK), n):
        x = level[i]
        if np.isnan(x) or x <= cfg["tank_low"]:
            continue
        usual = np.nanpercentile(level[i - 4 * WEEK if i >= 4 * WEEK else 0:i], 5)
        if x >= usual:
            continue
        s = slope(level[i - w + 1:i + 1])
        if s < 0:
            hours_to[i] = (x - cfg["tank_low"]) / -s
            flags[i] = hours_to[i] <= cfg["tank_horizon_h"]

    def make(a, b_, p):
        return Episode("limits", "tank_low_soon", tag, a, b_, float(cfg["tank_horizon_h"] / max(hours_to[p], 0.5)),
                       f"level {level[p]:.0f} %, below its usual range and falling {abs(slope(level[p - w + 1:p + 1])):.1f} %/h: "
                       f"below {cfg['tank_low']:.0f} % in about {hours_to[p]:.0f} h", "stat",
                       {"hours_to_limit": round(float(hours_to[p]), 1)})
    return episodes(flags, times, np.nan_to_num(-hours_to, nan=-1e9), make, 12, 1)     # one draining is one warning, through the quiet night


def bearing_alerts(tag: str, times: np.ndarray, bearing: np.ndarray, outdoor: np.ndarray, running: np.ndarray, cfg: dict | None = None) -> list[Episode]:
    """The bearing's daily rise over the outdoor temperature (running hours only), its trend over `bearing_trend_d`
    days projected to the limit: an alert when it gets there within `bearing_horizon_d` days."""
    cfg = {**LIMITS, **(cfg or {})}
    n_days = len(times) // 24
    rise, peak_out = np.full(n_days, np.nan), np.full(n_days, np.nan)
    for d in range(n_days):
        sl = slice(d * 24, d * 24 + 24)
        on = np.nan_to_num(running[sl]) > 0.5
        if on.sum() >= 3:
            rise[d] = np.nanmax(bearing[sl][on] - outdoor[sl][on])
            peak_out[d] = np.nanmax(outdoor[sl])
    flags = np.zeros(len(times), dtype=bool)
    days_to = np.full(len(times), np.nan)
    td = cfg["bearing_trend_d"]
    for d in range(td + 7, n_days):
        r = rise[d - td:d]
        if np.sum(~np.isnan(r)) < td // 2:
            continue
        s = slope(r)
        if not s or np.isnan(s) or s < 0.05:
            continue
        hot = np.nanmax(outdoor[max(0, (d - 7) * 24):d * 24])                  # a hot day of last week
        now_peak = np.nanmedian(r[-3:]) + hot
        dt = (cfg["bearing_limit"] - now_peak) / s
        if 0 < dt <= cfg["bearing_horizon_d"]:
            flags[d * 24:(d + 1) * 24] = True
            days_to[d * 24:(d + 1) * 24] = dt

    def make(a, b_, p):
        return Episode("limits", "bearing_limit_soon", tag, a, b_, float(cfg["bearing_horizon_d"] / max(days_to[p], 0.5)),
                       f"the bearing runs {np.nanmedian(rise[max(0, p // 24 - 3):p // 24]):.1f} °C over the outdoor temperature, rising "
                       f"{slope(rise[max(0, p // 24 - td):p // 24]):.2f} °C a day: {cfg['bearing_limit']:.0f} °C on a hot day in about {days_to[p]:.0f} days",
                       "stat", {"days_to_limit": round(float(days_to[p]), 1)})
    return episodes(flags, times, np.nan_to_num(-days_to, nan=-1e9), make, 24, 1)


def bin_alerts(tag: str, times: np.ndarray, hod: np.ndarray, fill: np.ndarray, cfg: dict | None = None, collect_h: int = 7) -> list[Episode]:
    """The fill at the next collection, from the bin's usual filling for each hour of the day (median over the last
    7 days): an alert when it would pass the full level before the collection."""
    cfg = {**LIMITS, **(cfg or {})}
    n = len(times)
    inc = np.diff(fill, prepend=np.nan)
    inc[inc < 0] = np.nan                                                # the collection empties it
    flags = np.zeros(n, dtype=bool)
    at = np.full(n, np.nan)
    for i in range(7 * 24, n):
        x = fill[i]
        if np.isnan(x) or x >= cfg["bin_full"]:
            continue
        past = inc[i - 7 * 24:i]
        ph = hod[i - 7 * 24:i]
        prof = np.array([np.nanmedian(past[ph == hh]) if np.any((ph == hh) & ~np.isnan(past)) else 0.0 for hh in range(24)])
        to_collect = (collect_h - int(hod[i]) - 1) % 24
        acc, hit = x, None
        for k in range(1, to_collect + 1):
            acc += prof[(int(hod[i]) + k) % 24]
            if acc >= cfg["bin_full"]:
                hit = k
                break
        if hit:
            flags[i], at[i] = True, hit

    def make(a, b_, p):
        return Episode("limits", "bin_full_soon", tag, a, b_, 1.0, f"{fill[p]:.0f} % full; at its usual filling for these hours it is full in about "
                       f"{at[p]:.0f} h, before the next collection at {collect_h:02d}:00", "stat", {"hours_to_limit": round(float(at[p]), 1)})
    return episodes(flags, times, np.nan_to_num(-at, nan=-1e9), make, 2, 1)


def r(v, n=3):
    return None if v is None or (isinstance(v, float) and (math.isnan(v) or math.isinf(v))) else round(float(v), n)
