"""The operations assistant (roadmap step 6.3): questions in plain language, in Arabic or English, answered from the
platform's own data; and the shift handover drafted into the logbook.

How an answer is made
    The language model gets the question and a set of read-only tools over the platform (TOOLS): the time and the
    shifts, finding equipment and tags, latest values, history, alarms (active and their journal), work orders,
    maintenance due, insights and forecasts, failure risk, energy use, carbon, OEE and the shift logbook. It calls them
    as it needs (at most `max_steps` rounds) and answers. There is no tool that writes or commands anything: the
    assistant cannot open a valve, acknowledge an alarm or change a setting, and says where that is done.

    Every number in the answer is then looked for in what the tools returned (allowing for rounding); numbers that are
    not are listed as unverified and shown to the person with a warning. The tools the answer used are its sources.

Models (settings "assistant")
    anthropic   Claude through the Messages API (api.anthropic.com or a gateway): `model`, the key in the secret
                `api_key_secret` (default assistant-api-key).
    openai      any OpenAI-compatible chat-completions server with tool calling, e.g. an on-premise vLLM, Ollama or
                llama.cpp server: `base_url`, `model`, optionally a key. Nothing leaves the site.
    A site without either still gets drafted handovers (from the facts, without the model's prose).

Shift handover drafts
    At the end of a shift (or on request) the facts of the shift are gathered (alarms with what they were, work orders
    opened and closed, the logbook notes and open issues, insights and high failure risks raised during the shift) and
    the model writes the handover from them in the shift's language; without a model, the facts are set out as a list.
    The draft is saved in the logbook (production doc "draft"); the shift lead edits it and signs the handover, which
    keeps the signed text.
"""
from __future__ import annotations

import asyncio
import json
import logging
import math
import re
import time
import urllib.error
import urllib.request
import uuid
from datetime import date, datetime, timedelta, timezone

from .services import ApiError
from .tenancy import ALL, alarm_visible, insight_visible
from .store import iso_to_ms, ms_to_iso, now_ms
from .security import web_url

log = logging.getLogger("daq_platform.assistant")

H, D = 3_600_000, 86_400_000
DEFAULTS = {"enabled": True, "provider": "anthropic", "model": "claude-sonnet-5-5", "base_url": "https://api.anthropic.com",
            "api_key_secret": "assistant-api-key", "max_steps": 8, "timeout_s": 90, "max_tokens": 1500}
ARABIC_DIGITS = str.maketrans("٠١٢٣٤٥٦٧٨٩٫", "0123456789.")


# ---------------------------------------------------------------------------------------------- time
def _tz(platform):
    return platform.store.tz or timezone.utc


def parse_time(v, tz, default: int | None = None) -> int:
    """ISO date or date-time in the site's time zone (or with an offset / Z), or epoch ms."""
    if v is None or v == "":
        if default is None:
            raise ApiError(400, "BAD_REQUEST", "a time is needed")
        return default
    if isinstance(v, (int, float)):
        return int(v)
    s = str(v).strip().replace(" ", "T")
    try:
        if len(s) == 10:
            return int(datetime.combine(date.fromisoformat(s), datetime.min.time(), tzinfo=tz).timestamp() * 1000)
        dt = datetime.fromisoformat(s.replace("Z", "+00:00"))
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=tz)
        return int(dt.timestamp() * 1000)
    except ValueError:
        raise ApiError(400, "BAD_REQUEST", f"not a time: {v} (use 2026-12-21 or 2026-12-21T06:00)") from None


def local(ms, tz) -> str | None:
    """Epoch ms or an ISO time, as the site's local time."""
    if ms is None or ms == "":
        return None
    if isinstance(ms, str):
        ms = iso_to_ms(ms)
    return datetime.fromtimestamp(ms / 1000, tz).strftime("%Y-%m-%d %H:%M")


def _r(v, n=3):
    if v is None or (isinstance(v, float) and (math.isnan(v) or math.isinf(v))):
        return None
    return round(v, n) if isinstance(v, float) else v


