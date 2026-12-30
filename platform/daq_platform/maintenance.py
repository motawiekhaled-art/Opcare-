"""Condition-based maintenance (roadmap step 4.1): maintenance plans on templates or assets, triggers from run hours,
starts, counters, the calendar and the equipment's condition (a threshold, and its trend projected to the limit), a
due list, and work orders opened by themselves when a trigger is reached — the work orders of step 2.4, done from the
technician app; closing one starts the plan's next interval.

Plan  {plan_id, name, name_ar, applies_to: {template} | {assets: [...]}, task: {title, title_ar, description, checklist,
       priority, assignee}, triggers: [...], auto_work_order: true, soon_pct: 90}
Triggers (each measured since the plan was last done on the asset):
       {kind: "run_hours", role, every}          hours a status role was on (or the increase of a counter role in h)
       {kind: "starts", role, every}             times a status role went from off to on
       {kind: "usage", role, every, unit, rate}  the increase of a counter role (rate: true — a rate integrated over time,
                                                 e.g. m³/h → m³)
       {kind: "calendar", every_days}            days
       {kind: "condition", role, op: ">"|"<", limit, agg: "avg"|"max", window_hours, trend_days, lead_days,
        ignore_below}                            the role's value over the last hours against the limit; and its daily
                                                 values' straight-line trend over the last days, projected to the limit:
                                                 due when the limit would be reached within lead_days
State per plan and asset: {last_done (time), done_by, work_order}; a work order the plan opened, closed as done, starts
the next interval.
"""
from __future__ import annotations

import asyncio

from .energy import _id, _num, _text
from .services import ApiError
from .store import iso_to_ms, ms_to_iso, now_ms

KINDS = ("run_hours", "starts", "usage", "calendar", "condition")
HOUR, DAY = 3_600_000, 86_400_000
PRIORITIES = ("critical", "high", "medium", "low")
DUE_DAYS = {"critical": 1, "high": 3, "medium": 7, "low": 14}      # a plan's work order is on time when done within these days


def check_plan(doc: dict) -> dict:
    if not isinstance(doc, dict):
        raise ApiError(400, "BAD_REQUEST", "a plan is an object")
    p = {"plan_id": _id(doc.get("plan_id"), "plan_id"), "name": _text(doc.get("name"), "name", required=True), "name_ar": _text(doc.get("name_ar"), "name_ar"),
         "auto_work_order": doc.get("auto_work_order", True) is not False, "soon_pct": _num(doc.get("soon_pct", 90), "soon_pct", 1)}
    a = doc.get("applies_to") or {}
    if a.get("template"):
        p["applies_to"] = {"template": _text(a["template"], "applies_to.template", 100)}
    elif isinstance(a.get("assets"), list) and a["assets"]:
        p["applies_to"] = {"assets": [str(x) for x in a["assets"]][:200]}
    else:
        raise ApiError(400, "BAD_REQUEST", "applies_to: {template} or {assets: [...]}")
    t = doc.get("task") or {}
    p["task"] = {"title": _text(t.get("title"), "task.title", 160, required=True), "title_ar": _text(t.get("title_ar"), "task.title_ar", 160),
                 "description": _text(t.get("description"), "task.description", 2000),
                 "checklist": [str(x)[:200] for x in (t.get("checklist") or [])][:30],
                 "priority": t.get("priority") if t.get("priority") in PRIORITIES else "medium", "assignee": _text(t.get("assignee"), "task.assignee", 60)}
    p["task"]["due_days"] = _num(t.get("due_days", DUE_DAYS[p["task"]["priority"]]), "task.due_days", 0.04)     # Gate 4: on time = done within these days
    trs = doc.get("triggers")
    if not isinstance(trs, list) or not 1 <= len(trs) <= 6:
        raise ApiError(400, "BAD_REQUEST", "triggers: from 1 to 6")
    p["triggers"] = []
    for i, x in enumerate(trs):
        w = f"trigger {i + 1}"
        if not isinstance(x, dict) or x.get("kind") not in KINDS:
            raise ApiError(400, "BAD_REQUEST", f"{w}: kind is one of {', '.join(KINDS)}")
        k = x["kind"]
        tr = {"kind": k}
        if k != "calendar":
            tr["role"] = _text(x.get("role"), f"{w}: role", 60, required=True)
        if k in ("run_hours", "starts", "usage"):
            tr["every"] = _num(x.get("every"), f"{w}: every", 0.001)
        if k == "usage":
            tr["unit"] = _text(x.get("unit"), f"{w}: unit", 20)
            tr["rate"] = bool(x.get("rate"))
        if k == "calendar":
            tr["every_days"] = _num(x.get("every_days"), f"{w}: every_days", 1)
        if k == "condition":
            if x.get("op") not in (">", "<"):
                raise ApiError(400, "BAD_REQUEST", f"{w}: op > or <")
            tr.update(op=x["op"], limit=_num(x.get("limit"), f"{w}: limit"), agg=x.get("agg") if x.get("agg") in ("avg", "max") else "avg",
                      window_hours=_num(x.get("window_hours", 2), f"{w}: window_hours", 0.25), trend_days=int(_num(x.get("trend_days", 0), f"{w}: trend_days", 0)),
                      lead_days=_num(x.get("lead_days", 14), f"{w}: lead_days", 0), ignore_below=_num(x.get("ignore_below"), f"{w}: ignore_below", allow_none=True))
            if tr["trend_days"] and tr["trend_days"] < 3:
                raise ApiError(400, "BAD_REQUEST", f"{w}: trend_days, 0 (no trend) or at least 3")
        p["triggers"].append(tr)
    return p


