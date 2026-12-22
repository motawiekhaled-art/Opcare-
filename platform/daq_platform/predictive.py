"""Predictive maintenance (roadmap step 6.2): a failure risk for every piece of equipment, from its condition and its
type's failure history, explained in words.

Health index. Each equipment type (template) has condition indicators on its roles (PROFILES):

  residual    a role against what it should be: a straight-line model of it on the type's drivers (load, power, the
              outdoor temperature, the hour of the day), fitted on a reference period of healthy running: from the
              start of history (and again from each repair) until the equipment has run `ref_hours` hours over at least
              7 days. The day's average residual in units of the reference days' spread (at least the sensor's
              accuracy, `min_spread`) is the indicator's z.
  level       a role's daily maximum while running against an absolute warning and limit (vibration, ISO 10816).
  events      how often a fault signal comes on: the hours with a fault in the last 7 days against the reference rate
              (z of a Poisson count).

Each indicator's severity is 0 below z = `z_warn` (3) and 1 at `z_limit` (10), on its 3-day average; and at least
0.6 when its 14-day trend reaches the limit within 21 days. The health index is 100 × (1 − the worst severity).

Failure risk in the next 30 days: 1 − exp(−λ · 30/365 · e^(k · severity)). λ is the type's failure rate from the
breakdown work orders on equipment of that template ((failures + 0.5) / (asset-years + 1)), so a type that fails
often is flagged earlier; k = 6. High risk ≥ 50 %, medium ≥ 20 %. While a breakdown work order on the asset is open,
it is under repair and not rated.

A high risk opens a work order request (state "requested") for the planner, with the risk and the reasons; the
planner approves it (it becomes an open work order for the technicians) or cancels it.

The same code runs day by day over a year of history in the backtest (backtest()) and on the last day live
(PredictiveService). Everything is causal: a day is rated from the hours and work orders before it.
"""
from __future__ import annotations

import asyncio
import math
from datetime import datetime, time as dtime, timedelta, timezone

import numpy as np

from .services import ApiError
from .store import ms_to_iso, now_ms

H, D = 3_600_000, 86_400_000
CFG = {"ref_days": 28, "ref_hours": 168, "ref_max_days": 180, "min_hours": 2, "events_days": 7, "carry_days": 3, "z_warn": 3.0, "z_limit": 10.0, "trend_days": 14, "trend_horizon_days": 21, "k": 6.0, "horizon_days": 30,
       "high": 0.5, "medium": 0.2, "prior_failures": 0.5, "prior_years": 1.0, "smooth_days": 3, "history_days": 365}

# per template: the condition indicators (roles are the template's roles; drivers are roles of the same asset;
# "outdoor": the site's outdoor temperature; "by_hour": an hour-of-day profile; "square": drivers squared too)
PROFILES = {
    "centrifugal-pump": {"label": "Pump: bearing", "running": "running", "indicators": [
        {"id": "vibration", "kind": "level", "role": "vibration", "warn": 4.5, "limit": 7.1, "label": "vibration (ISO 10816 class II)"},
        {"id": "bearing", "kind": "residual", "role": "bearing_temperature", "min_spread": 0.5, "drivers": ["power"], "outdoor": True, "label": "bearing temperature for the load"}]},
    "submersible-pump": {"label": "Sewage pump: impeller", "running": "running", "indicators": [
        {"id": "current", "kind": "residual", "role": "motor_current", "min_spread": 0.5, "label": "motor current"}]},
    "water-chiller": {"label": "Chiller: condenser", "running": "running", "indicators": [
        {"id": "power", "kind": "residual", "role": "power", "drivers": ["load"], "min_spread": 1.0, "outdoor": True, "label": "power for the load"},
        {"id": "chws", "kind": "residual", "role": "chw_supply_temperature", "min_spread": 0.15, "drivers": ["load"], "label": "chilled water supply temperature for the load"}]},
    "air-handling-unit": {"label": "AHU: fan and belt", "running": "fan_running", "indicators": [
        {"id": "co2", "kind": "residual", "role": "co2", "min_spread": 30, "by_hour": True, "label": "room CO₂ for the time of day"},
        {"id": "rat", "kind": "residual", "role": "return_air_temperature", "min_spread": 0.3, "by_hour": True, "label": "return air temperature for the time of day"},
        {"id": "sat", "kind": "residual", "role": "supply_air_temperature", "min_spread": 0.3, "by_hour": True, "label": "supply air temperature"}]},
    "power-transformer": {"label": "Transformer: cooling", "indicators": [
        {"id": "winding", "kind": "residual", "role": "winding_temperature", "min_spread": 1.0, "drivers": ["load"], "square": True, "outdoor": True,
         "label": "winding temperature for the load and the weather"},
        {"id": "oil", "kind": "residual", "role": "oil_temperature", "min_spread": 0.7, "drivers": ["load"], "square": True, "outdoor": True,
         "label": "oil temperature for the load and the weather"}]},
    "lift": {"label": "Lift: door operator", "indicators": [
        {"id": "faults", "kind": "events", "role": "fault", "label": "door and controller faults"}]},
    "vehicle-gate": {"label": "Barrier: motor", "indicators": [
        {"id": "cycle", "kind": "residual", "role": "barrier_cycle_time", "min_spread": 0.2, "label": "barrier cycle time"},
        {"id": "faults", "kind": "events", "role": "barrier_fault", "label": "barrier faults"}]},
}