# ---------------------------------------------------------------------------------------------- tools
TOOLS = [
    {"name": "now", "description": "The current local date and time at the site, the time zone, and the shifts of each logbook area now.",
     "input_schema": {"type": "object", "properties": {}}},
    {"name": "find", "description": "Find equipment (assets) and tags by words in their names or ids, in English or Arabic (e.g. 'tank 1', 'pump P-2', 'مضخة', 'chiller', 'gate'). Returns assets with their bound signals (role, tag id, unit, latest value) and matching tags.",
     "input_schema": {"type": "object", "properties": {"query": {"type": "string"}, "limit": {"type": "integer", "default": 15}}, "required": ["query"]}},
    {"name": "latest", "description": "The latest value, quality and time of one or more tags.",
     "input_schema": {"type": "object", "properties": {"tags": {"type": "array", "items": {"type": "string"}}}, "required": ["tags"]}},
    {"name": "history", "description": "A tag's history between two local times. agg: avg, min, max, first, last, delta (a counter's increase, e.g. energy or volume), hours_on (hours an on/off signal was on), starts (times it switched on). interval: none (one figure), hour or day (a series). Times are local (YYYY-MM-DD or YYYY-MM-DDTHH:MM).",
     "input_schema": {"type": "object", "properties": {"tag": {"type": "string"}, "from": {"type": "string"}, "to": {"type": "string"},
                                                       "agg": {"type": "string", "enum": ["avg", "min", "max", "first", "last", "delta", "hours_on", "starts"]},
                                                       "interval": {"type": "string", "enum": ["none", "hour", "day"], "default": "none"}},
                      "required": ["tag", "from", "to", "agg"]}},
    {"name": "alarms_active", "description": "Alarms that are active or not yet acknowledged now, with priority, equipment, message and since when. Optionally only for words in the equipment or tag (asset) or one priority.",
     "input_schema": {"type": "object", "properties": {"asset": {"type": "string"}, "priority": {"type": "string", "enum": ["critical", "high", "medium", "low"]}}}},
    {"name": "alarm_history", "description": "The alarm journal between two local times: each alarm coming on, clearing, acknowledged (by whom), shelved, comments; and counts by alarm and priority. Optionally for an asset id or tag id.",
     "input_schema": {"type": "object", "properties": {"from": {"type": "string"}, "to": {"type": "string"}, "asset": {"type": "string"}, "tag": {"type": "string"},
                                                       "event": {"type": "string", "enum": ["active", "cleared", "ack", "shelved", "comment"]}}, "required": ["from", "to"]}},
    {"name": "work_orders", "description": "Work orders: state (requested, open, in_progress, done, cancelled, or all), optionally on an asset id, opened or closed between two local times.",
     "input_schema": {"type": "object", "properties": {"state": {"type": "string"}, "asset": {"type": "string"}, "from": {"type": "string"}, "to": {"type": "string"}}}},
    {"name": "maintenance_due", "description": "The maintenance plans' due list: each plan on each asset with its status (overdue, due, soon, ok) and how far each trigger has got (run hours, starts, usage, calendar, condition).",
     "input_schema": {"type": "object", "properties": {"asset": {"type": "string"}, "only_attention": {"type": "boolean", "default": True}}}},
    {"name": "insights", "description": "Anomaly insights (values out of pattern, stuck, drifting, leaks, network losses, tanks/bearings/bins heading for a limit) and tomorrow's energy forecasts.",
     "input_schema": {"type": "object", "properties": {"state": {"type": "string", "enum": ["open", "all"], "default": "open"}}}},
    {"name": "failure_risk", "description": "Predicted failure risk in the next 30 days per piece of equipment (pumps, chillers, AHUs, transformers, lifts, barriers) with health and reasons; optionally one asset id.",
     "input_schema": {"type": "object", "properties": {"asset": {"type": "string"}}}},
    {"name": "energy_usage", "description": "Energy and utility use per meter (electricity kWh, water m³, gas) between two local dates, with cost from the tariffs; the list of meters if none named.",
     "input_schema": {"type": "object", "properties": {"from": {"type": "string"}, "to": {"type": "string"}, "meter": {"type": "string"}}, "required": ["from", "to"]}},
    {"name": "carbon", "description": "Greenhouse-gas inventory (Scope 1, 2, 3 in t CO2e) between two local dates, by month.",
     "input_schema": {"type": "object", "properties": {"from": {"type": "string"}, "to": {"type": "string"}}, "required": ["from", "to"]}},
    {"name": "oee", "description": "OEE (availability, performance, quality), production and downtime of a production line between two dates (the lines are listed if none named).",
     "input_schema": {"type": "object", "properties": {"line": {"type": "string"}, "from": {"type": "string"}, "to": {"type": "string"}}}},
    {"name": "shift_logbook", "description": "A shift's logbook for an area (security, utilities, maintenance ...): notes, open issues carried over, alarms and work orders of the shift, who signed the handover. Areas are listed if none named; date and shift default to the current one.",
     "input_schema": {"type": "object", "properties": {"area": {"type": "string"}, "date": {"type": "string"}, "shift": {"type": "string"}}}},
]
TOOL_NAMES = {t["name"] for t in TOOLS}
MAX_RESULT = 12_000


