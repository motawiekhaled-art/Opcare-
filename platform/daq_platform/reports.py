"""Reports (roadmap 2.4): shift, daily and monthly reports from history, alarms and field work.

A report definition says what to show and when to send it:

    {"report_id": "daily-facility", "name": "Daily facility report", "name_ar": "التقرير اليومي للمرافق",
     "period": "shift" | "day" | "month",
     "shifts": [{"name": "Morning", "name_ar": "الصباحية", "from": "06:00", "to": "14:00"}, ...],   (period "shift")
     "send_at": "07:00",        (day: the next morning; month: on the 1st; shift reports go 15 minutes after the shift)
     "sections": [
        {"type": "figures", "title": ..., "title_ar": ..., "items": [{"label", "label_ar", "tag", "agg", "unit", "decimals"}]},
        {"type": "table", "title": ..., "template": "villa", "parent": "zone-c" (optional), "sort": 1, "desc": true, "top": 20,
         "columns": [{"label", "label_ar", "role", "agg", "unit", "decimals"}]},
        {"type": "alarms", "title": ...}, {"type": "workorders", "title": ...}, {"type": "readings", "title": ...},
        {"type": "pilot", "title": ...} (uptime and daily use, Gate 2),
        {"type": "carbon", "title": ...} (greenhouse-gas emissions by scope, step 3.3),
        {"type": "maintenance", "asset": ..., "title": ...} (the maintenance scorecard: PM compliance, work orders, breakdowns,
                                                             MTTR / MTBF — Gate 4)],
     "delivery": {"people": [person_id], "rotas": [rota_id], "channels": ["email", "whatsapp"], "formats": ["pdf", "xlsx"]},
     "acceptance": {"people": [person_id], "due_days": 10}   (optional, Gate 3: the customer accepts each report sent)
     "enabled": true}

Aggregates (the same history the History page and /api/history read, so a report reconciles with them):
    avg, min, max, first, last   of the Good readings in the period
    delta     increase of a counter (energy or water register): last in the period minus last before it
    energy    a rate times the period's hours (kW -> kWh, m³/h -> m³), from the average
    hours     on-time of an on/off tag (running hours), from the share of readings that are on
    starts    how many times an on/off tag went from off to on (from the raw readings)
Shift and day reports read the hourly rollups, monthly reports the daily ones (both kept as values arrive).
"""
from __future__ import annotations

import asyncio
import logging
import re
import uuid
from datetime import date, datetime, timedelta

from . import report_files as RF
from .services import ApiError
from .store import Store, ms_to_iso, now_ms

log = logging.getLogger("daq_platform.reports")

PERIODS = ("shift", "day", "month")
SECTION_TYPES = ("figures", "table", "alarms", "workorders", "readings", "pilot", "carbon", "maintenance")
AGGS = ("avg", "min", "max", "first", "last", "delta", "energy", "hours", "starts")
SUMMABLE = {"delta", "energy", "hours", "starts"}
FORMATS = ("pdf", "xlsx")
CHANNELS = ("email", "whatsapp")
ID_RE = re.compile(r"[a-z0-9][a-z0-9-]{0,59}")
HHMM = re.compile(r"([01]\d|2[0-3]):([0-5]\d)")
HOUR, DAY = 3600_000, 86400_000
SHIFT_DELAY_MS = 15 * 60_000
DAYS_AR = ["الاثنين", "الثلاثاء", "الأربعاء", "الخميس", "الجمعة", "السبت", "الأحد"]
MONTHS_AR = ["يناير", "فبراير", "مارس", "أبريل", "مايو", "يونيو", "يوليو", "أغسطس", "سبتمبر", "أكتوبر", "نوفمبر", "ديسمبر"]
MONTHS_EN = ["January", "February", "March", "April", "May", "June", "July", "August", "September", "October", "November", "December"]
PRIORITIES = ("critical", "high", "medium", "low")


def _err(msg: str, details: list | None = None) -> ApiError:
    return ApiError(400, "BAD_REQUEST", msg, details=details or [msg])


def _txt(v, n: int) -> str | None:
    s = str(v or "").strip()
    return s[:n] or None