# ---------------------------------------------------------------------------------------------- data
def local_days(t0: int, t1: int, tz) -> np.ndarray:
    """Local midnights (epoch ms) from the first at or after t0 up to t1."""
    tz = tz or timezone.utc
    d, out = datetime.fromtimestamp(t0 / 1000, tz).date(), []
    while True:
        ms = int(datetime.combine(d, dtime(0), tzinfo=tz).timestamp() * 1000)
        if ms > t1:
            break
        if ms >= t0:
            out.append(ms)
        d += timedelta(days=1)
    return np.array(out, dtype=np.int64)


class History:
    """Hourly means of every role of the rated assets, the outdoor temperature, and the breakdown work orders."""

    def __init__(self, store, t0: int, t1: int, outdoor_tag: str | None = None, assets: list[str] | None = None):
        self.t0, self.t1, self.tz = t0 - t0 % H, t1, store.tz
        all_assets = store.list_assets()
        self.assets = [a for a in all_assets if a.get("template") in PROFILES and (assets is None or a["asset_id"] in assets)]
        ids = [a["asset_id"] for a in self.assets]
        self.bind = {aid: {b["role"]: b["tag_id"] for b in lst} for aid, lst in store.asset_tags(ids).items()}
        tags = sorted({t for b in self.bind.values() for t in b.values()} | ({outdoor_tag} if outdoor_tag else set()))
        self.times = np.arange(self.t0, t1, H, dtype=np.int64)
        self.m = np.full((len(tags), len(self.times)), np.nan)
        self.row = {t: i for i, t in enumerate(tags)}
        for r in store.rollups("rollup_1h", tags, self.t0, t1):
            j = (r[1] - self.t0) // H
            if 0 <= j < len(self.times) and r[2]:
                self.m[self.row[r[0]], j] = r[3] / r[2]
        self.outdoor = self.x(outdoor_tag) if outdoor_tag else None
        have = np.where(np.any(~np.isnan(self.m), axis=0))[0]
        self.first = int(self.times[have[0]]) if len(have) else self.t0          # the first hour with any data
        self.hod = np.array([datetime.fromtimestamp(int(t) / 1000, self.tz or timezone.utc).hour for t in self.times], dtype=np.int16)
        self.days = local_days(self.t0, t1, self.tz)
        self.day_of = np.searchsorted(self.days, self.times, side="right") - 1        # hour -> index of its local day (-1 before)
        wos = store.work_orders(limit=100000)
        self.breakdowns: dict[str, list[tuple[int, int | None]]] = {}
        for w in wos:
            if w.get("maintenance") or w.get("prediction") or not w.get("asset_id") or w["state"] == "cancelled":
                continue
            self.breakdowns.setdefault(w["asset_id"], []).append((int(w["created_ms"]), int(w["closed_ms"]) if w.get("closed_ms") else None))
        for v in self.breakdowns.values():
            v.sort()

    def x(self, tag: str | None) -> np.ndarray:
        i = self.row.get(tag) if tag else None
        return self.m[i] if i is not None else np.full(len(self.times), np.nan)

    def role(self, aid: str, role: str) -> np.ndarray:
        return self.x(self.bind.get(aid, {}).get(role))


# ---------------------------------------------------------------------------------------------- indicators
def _daily(values: np.ndarray, mask: np.ndarray, day_of: np.ndarray, n_days: int, how: str = "mean") -> tuple[np.ndarray, np.ndarray]:
    """Per local day: the mean (or max, or sum) of the values where mask, and how many hours."""
    ok = mask & ~np.isnan(values) & (day_of >= 0)
    idx, v = day_of[ok], values[ok]
    n = np.bincount(idx, minlength=n_days)[:n_days].astype(float)
    if how == "max":
        out = np.full(n_days, -np.inf)
        np.maximum.at(out, idx, v)
        out[n == 0] = np.nan
        return out, n
    s = np.bincount(idx, weights=v, minlength=n_days)[:n_days]
    if how == "sum":
        return np.where(n > 0, s, np.nan), n
    with np.errstate(invalid="ignore", divide="ignore"):
        return np.where(n > 0, s / n, np.nan), n