class Toolbox:
    """The tools, run against the platform (read-only)."""

    def __init__(self, platform, clock=now_ms, scope=None):
        self.p, self.clock = platform, clock
        self.tz = _tz(platform)
        self.sc = scope or ALL                            # a customer's person sees only what their roles allow (7.1)

    def _area_ok(self, a: dict) -> bool:
        return self.sc.everything or bool(a.get("asset_id") and self.sc.asset(a["asset_id"]))

    def _staff_only(self):
        return None if self.sc.everything else {"error": "this figure covers the whole platform: it is not available to customer accounts"}

    async def call(self, name: str, args: dict) -> dict:
        if name not in TOOL_NAMES:
            return {"error": f"no tool {name}"}
        try:
            out = await getattr(self, "t_" + name)(**(args or {}))
        except ApiError as e:
            out = {"error": e.message}
        except TypeError as e:
            out = {"error": f"bad arguments: {e}"}
        text = json.dumps(out, ensure_ascii=False, default=str)
        if len(text) > MAX_RESULT:
            out = {"truncated": True, "text": text[:MAX_RESULT]}
        return out

    def _t(self, v, default=None):
        return parse_time(v, self.tz, default)

    # -- the tools
    async def t_now(self):
        now = self.clock()
        shifts = []
        prod = getattr(self.p, "production", None)
        if prod:
            for a in [x for x in prod.areas() if self._area_ok(x)]:
                sh = prod.current_shift(a["shifts"]) if a.get("shifts") else None
                if sh:
                    shifts.append({"area": a["area_id"], "name": a.get("name"), "shift": sh["name"], "date": sh["date"],
                                   "from": local(sh["from_ms"], self.tz), "to": local(sh["to_ms"], self.tz)})
        d = datetime.fromtimestamp(now / 1000, self.tz)
        return {"now": d.strftime("%Y-%m-%d %H:%M"), "weekday": d.strftime("%A"), "time_zone": str(self.tz), "shifts_now": shifts}

    async def t_find(self, query: str, limit: int = 15):
        words = [w for w in re.split(r"[\s,]+", str(query).lower()) if w]
        st = self.p.store
        assets = [a for a in await st.run(st.list_assets) if self.sc.asset(a["asset_id"])]
        def score(text):
            t = (text or "").lower().replace("-", " ").replace("_", " ")
            return sum(1 for w in words if w.replace("-", " ") in t)
        ranked = []
        for a in assets:
            s = max(score(a.get("name")), score(a.get("name_ar")), score(a["asset_id"]), score(a.get("template")))
            if s:
                ranked.append((s, a))
        ranked.sort(key=lambda x: (-x[0], len(x[1].get("name") or "")))
        top = [a for _, a in ranked[:limit]]
        binds = await st.run(st.asset_tags, [a["asset_id"] for a in top]) if top else {}
        out_assets = [{"asset_id": a["asset_id"], "name": a.get("name"), "name_ar": a.get("name_ar"), "template": a.get("template"), "parent": a.get("parent_id"),
                       "signals": [{"role": b["role"], "tag": b["tag_id"], "unit": b.get("unit"), "value": b.get("v"), "time": local(b.get("ts"), self.tz)}
                                   for b in binds.get(a["asset_id"], []) if self.sc.tag(b["tag_id"])][:25]} for a in top]
        # tags whose id has the words (a word matches a part of the id that starts like it: "temperature" ~ "temp")
        def tag_score(tid):
            parts = [x for x in re.split(r"[.\-_]", tid.lower()) if x]
            return sum(1 for w in words if any(p.startswith(w[:4]) or (len(p) >= 3 and w.startswith(p)) for p in parts))
        cand = {}
        for w in words:
            if len(w) < 3:
                continue
            for t in await st.run(lambda w=w: st.list_tags(search=w[:4], limit=500)):
                if self.sc.tag(t["tag_id"]):
                    cand[t["tag_id"]] = t
        need = max(1, len([w for w in words if len(w) >= 3]))
        ranked_t = sorted(((tag_score(k), t) for k, t in cand.items()), key=lambda x: (-x[0], len(x[1]["tag_id"])))
        tags = [{"tag": t["tag_id"], "unit": t.get("unit"), "value": t.get("v"), "time": local(t.get("ts"), self.tz)}
                for sc, t in ranked_t if sc >= max(1, need - 1)][:limit]
        return {"assets": out_assets, "tags": tags}

    async def t_latest(self, tags: list):
        st = self.p.store
        rows = []
        for t in list(tags)[:40]:
            found = await st.run(lambda t=t: st.list_tags(search=t, limit=5)) if self.sc.tag(t) else []
            m = next((x for x in found if x["tag_id"] == t), None)
            rows.append({"tag": t, "value": m.get("v"), "quality": "good" if (m.get("q") or 0) >= 192 else "uncertain" if (m.get("q") or 0) >= 64 else "bad",
                         "unit": m.get("unit"), "time": local(m.get("ts"), self.tz)} if m else {"tag": t, "error": "no such tag"})
        return {"values": rows}

    async def t_history(self, tag: str, agg: str, interval: str = "none", **kw):
        st = self.p.store
        if not self.sc.tag(tag):
            return {"tag": tag, "error": "no such tag"}
        f, t = self._t(kw.get("from")), self._t(kw.get("to"), self.clock())
        if t <= f:
            return {"error": "to must be after from"}
        if agg == "starts":
            n = (await st.run(st.bool_starts, [tag], f, t)).get(tag)
            return {"tag": tag, "from": local(f, self.tz), "to": local(t, self.tz), "starts": n}
        rows = await st.run(st.rollups, "rollup_1h", [tag], f - f % H, t)
        if not rows:
            return {"tag": tag, "from": local(f, self.tz), "to": local(t, self.tz), "error": "no history for this tag in this period"}
        unit = next((x.get("unit") for x in await st.run(lambda: st.list_tags(search=tag, limit=3)) if x["tag_id"] == tag), None)

        def fig(rs):
            n = sum(r[2] for r in rs)
            if not n:
                return None
            if agg == "avg":
                return sum(r[3] for r in rs) / n
            if agg == "min":
                return min(r[4] for r in rs)
            if agg == "max":
                return max(r[5] for r in rs)
            if agg == "first":
                return min(rs, key=lambda r: r[6])[7]
            if agg == "last":
                return max(rs, key=lambda r: r[8])[9]
            if agg == "delta":
                return max(rs, key=lambda r: r[8])[9] - min(rs, key=lambda r: r[6])[7]
            if agg == "hours_on":
                return sum((r[3] / r[2]) for r in rs)           # an hour's mean of an on/off signal is the part of it on
            return None
        out = {"tag": tag, "unit": unit if agg != "hours_on" else "h", "agg": agg, "from": local(f, self.tz), "to": local(t, self.tz)}
        if interval in ("hour", "day"):
            buckets: dict[str, list] = {}
            for r in rows:
                key = local(r[1], self.tz)[:13 if interval == "hour" else 10]
                buckets.setdefault(key, []).append(r)
            out["series"] = [{"at": k, "value": _r(fig(v))} for k, v in sorted(buckets.items())][:400]
        else:
            out["value"] = _r(fig(rows))
            if agg in ("max", "min"):
                key = 5 if agg == "max" else 4
                best = (max if agg == "max" else min)(rows, key=lambda r: r[key])
                out["in_hour"] = local(best[1], self.tz)
        return out

    async def t_alarms_active(self, asset: str | None = None, priority: str | None = None):
        eng = self.p.alarms
        items = [eng.view(a) for a in eng.alarms.values() if alarm_visible(self.sc, a)]
        if priority:
            items = [a for a in items if a.get("priority") == priority]
        if asset:
            w = asset.lower()
            items = [a for a in items if w in json.dumps({k: a.get(k) for k in ("asset_id", "asset_name", "asset_name_ar", "tag_id", "name", "message")}, ensure_ascii=False).lower()]
        keep = ("alarm_id", "priority", "name", "message", "asset_id", "asset_name", "tag_id", "value", "unit", "active", "acked", "acked_by", "activated", "cleared", "shelved_until", "count")
        rows = [{k: a.get(k) for k in keep if a.get(k) not in (None, "")} for a in sorted(items, key=lambda a: a.get("activated") or "", reverse=True)]
        for r in rows:
            for k in ("activated", "cleared"):
                if r.get(k):
                    r[k] = local(iso_to_ms(r[k]), self.tz)
        return {"count": len(rows), "active": sum(1 for r in rows if r.get("active")), "unacknowledged": sum(1 for r in rows if not r.get("acked")), "alarms": rows[:60]}

    async def t_alarm_history(self, asset: str | None = None, tag: str | None = None, event: str | None = None, **kw):
        st = self.p.store
        f, t = self._t(kw.get("from")), self._t(kw.get("to"), self.clock())
        rows = [r for r in await st.run(lambda: st.alarm_events(f, t, asset=asset, tag=tag, event=event, limit=2000)) if alarm_visible(self.sc, r)]
        names = await st.run(st.asset_names)
        by_alarm: dict[str, int] = {}
        by_prio: dict[str, int] = {}
        for r in rows:
            if r["event"] == "active":
                key = f"{r.get('message') or r['rule_id']}"
                by_alarm[key] = by_alarm.get(key, 0) + 1
                by_prio[r["priority"]] = by_prio.get(r["priority"], 0) + 1
        ev = [{"time": local(r["ts"], self.tz), "event": r["event"], "priority": r["priority"], "message": r.get("message"),
               "asset": (names.get(r.get("asset_id") or "") or (None,))[0] or r.get("asset_id"), "tag": r.get("tag_id"),
               "by": r.get("user"), "comment": r.get("comment")} for r in rows[:150]]
        return {"from": local(f, self.tz), "to": local(t, self.tz), "alarms_came_on": sum(by_prio.values()), "by_priority": by_prio,
                "most_frequent": sorted(by_alarm.items(), key=lambda x: -x[1])[:15], "events": ev}

    async def t_work_orders(self, state: str | None = None, asset: str | None = None, **kw):
        st = self.p.store
        f = self._t(kw["from"]) if kw.get("from") else None
        t = self._t(kw["to"], self.clock()) if kw.get("to") or f is not None else None
        rows = await st.run(lambda: st.work_orders(state=None if state in (None, "", "all") else state, from_ms=f, to_ms=t, limit=500))
        if not self.sc.everything:
            rows = [w for w in rows if w.get("asset_id") and self.sc.asset(w["asset_id"])]
        if asset:
            rows = [w for w in rows if w.get("asset_id") == asset or asset.lower() in (w.get("title") or "").lower()]
        names = await st.run(st.asset_names)
        out = [{"wo": w["wo_id"], "title": w.get("title"), "asset": (names.get(w.get("asset_id") or "") or (None,))[0] or w.get("asset_id"), "state": w["state"],
                "priority": w.get("priority"), "assignee": w.get("assignee"), "opened": local(w["created_ms"], self.tz), "closed": local(w.get("closed_ms"), self.tz),
                "result": (w.get("result") or "")[:200] or None, "from_plan": bool(w.get("maintenance")), "predicted": bool(w.get("prediction"))} for w in rows]
        return {"count": len(out), "by_state": {s: sum(1 for w in out if w["state"] == s) for s in {w["state"] for w in out}}, "work_orders": out[:80]}

    async def t_maintenance_due(self, asset: str | None = None, only_attention: bool = True):
        rows = await self.p.maintenance.due_list(asset_id=asset) if asset else await self.p.maintenance.due_list()
        rows = [r for r in rows if self.sc.asset(r["asset_id"])]
        if only_attention:
            rows = [r for r in rows if r["status"] in ("overdue", "due", "soon")]
        return {"count": len(rows), "due": [{"asset": r.get("asset"), "asset_id": r["asset_id"], "plan": r.get("plan"), "status": r["status"], "work_order": r.get("work_order"),
                                             "triggers": [{k: t.get(k) for k in ("kind", "status", "used", "every", "unit", "value", "limit", "days_to_limit", "next_due") if t.get(k) is not None}
                                                          for t in r["triggers"]]} for r in rows][:60]}

    async def t_insights(self, state: str = "open"):
        a = getattr(self.p, "analytics", None)
        if not a:
            return {"error": "insights are not available on this platform"}
        lst = a.list(state)
        mine = [i for i in lst["insights"] if insight_visible(self.sc, i)]
        ins = [{k: i.get(k) for k in ("kind", "name", "target", "state", "first", "last", "why", "verdict", "members")} for i in mine[:40]]
        for i in ins:
            for k in ("first", "last"):
                if i.get(k):
                    i[k] = local(iso_to_ms(i[k]), self.tz)
        fc = [{"meter": f["target"], "day": f["day"], "energy_kwh": f.get("energy_kwh"), "peak_kw": f.get("peak_kw"), "peak_at": local(iso_to_ms(f["peak_at"]), self.tz) if f.get("peak_at") else None}
              for f in a.forecasts.values() if self.sc.tag(f["target"])]
        return {"open": sum(i["state"] == "open" for i in mine), "insights": ins, "forecasts_tomorrow": fc}

    async def t_failure_risk(self, asset: str | None = None):
        pm = getattr(self.p, "predictive", None)
        if not pm:
            return {"error": "failure risk is not available on this platform"}
        rows = [r for r in pm.list()["assets"] if self.sc.asset(r["asset_id"])]
        if asset:
            rows = [r for r in rows if r["asset_id"] == asset or asset.lower() in (r.get("name") or "").lower()]
        return {"rated": pm.last_run.get("at") and local(iso_to_ms(pm.last_run["at"]), self.tz),
                "assets": [{"asset_id": r["asset_id"], "name": r.get("name"), "watched_for": r.get("profile"), "band": r["band"],
                            "risk_30_days_pct": None if r.get("risk") is None else min(99, round(100 * r["risk"])), "health": r.get("health"),
                            "why": r.get("why"), "request": r.get("request")} for r in rows][:40]}

    async def t_energy_usage(self, meter: str | None = None, **kw):
        e = self.p.energy
        f, t = self._t(kw.get("from")), self._t(kw.get("to"), self.clock())
        meters = {m: d for m, d in e.meters.items() if self.sc.everything or (d.get("asset_id") and self.sc.asset(d["asset_id"]))}
        ids = None if self.sc.everything else list(meters)
        if meter:
            ids = [m for m, d in meters.items() if m == meter or meter.lower() in (d.get("name") or "").lower()]
            if not ids:
                return {"error": f"no meter {meter}", "meters": [{"meter": m, "name": d.get("name"), "utility": d.get("utility")} for m, d in meters.items()]}
        if ids == []:
            return {"from": local(f, self.tz), "to": local(t, self.tz), "meters": []}
        u = await e.usage(f, t, ids)
        return {"from": local(f, self.tz), "to": local(t, self.tz), "meters": [{"meter": r.get("meter_id"), "name": r.get("name"), "utility": r.get("utility"), "unit": r.get("unit"),
                                                                               "quantity": r.get("quantity"), "max_kw": r.get("max_kw"),
                                                                               "cost": (r.get("cost") or {}).get("total"), "currency": (r.get("cost") or {}).get("currency")}
                                                                              for r in u["meters"]][:40]}

    async def t_carbon(self, **kw):
        if self._staff_only():
            return self._staff_only()
        c = getattr(self.p, "carbon", None)
        f, t = self._t(kw.get("from")), self._t(kw.get("to"), self.clock())
        inv = await c.inventory(datetime.fromtimestamp(f / 1000, self.tz).date(), datetime.fromtimestamp(t / 1000, self.tz).date())
        return {k: inv.get(k) for k in ("from", "to", "totals", "periods", "unit") if k in inv}

    async def t_oee(self, line: str | None = None, **kw):
        if self._staff_only():
            return self._staff_only()
        prod = self.p.production
        if not line or line not in prod.lines:
            return {"lines": [{"line": k, "name": v.get("name")} for k, v in prod.lines.items()], "error": None if not line else f"no line {line}"}
        today = datetime.fromtimestamp(self.clock() / 1000, self.tz).date()
        f = date.fromisoformat(kw["from"][:10]) if kw.get("from") else today - timedelta(days=1)
        t = date.fromisoformat(kw["to"][:10]) if kw.get("to") else today
        o = await prod.oee(line, f, t)
        return {k: o.get(k) for k in ("line", "from", "to", "oee", "availability", "performance", "quality", "total", "good", "reject", "downtime_s", "stops", "shifts") if k in o}

    async def t_shift_logbook(self, area: str | None = None, date: str | None = None, shift: str | None = None):
        prod = self.p.production
        areas = [a for a in prod.areas() if self._area_ok(a)]
        if not area or area not in [a["area_id"] for a in areas]:
            return {"areas": [{"area": a["area_id"], "name": a.get("name"), "name_ar": a.get("name_ar")} for a in areas], "error": None if not area else f"no area {area}"}
        v = await prod.shift_view(area, date, shift)
        sh = v["shift"]
        return {"area": area, "date": sh["date"], "shift": sh["name"], "from": local(sh["from_ms"], self.tz), "to": local(sh["to_ms"], self.tz),
                "summary": v["summary"], "notes": [{"text": e["text"], "by": e["author"], "issue": e["issue"], "closed": bool(e["closed"])} for e in v["entries"]],
                "open_issues_carried": [{"text": e["text"], "by": e["author"], "since": e["date"], "closed": bool(e["closed"])} for e in v["carried"]],
                "signed_by": (v.get("signoff") or {}).get("signed_by"), "draft": bool(v.get("draft"))}


