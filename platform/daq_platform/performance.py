"""Energy performance (roadmap step 3.2, ISO 50001 / ISO 50006): energy performance indicators (EnPIs), energy baselines
(EnBs) and savings.

Sources — one figure per interval (a local day or month) from the history:

    {"kind": "meter", "meter": id}                  a meter's consumption (energy model, step 3.1)
    {"kind": "counter", "tag": t, "factor": 1}      the increase of a counter tag
    {"kind": "integral", "tag": t, "factor": 1}     a rate over time: average × hours (kW → kWh, m³/h → m³, % load → %·h)
    {"kind": "hours", "tag": t}                     hours a status was on
    {"kind": "avg", "tag": t}                       the average of a tag
    {"kind": "cdd" | "hdd", "tag": t, "base": 18}   cooling / heating degree days from an outdoor temperature, by the
                                                    hourly method (each hour's mean above / below the base, a 24th of a
                                                    day; a day needs 20 hours of data); in a baseline the base may be
                                                    "auto": the balance point that fits best (10–30 °C, 0.5 °C steps)
    {"kind": "days"}                                the interval's length in days
    {"kind": "constant", "value": v}                e.g. road length in km
    {"kind": "asset_count", "template": t, "attr": a, "equals": v, "parent": p}   e.g. occupied villas (of one site: p)

EnPI   {enpi_id, name, name_ar, unit, numerator: [sources], denominator: [sources], per: [sources], scale, decimals,
        lower_is_better, base: {from, to}, target_pct}
       value = scale × Σ numerator / (Σ denominator × Π per). Against the base period's value: the change in %, and the
       "savings by ratio" (the simple method): (base − value) / scale × the denominator.

EnB    {baseline_id, name, name_ar, energy: [sources], variables: [{name, name_ar, source}], interval: day | month,
        from, to, notes}
       A linear regression (ordinary least squares) of the energy on the relevant variables over the baseline period
       (ISO 50006, IPMVP option C). Kept with the model: coefficients, R², adjusted R², CV(RMSE), t-statistics, the
       variables' ranges. Valid when CV(RMSE) ≤ 15 % (monthly) or 25 % (daily) — ASHRAE Guideline 14 — and every
       variable is significant (|t| ≥ 2); an R² below 0.75 is a warning (IPMVP guidance).
       Savings over a reporting period: adjusted baseline (the model with the period's variables) − actual, per interval
       and cumulative, with the fractional savings uncertainty at 90 % (ASHRAE Guideline 14) and the intervals whose
       variables are outside the baseline's range.
"""
from __future__ import annotations

import math
from datetime import date, datetime, timedelta

from .energy import TAG_RE, _day, _id, _num, _text
from .services import ApiError
from .store import ms_to_iso, now_ms

KINDS = ("meter", "counter", "integral", "hours", "avg", "cdd", "hdd", "days", "constant", "asset_count")
DAY = 86_400_000
# Student's t, two-sided 90 %, by degrees of freedom
T90 = [(1, 6.314), (2, 2.920), (3, 2.353), (4, 2.132), (5, 2.015), (6, 1.943), (7, 1.895), (8, 1.860), (9, 1.833), (10, 1.812),
       (12, 1.782), (15, 1.753), (20, 1.725), (25, 1.708), (30, 1.697), (40, 1.684), (60, 1.671), (120, 1.658)]


def t90(df: int) -> float:
    for d, t in T90:
        if df <= d:
            return t
    return 1.645


# -------------------------------------------------------------------------------------------- least squares
def _solve(a: list[list[float]], b: list[float]) -> list[float]:
    n = len(a)
    m = [row[:] + [b[i]] for i, row in enumerate(a)]
    for c in range(n):
        p = max(range(c, n), key=lambda r: abs(m[r][c]))
        if abs(m[p][c]) < 1e-12:
            raise ApiError(400, "SINGULAR", "the variables do not vary enough (or one repeats another) to fit a model")
        m[c], m[p] = m[p], m[c]
        for r in range(n):
            if r != c:
                k = m[r][c] / m[c][c]
                for j in range(c, n + 1):
                    m[r][j] -= k * m[c][j]
    return [m[i][n] / m[i][i] for i in range(n)]