def _ref_windows(days: np.ndarray, repairs: list[int], ref_days: int, first: int | None = None) -> np.ndarray:
    """For each day, the start of the reference period that rates it: the first day of history, or the end of the
    latest repair at least `ref_days` before (until then, the previous reference)."""
    starts = [int(days[0]) if first is None else max(int(days[0]), first)] + [r for r in repairs]
    ref = np.full(len(days), starts[0], dtype=np.int64)
    for r in starts[1:]:
        ref[days >= r + ref_days * D] = r
    return ref


def residual_z(h: History, aid: str, ind: dict, running: np.ndarray, cfg: dict, repairs: list[int],
               fleet: dict | None = None) -> tuple[np.ndarray, dict]:
    """Daily z of the role's residual against its reference model (NaN where it cannot be rated). Until the asset has
    a reference of its own, the reference of a sister unit (same template) rates it (fleet: (coef, mu, scale, end))."""
    y = h.role(aid, ind["role"])
    n_days = len(h.days)
    feats = [np.ones(len(h.times))]
    for dr in ind.get("drivers", []):
        x = h.role(aid, dr)
        feats.append(x)
        if ind.get("square"):
            feats.append(x * x)
    if ind.get("outdoor") and h.outdoor is not None:
        feats.append(h.outdoor)
    if ind.get("by_hour"):
        for k in range(1, 24):
            feats.append((h.hod == k).astype(float))
    X = np.column_stack(feats)
    usable = running & ~np.isnan(y) & ~np.isnan(X).any(axis=1)
    z = np.full(n_days, np.nan)
    info = {"model": None}
    if usable.sum() < 24:
        return z, info
    if fleet:
        coef, mu, scale, fend = fleet
        res = np.where(usable, y - X @ np.array(coef), np.nan)
        dres, n = _daily(res, usable, h.day_of, n_days)
        zz = (dres - mu) / scale * ind.get("direction", 1)
        zz[n < cfg["min_hours"]] = np.nan
        sel = h.days >= fend
        z[sel] = zz[sel]
        info = {"model": "sister unit's reference", "spread": round(scale, 4)}
    starts = [max(int(h.days[0]), h.first)] + list(repairs)          # from the first data, and from each repair
    refs = []
    for rs in starts:
        # the reference: from rs until `ref_hours` usable hours over 7 days or more (at most ref_max_days)
        after = usable & (h.times >= rs) & (h.times < rs + cfg["ref_max_days"] * D)
        idx = np.where(after)[0]
        if len(idx) < cfg["ref_hours"]:
            continue
        end = max(int(h.times[idx[int(cfg["ref_hours"]) - 1]]) + H, rs + 7 * D)
        in_ref = after & (h.times < end)
        # rated with this reference from its end on; a later repair's reference takes over once it is ready
        sel_days = np.where(h.days >= end)[0]
        A, b = X[in_ref], y[in_ref]
        coef = np.linalg.lstsq(A.T @ A + 1e-6 * np.eye(A.shape[1]), A.T @ b, rcond=None)[0]
        res = np.where(usable, y - X @ coef, np.nan)
        dres, n = _daily(res, usable, h.day_of, n_days)
        ref_day = (h.days >= rs) & (h.days < end) & (n >= 3)
        if ref_day.sum() < 7:
            continue
        mu = float(np.nanmean(dres[ref_day]))
        sd = float(np.nanstd(dres[ref_day]))
        scale = max(sd, float(ind.get("min_spread", 0)), 1e-6, 0.002 * abs(float(np.nanmean(y[in_ref]))))
        zz = (dres - mu) / scale * ind.get("direction", 1)
        zz[n < cfg["min_hours"]] = np.nan
        z[sel_days] = zz[sel_days]
        refs.append((coef.tolist(), mu, scale, end))
        info = {"model": [round(float(c), 4) for c in coef], "spread": round(scale, 4), "ref_from": ms_to_iso(int(rs)), "ref_to": ms_to_iso(int(end)),
                "refs": refs}
    return z, info


def level_z(h: History, aid: str, ind: dict, running: np.ndarray, cfg: dict) -> tuple[np.ndarray, dict]:
    """Daily maximum while running, mapped so that `warn` is z_warn and `limit` is z_limit."""
    y = h.role(aid, ind["role"])
    mx, n = _daily(y, running, h.day_of, len(h.days), "max")
    zw, zl = cfg["z_warn"], cfg["z_limit"]
    z = zw + (mx - ind["warn"]) / (ind["limit"] - ind["warn"]) * (zl - zw)
    z[n < 1] = np.nan
    return z, {"warn": ind["warn"], "limit": ind["limit"]}


