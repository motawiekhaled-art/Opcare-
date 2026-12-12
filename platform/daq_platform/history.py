"""History queries and retention (roadmap step 1.3).

    GET /api/history?tags=a,b&from=&to=&interval=auto|raw|30s|5m|1h|6h|1d|7d|1w|1mo&agg=avg,min,max&max_points=1000

Where the answer comes from depends on the interval, so a year of a tag costs the same as a day:

    interval < 1 h     raw readings, grouped in the database (ranges up to 31 days)
    1 h … < 1 day      rollup_1h (hours kept as values arrive), merged to 2 h, 6 h … from local midnight
    1 day and more     rollup_1d (local days, OPCARE_TIMEZONE), merged to weeks (from Monday) and months

Aggregates (Good numeric values only): avg, min, max, first, last, count, sum, delta (last minus the previous
bucket's last: the increase of a counter such as an energy register). interval=raw returns the stored values.
"""
from __future__ import annotations

import csv
import io
import re
from datetime import date, datetime, time as dtime, timedelta

from .services import ApiError
from .store import Store, iso_to_ms, ms_to_iso, now_ms

AGGS = ("avg", "min", "max", "first", "last", "count", "sum", "delta")
UNITS = {"s": 1000, "m": 60000, "h": 3600000, "d": 86400000, "w": 7 * 86400000}
LADDER = ["1s", "5s", "10s", "30s", "1m", "5m", "15m", "30m", "1h", "2h", "3h", "6h", "12h", "1d", "1w", "1mo"]
HOUR, DAY = 3600000, 86400000
MAX_RAW_RANGE = 31 * DAY
MAX_TAGS = 1000
MAX_CELLS = 2_000_000
DEFAULTS = {"raw_days": 730, "hourly_days": 1825, "daily_days": 0}


def parse_interval(text: str) -> tuple[str, int]:
    """'15m' -> ('15m', 900000); '1mo' -> ('1mo', 30 days nominal)."""
    t = (text or "").strip().lower()
    if t in ("1mo", "mo", "month"):
        return "1mo", 30 * DAY
    m = re.fullmatch(r"(\d{1,6})\s*(s|m|h|d|w)", t)
    if not m or int(m.group(1)) == 0:
        raise ApiError(400, "BAD_REQUEST", f"interval '{text}': auto, raw, or a number with s, m, h, d or w (e.g. 30s, 15m, 1h, 1d), or 1mo")
    n, u = int(m.group(1)), m.group(2)
    if u == "w" and n != 1:
        raise ApiError(400, "BAD_REQUEST", "weeks: only 1w (use days, e.g. 14d)")
    return f"{n}{u}", n * UNITS[u]


def auto_interval(span_ms: int, max_points: int) -> tuple[str, int]:
    for name in LADDER:
        label, ms = parse_interval(name)
        if span_ms / ms <= max_points:
            return label, ms
    return parse_interval("1mo")


def _merge(a: list | None, r: tuple) -> list:
    """Combine rollup rows: [n, sum, min, max, first_ts, first_v, last_ts, last_v]."""
    n, s, mn, mx, fts, fv, lts, lv = r
    if a is None:
        return [n, s, mn, mx, fts, fv, lts, lv]
    a[0] += n
    a[1] += s
    a[2] = min(a[2], mn)
    a[3] = max(a[3], mx)
    if fts < a[4]:
        a[4], a[5] = fts, fv
    if lts >= a[6]:
        a[6], a[7] = lts, lv
    return a


