"""Production (roadmap step 4.2): OEE, downtime with reasons, and the shift logbook.

Lines (work centres)
    {line_id, name, name_ar, asset_id, running_tag (on/off), total_tag (counter of everything made), reject_tag (counter of
     rejects) | good_tag, ideal_rate (units per minute at the nameplate speed), micro_stop_s (stops shorter than this are
     a speed loss, not downtime; default 120), shifts: [{name, name_ar, from: "06:00", to: "14:00", days: [0..6, Monday = 0]}],
     reasons: the reason tree's codes this line uses (default: all)}

OEE (Nakajima, as in ISO 22400-2) over each shift:
    planned production time = the shift − planned stops (stops coded with a planned reason: breaks, cleaning, …)
    run time                = planned production time − downtime (every other stop of micro_stop_s or more; uncoded included)
    availability = run time / planned production time
    performance  = ideal cycle time × total count / run time        (ideal cycle time = 60 / ideal_rate seconds)
    quality      = good count / total count
    OEE          = availability × performance × quality          (= good count × ideal cycle time / planned production time)

Stops come from the running tag's readings (each off period inside a shift, clipped to it); the operator codes each stop
with a reason from the reason tree (and a note). Counts come from the counters' readings: the counter as it stood when
the shift ended (its last reading at or before the end) less the same at the start.

Shift logbook
    entries {entry_id, area (a line or an area such as "security"), shift: {date, name}, text, issue (an open issue carried
    to the next shift until closed), closed, created, author}; a shift's handover is signed by whoever takes over
    {area, date, shift, signed_by, at}; the shift's summary is filled in: alarms, work orders, stops and their minutes,
    production and OEE (for a line).
"""
from __future__ import annotations

import uuid
from datetime import date, datetime, timedelta

from .energy import TAG_RE, _id, _num, _text
from .services import ApiError
from .store import ms_to_iso, now_ms

DAY, MIN = 86_400_000, 60_000
DEFAULT_REASONS = [
    {"code": "planned", "name": "Planned stop", "name_ar": "توقف مخطط", "planned": True, "parent": None},
    {"code": "break", "name": "Break", "name_ar": "استراحة", "planned": True, "parent": "planned"},
    {"code": "cleaning", "name": "Cleaning", "name_ar": "تنظيف", "planned": True, "parent": "planned"},
    {"code": "planned-maintenance", "name": "Planned maintenance", "name_ar": "صيانة مخططة", "planned": True, "parent": "planned"},
    {"code": "no-orders", "name": "No orders", "name_ar": "لا توجد طلبيات", "planned": True, "parent": "planned"},
    {"code": "breakdown", "name": "Breakdown", "name_ar": "عطل", "planned": False, "parent": None},
    {"code": "breakdown-mechanical", "name": "Mechanical breakdown", "name_ar": "عطل ميكانيكي", "planned": False, "parent": "breakdown"},
    {"code": "breakdown-electrical", "name": "Electrical breakdown", "name_ar": "عطل كهربائي", "planned": False, "parent": "breakdown"},
    {"code": "changeover", "name": "Changeover", "name_ar": "تغيير المنتج", "planned": False, "parent": None},
    {"code": "material", "name": "Material shortage", "name_ar": "نقص الخامات", "planned": False, "parent": None},
    {"code": "quality", "name": "Quality problem", "name_ar": "مشكلة جودة", "planned": False, "parent": None},
    {"code": "operator", "name": "No operator", "name_ar": "غياب المشغل", "planned": False, "parent": None},
    {"code": "other", "name": "Other", "name_ar": "أخرى", "planned": False, "parent": None},
]
UNCODED = {"code": "uncoded", "name": "Not coded", "name_ar": "بدون سبب", "planned": False}


def _hhmm(v: str, what: str) -> int:
    try:
        h, m = str(v).split(":")
        h, m = int(h), int(m)
        if not (0 <= h <= 24 and 0 <= m < 60 and h * 60 + m <= 1440):
            raise ValueError(v)
        return h * 60 + m
    except (ValueError, AssertionError):
        raise ApiError(400, "BAD_REQUEST", f"{what}: a time HH:MM") from None