def clean_report(doc: dict, rid: str) -> dict:
    if not isinstance(doc, dict):
        raise _err("a report is an object")
    errs: list[str] = []
    if not ID_RE.fullmatch(rid or ""):
        errs.append("report_id: lower-case letters, digits and dashes")
    period = doc.get("period")
    if period not in PERIODS:
        errs.append(f"period: one of {', '.join(PERIODS)}")
    out = {"report_id": rid, "name": _txt(doc.get("name"), 100) or rid, "name_ar": _txt(doc.get("name_ar"), 100), "period": period,
           "send_at": doc.get("send_at") or "07:00", "enabled": doc.get("enabled", True) is not False, "shifts": [], "sections": []}
    if not HHMM.fullmatch(str(out["send_at"])):
        errs.append("send_at: a time HH:MM")
    if period == "shift":
        shifts = doc.get("shifts") or []
        if not isinstance(shifts, list) or not 1 <= len(shifts) <= 6:
            errs.append("shifts: 1 to 6 shifts")
            shifts = []
        for i, sh in enumerate(shifts):
            if not isinstance(sh, dict) or not all(HHMM.fullmatch(str(sh.get(k) or "")) for k in ("from", "to")):
                errs.append(f"shifts/{i}: from and to as HH:MM")
                continue
            if sh["from"][3:] != "00" or sh["to"][3:] != "00":
                errs.append(f"shifts/{i}: shifts start and end on the hour (the report reads hourly history)")
            out["shifts"].append({"name": _txt(sh.get("name"), 40) or f"Shift {i + 1}", "name_ar": _txt(sh.get("name_ar"), 40), "from": sh["from"], "to": sh["to"]})
    sections = doc.get("sections") or []
    if not isinstance(sections, list) or not 1 <= len(sections) <= 30:
        errs.append("sections: 1 to 30 sections")
        sections = []
    for i, s in enumerate(sections):
        p = f"sections/{i}"
        if not isinstance(s, dict) or s.get("type") not in SECTION_TYPES:
            errs.append(f"{p}/type: one of {', '.join(SECTION_TYPES)}")
            continue
        sec = {"type": s["type"], "title": _txt(s.get("title"), 100), "title_ar": _txt(s.get("title_ar"), 100)}
        if s["type"] == "maintenance":
            sec["asset"] = _txt(s.get("asset"), 100) or None
        if s["type"] == "figures":
            items = s.get("items") or []
            if not isinstance(items, list) or not 1 <= len(items) <= 40:
                errs.append(f"{p}/items: 1 to 40 figures")
                items = []
            sec["items"] = []
            for j, it in enumerate(items):
                if not isinstance(it, dict) or not it.get("tag") or it.get("agg") not in AGGS:
                    errs.append(f"{p}/items/{j}: a tag and an agg ({', '.join(AGGS)})")
                    continue
                sec["items"].append({"label": _txt(it.get("label"), 80) or it["tag"], "label_ar": _txt(it.get("label_ar"), 80), "tag": str(it["tag"]),
                                     "agg": it["agg"], "unit": _txt(it.get("unit"), 20), "decimals": _dec(it.get("decimals"))})
        elif s["type"] == "table":
            if not s.get("template"):
                errs.append(f"{p}/template: the asset template whose assets are the rows")
            cols = s.get("columns") or []
            if not isinstance(cols, list) or not 1 <= len(cols) <= 8:
                errs.append(f"{p}/columns: 1 to 8 columns")
                cols = []
            sec.update(template=str(s.get("template") or ""), parent=_txt(s.get("parent"), 100), columns=[],
                       sort=int(s["sort"]) if str(s.get("sort", "")).isdigit() else None, desc=s.get("desc", True) is not False,
                       top=int(s["top"]) if str(s.get("top", "")).isdigit() and 0 < int(s["top"]) <= 1000 else None)
            for j, c in enumerate(cols):
                if not isinstance(c, dict) or not c.get("role") or c.get("agg") not in AGGS:
                    errs.append(f"{p}/columns/{j}: a role and an agg ({', '.join(AGGS)})")
                    continue
                sec["columns"].append({"label": _txt(c.get("label"), 60) or c["role"], "label_ar": _txt(c.get("label_ar"), 60), "role": str(c["role"]),
                                       "agg": c["agg"], "unit": _txt(c.get("unit"), 20), "decimals": _dec(c.get("decimals"))})
            if sec["sort"] is not None and not 0 <= sec["sort"] <= len(sec["columns"]):
                errs.append(f"{p}/sort: 0 (by name) or a column number from 1")
        out["sections"].append(sec)
    d = doc.get("delivery") or {}
    if not isinstance(d, dict):
        errs.append("delivery: an object")
        d = {}
    out["delivery"] = {"people": [str(x) for x in d.get("people") or []][:50], "rotas": [str(x) for x in d.get("rotas") or []][:10],
                       "channels": [c for c in d.get("channels") or ["email"] if c in CHANNELS],
                       "formats": [f for f in d.get("formats") or ["pdf"] if f in FORMATS]}
    a = doc.get("acceptance") or {}
    if not isinstance(a, dict):
        errs.append("acceptance: an object {people, due_days}")
        a = {}
    out["acceptance"] = {"people": [str(x) for x in a.get("people") or []][:10], "due_days": max(1, min(int(a.get("due_days") or 10), 60))} if a.get("people") else None
    if errs:
        raise _err(errs[0], errs)
    return out