def events_z(h: History, aid: str, ind: dict, cfg: dict, repairs: list[int]) -> tuple[np.ndarray, dict]:
    """The last `events_days` days' count of a fault coming on against the reference rate."""
    f = h.role(aid, ind["role"])
    # hours in which the fault came on at all (the hour's mean above 0): a fault that keeps coming back hour after hour
    # counts each hour, where counting only its rising edges would see one
    on = np.nan_to_num(f) > 0
    known = ~np.isnan(f)
    cnt, n = _daily(on.astype(float), known, h.day_of, len(h.days), "sum")
    cnt = np.nan_to_num(cnt)
    w = int(cfg["events_days"])
    k7 = np.convolve(cnt, np.ones(w), mode="full")[:len(cnt)]
    z = np.full(len(h.days), np.nan)
    ref_start = _ref_windows(h.days, repairs, cfg["ref_days"], h.first)
    for rs in np.unique(ref_start):
        ref_day = (h.days >= rs) & (h.days < rs + cfg["ref_days"] * D) & (n >= 12)
        if ref_day.sum() < 14:
            continue
        rate = max(float(cnt[ref_day].mean()), 0.05)
        lam = w * rate
        sel = ref_start == rs
        z[sel] = (k7[sel] - lam) / math.sqrt(lam + 1)
    z[:6] = np.nan
    return z, {"metric": "faults in the last 7 days"}


def severity(z: np.ndarray, cfg: dict) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    """(severity 0..1, smoothed z, days to the limit by the trend) per day, causal."""
    n = len(z)
    sm = np.full(n, np.nan)
    w = int(cfg["smooth_days"])
    for i in range(n):
        seg = z[max(0, i - w + 1):i + 1]
        if np.any(~np.isnan(seg)):
            sm[i] = np.nanmean(seg)
    zw, zl = cfg["z_warn"], cfg["z_limit"]
    sev = np.clip((sm - zw) / (zl - zw), 0, 1)
    days_to = np.full(n, np.nan)
    td = int(cfg["trend_days"])
    t = np.arange(td, dtype=float)
    for i in range(td - 1, n):
        seg = sm[i - td + 1:i + 1]
        ok = ~np.isnan(seg)
        if ok.sum() < td * 0.6 or np.isnan(sm[i]) or sm[i] < zw:
            continue
        slope = np.polyfit(t[ok], seg[ok], 1)[0]
        if slope > 0:
            days_to[i] = max(0.0, (zl - sm[i]) / slope)
    trending = ~np.isnan(days_to) & (days_to <= cfg["trend_horizon_days"])
    sev = np.where(trending, np.fmax(np.nan_to_num(sev), 0.6), sev)
    return sev, sm, days_to


def rate_asset(h: History, asset: dict, cfg: dict, fleet: dict | None = None) -> dict:
    """Every day's severity per indicator for one asset. fleet: {indicator id: the earliest reference of a sister unit}."""
    prof = PROFILES[asset["template"]]
    aid = asset["asset_id"]
    run_role = prof.get("running")
    running = (np.nan_to_num(h.role(aid, run_role)) >= 0.5) if run_role and run_role in h.bind.get(aid, {}) else np.ones(len(h.times), bool)
    repairs = [c for _, c in h.breakdowns.get(aid, []) if c]
    out = {}
    for ind in prof["indicators"]:
        if ind["role"] not in h.bind.get(aid, {}):
            continue
        if ind["kind"] == "residual":
            if any(dr not in h.bind.get(aid, {}) for dr in ind.get("drivers", [])):
                continue
            z, info = residual_z(h, aid, ind, running, cfg, repairs, (fleet or {}).get(ind["id"]))
        elif ind["kind"] == "level":
            z, info = level_z(h, aid, ind, running, cfg)
        else:
            z, info = events_z(h, aid, ind, cfg, repairs)
        sev, sm, days_to = severity(z, cfg)
        out[ind["id"]] = {"z": sm, "sev": sev, "days_to": days_to, "info": info, "ind": ind, "raw": z}
    if len(out) >= 2:
        # the indicators of one failure mode together (Stouffer): several signals a little off is stronger evidence
        # than any one of them
        zs = np.vstack([v["raw"] for v in out.values()])
        n = np.sum(~np.isnan(zs), axis=0)
        with np.errstate(invalid="ignore"):
            zc = np.where(n >= 2, np.nansum(zs, axis=0) / np.sqrt(np.maximum(n, 1)), np.nan)
        sev, sm, days_to = severity(zc, cfg)
        label = " and ".join(v["ind"]["label"].split(" for ")[0] for v in out.values())
        out["together"] = {"z": sm, "sev": sev, "days_to": days_to, "info": {"of": list(out)}, "raw": zc,
                           "ind": {"id": "together", "kind": "combined", "label": f"{label} together", "role": None}}
    return out