# ---------------------------------------------------------------------------------------------- verification
NUM_RE = re.compile(r"(?<![\w.])-?\d+(?:[.,]\d+)*(?:\.\d+)?")
SKIP_RE = re.compile(r"\d{4}-\d{2}-\d{2}|\d{1,2}:\d{2}|#\d+|[A-Za-z]+[-_]?\d+|\d+(?:st|nd|rd|th)\b|"
                     # equipment named by its number: tank 1, pump 2, gate 2, zone 4, الخزان ١, البوابة ٢
                     r"(?i:\b(?:tank|pump|gate|zone|chiller|lift|elevator|ahu|villa|feeder|line|transformer|substation|bin|pillar|camera|shift|meter|well)s?)\s+\d+|"
                     r"(?:الخزان|خزان|المضخة|مضخة|البوابة|بوابة|المصعد|مصعد|الفيلا|فيلا|المنطقة|منطقة|المبرد|مبرد|المحول|محول|الحاوية|حاوية)\s+\d+")


def numbers_in(text: str) -> list[float]:
    """The figures of an answer: not dates, times, ids (P-2, #41, ss1, CH-1), list markers or years."""
    s = text.translate(ARABIC_DIGITS)
    s = SKIP_RE.sub(" ", s)
    s = re.sub(r"(?m)^\s*\d+[.)]\s", " ", s)                 # numbered list markers
    out = []
    for m in NUM_RE.finditer(s):
        raw = m.group(0)
        if raw.count(",") and not raw.count("."):
            raw = raw.replace(",", "") if re.fullmatch(r"-?\d{1,3}(,\d{3})+", raw) else raw.replace(",", ".")
        else:
            raw = raw.replace(",", "")
        try:
            v = float(raw)
        except ValueError:
            continue
        if 1900 <= v <= 2100 and v == int(v) and "." not in raw:   # a year ("2026"), not a figure such as "2034.0 m³"
            continue
        out.append(v)
    return out