def check_line(doc: dict) -> dict:
    if not isinstance(doc, dict):
        raise ApiError(400, "BAD_REQUEST", "a line is an object")
    ln = {"line_id": _id(doc.get("line_id"), "line_id"), "name": _text(doc.get("name"), "name", required=True), "name_ar": _text(doc.get("name_ar"), "name_ar"),
          "asset_id": _text(doc.get("asset_id"), "asset_id"), "unit": _text(doc.get("unit"), "unit", 20) or "units",
          "ideal_rate": _num(doc.get("ideal_rate"), "ideal_rate (units per minute)", 0.001), "micro_stop_s": _num(doc.get("micro_stop_s", 120), "micro_stop_s", 0)}
    for k, req in (("running_tag", True), ("total_tag", True), ("reject_tag", False), ("good_tag", False)):
        v = doc.get(k) or None
        if v is None:
            if req:
                raise ApiError(400, "BAD_REQUEST", f"{k} is required")
            ln[k] = None
            continue
        if not isinstance(v, str) or not TAG_RE.match(v) or "*" in v:
            raise ApiError(400, "BAD_REQUEST", f"{k}: a tag id")
        ln[k] = v
    if ln["reject_tag"] and ln["good_tag"]:
        raise ApiError(400, "BAD_REQUEST", "give reject_tag or good_tag, not both")
    shifts = doc.get("shifts")
    if not isinstance(shifts, list) or not 1 <= len(shifts) <= 6:
        raise ApiError(400, "BAD_REQUEST", "shifts: from 1 to 6")
    ln["shifts"] = []
    for i, s in enumerate(shifts):
        w = f"shift {i + 1}"
        if not isinstance(s, dict):
            raise ApiError(400, "BAD_REQUEST", f"{w}: an object")
        f, t = _hhmm(s.get("from"), f"{w}: from"), _hhmm(s.get("to"), f"{w}: to")
        if f == t:
            raise ApiError(400, "BAD_REQUEST", f"{w}: from and to must differ")
        days = s.get("days", list(range(7)))
        if not isinstance(days, list) or not days or any(not isinstance(d, int) or isinstance(d, bool) or not 0 <= d <= 6 for d in days):
            raise ApiError(400, "BAD_REQUEST", f"{w}: days, 0 (Monday) to 6 (Sunday)")
        ln["shifts"].append({"name": _text(s.get("name"), f"{w}: name", 40, required=True), "name_ar": _text(s.get("name_ar"), f"{w}: name_ar", 40),
                             "from": s["from"], "to": s["to"], "days": sorted(set(days))})
    return ln