class HistoryService:
    def __init__(self, store: Store):
        self.store = store

    # ------------------------------------------------------------------ calendar in the history time zone
    def _local_midnight(self, d: date) -> int:
        return int(datetime.combine(d, dtime(0), tzinfo=self.store.tz).timestamp() * 1000)

    def _local_date(self, ms: int) -> date:
        return datetime.fromtimestamp(ms / 1000, self.store.tz).date()

    def _day_group(self, day_ms: int, label: str, origin: date) -> int:
        d = self._local_date(day_ms)
        if label == "1mo":
            return self._local_midnight(d.replace(day=1))
        if label == "1w":
            return self._local_midnight(d - timedelta(days=d.weekday()))
        n = int(label[:-1])
        k = (d - origin).days // n
        return self._local_midnight(origin + timedelta(days=k * n))

    # ------------------------------------------------------------------ query
    async def query(self, qp) -> dict:
        tags = [t.strip() for t in (qp.get("tags") or "").split(",") if t.strip()]
        tags = list(dict.fromkeys(tags))
        if not tags:
            raise ApiError(400, "BAD_REQUEST", "tags: one or more tag ids, comma separated")
        if len(tags) > MAX_TAGS:
            raise ApiError(400, "BAD_REQUEST", f"at most {MAX_TAGS} tags per query")
        try:
            to_ms = iso_to_ms(qp["to"]) if qp.get("to") else now_ms()
            from_ms = iso_to_ms(qp["from"]) if qp.get("from") else to_ms - int(qp.get("minutes") or 60) * 60000
        except (ValueError, KeyError) as exc:
            raise ApiError(400, "BAD_REQUEST", f"from / to: ISO 8601 times ({exc})") from None
        if to_ms <= from_ms:
            raise ApiError(400, "BAD_REQUEST", "to must be after from")
        aggs = [a.strip() for a in (qp.get("agg") or "avg,min,max").split(",") if a.strip()]
        bad = [a for a in aggs if a not in AGGS]
        if bad:
            raise ApiError(400, "BAD_REQUEST", f"agg: {', '.join(bad)} — use {', '.join(AGGS)}")
        try:
            max_points = max(1, min(int(qp.get("max_points") or 1000), 100000))
        except ValueError:
            raise ApiError(400, "BAD_REQUEST", "max_points: a whole number") from None
        iv = (qp.get("interval") or "auto").strip().lower()
        info = await self.store.run(self.store.tag_info, tags)
        await self.store.run(self.store.flush_rollups)            # the current hour and day are complete
        base = {"from": ms_to_iso(from_ms), "to": ms_to_iso(to_ms), "timezone": self.store.tz_name}
        if iv == "raw":
            limit = max(1, min(int(qp.get("limit") or 10000), 100000))
            rows = await self.store.run(self.store.raw_series, tags, from_ms, to_ms, limit * len(tags))
            series = {t: [] for t in tags}
            for t, ts, num, text, q in rows:
                if len(series[t]) < limit:
                    series[t].append({"t": ms_to_iso(ts), "v": text if text is not None else (bool(num) if info.get(t, {}).get("data_type") == "bool" and num is not None else num), "q": q})
            return {**base, "interval": "raw", "source": "raw", "aggregates": [],
                    "series": [self._series(t, info, series[t]) for t in tags]}
        label, ms = auto_interval(to_ms - from_ms, max_points) if iv == "auto" else parse_interval(iv)
        if (to_ms - from_ms) / ms * len(tags) > MAX_CELLS:
            raise ApiError(413, "TOO_LARGE", f"{len(tags)} tag(s) × {int((to_ms - from_ms) / ms)} intervals: choose a longer interval or fewer tags")
        if ms < HOUR:
            if to_ms - from_ms > MAX_RAW_RANGE:
                raise ApiError(422, "RANGE_TOO_LONG", "intervals under 1 hour cover at most 31 days: use 1h or more for longer ranges")
            groups = await self._raw_groups(tags, from_ms, to_ms, ms, aggs)
            source = "raw"
        elif ms < DAY:
            if ms % HOUR:
                raise ApiError(400, "BAD_REQUEST", "intervals from 1 hour to 1 day must be whole hours")
            start = from_ms - from_ms % HOUR
            rows = await self.store.run(self.store.rollups, "rollup_1h", tags, start, to_ms)
            groups: dict[str, dict[int, list]] = {t: {} for t in tags}
            for t, b, *r in rows:
                day = self.store.day_bucket(b)
                key = day + ((b - day) // ms) * ms
                groups[t][key] = _merge(groups[t].get(key), r)
            source = "rollup_1h"
        else:
            if label != "1mo" and label != "1w" and ms % DAY:
                raise ApiError(400, "BAD_REQUEST", "intervals of a day or more must be whole days, 1w or 1mo")
            origin = self._local_date(from_ms)
            start = self._local_midnight(origin)
            rows = await self.store.run(self.store.rollups, "rollup_1d", tags, start, to_ms)
            groups = {t: {} for t in tags}
            cache: dict[int, int] = {}
            for t, b, *r in rows:
                key = cache.get(b)
                if key is None:
                    key = cache[b] = self._day_group(b, label, origin)
                groups[t][key] = _merge(groups[t].get(key), r)
            source = "rollup_1d"
        series = []
        for t in tags:
            pts, prev_last = [], None
            for key in sorted(groups[t]):
                a = groups[t][key]
                p = {"t": ms_to_iso(key)}
                for g in aggs:
                    if g == "avg":
                        p["avg"] = a[1] / a[0] if a[0] else None
                    elif g == "min":
                        p["min"] = a[2]
                    elif g == "max":
                        p["max"] = a[3]
                    elif g == "first":
                        p["first"] = a[5]
                    elif g == "last":
                        p["last"] = a[7]
                    elif g == "count":
                        p["count"] = a[0]
                    elif g == "sum":
                        p["sum"] = a[1]
                    elif g == "delta":
                        p["delta"] = (a[7] - prev_last) if prev_last is not None else (a[7] - a[5])
                prev_last = a[7]
                pts.append(p)
            series.append(self._series(t, info, pts))
        return {**base, "interval": label, "interval_ms": ms, "source": source, "aggregates": aggs, "series": series}

    async def _raw_groups(self, tags, from_ms, to_ms, ms, aggs) -> dict[str, dict[int, list]]:
        rows = await self.store.run(self.store.raw_buckets, tags, from_ms, to_ms, ms)
        groups: dict[str, dict[int, list]] = {t: {} for t in tags}
        need_values = any(a in aggs for a in ("first", "last", "delta"))
        stamps: dict[str, set] = {}
        for t, b, n, s, mn, mx, fts, lts in rows:
            groups[t][int(b)] = [n, s, mn, mx, fts, None, lts, None]
            if need_values:
                stamps.setdefault(t, set()).update((fts, lts))
        for t, st in stamps.items():
            vals = await self.store.run(self.store.values_at, t, sorted(st))
            for a in groups[t].values():
                a[5], a[7] = vals.get(a[4]), vals.get(a[6])
        return groups

    @staticmethod
    def _series(t: str, info: dict, points: list) -> dict:
        i = info.get(t) or {}
        return {"tag_id": t, "unit": i.get("unit"), "data_type": i.get("data_type"), "source_id": i.get("source_id"),
                "known": t in info, "points": points}

    @staticmethod
    def to_csv(res: dict) -> str:
        cols = ["v", "q"] if res["interval"] == "raw" else res["aggregates"]
        out = io.StringIO()
        w = csv.writer(out)
        w.writerow(["tag_id", "time", *cols] + (["unit"]))
        for s in res["series"]:
            for p in s["points"]:
                w.writerow([s["tag_id"], p["t"], *[p.get(c, "") if p.get(c) is not None else "" for c in cols], s.get("unit") or ""])
        return out.getvalue()

    # ------------------------------------------------------------------ retention
    async def settings(self) -> dict:
        cur = await self.store.run(self.store.get_setting, "history") or {}
        return {**DEFAULTS, **{k: v for k, v in cur.items() if k in DEFAULTS}, "timezone": self.store.tz_name,
                "timescale": await self.store.run(self.store.timescale)}

    async def update_settings(self, doc: dict, user: str) -> dict:
        if not isinstance(doc, dict):
            raise ApiError(400, "BAD_REQUEST", "body must be an object")
        cur = await self.settings()
        new = {k: cur[k] for k in DEFAULTS}
        errors = []
        for k in DEFAULTS:
            if k in doc:
                v = doc[k]
                if not isinstance(v, int) or isinstance(v, bool) or not 0 <= v <= 36500:
                    errors.append(f"{k}: a whole number of days, 0 (keep everything) to 36500")
                else:
                    new[k] = v
        if new["raw_days"] and new["hourly_days"] and new["hourly_days"] < new["raw_days"]:
            errors.append("hourly_days: keep hours at least as long as raw values (or 0)")
        if new["hourly_days"] and new["daily_days"] and new["daily_days"] < new["hourly_days"]:
            errors.append("daily_days: keep days at least as long as hours (or 0)")
        if errors:
            raise ApiError(422, "SETTINGS_INVALID", errors[0], details=errors)
        await self.store.run(self.store.set_setting, "history", new, user)
        if cur["timescale"] and new["raw_days"] != cur["raw_days"]:
            await self.store.run(self.store.set_timescale_retention, new["raw_days"])
        await self.store.run(self.store.audit, user, "history.settings", "history",
                             f"raw {new['raw_days']} d, hourly {new['hourly_days']} d, daily {new['daily_days']} d")
        deleted = await self.apply_retention()
        return {**(await self.settings()), "deleted": deleted}

    async def apply_retention(self) -> dict:
        await self.store.run(self.store.flush_rollups)
        s = await self.settings()
        return await self.store.run(self.store.retention, s["raw_days"], s["hourly_days"], s["daily_days"], s["timescale"])