def _flatten(o, acc: list) -> list:
    if isinstance(o, bool):
        return acc
    if isinstance(o, (int, float)):
        acc.append(float(o))
    elif isinstance(o, str):
        acc.extend(numbers_in(o))
    elif isinstance(o, dict):
        for v in o.values():
            _flatten(v, acc)
    elif isinstance(o, (list, tuple)):
        for v in o:
            _flatten(v, acc)
    return acc


def verify(answer: str, results: list) -> list[float]:
    """Numbers of the answer not found in the tool results (allowing rounding to the answer's decimals, units in %,
    seconds as minutes or hours, and small counts that need no source)."""
    seen = _flatten(results, [])
    seen += [v * 100 for v in seen if abs(v) <= 1.5] + [v / 60 for v in seen] + [v / 3600 for v in seen] + [v / 1000 for v in seen]
    bad = []
    for v in numbers_in(answer):
        if v == int(v) and 0 <= v <= 10:
            continue                                     # one, two, three … (lists, counts of things named in the answer)
        txt = repr(v)
        dec = len(txt.split(".")[1]) if "." in txt and not txt.endswith(".0") else 0
        tol = max(0.5 * 10 ** -dec, abs(v) * 0.005)
        if not any(abs(s - v) <= tol or abs(abs(s) - abs(v)) <= tol for s in seen):
            bad.append(v)
    return bad


# ---------------------------------------------------------------------------------------------- models
class ModelError(Exception):
    pass


def _post(url: str, body: dict, headers: dict, timeout: float) -> dict:
    req = urllib.request.Request(web_url(url), data=json.dumps(body).encode(), headers={"Content-Type": "application/json", **headers}, method="POST")
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return json.loads(r.read().decode())
    except urllib.error.HTTPError as e:
        detail = e.read().decode(errors="replace")[:400]
        raise ModelError(f"the model answered {e.code}: {detail}") from None
    except (urllib.error.URLError, TimeoutError, OSError) as e:
        raise ModelError(f"the model could not be reached: {e}") from None


class AnthropicModel:
    """Claude through the Messages API, with tools."""

    def __init__(self, api_key: str, model: str, base_url: str = "https://api.anthropic.com", timeout: float = 90, max_tokens: int = 1500):
        self.key, self.model, self.url, self.timeout, self.max_tokens = api_key, model, base_url.rstrip("/") + "/v1/messages", timeout, max_tokens
        self.name = f"anthropic:{model}"

    async def step(self, system: str, history: list[dict], tools: list[dict]) -> dict:
        msgs = []
        for m in history:
            if m["role"] == "user":
                msgs.append({"role": "user", "content": m["text"]})
            elif m["role"] == "assistant":
                content = ([{"type": "text", "text": m["text"]}] if m.get("text") else []) + \
                          [{"type": "tool_use", "id": c["id"], "name": c["name"], "input": c["args"]} for c in m.get("calls", [])]
                msgs.append({"role": "assistant", "content": content})
            else:
                block = {"type": "tool_result", "tool_use_id": m["id"], "content": json.dumps(m["result"], ensure_ascii=False, default=str)}
                if msgs and msgs[-1]["role"] == "user" and isinstance(msgs[-1]["content"], list):
                    msgs[-1]["content"].append(block)
                else:
                    msgs.append({"role": "user", "content": [block]})
        body = {"model": self.model, "max_tokens": self.max_tokens, "system": system, "messages": msgs}
        if tools:                                              # a draft (roadmap 9.3) asks without tools
            body["tools"] = [{"name": t["name"], "description": t["description"], "input_schema": t["input_schema"]} for t in tools]
        r = await asyncio.to_thread(_post, self.url, body, {"x-api-key": self.key, "anthropic-version": "2023-06-01"}, self.timeout)
        text = "".join(b.get("text", "") for b in r.get("content", []) if b.get("type") == "text")
        calls = [{"id": b["id"], "name": b["name"], "args": b.get("input") or {}} for b in r.get("content", []) if b.get("type") == "tool_use"]
        return {"text": text, "calls": calls, "usage": r.get("usage")}