def ols(y: list[float], xs: list[list[float]]) -> dict:
    """y = b0 + b1·x1 + … ; xs: one list per variable. Coefficients and the statistics an M&V engineer checks."""
    n, p = len(y), len(xs)
    if n < p + 3:
        raise ApiError(400, "TOO_FEW", f"{n} intervals with data: at least {p + 3} are needed for {p} variable(s)")
    rows = [[1.0] + [x[i] for x in xs] for i in range(n)]
    xtx = [[sum(r[a] * r[b] for r in rows) for b in range(p + 1)] for a in range(p + 1)]
    xty = [sum(r[a] * y[i] for i, r in enumerate(rows)) for a in range(p + 1)]
    beta = _solve(xtx, xty)
    fit = [sum(b * v for b, v in zip(beta, r)) for r in rows]
    mean = sum(y) / n
    sse = sum((yi - fi) ** 2 for yi, fi in zip(y, fit))
    sst = sum((yi - mean) ** 2 for yi in y)
    df = n - p - 1
    rmse = math.sqrt(sse / df) if df > 0 else 0.0
    r2 = 1 - sse / sst if sst > 0 else 1.0
    # standard errors: σ² (XᵀX)⁻¹
    inv = [_solve(xtx, [1.0 if i == j else 0.0 for i in range(p + 1)]) for j in range(p + 1)]
    se = [math.sqrt(max(rmse ** 2 * inv[j][j], 0.0)) for j in range(p + 1)]
    return {"beta": beta, "n": n, "p": p, "df": df, "r2": r2, "adj_r2": 1 - (1 - r2) * (n - 1) / df if df > 0 else r2,
            "rmse": rmse, "cv_rmse": rmse / mean * 100 if mean else None, "se": se,
            "t": [b / s if s > 0 else None for b, s in zip(beta, se)], "mean": mean, "sse": sse}


# -------------------------------------------------------------------------------------------- definitions
def check_source(s, where: str, meters: dict, allow_auto: bool = False) -> dict:
    if not isinstance(s, dict) or s.get("kind") not in KINDS:
        raise ApiError(400, "BAD_REQUEST", f"{where}: kind is one of {', '.join(KINDS)}")
    k = s["kind"]
    out = {"kind": k}
    if k == "meter":
        if s.get("meter") not in meters:
            raise ApiError(400, "BAD_REQUEST", f"{where}: no meter {s.get('meter')}")
        out["meter"] = s["meter"]
    elif k in ("counter", "integral", "hours", "avg", "cdd", "hdd"):
        tag = s.get("tag")
        if not isinstance(tag, str) or not TAG_RE.match(tag) or "*" in tag:
            raise ApiError(400, "BAD_REQUEST", f"{where}: tag, a tag id")
        out["tag"] = tag
        if k in ("counter", "integral"):
            out["factor"] = _num(s.get("factor", 1), f"{where}: factor")
        if k in ("cdd", "hdd"):
            if s.get("base", 18) == "auto":
                if not allow_auto:
                    raise ApiError(400, "BAD_REQUEST", f"{where}: base 'auto' is for a baseline's variables only")
                out["base"] = "auto"
            else:
                out["base"] = _num(s.get("base", 18), f"{where}: base")
    elif k == "constant":
        out["value"] = _num(s.get("value"), f"{where}: value")
    elif k == "asset_count":
        out["template"] = _text(s.get("template"), f"{where}: template", 100, required=True)
        out["attr"] = _text(s.get("attr"), f"{where}: attr", 100)
        if out["attr"]:
            out["equals"] = s.get("equals", True)
        parent = _text(s.get("parent"), f"{where}: parent", 100)
        if parent:
            out["parent"] = parent
    return out


def _sources(v, where, meters, required=True, allow_auto=False) -> list[dict]:
    if v in (None, []) and not required:
        return []
    if not isinstance(v, list) or not 1 <= len(v) <= 20:
        raise ApiError(400, "BAD_REQUEST", f"{where}: a list of 1 to 20 sources")
    return [check_source(s, f"{where} {i + 1}", meters, allow_auto) for i, s in enumerate(v)]


def _period(v, where) -> dict:
    if not isinstance(v, dict):
        raise ApiError(400, "BAD_REQUEST", f"{where}: {{from, to}} dates")
    f, t = _day(v.get("from"), f"{where}.from"), _day(v.get("to"), f"{where}.to")
    if t <= f:
        raise ApiError(400, "BAD_REQUEST", f"{where}: to after from")
    return {"from": f, "to": t}