def failure_rate(h: History, template: str, day_ms: int, cfg: dict) -> float:
    """λ of a template at a day: its breakdowns before the day over its asset-years so far (with a prior)."""
    ids = [a["asset_id"] for a in h.assets if a["template"] == template]
    n = sum(1 for a in ids for (c, _) in h.breakdowns.get(a, []) if h.t0 <= c < day_ms)
    years = len(ids) * max(0.0, (day_ms - max(h.t0, h.first)) / (365 * D))
    return (n + cfg["prior_failures"]) / (years + cfg["prior_years"])


def risk_of(sev: float, lam: float, cfg: dict) -> float:
    return 1 - math.exp(-lam * cfg["horizon_days"] / 365 * math.exp(cfg["k"] * sev))


def band(r: float | None, cfg: dict) -> str:
    if r is None:
        return "unknown"
    return "high" if r >= cfg["high"] else "medium" if r >= cfg["medium"] else "low"


def in_repair(h: History, aid: str, day_ms: int) -> bool:
    return any(c <= day_ms and (cl is None or cl > day_ms) for c, cl in h.breakdowns.get(aid, []))


def why_text(ind: dict, z: float, days_to: float | None, unit: str | None) -> str:
    if ind["kind"] == "combined":
        s = f"{ind['label']}: {z:.1f} standard deviations above normal, taken together"
    elif ind["kind"] == "level":
        s = f"{ind['label']}: daily maximum at z {z:.1f} of the warning–limit band ({ind['warn']}–{ind['limit']}{' ' + unit if unit else ''})"
    elif ind["kind"] == "events":
        s = f"{ind['label']}: {z:.1f} standard deviations above their usual rate over the last 7 days"
    else:
        s = f"{ind['label']}: {z:.1f} times its usual daily spread above normal"
    if z >= CFG["z_limit"]:
        s += "; past the limit"
    elif days_to is not None and not math.isnan(days_to):
        n = max(1, round(days_to))
        s += f"; at this trend it reaches the limit in about {n} day{'s' if n != 1 else ''}"
    return s


def assess(h: History, cfg: dict | None = None) -> dict[str, dict]:
    """{asset_id: {"days": [...], "risk": [...], "band": [...], "sev": [...], "top": [...], "indicators": {...}}}"""
    cfg = {**CFG, **(cfg or {})}
    out = {}
    lam_cache: dict[tuple[str, int], float] = {}
    # first pass: each asset's own references; the earliest of each template and indicator rates its sister units
    # until they have their own (identical chillers, pumps, AHUs behave alike)
    own = {a["asset_id"]: rate_asset(h, a, cfg) for a in h.assets}
    fleet: dict[tuple[str, str], tuple] = {}
    for a in h.assets:
        for k, v in own[a["asset_id"]].items():
            ref = min(v["info"].get("refs") or [], key=lambda r: r[3], default=None) if v["ind"]["kind"] == "residual" else None
            if ref and ((a["template"], k) not in fleet or ref[3] < fleet[(a["template"], k)][3]):
                fleet[(a["template"], k)] = ref
    for a in h.assets:
        mine = {k: f for (t, k), f in fleet.items() if t == a["template"]}
        ind = rate_asset(h, a, cfg, mine) if mine else own[a["asset_id"]]
        n = len(h.days)
        risk, bands, worst, top = [None] * n, ["unknown"] * n, np.full(n, np.nan), [None] * n
        last = None                                       # (index, severity, indicator) of the last day with data
        for i, day in enumerate(h.days):
            day = int(day)
            if in_repair(h, a["asset_id"], day):
                bands[i], last = "repair", None
                continue
            cand = [(float(v["sev"][i]), k) for k, v in ind.items() if not np.isnan(v["sev"][i])]
            if cand:
                s, k = max(cand)
                last = (i, s, k)
            elif last and i - last[0] <= cfg["carry_days"]:
                s, k = last[1], last[2]                   # a day it stood idle (a duty/standby pump): yesterday's rating holds
            else:
                continue
            key = (a["template"], i)
            if key not in lam_cache:
                lam_cache[key] = failure_rate(h, a["template"], day, cfg)
            r = risk_of(s, lam_cache[key], cfg)
            risk[i], bands[i], worst[i], top[i] = r, band(r, cfg), s, k
        out[a["asset_id"]] = {"asset": a, "days": h.days, "risk": risk, "band": bands, "sev": worst, "top": top, "indicators": ind}
    return out


# ---------------------------------------------------------------------------------------------- backtest
def episodes(bands: list[str], days: np.ndarray, gap: int = 3) -> list[tuple[int, int]]:
    """High-risk episodes (index ranges), gaps of up to `gap` days merged."""
    out = []
    for i, b in enumerate(bands):
        if b != "high":
            continue
        if out and i - out[-1][1] <= gap + 1:
            out[-1] = (out[-1][0], i)
        else:
            out.append((i, i))
    return out