class OpenAIModel:
    """An OpenAI-compatible chat-completions server with tool calling (an on-premise vLLM, Ollama, llama.cpp server)."""

    def __init__(self, base_url: str, model: str, api_key: str | None = None, timeout: float = 90, max_tokens: int = 1500):
        self.url = base_url.rstrip("/") + ("/chat/completions" if base_url.rstrip("/").endswith("/v1") else "/v1/chat/completions")
        self.model, self.key, self.timeout, self.max_tokens = model, api_key, timeout, max_tokens
        self.name = f"openai:{model}"

    async def step(self, system: str, history: list[dict], tools: list[dict]) -> dict:
        msgs = [{"role": "system", "content": system}]
        for m in history:
            if m["role"] == "user":
                msgs.append({"role": "user", "content": m["text"]})
            elif m["role"] == "assistant":
                x = {"role": "assistant", "content": m.get("text") or ""}
                if m.get("calls"):
                    x["tool_calls"] = [{"id": c["id"], "type": "function", "function": {"name": c["name"], "arguments": json.dumps(c["args"], ensure_ascii=False)}}
                                       for c in m["calls"]]
                msgs.append(x)
            else:
                msgs.append({"role": "tool", "tool_call_id": m["id"], "content": json.dumps(m["result"], ensure_ascii=False, default=str)})
        body = {"model": self.model, "messages": msgs, "max_tokens": self.max_tokens, "temperature": 0}
        if tools:
            body["tools"] = [{"type": "function", "function": {"name": t["name"], "description": t["description"], "parameters": t["input_schema"]}} for t in tools]
        r = await asyncio.to_thread(_post, self.url, body, {"Authorization": f"Bearer {self.key}"} if self.key else {}, self.timeout)
        msg = (r.get("choices") or [{}])[0].get("message") or {}
        calls = []
        for c in msg.get("tool_calls") or []:
            try:
                args = json.loads(c["function"].get("arguments") or "{}")
            except json.JSONDecodeError:
                args = {}
            calls.append({"id": c.get("id") or uuid.uuid4().hex[:8], "name": c["function"]["name"], "args": args})
        return {"text": msg.get("content") or "", "calls": calls, "usage": r.get("usage")}


class FallbackModel:
    """The main model, and the second one for any step the main one cannot answer (no internet, the server down)."""

    def __init__(self, main, back):
        self.main, self.back = main, back
        self.name = f"{main.name} (fallback {back.name})"
        self.used = main.name

    async def step(self, system: str, history: list[dict], tools: list[dict]) -> dict:
        try:
            r = await self.main.step(system, history, tools)
            self.used = self.main.name
            return r
        except ModelError as e:
            log.warning("assistant: %s failed (%s); using %s", self.main.name, e, self.back.name)
            r = await self.back.step(system, history, tools)
            self.used = self.back.name
            return r


def system_prompt(site: str, now_text: str) -> str:
    return f"""You are the operations assistant of the Opcare data acquisition platform at {site}. Operators, engineers and
managers ask you about the site: equipment, values, alarms, work orders, maintenance, insights, failure risk, energy,
carbon, production and the shift logbook. It is now {now_text} (site time).

Rules:
- Answer in the language of the question (Arabic or English), briefly and plainly, as a good shift engineer would.
- Get every fact from the tools; call them as needed (find the equipment first when you do not know its id). Never
  guess or make up a value, a time, a name or a count. If the data does not say, say that you do not know and what
  would tell.
- Give numbers with their units and say when they are from (latest value: its time).
- You can only read. You cannot operate equipment, acknowledge or shelve alarms, open or close work orders, or change
  settings, and you never say you did. When asked to, say so and where it is done in the platform (Control tab with
  the right permission; Alarms tab; Maintenance tab; Admin), and give what you can read about it.
- Do not give safety-critical instructions as if certain (isolation, permits, electrical work): point to the site's
  procedures and the responsible engineer.
- Keep answers short: a sentence or a few lines; a short list when several items are asked for."""