def check_enpi(doc: dict, meters: dict) -> dict:
    if not isinstance(doc, dict):
        raise ApiError(400, "BAD_REQUEST", "an EnPI is an object")
    e = {"enpi_id": _id(doc.get("enpi_id"), "enpi_id"), "name": _text(doc.get("name"), "name", required=True), "name_ar": _text(doc.get("name_ar"), "name_ar"),
         "unit": _text(doc.get("unit"), "unit", 40) or "", "notes": _text(doc.get("notes"), "notes", 1000),
         "numerator": _sources(doc.get("numerator"), "numerator", meters), "denominator": _sources(doc.get("denominator"), "denominator", meters),
         "per": _sources(doc.get("per"), "per", meters, required=False), "scale": _num(doc.get("scale", 1), "scale"),
         "decimals": int(_num(doc.get("decimals", 2), "decimals", 0)), "lower_is_better": bool(doc.get("lower_is_better", True)),
         "base": _period(doc["base"], "base") if doc.get("base") else None,
         "target_pct": _num(doc.get("target_pct"), "target_pct", 0, allow_none=True)}
    if e["scale"] == 0:
        raise ApiError(400, "BAD_REQUEST", "scale: not zero")
    return e


def check_baseline(doc: dict, meters: dict) -> dict:
    if not isinstance(doc, dict):
        raise ApiError(400, "BAD_REQUEST", "a baseline is an object")
    b = {"baseline_id": _id(doc.get("baseline_id"), "baseline_id"), "name": _text(doc.get("name"), "name", required=True),
         "name_ar": _text(doc.get("name_ar"), "name_ar"), "notes": _text(doc.get("notes"), "notes", 1000),
         "energy": _sources(doc.get("energy"), "energy", meters), "interval": doc.get("interval", "day")}
    if b["interval"] not in ("day", "month"):
        raise ApiError(400, "BAD_REQUEST", "interval: day or month")
    vs = doc.get("variables") or []
    if not isinstance(vs, list) or len(vs) > 6:
        raise ApiError(400, "BAD_REQUEST", "variables: at most 6")
    b["variables"] = []
    for i, v in enumerate(vs):
        if not isinstance(v, dict):
            raise ApiError(400, "BAD_REQUEST", f"variable {i + 1}: an object")
        b["variables"].append({"name": _text(v.get("name"), f"variable {i + 1}: name", 60, required=True), "name_ar": _text(v.get("name_ar"), f"variable {i + 1}: name_ar", 60),
                               "unit": _text(v.get("unit"), f"variable {i + 1}: unit", 20),
                               "source": check_source(v.get("source"), f"variable {i + 1}", meters, allow_auto=True)})
    if sum(v["source"].get("base") == "auto" for v in b["variables"]) > 1:
        raise ApiError(400, "BAD_REQUEST", "one variable at most with base 'auto'")
    p = _period({"from": doc.get("from"), "to": doc.get("to")}, "baseline period")
    b.update(p)
    return b