class ProductionService:
    def __init__(self, store, platform, clock=now_ms):
        self.store, self.platform, self.clock = store, platform, clock
        self.lines: dict[str, dict] = {}
        self.codes: dict[str, dict] = {}            # "line|start_ms" -> {code, note, by, at}
        self.entries: dict[str, dict] = {}
        self.signoffs: dict[str, dict] = {}         # "area|date|shift" -> {signed_by, at, handover}
        self.drafts: dict[str, dict] = {}           # "area|date|shift" -> the handover text being written (6.3)
        self.stop_wos: dict[str, dict] = {}         # "line|start_ms" -> {wo_id} (a work order opened from the stop, Gate 4)
        self.settings: dict = {"reasons": DEFAULT_REASONS, "areas": []}

    @property
    def tz(self):
        return self.store.tz

    async def load(self) -> None:
        self.stop_wos = {}
        for kind, into in (("line", self.lines), ("code", self.codes), ("entry", self.entries), ("signoff", self.signoffs), ("stopwo", self.stop_wos),
                           ("draft", self.drafts)):
            into.clear()
            for d in await self.store.run(self.store.production_docs, kind):
                into[d["_id"]] = {k: v for k, v in d.items() if k != "_id"}
        self.settings = {"reasons": DEFAULT_REASONS, "areas": [], **(await self.store.run(self.store.get_setting, "production") or {})}

    def reasons(self) -> dict[str, dict]:
        return {r["code"]: r for r in self.settings["reasons"]}

    def overview(self) -> dict:
        return {"lines": sorted(self.lines.values(), key=lambda x: x["name"].lower()), "reasons": self.settings["reasons"], "areas": self.settings["areas"]}

    async def save_line(self, doc: dict, user: str, line_id: str | None = None) -> dict:
        if isinstance(doc, dict) and line_id:
            doc = {**doc, "line_id": line_id}
        ln = check_line(doc)
        ln["updated"], ln["updated_by"] = ms_to_iso(self.clock()), user
        await self.store.run(lambda: self.store.save_production_doc("line", ln["line_id"], ln, user))
        self.lines[ln["line_id"]] = ln
        return ln

    async def delete_line(self, line_id: str) -> None:
        if line_id not in self.lines:
            raise ApiError(404, "NOT_FOUND", f"no line {line_id}")
        await self.store.run(self.store.delete_production_doc, "line", line_id)
        del self.lines[line_id]

    async def save_settings(self, doc: dict, user: str) -> dict:
        if not isinstance(doc, dict):
            raise ApiError(400, "BAD_REQUEST", "body must be an object")
        out = dict(self.settings)
        if "reasons" in doc:
            rs = doc["reasons"]
            if not isinstance(rs, list) or not 1 <= len(rs) <= 100:
                raise ApiError(400, "BAD_REQUEST", "reasons: from 1 to 100")
            seen, clean = set(), []
            for i, r in enumerate(rs):
                code = _id(r.get("code") if isinstance(r, dict) else None, f"reason {i + 1}: code")
                if code in seen or code == "uncoded":
                    raise ApiError(400, "BAD_REQUEST", f"reason {i + 1}: code {code} repeated or reserved")
                seen.add(code)
                clean.append({"code": code, "name": _text(r.get("name"), f"reason {i + 1}: name", 60, required=True), "name_ar": _text(r.get("name_ar"), f"reason {i + 1}: name_ar", 60),
                              "planned": bool(r.get("planned")), "parent": r.get("parent") or None})
            for r in clean:
                if r["parent"] and r["parent"] not in seen:
                    raise ApiError(400, "BAD_REQUEST", f"reason {r['code']}: no parent {r['parent']}")
            out["reasons"] = clean
        if "areas" in doc:
            ar = doc["areas"]
            if not isinstance(ar, list) or len(ar) > 20:
                raise ApiError(400, "BAD_REQUEST", "areas: at most 20")
            out["areas"] = []
            for i, a in enumerate(ar):
                tmp = check_line({"line_id": a.get("area_id"), "name": a.get("name"), "ideal_rate": 1, "running_tag": "x", "total_tag": "x", "shifts": a.get("shifts")})
                out["areas"].append({"area_id": tmp["line_id"], "name": tmp["name"], "name_ar": _text(a.get("name_ar"), f"area {i + 1}: name_ar"),
                                     "asset_id": _text(a.get("asset_id"), f"area {i + 1}: asset_id"), "shifts": tmp["shifts"]})
        self.settings = out
        await self.store.run(self.store.set_setting, "production", out, user)
        return out

    # ---------------------------------------------------------------- shifts
    def local(self, d: date, minute: int = 0) -> int:
        return int(datetime(d.year, d.month, d.day, tzinfo=self.tz).timestamp() * 1000) + minute * MIN if minute < 1440 else \
            int(datetime(d.year, d.month, d.day, tzinfo=self.tz).timestamp() * 1000) + 1440 * MIN

    def shift_instances(self, shifts: list[dict], f: date, t: date) -> list[dict]:
        """Each shift that starts on a day in [f, t), with its start and end (a shift past midnight ends the next day)."""
        out = []
        d = f
        while d < t:
            for i, s in enumerate(shifts):
                if d.weekday() not in s["days"]:
                    continue
                a, b = _hhmm(s["from"], "from"), _hhmm(s["to"], "to")
                start = int(datetime(d.year, d.month, d.day, a // 60, a % 60, tzinfo=self.tz).timestamp() * 1000) if a < 1440 else self.local(d + timedelta(days=1))
                e = d + timedelta(days=1) if b <= a else d
                end = int(datetime(e.year, e.month, e.day, b // 60 if b < 1440 else 0, b % 60, tzinfo=self.tz).timestamp() * 1000) if b < 1440 else self.local(e + timedelta(days=1))
                out.append({"date": str(d), "name": s["name"], "name_ar": s.get("name_ar"), "index": i, "from_ms": start, "to_ms": end,
                            "from": ms_to_iso(start), "to": ms_to_iso(end)})
            d += timedelta(days=1)
        return sorted(out, key=lambda x: x["from_ms"])

    def shift_bounds(self, area_id: str, day: str, shift: str) -> dict:
        """One shift of an area by its date and name (its start and end)."""
        a = self.area(area_id)
        d = date.fromisoformat(day)
        sh = next((x for x in self.shift_instances(a["shifts"], d, d + timedelta(days=1)) if x["name"] == shift and x["date"] == day), None)
        if not sh:
            raise ApiError(404, "NOT_FOUND", "no such shift")
        return sh

    def current_shift(self, shifts: list[dict], now: int | None = None) -> dict | None:
        now = now or self.clock()
        today = datetime.fromtimestamp(now / 1000, self.tz).date()
        for s in self.shift_instances(shifts, today - timedelta(days=1), today + timedelta(days=1)):
            if s["from_ms"] <= now < s["to_ms"]:
                return s
        return None

    # ---------------------------------------------------------------- stops and counts
    async def stops(self, ln: dict, f: int, t: int) -> list[dict]:
        """Off periods of the running tag inside [f, t), clipped to it, with their reasons."""
        rows = await self.store.run(self.store.raw_series, [ln["running_tag"]], f, t, 500000)
        before = await self.store.run(self.store.last_before, ln["running_tag"], f)
        state = bool(before[1]) if before and before[1] is not None else True
        out, start = [], (f if not state else None)
        for _, ts, v, _vt, q in rows:
            if q < 192 or v is None:
                continue
            on = v > 0.5
            if not on and state:
                start = ts
            elif on and not state and start is not None:
                out.append((start, ts))
                start = None
            state = on
        if not state and start is not None:
            out.append((start, min(t, self.clock())))
        reasons = self.reasons()
        res = []
        for a, b in out:
            if b <= a:
                continue
            dur = (b - a) / 1000
            c = self.codes.get(f"{ln['line_id']}|{a}") or {}
            r = reasons.get(c.get("code")) or UNCODED
            res.append({"start_ms": a, "start": ms_to_iso(a), "end": ms_to_iso(b), "seconds": round(dur, 3), "micro": dur < ln["micro_stop_s"],
                        "code": c.get("code") or "uncoded", "reason": r["name"], "reason_ar": r.get("name_ar"), "planned": bool(r.get("planned")),
                        "note": c.get("note"), "coded_by": c.get("by"), "work_order": (self.stop_wos.get(f"{ln['line_id']}|{a}") or {}).get("wo_id")})
        return res

    async def counts(self, ln: dict, f: int, t: int) -> dict:
        def delta(tag):
            if not tag:
                return None
            a = self.store.last_before(tag, f + 1)            # the counter as it stood at the start (a reading at f counts)
            b = self.store.last_before(tag, t + 1)
            if not b or b[1] is None:
                return 0.0
            return max(0.0, b[1] - (a[1] if a and a[1] is not None else b[1]))
        total = await self.store.run(delta, ln["total_tag"])
        if ln.get("reject_tag"):
            rej = await self.store.run(delta, ln["reject_tag"])
            good = total - rej
        elif ln.get("good_tag"):
            good = await self.store.run(delta, ln["good_tag"])
            rej = total - good
        else:
            good, rej = total, 0.0
        return {"total": total, "good": good, "reject": rej}

    def _oee(self, ln, planned_s, down_s, counts) -> dict:
        run_s = planned_s - down_s
        cycle = 60.0 / ln["ideal_rate"]
        a = run_s / planned_s if planned_s > 0 else None
        p = (cycle * counts["total"]) / run_s if run_s > 0 else None
        q = counts["good"] / counts["total"] if counts["total"] > 0 else None
        oee = a * p * q if None not in (a, p, q) else None
        return {"planned_s": round(planned_s, 3), "downtime_s": round(down_s, 3), "run_s": round(run_s, 3), "availability": _r(a), "performance": _r(p),
                "quality": _r(q), "oee": _r(oee), **{k: round(v, 3) for k, v in counts.items()}, "ideal_cycle_s": round(cycle, 6)}

    async def shift_oee(self, ln: dict, s: dict) -> dict:
        end = min(s["to_ms"], self.clock())
        if end <= s["from_ms"]:
            return {**s, "future": True}
        if not await self.store.run(self.store.last_before, ln["running_tag"], end + 1):
            return {**s, "no_data": True}                # the line's signal had not been recorded yet: no OEE, not a zero
        st = await self.stops(ln, s["from_ms"], end)
        planned_stop = sum(x["seconds"] for x in st if x["planned"] and not x["micro"])
        down = sum(x["seconds"] for x in st if not x["planned"] and not x["micro"])
        micro = [x for x in st if x["micro"]]
        cnt = await self.counts(ln, s["from_ms"], end)
        res = self._oee(ln, (end - s["from_ms"]) / 1000 - planned_stop, down, cnt)
        return {**s, **res, "planned_stop_s": round(planned_stop, 3), "stops": len([x for x in st if not x["micro"]]), "micro_stops": len(micro),
                "micro_s": round(sum(x["seconds"] for x in micro), 3), "uncoded": len([x for x in st if x["code"] == "uncoded" and not x["micro"]]),
                "partial": end < s["to_ms"]}

    async def oee(self, line_id: str, f: date, t: date) -> dict:
        ln = self.lines.get(line_id)
        if not ln:
            raise ApiError(404, "NOT_FOUND", f"no line {line_id}")
        shifts = [await self.shift_oee(ln, s) for s in self.shift_instances(ln["shifts"], f, t)]
        done = [s for s in shifts if not s.get("future") and not s.get("no_data")]
        tot_c = {k: sum(s[k] for s in done) for k in ("total", "good", "reject")}
        total = self._oee(ln, sum(s["planned_s"] for s in done), sum(s["downtime_s"] for s in done), tot_c) if done else None
        losses: dict[str, dict] = {}
        for s in done:
            for x in await self.stops(ln, s["from_ms"], min(s["to_ms"], self.clock())):
                if x["micro"]:
                    key = "micro"
                    nm, na, pl = "Minor stops (speed loss)", "توقفات قصيرة (فاقد سرعة)", False
                else:
                    key, nm, na, pl = x["code"], x["reason"], x.get("reason_ar"), x["planned"]
                L = losses.setdefault(key, {"code": key, "reason": nm, "reason_ar": na, "planned": pl, "count": 0, "seconds": 0.0})
                L["count"] += 1
                L["seconds"] = round(L["seconds"] + x["seconds"], 3)
        days: dict[str, dict] = {}
        for s in done:
            d = days.setdefault(s["date"], {"date": s["date"], "planned_s": 0.0, "downtime_s": 0.0, "total": 0.0, "good": 0.0, "reject": 0.0})
            for k in ("planned_s", "downtime_s", "total", "good", "reject"):
                d[k] += s[k]
        day_rows = [{"date": d["date"], **self._oee(ln, d["planned_s"], d["downtime_s"], {k: d[k] for k in ("total", "good", "reject")})} for d in days.values()]
        return {"line_id": line_id, "name": ln["name"], "name_ar": ln.get("name_ar"), "unit": ln["unit"], "from": str(f), "to": str(t), "total": total, "shifts": shifts,
                "days": sorted(day_rows, key=lambda d: d["date"]), "losses": sorted(losses.values(), key=lambda x: -x["seconds"])}

    async def set_reason(self, line_id: str, start_ms: int, code: str, note: str | None, user: str) -> dict:
        ln = self.lines.get(line_id)
        if not ln:
            raise ApiError(404, "NOT_FOUND", f"no line {line_id}")
        if code not in self.reasons():
            raise ApiError(400, "BAD_REQUEST", f"no reason {code}")
        found = [x for x in await self.stops(ln, start_ms - 1, start_ms + 1) if x["start_ms"] == start_ms]
        before = await self.store.run(self.store.last_before, ln["running_tag"], start_ms + 1)
        if not found and not (before and before[0] == start_ms and (before[1] or 0) <= 0.5):
            raise ApiError(404, "NOT_FOUND", "no stop starts at that time")
        c = {"line_id": line_id, "start_ms": start_ms, "code": code, "note": _text(note, "note", 500) if note else None, "by": user, "at": ms_to_iso(self.clock())}
        key = f"{line_id}|{start_ms}"
        await self.store.run(lambda: self.store.save_production_doc("code", key, c, user))
        self.codes[key] = c
        return c

    async def stop_work_order(self, line_id: str, start_ms: int, data: dict, user: str) -> dict:
        """A work order for a stop (a breakdown): on the line's equipment, linked to the stop, once per stop."""
        ln = self.lines.get(line_id)
        if not ln:
            raise ApiError(404, "NOT_FOUND", f"no line {line_id}")
        key = f"{line_id}|{start_ms}"
        if key in self.stop_wos:
            raise ApiError(409, "EXISTS", f"work order #{self.stop_wos[key]['wo_id']} is already open for this stop", details=[self.stop_wos[key]["wo_id"]])
        found = [x for x in await self.stops(ln, start_ms - 1, self.clock()) if x["start_ms"] == start_ms]
        if not found:
            raise ApiError(404, "NOT_FOUND", "no stop starts at that time")
        x = found[0]
        data = data if isinstance(data, dict) else {}
        title = (data.get("title") or f"{ln['name']}: {x['reason'] if x['code'] != 'uncoded' else 'stopped'} at {ms_to_iso(start_ms)[11:16]}")[:160]
        wo = await self.platform.field.create({"title": title, "asset_id": data.get("asset_id") or ln.get("asset_id"), "priority": data.get("priority") or "high",
                                               "assignee": data.get("assignee"), "description": data.get("description")}, user,
                                              link={"kind": "stop", "line_id": line_id, "start_ms": start_ms})
        doc = {"wo_id": wo["wo_id"], "line_id": line_id, "start_ms": start_ms}
        await self.store.run(lambda: self.store.save_production_doc("stopwo", key, doc, user))
        self.stop_wos[key] = doc
        return wo

    # ---------------------------------------------------------------- the shift logbook
    def area(self, area_id: str) -> dict:
        if area_id in self.lines:
            ln = self.lines[area_id]
            return {"area_id": area_id, "name": ln["name"], "name_ar": ln.get("name_ar"), "asset_id": ln.get("asset_id"), "shifts": ln["shifts"], "line": True}
        a = next((a for a in self.settings["areas"] if a["area_id"] == area_id), None)
        if not a:
            raise ApiError(404, "NOT_FOUND", f"no line or area {area_id}")
        return {**a, "line": False}

    def areas(self) -> list[dict]:
        return [self.area(l) for l in sorted(self.lines)] + [{**a, "line": False} for a in self.settings["areas"]]

    async def add_entry(self, doc: dict, user: str) -> dict:
        if not isinstance(doc, dict):
            raise ApiError(400, "BAD_REQUEST", "an entry is an object")
        a = self.area(str(doc.get("area") or ""))
        sh = self.current_shift(a["shifts"])
        if doc.get("date") and doc.get("shift"):
            sh = next((s for s in self.shift_instances(a["shifts"], date.fromisoformat(doc["date"]), date.fromisoformat(doc["date"]) + timedelta(days=1))
                       if s["name"] == doc["shift"]), None)
        if not sh:
            raise ApiError(400, "BAD_REQUEST", "no shift now: give date and shift")
        e = {"entry_id": uuid.uuid4().hex[:12], "area": a["area_id"], "date": sh["date"], "shift": sh["name"], "text": _text(doc.get("text"), "text", 4000, required=True),
             "shift_from_ms": sh["from_ms"], "issue": bool(doc.get("issue")), "closed": None, "created": ms_to_iso(self.clock()), "author": user}
        await self.store.run(lambda: self.store.save_production_doc("entry", e["entry_id"], e, user))
        self.entries[e["entry_id"]] = e
        return e

    async def close_issue(self, entry_id: str, note: str | None, user: str) -> dict:
        e = self.entries.get(entry_id)
        if not e:
            raise ApiError(404, "NOT_FOUND", f"no entry {entry_id}")
        if not e["issue"] or e["closed"]:
            raise ApiError(409, "NOT_OPEN", "not an open issue")
        e["closed"] = {"by": user, "at": ms_to_iso(self.clock()), "at_ms": self.clock(), "note": _text(note, "note", 500) if note else None}
        await self.store.run(lambda: self.store.save_production_doc("entry", entry_id, e, user))
        return e

    async def save_draft(self, area_id: str, day: str, shift: str, draft: dict, user: str) -> dict:
        """The handover text of a shift, drafted by the assistant (step 6.3) or typed; edited until the handover is signed."""
        self.area(area_id)
        key = f"{area_id}|{day}|{shift}"
        if key in self.signoffs:
            raise ApiError(409, "SIGNED", "the handover is already signed")
        text = _text(draft.get("text"), "text", 6000, required=True)
        d = {**{k: draft.get(k) for k in ("lang", "by", "unverified", "generated", "generated_by") if draft.get(k) is not None},
             "area": area_id, "date": day, "shift": shift, "text": text, "edited_by": draft.get("edited_by"), "saved": ms_to_iso(self.clock())}
        await self.store.run(lambda: self.store.save_production_doc("draft", key, d, user))
        self.drafts[key] = d
        return d

    async def edit_draft(self, area_id: str, day: str, shift: str, text: str, user: str) -> dict:
        key = f"{area_id}|{day}|{shift}"
        cur = self.drafts.get(key) or {}
        return await self.save_draft(area_id, day, shift, {**cur, "text": text, "edited_by": user}, user)

    async def sign(self, area_id: str, day: str, shift: str, user: str) -> dict:
        a = self.area(area_id)
        sh = next((s for s in self.shift_instances(a["shifts"], date.fromisoformat(day), date.fromisoformat(day) + timedelta(days=1)) if s["name"] == shift), None)
        if not sh:
            raise ApiError(404, "NOT_FOUND", "no such shift")
        if sh["to_ms"] > self.clock() + 2 * 3_600_000:
            raise ApiError(409, "TOO_EARLY", "the shift is not over yet")
        key = f"{area_id}|{day}|{shift}"
        if key in self.signoffs:
            raise ApiError(409, "SIGNED", f"already signed by {self.signoffs[key]['signed_by']}")
        s = {"area": area_id, "date": day, "shift": shift, "signed_by": user, "at": ms_to_iso(self.clock())}
        if key in self.drafts:                         # the handover text as it stood when signed
            s["handover"] = self.drafts[key]["text"]
        await self.store.run(lambda: self.store.save_production_doc("signoff", key, s, user))
        self.signoffs[key] = s
        return s

    async def shift_view(self, area_id: str, day: str | None = None, shift: str | None = None) -> dict:
        """The logbook of one shift: its entries, the open issues carried over, the summary, the sign-off."""
        a = self.area(area_id)
        if day and shift:
            sh = next((s for s in self.shift_instances(a["shifts"], date.fromisoformat(day), date.fromisoformat(day) + timedelta(days=1)) if s["name"] == shift), None)
        else:
            sh = self.current_shift(a["shifts"])
            if not sh:                               # between shifts: the last one
                today = datetime.fromtimestamp(self.clock() / 1000, self.tz).date()
                past = [s for s in self.shift_instances(a["shifts"], today - timedelta(days=7), today + timedelta(days=1)) if s["from_ms"] <= self.clock()]
                sh = past[-1] if past else None
        if not sh:
            raise ApiError(404, "NOT_FOUND", "no such shift")
        mine = [e for e in self.entries.values() if e["area"] == area_id and e["date"] == sh["date"] and e["shift"] == sh["name"]]
        # issues raised in an earlier shift and still open when this one started (open now, or closed since: shown as closed)
        carried = [e for e in self.entries.values() if e["area"] == area_id and e["issue"] and e.get("shift_from_ms", 0) < sh["from_ms"]
                   and (not e["closed"] or e["closed"].get("at_ms", 0) >= sh["from_ms"])]
        end = min(sh["to_ms"], self.clock())
        summary = await self.summary(a, sh["from_ms"], end)
        if a["line"] and end > sh["from_ms"] and not (o := await self.shift_oee(self.lines[area_id], sh)).get("no_data"):
            ln = self.lines[area_id]
            summary["production"] = {k: o.get(k) for k in ("total", "good", "reject", "availability", "performance", "quality", "oee", "downtime_s", "planned_s", "stops", "uncoded")}
            summary["stops"] = [x for x in await self.stops(ln, sh["from_ms"], end) if not x["micro"]]
        all_sh = self.shift_instances(a["shifts"], date.fromisoformat(sh["date"]) - timedelta(days=1), date.fromisoformat(sh["date"]) + timedelta(days=2))
        i = next(k for k, s in enumerate(all_sh) if s["from_ms"] == sh["from_ms"])
        nb = lambda s: {"date": s["date"], "name": s["name"]} if s else None            # noqa: E731
        return {"area": a, "shift": sh, "entries": sorted(mine, key=lambda e: e["created"]), "carried": sorted(carried, key=lambda e: e["created"]),
                "summary": summary, "signoff": self.signoffs.get(f"{area_id}|{sh['date']}|{sh['name']}"),
                "draft": self.drafts.get(f"{area_id}|{sh['date']}|{sh['name']}"),
                "previous": nb(all_sh[i - 1] if i > 0 else None), "next": nb(all_sh[i + 1] if i + 1 < len(all_sh) else None)}

    async def summary(self, a: dict, f: int, t: int) -> dict:
        """Alarms and work orders of the shift (under the area's asset when it has one)."""
        if t <= f:
            return {"alarms": 0, "alarms_by_priority": {}, "work_orders_opened": 0, "work_orders_closed": 0}
        names = await self.store.run(self.store.asset_names)
        under = None
        if a.get("asset_id"):
            root = a["asset_id"]
            under = {x for x in names if self._under(names, x, root) or x == root}
        ev = await self.store.run(self.store.alarm_event_rows, f, t)
        acts = [e for e in ev if e[5] == "active" and (under is None or e[3] in under)]
        by: dict[str, int] = {}
        for e in acts:
            by[e[4]] = by.get(e[4], 0) + 1
        wos = await self.store.run(lambda: self.store.work_orders(from_ms=f, to_ms=t, limit=2000))
        wos = [w for w in wos if under is None or w.get("asset_id") in under]
        return {"alarms": len(acts), "alarms_by_priority": by, "work_orders_opened": sum(f <= w["created_ms"] < t for w in wos),
                "work_orders_closed": sum(bool(w.get("closed_ms")) and f <= w["closed_ms"] < t for w in wos)}

    @staticmethod
    def _under(names: dict, asset: str, root: str) -> bool:
        seen, p = 0, names.get(asset, (None, None, None))[1]
        while p and seen < 50:
            if p == root:
                return True
            p = names.get(p, (None, None, None))[1]
            seen += 1
        return False


def _r(v, n=6):
    return None if v is None else round(v, n)