# ---------------------------------------------------------------------------------------------- the service
class AssistantService:
    def __init__(self, store, platform, clock=now_ms):
        self.store, self.platform, self.clock = store, platform, clock
        self.settings = dict(DEFAULTS)
        self.model_override = None                     # tests and the eval harness put a model here

    async def load(self) -> None:
        self.settings = {**DEFAULTS, **(await self.store.run(self.store.get_setting, "assistant") or {})}

    def _build(self, c: dict):
        s = self.settings
        key = self.platform.read_secret(c.get("api_key_secret") or "") if hasattr(self.platform, "read_secret") else None
        if c.get("provider") == "anthropic":
            return AnthropicModel(key, c.get("model") or DEFAULTS["model"], c.get("base_url") or DEFAULTS["base_url"], s["timeout_s"], s["max_tokens"]) if key else None
        if c.get("provider") == "openai" and c.get("base_url"):
            return OpenAIModel(c["base_url"], c.get("model") or "", key, s["timeout_s"], s["max_tokens"])
        return None

    def model(self):
        """The model: the main one, and the fallback when the main one cannot be reached (roadmap 9.3: the cloud by
        default, the site's own server when the internet is down, or the other way round)."""
        if self.model_override is not None:
            return self.model_override
        s = self.settings
        if not s.get("enabled"):
            return None
        main = self._build(s)
        back = self._build(s["fallback"]) if isinstance(s.get("fallback"), dict) else None
        if main and back:
            return FallbackModel(main, back)
        return main or back

    def view_settings(self) -> dict:
        m = self.model()
        return {**{k: v for k, v in self.settings.items()}, "ready": m is not None, "model_name": getattr(m, "name", None),
                "tools": [t["name"] for t in TOOLS]}

    async def save_settings(self, body: dict, user: str) -> dict:
        if not isinstance(body, dict):
            raise ApiError(400, "BAD_REQUEST", "body must be an object")
        s = dict(self.settings)
        if "enabled" in body:
            s["enabled"] = bool(body["enabled"])
        if "provider" in body:
            if body["provider"] not in ("anthropic", "openai"):
                raise ApiError(400, "BAD_REQUEST", "provider: anthropic or openai (an OpenAI-compatible server, e.g. on-premise)")
            s["provider"] = body["provider"]
        for k, n in (("model", 100), ("base_url", 300), ("api_key_secret", 64)):
            if k in body:
                v = str(body[k] or "").strip()[:n]
                if k == "base_url" and v and not re.match(r"^https?://", v):
                    raise ApiError(400, "BAD_REQUEST", "base_url: http(s)://…")
                s[k] = v
        if "fallback" in body:                                 # the second model, used when the first cannot be reached
            fb = body["fallback"]
            if fb in (None, {}):
                s.pop("fallback", None)
            elif not isinstance(fb, dict) or fb.get("provider") not in ("anthropic", "openai"):
                raise ApiError(400, "BAD_REQUEST", "fallback: {provider: anthropic|openai, model, base_url, api_key_secret} or null")
            else:
                if fb.get("base_url") and not re.match(r"^https?://", str(fb["base_url"])):
                    raise ApiError(400, "BAD_REQUEST", "fallback.base_url: http(s)://…")
                s["fallback"] = {k: str(fb.get(k) or "").strip()[:300] for k in ("provider", "model", "base_url", "api_key_secret")}
        for k, lo, hi in (("max_steps", 1, 15), ("timeout_s", 5, 600), ("max_tokens", 200, 8000)):
            if k in body:
                v = body[k]
                if not isinstance(v, (int, float)) or not lo <= v <= hi:
                    raise ApiError(400, "BAD_REQUEST", f"{k}: {lo} to {hi}")
                s[k] = int(v)
        self.settings = s
        await self.store.run(self.store.set_setting, "assistant", s, user)
        await self.store.run(self.store.audit, user, "assistant.settings", "assistant", ", ".join(sorted(body))[:200])
        return self.view_settings()

    # -- questions
    async def ask(self, question: str, user: str, conversation: str | None = None, model=None, scope=None) -> dict:
        q = str(question or "").strip()
        if not q or len(q) > 2000:
            raise ApiError(400, "BAD_REQUEST", "question: 1 to 2000 characters")
        if getattr(self.platform, "licensing", None):          # roadmap 7.2: an add-on of the licence
            self.platform.licensing.require("assistant")
        m = model or self.model()
        if m is None:
            raise ApiError(409, "NOT_CONFIGURED", "no language model is set up: an administrator chooses Claude (with its key) or an on-premise server in the assistant's settings")
        conv = None
        if conversation:
            docs = await self.store.run(self.store.analytics_docs, "assistant")
            conv = next((d for d in docs if d["id"] == conversation and d["user"] == user), None)
        conv = conv or {"id": uuid.uuid4().hex[:12], "user": user, "started": ms_to_iso(self.clock()), "turns": []}
        tb = Toolbox(self.platform, self.clock, scope)
        now_text = (await tb.t_now())["now"]
        site = ", ".join(sorted({a.get("name") or a["asset_id"] for a in await self.store.run(self.store.list_assets)
                                 if a.get("kind") == "site" and tb.sc.mine(a["asset_id"])})) or "the site"
        history: list[dict] = []
        for t in conv["turns"][-4:]:                     # the last turns, for follow-up questions ("and yesterday?")
            history += [{"role": "user", "text": t["question"]}, {"role": "assistant", "text": t["answer"]}]
        history.append({"role": "user", "text": q})
        trace, results = [], []
        started = time.perf_counter()
        answer, steps = "", 0
        try:
            for steps in range(1, int(self.settings["max_steps"]) + 2):
                last = steps > int(self.settings["max_steps"])
                r = await m.step(system_prompt(site, now_text), history, [] if last else TOOLS)
                history.append({"role": "assistant", "text": r["text"], "calls": r["calls"]})
                if not r["calls"]:
                    answer = r["text"].strip()
                    break
                for c in r["calls"]:
                    res = await tb.call(c["name"], c["args"])
                    trace.append({"tool": c["name"], "args": c["args"], "result_chars": len(json.dumps(res, ensure_ascii=False, default=str)),
                                  "error": res.get("error") if isinstance(res, dict) else None})
                    results.append(res)
                    history.append({"role": "tool", "id": c["id"], "name": c["name"], "result": res})
        except ModelError as e:
            raise ApiError(502, "MODEL_ERROR", str(e)) from None
        unverified = verify(answer, results) if answer else []
        turn = {"id": uuid.uuid4().hex[:10], "question": q, "answer": answer or "(no answer)", "at": ms_to_iso(self.clock()), "model": getattr(m, "name", "model"),
                "tools": trace, "unverified": unverified, "verified": not unverified, "seconds": round(time.perf_counter() - started, 1), "steps": steps,
                "feedback": None}
        conv["turns"].append(turn)
        conv["turns"] = conv["turns"][-30:]
        await self.store.run(self.store.save_analytics_doc, "assistant", conv["id"], conv, user)
        await self.store.run(self.store.audit, user, "assistant.ask", conv["id"], q[:300])
        return {"conversation": conv["id"], **turn}

    async def conversations(self, user: str) -> list[dict]:
        docs = await self.store.run(self.store.analytics_docs, "assistant")
        mine = [d for d in docs if d["user"] == user]
        return sorted(mine, key=lambda d: d["turns"][-1]["at"] if d["turns"] else d["started"], reverse=True)[:30]

    async def feedback(self, conversation: str, turn: str, body: dict, user: str) -> dict:
        docs = await self.store.run(self.store.analytics_docs, "assistant")
        conv = next((d for d in docs if d["id"] == conversation and d["user"] == user), None)
        if not conv:
            raise ApiError(404, "NOT_FOUND", "no such conversation")
        t = next((x for x in conv["turns"] if x["id"] == turn), None)
        if not t:
            raise ApiError(404, "NOT_FOUND", "no such answer")
        if not isinstance(body, dict) or body.get("verdict") not in ("right", "wrong"):
            raise ApiError(400, "BAD_REQUEST", "verdict: right or wrong, with an optional note")
        t["feedback"] = {"verdict": body["verdict"], "note": str(body.get("note") or "")[:500], "by": user, "at": ms_to_iso(self.clock())}
        await self.store.run(self.store.save_analytics_doc, "assistant", conv["id"], conv, user)
        return t

    # -- shift handover drafts
    async def shift_facts(self, area: str, day: str | None, shift: str | None) -> dict:
        prod = self.platform.production
        v = await prod.shift_view(area, day, shift)
        sh, tz = v["shift"], _tz(self.platform)
        f, t = sh["from_ms"], min(sh["to_ms"], self.clock())
        st = self.store
        ev = await st.run(lambda: st.alarm_events(f, t, limit=2000))
        names = await st.run(st.asset_names)
        under = None
        if v["area"].get("asset_id"):
            root = v["area"]["asset_id"]
            under = {x for x in names if x == root or prod._under(names, x, root)}
        acts = [e for e in ev if e["event"] == "active" and (under is None or e.get("asset_id") in under)]
        acks = {e["alarm_id"]: e.get("user") for e in ev if e["event"] == "ack"}
        alarms = [{"time": local(e["ts"], tz), "priority": e["priority"], "message": e.get("message"), "asset": (names.get(e.get("asset_id") or "") or (None,))[0],
                   "acked_by": acks.get(e["alarm_id"])} for e in sorted(acts, key=lambda e: e["ts"])]
        wos = await st.run(lambda: st.work_orders(from_ms=f, to_ms=t, limit=2000))
        wos = [w for w in wos if under is None or w.get("asset_id") in under]
        wo = lambda w: {"wo": w["wo_id"], "title": w.get("title"), "state": w["state"], "result": (w.get("result") or "")[:200] or None}   # noqa: E731
        facts = {"area": v["area"].get("name") or area, "area_id": area, "date": sh["date"], "shift": sh["name"], "from": local(sh["from_ms"], tz), "to": local(sh["to_ms"], tz),
                 "alarms": alarms[:60], "alarm_count": len(acts),
                 "work_orders_opened": [wo(w) for w in wos if f <= w["created_ms"] < t][:40],
                 "work_orders_closed": [wo(w) for w in wos if w.get("closed_ms") and f <= w["closed_ms"] < t and w["state"] == "done"][:40],
                 "notes": [{"text": e["text"], "by": e["author"], "issue": e["issue"]} for e in v["entries"]],
                 "open_issues": [{"text": e["text"], "since": e["date"]} for e in v["carried"] if not e["closed"]] +
                                [{"text": e["text"], "since": e["date"]} for e in v["entries"] if e["issue"] and not e["closed"]]}
        a = getattr(self.platform, "analytics", None)
        if a:
            facts["insights_raised"] = [{"what": i.get("name"), "where": i.get("target"), "why": i.get("why")} for i in a.insights.values()
                                        if f <= iso_to_ms(i["first"]) < t][:20]
        pm = getattr(self.platform, "predictive", None)
        if pm:
            facts["high_failure_risk"] = [{"equipment": r.get("name"), "risk_pct": min(99, round(100 * r["risk"])), "why": r.get("why")}
                                          for r in pm.list()["assets"] if r["band"] == "high"][:10]
        return facts

    @staticmethod
    def facts_text(fx: dict, lang: str = "en") -> str:
        """The handover from the facts alone (no model)."""
        ar = lang == "ar"
        L = []
        L.append((f"تسليم وردية {fx['shift']} — {fx['area']} — {fx['date']} ({fx['from']} إلى {fx['to']})" if ar else
                  f"Handover: {fx['area']}, {fx['shift']} shift, {fx['date']} ({fx['from']}–{fx['to']})"))
        L.append(("الإنذارات: " if ar else "Alarms: ") + (str(fx["alarm_count"]) if fx["alarm_count"] else ("لا توجد" if ar else "none")))
        for a in fx["alarms"][:12]:
            L.append(f"- {a['time'][11:]} {a['priority']}: {a['message'] or ''}" + ((f" (أقرّه {a['acked_by']})" if ar else f" (acknowledged by {a['acked_by']})") if a.get("acked_by") else ""))
        for key, en, arl in (("work_orders_opened", "Work orders opened", "أوامر عمل فُتحت"), ("work_orders_closed", "Work orders closed", "أوامر عمل أُغلقت")):
            if fx[key]:
                L.append(f"{arl if ar else en}:")
                L += [f"- #{w['wo']} {w['title']}" + (f": {w['result']}" if w.get("result") else "") for w in fx[key][:12]]
        if fx.get("insights_raised"):
            L.append("رؤى جديدة:" if ar else "New insights:")
            L += [f"- {i['what']}: {i['where']}" for i in fx["insights_raised"][:8]]
        if fx.get("high_failure_risk"):
            L.append("معدات عالية الخطر:" if ar else "Equipment at high failure risk:")
            L += [f"- {r['equipment']} ({r['risk_pct']} %)" for r in fx["high_failure_risk"]]
        if fx["open_issues"]:
            L.append("قضايا مفتوحة:" if ar else "Open issues:")
            L += [f"- {i['text']} ({'منذ' if ar else 'since'} {i['since']})" for i in fx["open_issues"][:12]]
        if fx["notes"]:
            L.append("ملاحظات الوردية:" if ar else "Notes of the shift:")
            L += [f"- {n['text']} ({n['by']})" for n in fx["notes"][:12]]
        return "\n".join(L)

    async def draft_handover(self, area: str, day: str | None, shift: str | None, lang: str, user: str, model=None) -> dict:
        if lang not in ("en", "ar"):
            raise ApiError(400, "BAD_REQUEST", "lang: en or ar")
        fx = await self.shift_facts(area, day, shift)
        m = model or self.model()
        text, used, unverified = self.facts_text(fx, lang), "facts", []
        if m is not None:
            prompt = (f"Write the shift handover for the {fx['area']} logbook, {fx['shift']} shift of {fx['date']}, "
                      f"in {'Arabic' if lang == 'ar' else 'English'}, from these facts only (JSON below). Start with the two or three things "
                      "the next shift most needs to know, then what happened (alarms that matter, grouped; work done), then what is "
                      "still open. Plain text, short lines, no headings in capitals, at most 200 words. Do not add anything that is not in "
                      "the facts.\n\n" + json.dumps(fx, ensure_ascii=False, default=str))
            try:
                r = await m.step(system_prompt(fx["area"], fx["to"]), [{"role": "user", "text": prompt}], [])
                if r["text"].strip():
                    text, used = r["text"].strip(), getattr(m, "name", "model")
                    unverified = verify(text, [fx])
            except ModelError as e:
                used = f"facts (the model failed: {str(e)[:120]})"
        draft = await self.platform.production.save_draft(area, fx["date"], fx["shift"], {"text": text, "lang": lang, "by": used, "unverified": unverified,
                                                                                          "generated": ms_to_iso(self.clock()), "generated_by": user}, user)
        return draft