# -------------------------------------------------------------------------------------------- the service
class PerformanceService:
    def __init__(self, store, platform, clock=now_ms):
        self.store, self.platform, self.clock = store, platform, clock
        self.enpis: dict[str, dict] = {}
        self.baselines: dict[str, dict] = {}

    @property
    def energy(self):
        return self.platform.energy

    @property
    def tz(self):
        return self.store.tz

    async def load(self) -> None:
        for kind, into in (("enpi", self.enpis), ("baseline", self.baselines)):
            into.clear()
            for d in await self.store.run(self.store.energy_docs, kind):
                into[d["_id"]] = {k: v for k, v in d.items() if k != "_id"}

    def overview(self) -> dict:
        return {"enpis": sorted(self.enpis.values(), key=lambda e: e["name"].lower()),
                "baselines": sorted(self.baselines.values(), key=lambda b: b["name"].lower()), "kinds": list(KINDS)}

    # ---------------------------------------------------------------- intervals and figures
    def local(self, d: date) -> int:
        return int(datetime(d.year, d.month, d.day, tzinfo=self.tz).timestamp() * 1000)

    def day_of(self, ms: int) -> date:
        return datetime.fromtimestamp(ms / 1000, self.tz).date()

    def intervals(self, f: date, t: date, interval: str) -> list[tuple[date, date]]:
        out, d = [], f
        while d < t:
            nxt = d + timedelta(days=1) if interval == "day" else min((d.replace(day=1) + timedelta(days=32)).replace(day=1), t)
            out.append((d, min(nxt, t)))
            d = nxt
        return out

    async def _tags_of(self, sources: list[dict]) -> tuple[set, set]:
        """(counter tags, other tags) the sources read (degree-day tags are read hourly, see daily())."""
        counters, others = set(), set()
        for s in sources:
            if s["kind"] == "meter":
                _, tags = await self.energy._plan([s["meter"]])
                counters |= tags
            elif s["kind"] == "counter":
                counters.add(s["tag"])
            elif "tag" in s:
                others.add(s["tag"])
        return counters, others

    async def daily(self, sources: list[dict], f: date, t: date) -> dict:
        """Per local day in [f, t): {"counter": {tag: {day: increase}}, "stat": {tag: {day: (n, sum)}}} from the daily
        rollups (a counter's increase is its last value of the day less the last value of the day before)."""
        counters, others = await self._tags_of(sources)
        degree = {s["tag"] for s in sources if s["kind"] in ("cdd", "hdd")}
        others -= degree
        await self.store.run(self.store.flush_rollups)
        rows = await self.store.run(self.store.rollups, "rollup_1d", sorted(counters | others), self.local(f - timedelta(days=7)), self.local(t))
        hourly: dict[str, dict] = {}
        if degree:          # degree days by the hourly method: each hour's mean above / below the base, a 24th of a day
            for tag, b, n, s_, mn, mx, fts, fv, lts, lv in await self.store.run(self.store.rollups, "rollup_1h", sorted(degree), self.local(f), self.local(t)):
                if n:
                    hourly.setdefault(tag, {}).setdefault(self.day_of(b), []).append(s_ / n)
        last: dict[str, float] = {}
        inc: dict[str, dict] = {}
        stat: dict[str, dict] = {}
        for tag, b, n, s, mn, mx, fts, fv, lts, lv in rows:
            d = self.day_of(b)
            if tag in counters:
                if d >= f and tag in last and lv - last[tag] >= 0:
                    inc.setdefault(tag, {})[d] = lv - last[tag]
                last[tag] = lv
            if tag in others and d >= f:
                stat.setdefault(tag, {})[d] = (n, s)
        return {"counter": inc, "stat": stat, "hourly": hourly}

    def _meter_day(self, mid: str, d: date, data: dict, cache: dict):
        key = (mid, d)
        if key in cache:
            return cache[key]
        m = self.energy.meters[mid]
        if m["kind"] == "register":
            v = data["counter"].get(m["tag"], {}).get(d)
            r = None if v is None else v * m["factor"]
        else:
            r = 0.0
            for x in m["terms"]:
                if x.get("meter"):
                    q = self._meter_day(x["meter"], d, data, cache)
                    if q is None:
                        r = None
                        break
                    r += x["factor"] * q
                else:
                    tags = self.energy._patterns.get(x["tags"], (0, [x["tags"]]))[1]
                    vals = [data["counter"].get(tag, {}).get(d) for tag in tags]
                    if not vals or all(v is None for v in vals):
                        r = None
                        break
                    r += x["factor"] * sum(v for v in vals if v is not None)
        cache[key] = r
        return r

    async def _asset_count(self, s: dict) -> float:
        rows = await self.store.run(self.store.list_assets)
        up = {a["asset_id"]: a.get("parent_id") for a in rows}

        def under(aid):                                      # the asset is the parent or below it
            seen = 0
            while aid and seen < 64:
                if aid == s["parent"]:
                    return True
                aid, seen = up.get(aid), seen + 1
            return False
        n = 0
        for a in rows:
            if a.get("template") != s["template"] and a.get("template_id") != s["template"]:
                continue
            if s.get("parent") and not under(a["asset_id"]):
                continue
            if s.get("attr") and (a.get("attrs") or {}).get(s["attr"]) != s.get("equals", True):
                continue
            n += 1
        return float(n)

    async def values(self, sources: list[dict], spans: list[tuple[date, date]], cdd_base: float | None = None) -> list[list]:
        """One row per source, one value per span (None where history is missing). cdd_base replaces a base 'auto'."""
        if not spans:
            return [[] for _ in sources]
        for s in sources:                                    # tag patterns of virtual meters, expanded once
            if s["kind"] == "meter":
                await self.energy._plan([s["meter"]])
        data = await self.daily(sources, spans[0][0], spans[-1][1])
        cache: dict = {}
        out = []
        for s in sources:
            k = s["kind"]
            const = await self._asset_count(s) if k == "asset_count" else s.get("value")
            row = []
            for f, t in spans:
                days = [f + timedelta(days=i) for i in range((t - f).days)]
                if k in ("constant", "asset_count"):
                    row.append(const)
                elif k == "days":
                    row.append(float(len(days)))
                elif k in ("meter", "counter"):
                    vals = [self._meter_day(s["meter"], d, data, cache) if k == "meter" else data["counter"].get(s["tag"], {}).get(d) for d in days]
                    row.append(None if any(v is None for v in vals) else sum(vals) * (s.get("factor", 1) if k == "counter" else 1))
                elif k in ("cdd", "hdd"):
                    hrs = data["hourly"].get(s["tag"], {})
                    per = [hrs.get(d) for d in days]
                    if any(not p or len(p) < 20 for p in per):                     # a day with fewer than 20 hours: no figure
                        row.append(None)
                        continue
                    base = cdd_base if s.get("base") == "auto" else s["base"]
                    row.append(sum(sum(max(0.0, (a - base) if k == "cdd" else (base - a)) for a in p) / len(p) for p in per))
                else:
                    st = data["stat"].get(s["tag"], {})
                    per = [st.get(d) for d in days]
                    if any(p is None or not p[0] for p in per):
                        row.append(None)
                        continue
                    avgs = [p[1] / p[0] for p in per]
                    hours = [(self.local(d + timedelta(days=1)) - self.local(d)) / 3_600_000 for d in days]
                    if k == "avg":
                        row.append(sum(p[1] for p in per) / sum(p[0] for p in per))
                    else:
                        row.append(sum(a * h for a, h in zip(avgs, hours)) * s.get("factor", 1))
            out.append(row)
        return out

    # ---------------------------------------------------------------- EnPIs
    async def save_enpi(self, doc: dict, user: str, enpi_id: str | None = None) -> dict:
        if isinstance(doc, dict) and enpi_id:
            doc = {**doc, "enpi_id": enpi_id}
        e = check_enpi(doc, self.energy.meters)
        e["updated"], e["updated_by"] = ms_to_iso(self.clock()), user
        await self.store.run(lambda: self.store.save_energy_doc("enpi", e["enpi_id"], e, user))
        self.enpis[e["enpi_id"]] = e
        return e

    async def delete_enpi(self, enpi_id: str) -> None:
        if enpi_id not in self.enpis:
            raise ApiError(404, "NOT_FOUND", f"no EnPI {enpi_id}")
        await self.store.run(self.store.delete_energy_doc, "enpi", enpi_id)
        del self.enpis[enpi_id]

    async def _ratio(self, e: dict, spans) -> list[dict]:
        srcs = e["numerator"] + e["denominator"] + e["per"]
        vals = await self.values(srcs, spans)
        nn, nd = len(e["numerator"]), len(e["denominator"])
        out = []
        for i in range(len(spans)):
            col = [row[i] for row in vals]
            if any(v is None for v in col):
                out.append({"value": None, "numerator": None, "denominator": None})
                continue
            num, den = sum(col[:nn]), sum(col[nn:nn + nd])
            for v in col[nn + nd:]:
                den *= v
            out.append({"value": e["scale"] * num / den if den else None, "numerator": num, "denominator": den})
        return out

    async def enpi_values(self, f: date, t: date, interval: str, ids: list[str] | None = None) -> dict:
        spans = self.intervals(f, t, interval)
        res = []
        for eid in (ids or sorted(self.enpis)):
            e = self.enpis.get(eid)
            if not e:
                continue
            rows = await self._ratio(e, spans)
            base = None
            if e.get("base"):
                bs = [(date.fromisoformat(e["base"]["from"]), date.fromisoformat(e["base"]["to"]))]
                base = (await self._ratio(e, bs))[0]["value"]
            sign = 1 if e["lower_is_better"] else -1
            vals = []
            for (a, b), r in zip(spans, rows):
                ch = (r["value"] - base) / base * 100 if base and r["value"] is not None else None
                saved = (base - r["value"]) / e["scale"] * r["denominator"] if base is not None and r["value"] is not None else None
                vals.append({"from": str(a), "to": str(b), "value": _r(r["value"], 6), "numerator": _r(r["numerator"]), "denominator": _r(r["denominator"]),
                             "change_pct": _r(ch, 2), "improvement_pct": _r(-sign * ch, 2) if ch is not None else None, "saved_by_ratio": _r(saved)})
            tot_n = sum(r["numerator"] for r in rows if r["value"] is not None)
            tot_d = sum(r["denominator"] for r in rows if r["value"] is not None)
            whole = e["scale"] * tot_n / tot_d if tot_d else None
            res.append({"enpi_id": eid, "name": e["name"], "name_ar": e.get("name_ar"), "unit": e["unit"], "decimals": e["decimals"],
                        "lower_is_better": e["lower_is_better"], "base": e.get("base"), "base_value": _r(base, 6), "target_pct": e.get("target_pct"),
                        "value": _r(whole, 6), "change_pct": _r((whole - base) / base * 100, 2) if base and whole is not None else None, "intervals": vals})
        return {"from": str(f), "to": str(t), "interval": interval, "enpis": res}

    # ---------------------------------------------------------------- baselines
    async def _table(self, b: dict, f: date, t: date, cdd_base: float | None):
        spans = self.intervals(f, t, b["interval"])
        srcs = b["energy"] + [v["source"] for v in b["variables"]]
        vals = await self.values(srcs, spans, cdd_base)
        ne = len(b["energy"])
        rows = []
        for i, (a, z) in enumerate(spans):
            col = [r[i] for r in vals]
            e = None if any(v is None for v in col[:ne]) else sum(col[:ne])
            rows.append({"from": str(a), "to": str(z), "energy": e, "x": col[ne:]})
        return rows

    async def fit(self, b: dict) -> dict:
        f, t = date.fromisoformat(b["from"]), date.fromisoformat(b["to"])
        auto = next((i for i, v in enumerate(b["variables"]) if v["source"].get("base") == "auto"), None)
        tries = [None] if auto is None else [10 + 0.5 * i for i in range(41)]
        best = None
        for base in tries:
            rows = [r for r in await self._table(b, f, t, base) if r["energy"] is not None and all(x is not None for x in r["x"])]
            if not rows:
                raise ApiError(400, "NO_DATA", "no history in the baseline period")
            xs = [[r["x"][j] for r in rows] for j in range(len(b["variables"]))]
            if base is not None and max(xs[auto]) - min(xs[auto]) < 1e-9:
                continue
            try:
                m = ols([r["energy"] for r in rows], xs)
            except ApiError:
                if base is None:
                    raise
                continue
            if best is None or m["r2"] > best[0]["r2"]:
                best = (m, base, rows, xs)
        if best is None:
            raise ApiError(400, "SINGULAR", "no balance point gives a model: the temperature never crosses it")
        m, base, rows, xs = best
        limit = 15.0 if b["interval"] == "month" else 25.0
        reasons, warnings = [], []
        if m["r2"] < 0.75:
            warnings.append(f"R² {m['r2']:.2f} is below 0.75: the energy varies little with the variables (acceptable when CV(RMSE) is small)")
        if m["cv_rmse"] is None or m["cv_rmse"] > limit:
            reasons.append(f"CV(RMSE) {m['cv_rmse']:.1f} % is above {limit:.0f} %" if m["cv_rmse"] is not None else "CV(RMSE) undefined")
        for j, v in enumerate(b["variables"]):
            tv = m["t"][j + 1]
            if tv is None or abs(tv) < 2:
                reasons.append(f"{v['name']}: t-statistic {tv:.2f} is below 2 (not significant)" if tv is not None else f"{v['name']}: no t-statistic")
        names = ["intercept"] + [v["name"] for v in b["variables"]]
        return {"coefficients": {n: round(c, 9) for n, c in zip(names, m["beta"])}, "beta": m["beta"],
                "se": {n: _r(s, 9) for n, s in zip(names, m["se"])}, "t": {n: _r(x, 3) for n, x in zip(names, m["t"])},
                "n": m["n"], "df": m["df"], "r2": round(m["r2"], 6), "adj_r2": round(m["adj_r2"], 6), "rmse": round(m["rmse"], 6),
                "cv_rmse": _r(m["cv_rmse"], 4), "mean": round(m["mean"], 6), "cdd_base": base,
                "ranges": {v["name"]: [round(min(xs[j]), 6), round(max(xs[j]), 6)] for j, v in enumerate(b["variables"])},
                "valid": not reasons, "reasons": reasons, "warnings": warnings, "limit_cv": limit, "fitted": ms_to_iso(self.clock()),
                "energy_total": round(sum(r["energy"] for r in rows), 6)}

    async def save_baseline(self, doc: dict, user: str, baseline_id: str | None = None) -> dict:
        if isinstance(doc, dict) and baseline_id:
            doc = {**doc, "baseline_id": baseline_id}
        b = check_baseline(doc, self.energy.meters)
        b["model"] = await self.fit(b)
        b["updated"], b["updated_by"] = ms_to_iso(self.clock()), user
        await self.store.run(lambda: self.store.save_energy_doc("baseline", b["baseline_id"], b, user))
        self.baselines[b["baseline_id"]] = b
        return b

    async def delete_baseline(self, baseline_id: str) -> None:
        if baseline_id not in self.baselines:
            raise ApiError(404, "NOT_FOUND", f"no baseline {baseline_id}")
        await self.store.run(self.store.delete_energy_doc, "baseline", baseline_id)
        del self.baselines[baseline_id]

    def baseline(self, baseline_id: str) -> dict:
        b = self.baselines.get(baseline_id)
        if not b:
            raise ApiError(404, "NOT_FOUND", f"no baseline {baseline_id}")
        return b

    async def data(self, baseline_id: str, f: date | None = None, t: date | None = None) -> dict:
        """The baseline period's and a reporting period's intervals: energy and the variables (the engineer's data)."""
        b = self.baseline(baseline_id)
        base = await self._table(b, date.fromisoformat(b["from"]), date.fromisoformat(b["to"]), b["model"]["cdd_base"])
        rep = await self._table(b, f, t, b["model"]["cdd_base"]) if f and t else []
        return {"baseline": b, "baseline_rows": base, "reporting_rows": rep, "variables": [v["name"] for v in b["variables"]]}

    async def savings(self, baseline_id: str, f: date, t: date) -> dict:
        b = self.baseline(baseline_id)
        m = b["model"]
        rows = await self._table(b, f, t, m["cdd_base"])
        out, cum = [], 0.0
        pred_tot = act_tot = 0.0
        n_rep = 0
        for r in rows:
            if r["energy"] is None or any(x is None for x in r["x"]):
                out.append({**r, "predicted": None, "savings": None, "cumulative": _r(cum), "outside": []})
                continue
            pred = m["beta"][0] + sum(bj * x for bj, x in zip(m["beta"][1:], r["x"]))
            s = pred - r["energy"]
            cum += s
            pred_tot += pred
            act_tot += r["energy"]
            n_rep += 1
            outside = [v["name"] for v, x in zip(b["variables"], r["x"])
                       if not (m["ranges"][v["name"]][0] - 0.1 * abs(m["ranges"][v["name"]][0]) - 1e-9 <= x <= m["ranges"][v["name"]][1] + 0.1 * abs(m["ranges"][v["name"]][1]) + 1e-9)]
            out.append({"from": r["from"], "to": r["to"], "energy": _r(r["energy"]), "x": [_r(x, 6) for x in r["x"]], "predicted": _r(pred),
                        "savings": _r(s), "savings_pct": _r(s / pred * 100, 2) if pred else None, "cumulative": _r(cum), "outside": outside})
        saved = pred_tot - act_tot
        unc = None
        if n_rep and saved and m["cv_rmse"] is not None:
            frac = saved / pred_tot
            # ASHRAE Guideline 14 (no autocorrelation correction): fractional savings uncertainty at 90 %
            fsu = t90(m["df"]) * 1.26 * (m["cv_rmse"] / 100) * math.sqrt(m["n"] / n_rep * (1 + 2 / m["n"])) / abs(frac)
            unc = {"fraction": round(fsu, 4), "absolute": round(abs(saved) * fsu, 3), "level": 90}
        return {"baseline_id": baseline_id, "name": b["name"], "name_ar": b.get("name_ar"), "interval": b["interval"], "from": str(f), "to": str(t),
                "variables": [v["name"] for v in b["variables"]], "valid": m["valid"], "intervals": out, "intervals_counted": n_rep,
                "predicted": _r(pred_tot), "actual": _r(act_tot), "savings": _r(saved), "savings_pct": _r(saved / pred_tot * 100, 2) if pred_tot else None,
                "uncertainty": unc, "outside": sum(1 for r in out if r.get("outside"))}


def _r(v, n=3):
    return None if v is None else round(v, n)