def _dec(v) -> int | None:
    try:
        return max(0, min(int(v), 4)) if v is not None and v != "" else None
    except (TypeError, ValueError):
        return None


class ReportService:
    def __init__(self, store: Store, alarms=None, notify=None, clock=now_ms, platform=None):
        self.store, self.alarms, self.notify, self.clock, self.platform = store, alarms, notify, clock, platform
        self.reports: dict[str, dict] = {}
        self._task: asyncio.Task | None = None
        self.stats = {"made": 0, "sent": 0, "failed": 0}

    @property
    def tz(self):
        return self.store.tz

    async def load(self) -> None:
        self.reports = {r["report_id"]: r for r in await self.store.run(self.store.list_reports)}

    # -------------------------------------------------------------- definitions
    async def save(self, rid: str, doc: dict, user: str, create: bool) -> dict:
        if create and rid in self.reports:
            raise ApiError(409, "EXISTS", f"report '{rid}' already exists")
        if not create and rid not in self.reports:
            raise ApiError(404, "NOT_FOUND", f"no report '{rid}'")
        r = clean_report(doc, rid)
        await self.store.run(self.store.save_report, r, user)
        await self.load()
        return self.reports[rid]

    async def delete(self, rid: str) -> None:
        if not await self.store.run(self.store.delete_report, rid):
            raise ApiError(404, "NOT_FOUND", f"no report '{rid}'")
        await self.load()

    def get(self, rid: str) -> dict:
        r = self.reports.get(rid)
        if not r:
            raise ApiError(404, "NOT_FOUND", f"no report '{rid}'")
        return r

    # -------------------------------------------------------------- periods
    def _local(self, d: date, hhmm: str = "00:00") -> int:
        h, m = int(hhmm[:2]), int(hhmm[3:])
        return int(datetime(d.year, d.month, d.day, h, m, tzinfo=self.tz).timestamp() * 1000)

    def _date(self, ms: int) -> date:
        return datetime.fromtimestamp(ms / 1000, self.tz).date()

    def periods_before(self, r: dict, at_ms: int, n: int = 1) -> list[tuple[int, int, int | None]]:
        """The last n complete periods ending at or before at_ms, newest first: (from_ms, to_ms, shift index)."""
        out: list[tuple[int, int, int | None]] = []
        d = self._date(at_ms) + timedelta(days=1)
        while len(out) < n:
            if r["period"] == "day":
                f, t = self._local(d - timedelta(days=1)), self._local(d)
                if t <= at_ms:
                    out.append((f, t, None))
                d -= timedelta(days=1)
            elif r["period"] == "month":
                first = d.replace(day=1)
                prev = (first - timedelta(days=1)).replace(day=1)
                f, t = self._local(prev), self._local(first)
                if t <= at_ms:
                    out.append((f, t, None))
                d = prev
            else:
                for i in sorted(range(len(r["shifts"])), key=lambda i: r["shifts"][i]["from"], reverse=True):
                    sh = r["shifts"][i]
                    start_day = d if sh["to"] > sh["from"] else d - timedelta(days=1)
                    f, t = self._local(start_day, sh["from"]), self._local(d, sh["to"])
                    if t <= at_ms and (f, t, i) not in out:
                        out.append((f, t, i))
                d -= timedelta(days=1)
        return sorted(out, key=lambda p: -p[1])[:n]

    def period_for(self, r: dict, day: str | None = None, shift: int | None = None, month: str | None = None) -> tuple[int, int, int | None]:
        """A named period: day=YYYY-MM-DD (with shift=index for shift reports), month=YYYY-MM; none: the last complete."""
        try:
            if r["period"] == "month" and (month or day):
                y, m = (int(x) for x in (month or day)[:7].split("-"))
                first = date(y, m, 1)
                nxt = (first + timedelta(days=32)).replace(day=1)
                return self._local(first), self._local(nxt), None
            if r["period"] == "day" and day:
                d = date.fromisoformat(day)
                return self._local(d), self._local(d + timedelta(days=1)), None
            if r["period"] == "shift" and day:
                d, i = date.fromisoformat(day), int(shift or 0)
                sh = r["shifts"][i]
                end = d + timedelta(days=1) if sh["to"] <= sh["from"] else d
                return self._local(d, sh["from"]), self._local(end, sh["to"]), i
        except (ValueError, IndexError) as exc:
            raise ApiError(400, "BAD_REQUEST", f"period: {exc}") from None
        return self.periods_before(r, self.clock())[0]

    def label(self, r: dict, f: int, t: int, shift: int | None) -> tuple[str, str]:
        d = self._date(f)
        if r["period"] == "month":
            return f"{MONTHS_EN[d.month - 1]} {d.year}", f"{MONTHS_AR[d.month - 1]} {d.year}"
        day_en = f"{d.strftime('%A')} {d.day} {MONTHS_EN[d.month - 1]} {d.year}"
        day_ar = f"{DAYS_AR[d.weekday()]} {d.day} {MONTHS_AR[d.month - 1]} {d.year}"
        if r["period"] == "day":
            return day_en, day_ar
        sh = r["shifts"][shift or 0]
        hours = f"{sh['from']}–{sh['to']}"
        return f"{sh['name']} shift · {day_en} · {hours}", f"الوردية {sh.get('name_ar') or sh['name']} · {day_ar} · {hours}"

    # -------------------------------------------------------------- figures from history
    async def aggregate(self, tags: list[str], f: int, t: int) -> dict[str, dict]:
        """Per tag over [f, t): n, sum, min, max, first, last, avg and prev (the last value before f), from the hourly
        rollups (periods up to 2 days) or the daily ones (longer), the history the History page reads."""
        tags = list(dict.fromkeys(tags))
        if not tags:
            return {}
        await self.store.run(self.store.flush_rollups)
        table, step = ("rollup_1h", HOUR) if t - f <= 2 * DAY else ("rollup_1d", DAY)
        prev_from = f - step if table == "rollup_1h" else self._local(self._date(f) - timedelta(days=1))
        rows = await self.store.run(self.store.rollups, table, tags, prev_from, t)
        acc: dict[str, dict] = {x: {"n": 0, "sum": 0.0, "min": None, "max": None, "first": None, "first_ts": None, "last": None, "last_ts": None, "prev": None, "prev_ts": None}
                                for x in tags}
        for tag, b, n, s, mn, mx, fts, fv, lts, lv in rows:
            a = acc[tag]
            if b < f:
                if a["prev_ts"] is None or lts > a["prev_ts"]:
                    a["prev"], a["prev_ts"] = lv, lts
                continue
            a["n"] += n
            a["sum"] += s
            a["min"] = mn if a["min"] is None else min(a["min"], mn)
            a["max"] = mx if a["max"] is None else max(a["max"], mx)
            if a["first_ts"] is None or fts < a["first_ts"]:
                a["first"], a["first_ts"] = fv, fts
            if a["last_ts"] is None or lts > a["last_ts"]:
                a["last"], a["last_ts"] = lv, lts
        for a in acc.values():
            a["avg"] = a["sum"] / a["n"] if a["n"] else None
        return acc

    @staticmethod
    def value(a: dict | None, agg: str, hours: float, starts: int | None = None):
        if agg == "starts":
            return starts or 0
        if not a or not a["n"]:
            return None
        if agg in ("avg", "min", "max", "first", "last"):
            return a[agg]
        if agg == "delta":
            base = a["prev"] if a["prev"] is not None else a["first"]
            d = a["last"] - base if a["last"] is not None and base is not None else None
            return d if d is not None and d >= 0 else None        # a meter reset or replaced: no figure rather than a wrong one
        if agg in ("energy", "hours"):
            return a["avg"] * hours
        return None

    # -------------------------------------------------------------- one report
    async def compute(self, r: dict, f: int, t: int, shift: int | None = None) -> dict:
        hours = (t - f) / HOUR
        names = await self.store.run(self.store.asset_names)
        site = next(((n, ar) for a, (n, p, ar) in names.items() if p is None), ("", None))
        en, ar = self.label(r, f, t, shift)
        out = {"report_id": r["report_id"], "name": r["name"], "name_ar": r.get("name_ar"), "site": site[0], "site_ar": site[1],
               "period": {"kind": r["period"], "from": ms_to_iso(f), "to": ms_to_iso(t), "from_ms": f, "to_ms": t, "shift": shift, "label": en, "label_ar": ar},
               "generated": ms_to_iso(self.clock()), "generated_label": RF.stamp(self.clock(), self.tz, "en"), "timezone": self.store.tz_name, "sections": []}
        # every tag the report reads, in one history query per kind
        fig_tags, starts_tags, tables = [], [], []
        for s in r["sections"]:
            if s["type"] == "figures":
                for it in s["items"]:
                    (starts_tags if it["agg"] == "starts" else fig_tags).append(it["tag"])
            elif s["type"] == "table":
                rows: dict[str, dict[str, str]] = {}
                for c in s["columns"]:
                    for asset, tag in await self.store.run(self.store.template_bindings, s["template"], c["role"]):
                        if s.get("parent") and not self._under(names, asset, s["parent"]):
                            continue
                        rows.setdefault(asset, {})[c["role"]] = tag
                        (starts_tags if c["agg"] == "starts" else fig_tags).append(tag)
                tables.append(rows)
        agg = await self.aggregate(fig_tags, f, t)
        starts = await self.store.run(self.store.bool_starts, list(dict.fromkeys(starts_tags)), f, t) if starts_tags else {}
        ti = 0
        for s in r["sections"]:
            sec = {"type": s["type"], "title": s.get("title"), "title_ar": s.get("title_ar")}
            if s["type"] == "figures":
                sec["items"] = [{**it, "value": self.value(agg.get(it["tag"]), it["agg"], hours, starts.get(it["tag"]))} for it in s["items"]]
            elif s["type"] == "table":
                rows = tables[ti]
                ti += 1
                lines = []
                for asset, by_role in rows.items():
                    n = names.get(asset, (asset, None, None))
                    vals = [self.value(agg.get(by_role.get(c["role"], "")), c["agg"], hours, starts.get(by_role.get(c["role"], ""))) if c["role"] in by_role else None
                            for c in s["columns"]]
                    lines.append({"asset_id": asset, "name": n[0], "name_ar": n[2], "values": vals})
                if s.get("sort"):
                    k = s["sort"] - 1
                    lines.sort(key=lambda x: (x["values"][k] is None, -(x["values"][k] or 0) if s.get("desc", True) else (x["values"][k] or 0), x["name"]))
                else:
                    lines.sort(key=lambda x: x["name"])
                have = lambda k: [x["values"][k] for x in lines if x["values"][k] is not None]    # noqa: E731
                total = [round(sum(have(k)), 6) if c["agg"] in SUMMABLE and have(k) else None for k, c in enumerate(s["columns"])]
                sec.update(columns=s["columns"], rows=lines[:s["top"]] if s.get("top") else lines, total=total, count=len(lines))
            elif s["type"] == "alarms":
                sec.update(await self.alarm_figures(f, t, names))
            elif s["type"] == "workorders":
                sec.update(await self.workorder_figures(f, t, names))
            elif s["type"] == "readings":
                sec.update(await self.reading_figures(f, t, names))
            elif s["type"] == "carbon":                                 # greenhouse gases by scope (step 3.3)
                co2 = getattr(self.platform, "carbon", None) if self.platform else None
                d0, d1 = self._date(f), self._date(t)
                if d1 <= d0:
                    d1 = d0 + timedelta(days=1)
                inv = await co2.inventory(d0, d1, "month") if co2 and co2.sources else None
                if inv:
                    top = sorted((x for x in inv["sources"] if x["co2e_t"]), key=lambda x: -x["co2e_t"])
                    sec.update(totals=inv["totals"], gwp=inv["gwp"], complete=inv["complete"], memo=inv["memo"], intensity=inv["intensity"],
                               sources=[{k: x.get(k) for k in ("source_id", "name", "name_ar", "scope", "activity", "unit", "co2e_t", "quality", "kyoto")} for x in top])
                else:
                    sec.update(totals=None, sources=[], memo=[], intensity=None, gwp=None, complete=True)
            elif s["type"] == "maintenance":                            # the maintenance scorecard (Gate 4)
                kpi = getattr(self.platform, "mkpi", None) if self.platform else None
                c = await kpi.card(f, t, s.get("asset")) if kpi else None
                if c:
                    late = [r for r in c["pm"]["rows"] if r["status"] != "on_time"]
                    sec.update(asset=s.get("asset"), pm={k: c["pm"][k] for k in ("due", "on_time", "late", "overdue", "missed", "compliance")}, pm_late=late[:20],
                               work_orders=c["work_orders"], reliability={k: v for k, v in c["reliability"].items() if k != "missing"},
                               missing=c["reliability"]["missing"][:20])
                else:
                    sec.update(asset=s.get("asset"), pm=None)
            elif s["type"] == "pilot":                                  # uptime and use (Gate 2)
                mon = getattr(self.platform, "pilot", None) if self.platform else None
                sec.update(await mon.window(f, t) if mon else {"minutes": 0, "uptime": None, "platform_up": None, "downtime_minutes": 0,
                                                                 "target": 99.5, "outages": [], "people": [], "days_used": 0, "actions": 0})
            out["sections"].append(sec)
        return out

    @staticmethod
    def _under(names: dict, asset: str, parent: str) -> bool:
        seen, p = 0, names.get(asset, (None, None, None))[1]
        while p and seen < 50:
            if p == parent:
                return True
            p, seen = names.get(p, (None, None, None))[1], seen + 1
        return False

    async def alarm_figures(self, f: int, t: int, names: dict) -> dict:
        rows = await self.store.run(self.store.alarm_event_rows, f - 7 * DAY, t)
        by_p = {p: 0 for p in PRIORITIES}
        per_alarm: dict[str, dict] = {}
        active: dict[str, bool] = {}
        last_active: dict[str, int] = {}
        ack_times = []
        for ts, aid, rid, asset, pr, ev in rows:
            if ev == "active":
                active[aid] = True
                last_active[aid] = ts
                if ts >= f:
                    by_p[pr] = by_p.get(pr, 0) + 1
                    a = per_alarm.setdefault(aid, {"alarm_id": aid, "rule_id": rid, "asset_id": asset, "priority": pr, "count": 0})
                    a["count"] += 1
            elif ev == "cleared":
                active[aid] = False
            elif ev == "ack" and ts >= f and aid in last_active and last_active[aid] >= f:
                ack_times.append((ts - last_active.pop(aid)) / 60_000)
        top = sorted(per_alarm.values(), key=lambda a: (-a["count"], PRIORITIES.index(a["priority"]) if a["priority"] in PRIORITIES else 9))[:10]
        for a in top:
            a.update(self._alarm_text(a["rule_id"], a["asset_id"], names))
        return {"by_priority": by_p, "total": sum(by_p.values()), "top": top, "standing": sum(1 for v in active.values() if v),
                "mean_ack_min": round(sum(ack_times) / len(ack_times), 1) if ack_times else None, "acked": len(ack_times)}

    def _alarm_text(self, rule_id: str, asset: str | None, names: dict) -> dict:
        rule = (self.alarms.rules.get(rule_id) if self.alarms else None)
        n = names.get(asset or "", (None, None, None))
        name, name_ar = (rule.name, rule.name_ar or rule.name) if rule else (rule_id, rule_id)
        return {"message": f"{n[0]}: {name}" if n[0] else name, "message_ar": f"{n[2] or n[0]}: {name_ar}" if n[0] else name_ar}

    async def workorder_figures(self, f: int, t: int, names: dict) -> dict:
        items = await self.store.run(lambda: self.store.work_orders(from_ms=f, to_ms=t, limit=2000))
        opened = sum(1 for w in items if f <= w["created_ms"] < t)
        closed = sum(1 for w in items if w.get("closed_ms") and f <= w["closed_ms"] < t and w["state"] == "done")
        open_end = sum(1 for w in items if w["created_ms"] < t and (not w.get("closed_ms") or w["closed_ms"] >= t))
        show = [{"wo_id": w["wo_id"], "title": w.get("title", ""), "state": w["state"], "assignee": w.get("assignee"),
                 "asset_name": names.get(w.get("asset_id") or "", (w.get("asset_id") or "", None, None))[0],
                 "asset_name_ar": names.get(w.get("asset_id") or "", (None, None, None))[2]} for w in items[:50]]
        return {"opened": opened, "closed": closed, "open_at_end": open_end, "items": show}

    async def reading_figures(self, f: int, t: int, names: dict) -> dict:
        rows = await self.store.run(self.store.manual_readings, f, t)
        owners = await self.store.run(self.store.tag_assets, list({r["tag_id"] for r in rows})) if rows else {}
        info = await self.store.run(self.store.tag_info, list({r["tag_id"] for r in rows})) if rows else {}
        labels = {}
        for rd in (await self.store.run(self.store.list_rounds)):
            for p in rd.get("points", []):
                labels[p["tag_id"]] = (p.get("label"), p.get("label_ar"))
        items = []
        for r in rows:
            a = owners.get(r["tag_id"])
            n = names.get(a or "", (r["tag_id"], None, None))
            lb = labels.get(r["tag_id"], (info.get(r["tag_id"], {}).get("name") or r["tag_id"], None))
            items.append({"asset_name": n[0], "asset_name_ar": n[2], "label": lb[0], "label_ar": lb[1], "value": r["value"],
                          "unit": info.get(r["tag_id"], {}).get("unit"), "by": r["by"], "time_label": RF.stamp(r["ts_ms"], self.tz, "en")[5:]})
        return {"items": items, "count": len(items)}

    # -------------------------------------------------------------- runs, files, delivery
    async def run(self, rid: str, f: int, t: int, shift: int | None, trigger: str = "manual", deliver: bool = False) -> dict:
        r = self.get(rid)
        doc = await self.compute(r, f, t, shift)
        run = {"run_id": uuid.uuid4().hex[:16], "report_id": rid, "from_ms": f, "to_ms": t, "created_ms": self.clock(), "trigger": trigger, "doc": doc, "delivery": []}
        if deliver:
            run["delivery"] = await self.deliver(r, run)
        await self.store.run(self.store.save_report_run, run)
        acc = getattr(self.platform, "acceptance", None) if self.platform else None
        if deliver and acc and r.get("acceptance"):
            run["acceptance"] = await acc.request(run, r["acceptance"]["people"], "schedule" if trigger == "schedule" else "report", r["acceptance"]["due_days"])
        self.stats["made"] += 1
        return run

    async def file(self, doc: dict, fmt: str, lang: str) -> bytes:
        if fmt not in FORMATS or lang not in ("en", "ar"):
            raise ApiError(400, "BAD_REQUEST", "format pdf or xlsx; lang en or ar")
        fn = RF.pdf if fmt == "pdf" else RF.xlsx
        try:
            return await asyncio.to_thread(fn, doc, lang)
        except RuntimeError as exc:                                     # a library missing
            raise ApiError(501, "NOT_AVAILABLE", str(exc)) from None

    def recipients(self, r: dict) -> list[dict]:
        """People named, and whoever is on call now in the rotas named (once each)."""
        if not self.notify:
            return []
        ids = list(r["delivery"]["people"])
        for rota in self.notify.on_call_now():
            if rota["rota_id"] in r["delivery"]["rotas"]:
                ids += [p["person_id"] for p in rota["people"]]
        return [self.notify.people[i] for i in dict.fromkeys(ids) if i in self.notify.people]

    async def deliver(self, r: dict, run: dict) -> list[dict]:
        """Queue the report in the notification outbox (its retries and log): e-mail with the files in each person's
        language, a WhatsApp summary with a link to the report page."""
        out = []
        doc = run["doc"]
        link = f"{self.notify.public_url}/#report-run-{run['run_id']}" if self.notify and self.notify.public_url else None
        files: dict[tuple, bytes] = {}
        for person in self.recipients(r):
            lang = person.get("language") if person.get("language") in ("en", "ar") else "en"
            for ch in r["delivery"]["channels"]:
                addr = {"email": person.get("email"), "whatsapp": person.get("whatsapp")}.get(ch)
                if not addr:
                    out.append({"person_id": person["person_id"], "channel": ch, "status": "skipped", "reason": f"no {ch} address"})
                    continue
                title = f"{RF.pick(doc, 'name', lang)} · {RF.pick(doc['period'], 'label', lang)}"
                summary = RF.whatsapp_text(doc, lang, link)
                content = {"subject": title, "text": summary, "html": None, "params": [RF.pick(doc, "name", lang), RF.pick(doc["period"], "label", lang),
                                                                                         summary.split("\n", 1)[-1][:900], link or "-"],
                           "payload": {"type": "report", "report_id": r["report_id"], "run_id": run["run_id"]}, "template_key": "report_template"}
                if ch == "email":
                    atts = []
                    for fmt in r["delivery"]["formats"]:
                        key = (fmt, lang)
                        if key not in files:
                            files[key] = await self.file(doc, fmt, lang)
                        ext = "pdf" if fmt == "pdf" else "xlsx"
                        mime = "application/pdf" if fmt == "pdf" else "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
                        atts.append((f"{r['report_id']}-{doc['period']['from'][:10]}.{ext}", files[key], mime))
                    content["attachments"] = atts
                self.notify.queue_report(person["person_id"], ch, addr, content)
                out.append({"person_id": person["person_id"], "channel": ch, "status": "queued", "language": lang})
        if self.notify:
            self.notify.wake()
        self.stats["sent"] += sum(1 for d in out if d["status"] == "queued")
        return out

    # -------------------------------------------------------------- schedule
    def due(self, r: dict, now: int, last_to: int | None) -> tuple[int, int, int | None] | None:
        """The latest complete period, if its send time has come and it was not sent yet."""
        if not r.get("enabled") or not (r["delivery"]["people"] or r["delivery"]["rotas"]):
            return None
        f, t, sh = self.periods_before(r, now)[0]
        if last_to is not None and t <= last_to:
            return None
        if r["period"] == "shift":
            send = t + SHIFT_DELAY_MS
        else:
            h, m = int(r["send_at"][:2]), int(r["send_at"][3:])
            send = t + (h * 60 + m) * 60_000
        if now < send:
            return None
        if last_to is None and now - send > HOUR:
            return None                     # a report just defined (or a first start) does not send an old period late
        return (f, t, sh)

    async def tick(self) -> int:
        made = 0
        now = self.clock()
        for r in list(self.reports.values()):
            last = await self.store.run(self.store.last_report_run, r["report_id"])
            p = self.due(r, now, last)
            if p:
                try:
                    await self.run(r["report_id"], p[0], p[1], p[2], "schedule", deliver=True)
                    made += 1
                except Exception as exc:                               # one report must not stop the others
                    self.stats["failed"] += 1
                    log.warning("report %s: %s", r["report_id"], exc)
        return made

    def start(self) -> None:
        self._task = asyncio.get_running_loop().create_task(self._loop())

    async def stop(self) -> None:
        if self._task:
            self._task.cancel()
            try:
                await self._task
            except asyncio.CancelledError:
                pass

    async def _loop(self) -> None:
        while True:
            await asyncio.sleep(30)
            try:
                await self.tick()
            except Exception as exc:                                   # pragma: no cover
                log.warning("reports: %s", exc)