def backtest(store, t0: int, t1: int, targets: dict, cfg: dict | None = None, outdoor_tag: str | None = None, warmup_days: int = 35) -> dict:
    """Rate every asset every day over [t0, t1); each breakdown must have been flagged high at least `lead_days`
    before it (within 45 days before it); a high episode with no breakdown within 45 days of its start is false."""
    cfg = {**CFG, **(cfg or {})}
    outdoor_tag = outdoor_tag or (store.get_setting("predictive") or {}).get("outdoor_tag") or _guess_outdoor(store)
    h = History(store, t0, t1, outdoor_tag)
    res = assess(h, cfg)
    lead = targets["lead_days"]
    eval_from = t0 + warmup_days * D
    fails, falses, by_t = [], [], {}
    for aid, r in res.items():
        tpl = r["asset"]["template"]
        bt = by_t.setdefault(tpl, {"failures": 0, "flagged": 0, "leads": [], "false_flags": 0})
        eps = episodes(r["band"], h.days)
        bds = [c for c, _ in h.breakdowns.get(aid, []) if c >= eval_from]
        for c in bds:
            win = [(a, b) for a, b in eps if h.days[a] <= c - lead * D and h.days[b] >= c - 45 * D]
            first = min((int(h.days[a]) for a, _ in win), default=None)
            ok = first is not None
            ld = round((c - first) / D, 1) if ok else None
            wi = max((b for _, b in win), default=None)
            why = None
            if wi is not None:
                k = r["top"][min(wi, len(h.days) - 1)]
                if k:
                    v = r["indicators"][k]
                    why = v["ind"]["label"]
            wo_what = next((w for w in _wos(store, aid) if int(w["created_ms"]) == c), {})
            # observed: the equipment was rated (it ran, its signals came in) on a third of the days before the lead
            seen = [i for i, d in enumerate(h.days) if c - 28 * D <= d <= c - lead * D and r["band"][i] not in ("unknown", "repair")]
            fails.append({"asset": aid, "template": tpl, "at": ms_to_iso(c), "flagged": ok, "lead_days": ld, "why": why, "observed": len(seen) >= 7,
                          "what": wo_what.get("description") or wo_what.get("title")})
            bt["failures"] += 1
            bt["flagged"] += ok
            if ok:
                bt["leads"].append(ld)
        for a, b in eps:
            s = int(h.days[a])
            if s < eval_from:
                continue
            if not any(s <= c <= s + 45 * D for c, _ in h.breakdowns.get(aid, [])):
                k = r["top"][a]
                falses.append({"asset": aid, "from": ms_to_iso(s), "to": ms_to_iso(int(h.days[b])),
                               "why": r["indicators"][k]["ind"]["label"] if k else ""})
                bt["false_flags"] += 1
    n_days = (t1 - eval_from) / D
    quarters = max(1, round(n_days / 91.25))
    aq = len(res) * quarters
    per_aq: dict[tuple[str, int], int] = {}
    for f in falses:
        q = int((int(datetime.fromisoformat(f["from"].replace("Z", "+00:00")).timestamp() * 1000) - eval_from) // int(91.25 * D))
        per_aq[(f["asset"], q)] = per_aq.get((f["asset"], q), 0) + 1
    flagged = sum(f["flagged"] for f in fails)
    leads = [f["lead_days"] for f in fails if f["flagged"]]
    obs = [f for f in fails if f["observed"]]
    score = {"failures": len(fails), "flagged": flagged, "flagged_share": round(flagged / len(fails), 4) if fails else None,
             "observed": len(obs), "flagged_observed": sum(f["flagged"] for f in obs),
             "median_lead_days": round(float(np.median(leads)), 1) if leads else None, "false_flags": len(falses), "asset_quarters": aq,
             "false_per_asset_quarter": round(len(falses) / aq, 3), "worst_false_per_asset_quarter": max(per_aq.values(), default=0),
             "by_template": {t: {"failures": v["failures"], "flagged": v["flagged"], "false_flags": v["false_flags"],
                                 "median_lead_days": round(float(np.median(v["leads"])), 1) if v["leads"] else None} for t, v in by_t.items()},
             "failures_list": sorted(fails, key=lambda f: f["at"]), "false_list": falses}
    passed = (score["flagged_share"] or 0) >= targets["flagged"] and score["worst_false_per_asset_quarter"] <= targets["false_per_asset_quarter"]
    return {"period": {"from": ms_to_iso(int(eval_from)), "to": ms_to_iso(int(t1))}, "targets": targets, "cfg": cfg, "assets": len(res),
            "outdoor_tag": outdoor_tag, "score": score, "passed": passed}


def _wos(store, aid):
    return [w for w in store.work_orders(limit=100000) if w.get("asset_id") == aid]


def _guess_outdoor(store) -> str | None:
    for a in store.list_assets():
        if a.get("template") == "weather-station":
            b = {x["role"]: x["tag_id"] for x in store.asset_tags([a["asset_id"]]).get(a["asset_id"], [])}
            if b.get("outdoor_temperature") or b.get("temperature"):
                return b.get("outdoor_temperature") or b.get("temperature")
    return None


# ---------------------------------------------------------------------------------------------- live service
class PredictiveService:
    """Rates every piece of equipment once a day (and on request); a high risk opens a work order request."""

    def __init__(self, store, platform=None, clock=now_ms):
        self.store, self.platform, self.clock = store, platform, clock
        self.settings = {"enabled": True, "auto_request": True, "cfg": {}, "outdoor_tag": None, "interval_h": 24}
        self.ratings: dict[str, dict] = {}
        self.last_run: dict = {}
        self._task = None
        self._lock = asyncio.Lock()

    async def load(self) -> None:
        self.settings = {**self.settings, **(await self.store.run(self.store.get_setting, "predictive") or {})}
        doc = await self.store.run(self.store.get_setting, "predictive_ratings") or {}
        self.ratings, self.last_run = doc.get("ratings", {}), doc.get("last_run", {})

    def start(self) -> None:
        if not self._task:
            self._task = asyncio.create_task(self._loop())

    async def stop(self) -> None:
        if self._task:
            self._task.cancel()
            await asyncio.gather(self._task, return_exceptions=True)
            self._task = None

    async def _loop(self) -> None:
        await asyncio.sleep(60)
        while True:
            try:
                if self.settings.get("enabled"):
                    await self.run("schedule")
            except Exception as exc:                          # noqa: BLE001 - keep running
                print(f"predictive run failed: {exc!r}", flush=True)
            await asyncio.sleep(max(1.0, float(self.settings.get("interval_h", 24))) * 3600)

    async def save_settings(self, body: dict, user: str) -> dict:
        if not isinstance(body, dict):
            raise ApiError(400, "BAD_REQUEST", "body must be an object")
        s = dict(self.settings)
        for k in ("enabled", "auto_request"):
            if k in body:
                s[k] = bool(body[k])
        if "outdoor_tag" in body:
            s["outdoor_tag"] = str(body["outdoor_tag"] or "")[:200] or None
        if "interval_h" in body:
            v = body["interval_h"]
            if not isinstance(v, (int, float)) or not 1 <= v <= 168:
                raise ApiError(400, "BAD_REQUEST", "interval_h: 1 to 168")
            s["interval_h"] = v
        if "cfg" in body:
            c = body["cfg"]
            if not isinstance(c, dict) or any(k not in CFG or not isinstance(v, (int, float)) for k, v in c.items()):
                raise ApiError(400, "BAD_REQUEST", f"cfg: numbers for {', '.join(sorted(CFG))}")
            s["cfg"] = c
        self.settings = s
        await self.store.run(self.store.set_setting, "predictive", s, user)
        await self.store.run(self.store.audit, user, "predictive.settings", "predictive", ", ".join(sorted(body))[:200])
        return self.view_settings()

    def view_settings(self) -> dict:
        return {**self.settings, "defaults": CFG, "profiles": {k: {"label": v["label"], "indicators": [i["label"] for i in v["indicators"]]} for k, v in PROFILES.items()},
                "last_run": self.last_run}

    async def run(self, trigger: str = "manual") -> dict:
        if getattr(self.platform, "licensing", None):          # roadmap 7.2: an add-on of the licence
            self.platform.licensing.require("predictive")
        async with self._lock:
            now = self.clock()
            cfg = {**CFG, **self.settings.get("cfg", {})}
            t0 = now - int(cfg["history_days"]) * D
            outdoor = self.settings.get("outdoor_tag") or await self.store.run(_guess_outdoor, self.store)
            h = await self.store.run(lambda: History(self.store, t0, now, outdoor))
            res = await asyncio.to_thread(assess, h, cfg)
            ratings, requested = {}, []
            # the last complete local day (today's is still filling)
            last_i = len(h.days) - 1 if now - int(h.days[-1]) >= D else len(h.days) - 2
            for aid, r in res.items():
                i = last_i
                if i < 0:
                    continue
                a = r["asset"]
                inds = []
                for k, v in r["indicators"].items():
                    z = v["z"][i]
                    unit = next((b.get("unit") for b in (await self.store.run(self.store.asset_tags, [aid])).get(aid, []) if b["role"] == v["ind"]["role"]), None)
                    inds.append({"id": k, "label": v["ind"]["label"], "z": None if np.isnan(z) else round(float(z), 2),
                                 "severity": None if np.isnan(v["sev"][i]) else round(float(v["sev"][i]), 3),
                                 "days_to_limit": None if np.isnan(v["days_to"][i]) else round(float(v["days_to"][i]), 1),
                                 "why": None if np.isnan(z) else why_text(v["ind"], float(z), None if np.isnan(v["days_to"][i]) else float(v["days_to"][i]), unit),
                                 "trend": [None if np.isnan(x) else round(float(x), 2) for x in v["z"][max(0, i - 59):i + 1]]})
                inds.sort(key=lambda x: -(x["severity"] or 0))
                rk = r["risk"][i]
                lam = failure_rate(h, a["template"], int(h.days[i]), cfg)
                doc = {"asset_id": aid, "name": a.get("name"), "name_ar": a.get("name_ar"), "template": a["template"],
                       "profile": PROFILES[a["template"]]["label"], "band": r["band"][i],
                       "risk": None if rk is None else round(rk, 3),
                       "health": None if np.isnan(r["sev"][i]) else round(100 * (1 - float(r["sev"][i]))),
                       "failure_rate": round(lam, 3), "failures": len(h.breakdowns.get(aid, [])),
                       "risk_trend": [None if x is None else round(x, 3) for x in r["risk"][max(0, i - 59):i + 1]],
                       "days": [ms_to_iso(int(d))[:10] for d in h.days[max(0, i - 59):i + 1]], "indicators": inds,
                       "why": "; ".join(x["why"] for x in inds if (x["severity"] or 0) > 0)[:600] or None, "rated": ms_to_iso(now)}
                prev = self.ratings.get(aid, {})
                doc["request"] = prev.get("request")
                if doc["band"] == "high" and self.settings.get("auto_request", True) and self.platform and getattr(self.platform, "field", None):
                    wo = await self._request(doc)
                    if wo:
                        doc["request"] = wo
                        requested.append(wo)
                ratings[aid] = doc
            self.ratings = ratings
            self.last_run = {"at": ms_to_iso(now), "trigger": trigger, "assets": len(ratings), "high": sum(r["band"] == "high" for r in ratings.values()),
                             "medium": sum(r["band"] == "medium" for r in ratings.values()), "requested": requested}
            await self.store.run(self.store.set_setting, "predictive_ratings", {"ratings": ratings, "last_run": self.last_run}, "predictive")
            return self.last_run

    async def _request(self, doc: dict) -> int | None:
        """A work order request for the planner, unless the asset already has one waiting or a work order open."""
        wos = await self.store.run(lambda: self.store.work_orders(limit=2000))
        if any(w.get("asset_id") == doc["asset_id"] and w["state"] in ("requested", "open", "in_progress") for w in wos):
            return None
        r = min(99, round(100 * doc["risk"]))            # a model never says certain
        text = f"Predicted failure risk {r} % in 30 days ({doc['profile']}). {doc['why'] or ''}".strip()
        wo = await self.platform.field.create({"title": f"Check {doc['name']}: failure risk {r} %"[:160], "asset_id": doc["asset_id"],
                                               "priority": "high", "state": "requested", "assignee": "planner", "description": text[:2000],
                                               "prediction": {"risk": doc["risk"], "health": doc["health"], "profile": doc["profile"], "rated": doc["rated"],
                                                              "indicators": [{k: x[k] for k in ("id", "label", "z", "days_to_limit")} for x in doc["indicators"][:3]]}},
                                              "predictive")
        await self.store.run(self.store.audit, "predictive", "predictive.request", doc["asset_id"], f"#{wo['wo_id']}: {text}"[:500])
        return wo["wo_id"]

    def list(self) -> dict:
        items = sorted(self.ratings.values(), key=lambda r: -(r["risk"] or -1))
        return {"assets": items, "last_run": self.last_run, "counts": {b: sum(r["band"] == b for r in items) for b in ("high", "medium", "low", "repair", "unknown")}}

    def get(self, aid: str) -> dict:
        if aid not in self.ratings:
            raise ApiError(404, "NOT_FOUND", f"no rating for {aid}")
        return self.ratings[aid]

    async def save_backtest(self, res: dict, user: str) -> dict:
        if not isinstance(res, dict) or "score" not in res:
            raise ApiError(400, "BAD_REQUEST", "a backtest result (pilots/gated-community/predictive_backtest.py writes one)")
        slim = {k: res.get(k) for k in ("period", "targets", "passed", "history", "assets")}
        s = res["score"]
        slim["score"] = {k: s.get(k) for k in ("failures", "flagged", "flagged_share", "median_lead_days", "false_flags", "asset_quarters",
                                               "false_per_asset_quarter", "worst_false_per_asset_quarter", "by_template")}
        slim["saved"], slim["saved_by"] = ms_to_iso(self.clock()), user
        await self.store.run(self.store.set_setting, "predictive_backtest", slim, user)
        return slim

    async def backtest(self) -> dict | None:
        return await self.store.run(self.store.get_setting, "predictive_backtest")