def trend(points: list[tuple[float, float]]) -> tuple[float, float] | None:
    """Least-squares line through (day, value): (slope per day, value at the last day)."""
    if len(points) < 3:
        return None
    n = len(points)
    mx, my = sum(x for x, _ in points) / n, sum(y for _, y in points) / n
    sxx = sum((x - mx) ** 2 for x, _ in points)
    if sxx == 0:
        return None
    b = sum((x - mx) * (y - my) for x, y in points) / sxx
    return b, my + b * (points[-1][0] - mx)


class MaintenanceService:
    def __init__(self, store, platform, clock=now_ms):
        self.store, self.platform, self.clock = store, platform, clock
        self.plans: dict[str, dict] = {}
        self.state: dict[str, dict] = {}            # "plan|asset" -> {last_done, done_by, work_order}
        self._task = None
        self.stats = {"checks": 0, "opened": 0}

    async def load(self) -> None:
        self.plans = {d["_id"]: {k: v for k, v in d.items() if k != "_id"} for d in await self.store.run(self.store.maintenance_docs, "plan")}
        self.state = {d["_id"]: {k: v for k, v in d.items() if k != "_id"} for d in await self.store.run(self.store.maintenance_docs, "state")}

    # ---------------------------------------------------------------- definitions
    async def save_plan(self, doc: dict, user: str, plan_id: str | None = None) -> dict:
        if isinstance(doc, dict) and plan_id:
            doc = {**doc, "plan_id": plan_id}
        p = check_plan(doc)
        p["updated"], p["updated_by"] = ms_to_iso(self.clock()), user
        await self.store.run(lambda: self.store.save_maintenance_doc("plan", p["plan_id"], p, user))
        self.plans[p["plan_id"]] = p
        return p

    async def delete_plan(self, plan_id: str) -> None:
        if plan_id not in self.plans:
            raise ApiError(404, "NOT_FOUND", f"no plan {plan_id}")
        await self.store.run(self.store.delete_maintenance_doc, "plan", plan_id)
        del self.plans[plan_id]

    async def set_done(self, plan_id: str, asset_id: str, when_ms: int | None, user: str, work_order: int | None = None, note: str | None = None) -> dict:
        if plan_id not in self.plans:
            raise ApiError(404, "NOT_FOUND", f"no plan {plan_id}")
        key = f"{plan_id}|{asset_id}"
        s = {"plan_id": plan_id, "asset_id": asset_id, "last_done": ms_to_iso(when_ms or self.clock()), "done_by": user, "work_order": work_order,
             "note": _text(note, "note", 500) if note else None}
        await self.store.run(lambda: self.store.save_maintenance_doc("state", key, s, user))
        self.state[key] = s
        return s

    async def assets_of(self, p: dict) -> list[dict]:
        assets = await self.store.run(self.store.list_assets)
        if p["applies_to"].get("template"):
            return [a for a in assets if a.get("template") == p["applies_to"]["template"]]
        ids = set(p["applies_to"]["assets"])
        return [a for a in assets if a["asset_id"] in ids]

    # ---------------------------------------------------------------- measuring
    async def evaluate(self, p: dict, asset: dict, bindings: dict, now: int | None = None) -> dict:
        now = now or self.clock()
        key = f"{p['plan_id']}|{asset['asset_id']}"
        st = self.state.get(key) or {}
        since = iso_to_ms(st["last_done"]) if st.get("last_done") else iso_to_ms(p.get("updated") or ms_to_iso(now - 30 * DAY))
        rep = self.platform.reports
        out = []
        for tr in p["triggers"]:
            r = {"kind": tr["kind"], "role": tr.get("role"), "since": ms_to_iso(since)}
            tag = bindings.get(tr.get("role") or "")
            if tr["kind"] != "calendar" and not tag:
                r.update(status="unbound", pct=None, detail=f"no tag bound to the role {tr.get('role')}")
                out.append(r)
                continue
            r["tag"] = tag
            if tr["kind"] == "calendar":
                used, every = (now - since) / DAY, tr["every_days"]
                r.update(used=round(used, 2), every=every, unit="d", next_due=ms_to_iso(since + int(every * DAY)))
            elif tr["kind"] in ("run_hours", "starts", "usage"):
                if tr["kind"] == "starts":
                    used = float((await self.store.run(self.store.bool_starts, [tag], since, now)).get(tag, 0))
                    unit = "starts"
                else:
                    agg = (await rep.aggregate([tag], since, now)).get(tag)
                    info = (await self.store.run(self.store.tag_info, [tag])).get(tag, {})
                    is_bool = info.get("data_type") == "bool"
                    if tr["kind"] == "run_hours":
                        used = (await self.hours_on(tag, since, now)) if is_bool else (rep.value(agg, "delta", 0) or 0.0)
                        unit = "h"
                    else:
                        used = (await self.integral(tag, since, now)) if tr.get("rate") else (rep.value(agg, "delta", 0) or 0.0)
                        unit = tr.get("unit") or info.get("unit") or ""
                every = tr["every"]
                r.update(used=round(used, 3), every=every, unit=unit)
                # when it will be due at the recent pace
                days = max((now - since) / DAY, 1e-9)
                pace = used / days
                ahead = max(every - used, 0) / pace if pace > 0 else None      # days
                # a machine that hardly runs (a standby generator) has no foreseeable date: none rather than year 15000
                r["next_due"] = ms_to_iso(now + int(ahead * DAY)) if ahead is not None and ahead <= 36_500 else None
            else:
                # only what was measured since the plan was last done (a bearing replaced starts afresh)
                agg = (await rep.aggregate([tag], max(now - int(tr["window_hours"] * HOUR), since), now)).get(tag) or {} if now > since else {}
                val = agg.get(tr["agg"])
                hit = val is not None and (val > tr["limit"] if tr["op"] == ">" else val < tr["limit"])
                r.update(value=None if val is None else round(val, 4), limit=tr["limit"], op=tr["op"], unit=(await self.store.run(self.store.tag_info, [tag])).get(tag, {}).get("unit"))
                r["projected"] = None
                if tr["trend_days"]:
                    rows = await self.store.run(self.store.rollups, "rollup_1d", [tag], max(now - tr["trend_days"] * DAY, since - DAY), now)
                    pts = []
                    for _, b, n, s, mn, mx, *_rest in rows:
                        if b + DAY <= since:
                            continue
                        v = (s / n if n else None) if tr["agg"] == "avg" else mx
                        if v is None or (tr.get("ignore_below") is not None and v < tr["ignore_below"]):
                            continue
                        pts.append(((b - now) / DAY, v))
                    t_ = trend(pts)
                    if t_:
                        slope, at_now = t_
                        r.update(slope_per_day=round(slope, 5), trend_value=round(at_now, 4))
                        gap = tr["limit"] - at_now
                        if ((tr["op"] == ">" and slope > 0 and gap > 0) or (tr["op"] == "<" and slope < 0 and gap < 0)) and gap / slope <= 3650:
                            d = gap / slope                     # a nearly flat trend reaches its limit beyond 10 years: not projected
                            r["projected"] = ms_to_iso(now + int(d * DAY))
                            r["days_to_limit"] = round(d, 1)
                        elif (tr["op"] == ">" and gap <= 0) or (tr["op"] == "<" and gap >= 0):
                            r["days_to_limit"] = 0.0
                predicted = r.get("days_to_limit") is not None and r["days_to_limit"] <= tr["lead_days"]
                r["status"] = "due" if hit or predicted else "ok"
                r["reason"] = "limit" if hit else ("trend" if predicted else None)
                r["pct"] = None if val is None or not tr["limit"] else round(val / tr["limit"] * 100, 1)
                out.append(r)
                continue
            pct = r["used"] / r["every"] * 100
            r["pct"] = round(pct, 1)
            r["status"] = "overdue" if pct >= 110 else "due" if pct >= 100 else "soon" if pct >= p.get("soon_pct", 90) else "ok"
            out.append(r)
        order = ["overdue", "due", "soon", "ok", "unbound"]
        status = min((x["status"] for x in out), key=order.index) if out else "ok"
        return {"plan_id": p["plan_id"], "plan": p["name"], "plan_ar": p.get("name_ar"), "asset_id": asset["asset_id"], "asset": asset["name"],
                "asset_ar": asset.get("name_ar"), "status": status, "triggers": out, "last_done": st.get("last_done"), "done_by": st.get("done_by"),
                "work_order": st.get("open_work_order"), "since": ms_to_iso(since)}

    async def hours_on(self, tag: str, f: int, t: int, hold_h: float = 12) -> float:
        """Hours a status was on in [f, t), from its readings: each reading's state holds until the next one, so a
        signal sent only when it changes (report by exception) is counted whole; a state with no reading for more
        than hold_h hours stops counting there, so a gap in the data is not filled with a guess."""
        rows = await self.store.run(self.store.raw_series, [tag], f, t, 1_000_000)
        last = await self.store.run(self.store.last_before, tag, f)
        hold = int(hold_h * HOUR)
        total, ts, on = 0, (last[0] if last else None), bool(last and last[1] and last[1] > 0.5)
        for _, rts, v, _vt, q in rows:
            if q < 192 or v is None:
                continue
            if on and ts is not None:
                total += max(0, min(rts, ts + hold) - max(ts, f))
            ts, on = rts, v > 0.5
        if on and ts is not None:
            total += max(0, min(t, ts + hold) - max(ts, f))
        return total / HOUR

    async def integral(self, tag: str, f: int, t: int) -> float:
        """Σ hourly average × the part of the hour inside [f, t): hours on for a status, m³ for m³/h — counting only the
        hours with readings, so a gap in the data is not filled with a guess."""
        await self.store.run(self.store.flush_rollups)
        rows = await self.store.run(self.store.rollups, "rollup_1h", [tag], f - HOUR, t)
        total = 0.0
        for _, b, n, s, *_rest in rows:
            part = (min(b + HOUR, t) - max(b, f)) / HOUR
            if n and part > 0:
                total += s / n * part
        return total

    async def due_list(self, plan_id: str | None = None, asset_id: str | None = None) -> list[dict]:
        rows = []
        tags = await self.store.run(self.store.asset_tags, None)
        open_wos = await self.store.run(lambda: self.store.work_orders(state="open", limit=2000))
        open_by = {(w.get("maintenance") or {}).get("key"): w["wo_id"] for w in open_wos if w.get("maintenance")}
        for p in self.plans.values():
            if plan_id and p["plan_id"] != plan_id:
                continue
            for a in await self.assets_of(p):
                if asset_id and a["asset_id"] != asset_id:
                    continue
                bindings = {b["role"]: b["tag_id"] for b in tags.get(a["asset_id"], [])}
                r = await self.evaluate(p, a, bindings)
                r["work_order"] = open_by.get(f"{p['plan_id']}|{a['asset_id']}")
                rows.append(r)
        order = ["overdue", "due", "soon", "ok", "unbound"]
        return sorted(rows, key=lambda r: (order.index(r["status"]), r["plan"], r["asset"]))

    # ---------------------------------------------------------------- work orders
    async def check(self) -> dict:
        """Close the loop: a plan's work order done starts the next interval; a trigger reached opens a work order."""
        self.stats["checks"] += 1
        opened, reset = [], []
        wos = await self.store.run(lambda: self.store.work_orders(limit=2000))
        for w in wos:
            m = w.get("maintenance")
            if not m or w["state"] != "done":
                continue
            key = m["key"]
            st = self.state.get(key) or {}
            if st.get("work_order") == w["wo_id"]:
                continue
            closed = w.get("closed") or w.get("updated")
            if closed and st.get("last_done") and iso_to_ms(closed) <= iso_to_ms(st["last_done"]):
                continue                                   # an older work order: the plan has been done since
            closer = next((x["by"] for x in reversed(w.get("log") or []) if x.get("kind") == "state" and x.get("text") == "done"), w.get("assignee") or "technician")
            await self.set_done(m["plan_id"], m["asset_id"], iso_to_ms(closed) if closed else None, closer, w["wo_id"], (w.get("result") or "")[:500])
            reset.append(key)
        for r in await self.due_list():
            p = self.plans[r["plan_id"]]
            if r["status"] not in ("due", "overdue") or r["work_order"] or not p.get("auto_work_order", True):
                continue
            why = [t for t in r["triggers"] if t["status"] in ("due", "overdue")]
            reason = "; ".join(self.reason_text(t) for t in why)
            title = f"{p['task']['title']} – {r['asset']}"
            prio = "high" if any(t["kind"] == "condition" for t in why) else p["task"]["priority"]
            due_days = min(p["task"].get("due_days", DUE_DAYS[p["task"]["priority"]]), DUE_DAYS[prio])
            doc = {"title": title[:160], "asset_id": r["asset_id"], "priority": prio,
                   "assignee": p["task"].get("assignee") or "maintenance", "description": "\n".join(filter(None, [p["task"].get("description"), reason,
                   *(f"☐ {c}" for c in p["task"].get("checklist") or [])]))[:2000]}
            wo = await self.platform.field.create({**doc, "maintenance": {"plan_id": p["plan_id"], "asset_id": r["asset_id"], "key": f"{p['plan_id']}|{r['asset_id']}",
                                                                          "triggers": why, "title_ar": p["task"].get("title_ar"), "due_days": due_days,
                                                                          "due": ms_to_iso(self.clock() + int(due_days * DAY))}}, "maintenance-plan")
            opened.append(wo["wo_id"])
            self.stats["opened"] += 1
            await self.store.run(self.store.audit, "maintenance-plan", "maintenance.work_order", r["asset_id"], f"#{wo['wo_id']} {p['plan_id']}: {reason}"[:500])
        return {"opened": opened, "reset": reset}

    @staticmethod
    def reason_text(t: dict) -> str:
        if t["kind"] == "condition":
            if t.get("reason") == "limit":
                return f"{t['role']} {t['value']} {t.get('unit') or ''} {t['op']} {t['limit']}".replace("  ", " ")
            return f"{t['role']} trend reaches {t['limit']} {t.get('unit') or ''} in {t.get('days_to_limit')} days".replace("  ", " ")
        return f"{t['kind'].replace('_', ' ')}: {t['used']:g} of {t['every']:g} {t.get('unit') or ''}".strip()

    async def history(self, asset_id: str) -> dict:
        wos = await self.store.run(lambda: self.store.work_orders(limit=2000))
        mine = [w for w in wos if (w.get("asset_id") == asset_id)]
        return {"asset_id": asset_id, "work_orders": mine[:200], "plans": [s for k, s in self.state.items() if s["asset_id"] == asset_id]}

    def start(self, every_s: float = 300) -> None:
        async def loop():
            while True:
                await asyncio.sleep(every_s)
                try:
                    await self.check()
                except Exception as exc:                   # pragma: no cover - keep checking
                    print(f"maintenance check failed: {exc!r}", flush=True)
        self._task = asyncio.create_task(loop())

    async def stop(self) -> None:
        if self._task:
            self._task.cancel()
            await asyncio.gather(self._task, return_exceptions=True)
