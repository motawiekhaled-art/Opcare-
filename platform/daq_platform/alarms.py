"""Alarms (roadmap step 2.1), following ISA-18.2 / IEC 62682.

A rule watches one tag, or one role of a template on every asset that uses it ("centrifugal pump > fault" covers every
pump, "villa > water leak" every villa):

    {rule_id, name, target: {tag} | {template, role}, condition: {type, limit?, deadband?, value?},
     priority: critical | high | medium | low, on_delay_s, off_delay_s, message, enabled}

    condition types   high, high_high (value above limit), low, low_low (below), with a deadband the value must cross back
                      before the alarm clears; equals / not_equals (a state: true, a number or a text such as "forced");
                      bad_quality (the value's quality is Bad: lost communication, a failed sensor)
    delays            the condition must hold for on_delay_s before the alarm goes active, and be gone for off_delay_s
                      before it clears (both 0 by default)

Each alarm (one rule on one tag) is in one of the ISA-18.2 states:

    normal              inactive and acknowledged: not shown
    unack_active        active, not acknowledged                  (flashing on the screen)
    ack_active          active, acknowledged
    unack_rtn           returned to normal, not acknowledged      (stays in the list until someone acknowledges it)
    + shelved           hidden from the list by an operator for a time, with a reason; it still changes state and is
                        journaled, and it is shown again when the shelf time ends
    out of service      the rule is disabled: not evaluated

Every change (active, cleared, ack, shelved, unshelved, comment) goes to the journal with the time, the user and the
value. The alarm-management figures (ISA-18.2 section 16) come from the journal: alarms per 10 minutes, time in flood
(more than 10 alarms in 10 minutes), the most frequent alarms, chattering alarms (3 or more activations in a minute),
standing alarms (active for more than 24 hours), shelved alarms.
"""
from __future__ import annotations

import json
import logging
import re
import time
from collections import deque

from .services import ApiError
from .store import Store, ms_to_iso

log = logging.getLogger("opcare.alarms")

PRIORITIES = {"critical": 1, "high": 2, "medium": 3, "low": 4}
NUMERIC = ("high", "high_high", "low", "low_low")
CONDITIONS = NUMERIC + ("equals", "not_equals", "bad_quality")
RULE_RE = re.compile(r"^[a-z0-9][a-z0-9._-]{1,99}$")
MAX_SHELVE_MIN = 7 * 24 * 60
FLOOD_PER_10MIN = 10
CHATTER_PER_MIN = 3


def now_ms() -> int:
    return int(time.time() * 1000)


class Rule:
    def __init__(self, doc: dict):
        self.doc = doc
        self.id = doc["rule_id"]
        self.name = doc.get("name") or self.id
        self.target = doc["target"]
        c = doc["condition"]
        self.type = c["type"]
        self.limit = c.get("limit")
        self.deadband = float(c.get("deadband") or 0)
        self.value = c.get("value")
        self.priority = doc.get("priority", "medium")
        self.on_delay = int(float(doc.get("on_delay_s") or 0) * 1000)
        self.off_delay = int(float(doc.get("off_delay_s") or 0) * 1000)
        self.message = doc.get("message") or ""
        self.message_ar = doc.get("message_ar") or ""
        self.name_ar = doc.get("name_ar") or ""
        self.enabled = doc.get("enabled", True) is not False

    def condition(self, v, q, active: bool) -> bool | None:
        """True / False, or None when the value cannot tell (bad quality for a value condition, not a number …)."""
        if self.type == "bad_quality":
            return q is not None and q < 64
        if q is None or q < 64:
            return None
        if self.type in NUMERIC:
            if isinstance(v, bool) or not isinstance(v, (int, float)):
                return None
            lim = float(self.limit)
            if self.type in ("high", "high_high"):
                return v > (lim - self.deadband if active else lim)
            return v < (lim + self.deadband if active else lim)
        want = self.value
        if isinstance(want, bool):
            same = bool(v) == want if isinstance(v, (bool, int, float)) else str(v).lower() == str(want).lower()
        elif isinstance(want, (int, float)) and isinstance(v, (int, float)) and not isinstance(v, bool):
            same = float(v) == float(want)
        else:
            same = str(v) == str(want)
        return same if self.type == "equals" else not same

    def text(self, asset: str, tag: str, value, unit: str | None, ar: bool = False) -> str:
        """The alarm message; ar=True: the Arabic one (empty when the rule has none)."""
        message, name = (self.message_ar, self.name_ar or self.name) if ar else (self.message, self.name)
        if ar and not message and not self.name_ar:
            return ""
        default = f"{asset}: {name}" if asset else name
        if not message:
            return default
        val = (("تشغيل" if value else "إيقاف") if ar else ("ON" if value else "OFF")) if isinstance(value, bool) else (f"{value:.4g}" if isinstance(value, float) else value)
        try:
            return message.format(asset=asset or tag, tag=tag, value=val, unit=unit or "", limit=self.limit if self.limit is not None else "",
                                       name=name).strip()
        except (KeyError, IndexError, ValueError):
            return default


def isa_state(a: dict) -> str:
    if a["active"]:
        return "ack_active" if a["acked"] else "unack_active"
    return "unack_rtn" if not a["acked"] else "normal"


class AlarmEngine:
    def __init__(self, store: Store, publish=None):
        self.store = store
        self.publish = publish or (lambda msg: None)
        self.rules: dict[str, Rule] = {}
        self.index: dict[str, list[tuple[Rule, str | None]]] = {}   # tag -> [(rule, asset_id)]
        self.alarms: dict[str, dict] = {}                           # alarm_id -> state (every alarm that is not normal)
        self.pending: dict[str, tuple[bool, int, object]] = {}       # alarm_id -> (target active, since ms, value)
        self.last: dict[str, tuple] = {}                             # alarm_id -> (value, q) last seen
        self.recent: deque = deque()                                 # (ms, alarm_id) activations in the last 10 minutes
        self.names: dict[str, tuple] = {}
        self.units: dict[str, str | None] = {}
        self.stats = {"activations": 0, "evaluations": 0}
        self.listeners: list = []          # fn([(event, alarm view)]) after every commit (notifications, roadmap 2.2)
        self.external: dict[str, Rule] = {}   # rules raised by other services, not by values (analytics insights, 6.1)

    # ------------------------------------------------------------------ model
    async def load(self) -> None:
        for a in await self.store.run(self.store.load_alarm_states):
            self.alarms[a["alarm_id"]] = a
        await self.rebuild()

    async def rebuild(self) -> None:
        """Rules from the database, expanded to the tags they watch (template rules: every asset of the template)."""
        rules = {d["rule_id"]: Rule(d) for d in await self.store.run(self.store.list_alarm_rules)}
        rules.update(self.external)
        index: dict[str, list] = {}
        tag_rules = [r for r in rules.values() if r.enabled and "tag" in r.target]
        owners = await self.store.run(self.store.tag_assets, sorted({r.target["tag"] for r in tag_rules})) if tag_rules else {}
        for r in rules.values():
            if not r.enabled or r.id in self.external:
                continue
            if "tag" in r.target:
                index.setdefault(r.target["tag"], []).append((r, owners.get(r.target["tag"])))
            else:
                for asset, tag in await self.store.run(self.store.template_bindings, r.target["template"], r.target["role"]):
                    index.setdefault(tag, []).append((r, asset))
        self.names = await self.store.run(self.store.asset_names)
        info = await self.store.run(self.store.tag_info, sorted(index)) if index else {}
        self.units = {t: i.get("unit") for t, i in info.items()}
        self.rules, self.index = rules, index
        # alarms whose rule went away (deleted, disabled, the asset changed) leave the list
        gone = [aid for aid, a in self.alarms.items() if a["rule_id"] not in self.external and (
                a["rule_id"] not in rules or not rules[a["rule_id"]].enabled or not any(r.id == a["rule_id"] for r, _ in index.get(a["tag_id"], [])))]
        if gone:
            for aid in gone:
                self.alarms.pop(aid, None)
                self.pending.pop(aid, None)
                self.publish({"type": "alarm", "alarm_id": aid, "normal": True})
            await self.store.run(self.store.save_alarm_changes, [], gone, [])

    def area_of(self, asset: str | None) -> tuple[str | None, str | None]:
        """(asset name, top area name) for an asset."""
        n = self.names_of(asset)
        return n[0], n[1]

    def names_of(self, asset: str | None) -> tuple:
        """(asset name, top area name, asset name in Arabic, area name in Arabic); the Arabic ones fall back to English."""
        if not asset or asset not in self.names:
            return None, None, None, None
        name, parent, name_ar = self.names[asset]
        area = area_ar = None
        seen = 0
        while parent and parent in self.names and seen < 50:
            pname, pparent, par = self.names[parent]
            if pparent is None:            # the site: the area is the asset just below it
                break
            area, area_ar, parent, seen = pname, par or pname, pparent, seen + 1
        return name, area, name_ar or name, area_ar

    # ------------------------------------------------------------------ evaluation
    async def process(self, values: list[dict]) -> int:
        """New values: evaluate the rules that watch them; returns the number of alarm changes."""
        if not self.index or not values:
            return 0
        now = now_ms()
        changes: dict[str, dict] = {}
        gone: list[str] = []
        events: list[tuple] = []
        for v in values:
            entries = self.index.get(v.get("t"))
            if not entries:
                continue
            for rule, asset in entries:
                self.stats["evaluations"] += 1
                aid = f"{rule.id}|{v['t']}"
                cur = self.alarms.get(aid)
                active = bool(cur and cur["active"])
                self.last[aid] = (v.get("v"), v.get("q"))
                cond = rule.condition(v.get("v"), v.get("q"), active)
                if cond is None:
                    continue
                if cond == active:
                    self.pending.pop(aid, None)
                    if active and cur:
                        cur["value"] = v.get("v")
                    continue
                delay = rule.on_delay if cond else rule.off_delay
                if delay:
                    p = self.pending.get(aid)
                    if p is None or p[0] != cond:
                        self.pending[aid] = (cond, now, v.get("v"))
                    continue
                self._transition(aid, rule, v["t"], asset, cond, v.get("v"), now, changes, gone, events)
        await self._commit(changes, gone, events)
        return len(events)

    async def tick(self) -> int:
        """Once a second: delays that have run out, shelf times that have ended."""
        now = now_ms()
        changes: dict[str, dict] = {}
        gone: list[str] = []
        events: list[tuple] = []
        for aid, (target, since, value) in list(self.pending.items()):
            rule_id, tag = aid.split("|", 1)
            rule = self.rules.get(rule_id)
            if rule is None:
                self.pending.pop(aid, None)
                continue
            if now - since >= (rule.on_delay if target else rule.off_delay):
                self.pending.pop(aid, None)
                asset = next((a for r, a in self.index.get(tag, []) if r.id == rule_id), None)
                last = self.last.get(aid, (value, 192))[0]
                self._transition(aid, rule, tag, asset, target, last, now, changes, gone, events)
        for aid, a in list(self.alarms.items()):
            if a.get("shelved_until") and a["shelved_until"] <= now:
                self._unshelve(a, "system", "shelf time ended", now, changes, gone, events)
        await self._commit(changes, gone, events)
        while self.recent and self.recent[0][0] < now - 600_000:
            self.recent.popleft()
        return len(events)

    def _transition(self, aid, rule, tag, asset, active, value, now, changes, gone, events) -> None:
        a = self.alarms.get(aid)
        name, area, name_ar, area_ar = self.names_of(asset)
        if a is None:
            if not active:
                return
            a = {"alarm_id": aid, "rule_id": rule.id, "tag_id": tag, "asset_id": asset, "count": 0, "acked": True, "active": False}
        a.update(priority=rule.priority, name=rule.name, name_ar=rule.name_ar or None, asset_name=name, asset_name_ar=name_ar, area=area,
                 area_ar=area_ar, unit=self.units.get(tag), value=value)
        if active:
            a.update(active=True, acked=False, activated=ms_to_iso(now), activated_ms=now, cleared=None, acked_at=None, acked_by=None)
            a["count"] = a.get("count", 0) + 1
            a["message"] = rule.text(name, tag, value, self.units.get(tag))
            a["message_ar"] = rule.text(name_ar, tag, value, self.units.get(tag), ar=True) or None
            self.recent.append((now, aid))
            self.stats["activations"] += 1
            events.append(self._event(now, a, "active", None, value, "shelved" if a.get("shelved_until") else None))
        else:
            a.update(active=False, cleared=ms_to_iso(now))
            events.append(self._event(now, a, "cleared", None, value, None))
        self.alarms[aid] = a
        if not a["active"] and a["acked"] and not a.get("shelved_until"):
            self.alarms.pop(aid, None)
            gone.append(aid)
            changes.pop(aid, None)
        else:
            changes[aid] = a

    @staticmethod
    def _event(now, a, event, user, value, comment) -> tuple:
        return (now, a["alarm_id"], a["rule_id"], a["tag_id"], a.get("asset_id"), a["priority"], event, user,
                json.dumps(value) if value is not None else None, a.get("message"), comment)

    async def _commit(self, changes: dict, gone: list, events: list) -> None:
        if not (changes or gone or events):
            return
        await self.store.run(self.store.save_alarm_changes, list(changes.values()), gone, events)
        for a in changes.values():
            self.publish({"type": "alarm", "alarm": self.view(a)})
        for aid in gone:
            self.publish({"type": "alarm", "alarm_id": aid, "normal": True})
        if self.listeners and events:
            out = []
            for e in events:
                a = self.alarms.get(e[1]) or changes.get(e[1])
                view = self.view(a) if a else {"alarm_id": e[1], "rule_id": e[2], "tag_id": e[3], "asset_id": e[4], "priority": e[5],
                                               "message": e[9], "active": False, "acked": True, "state": "normal"}
                out.append((e[6], {**view, "event_ms": e[0], "event_user": e[7], "event_comment": e[10]}))
            for fn in self.listeners:
                try:
                    fn(out)
                except Exception as exc:                       # a listener must never break the alarm engine
                    log.warning("alarm listener: %s", exc)

    # ------------------------------------------------------------------ alarms raised by other services
    def register_external(self, doc: dict) -> Rule:
        """A rule that no value drives: another service (the analytics, 6.1) raises and clears its alarms."""
        r = Rule({"target": {"external": True}, "condition": {"type": "equals", "value": True}, **doc})
        self.external[r.id] = r
        self.rules[r.id] = r
        return r

    async def raise_external(self, rule_id: str, target: str, asset: str | None, active: bool, message: str | None = None,
                             value=None) -> None:
        """Active or cleared, journaled and notified like any alarm (the message replaces the rule's text)."""
        rule = self.external[rule_id]
        aid = f"{rule_id}|{target}"
        cur = self.alarms.get(aid)
        if bool(cur and cur["active"]) == active:
            return
        changes, gone, events = {}, [], []
        self._transition(aid, rule, target, asset, active, value, now_ms(), changes, gone, events)
        a = self.alarms.get(aid)
        if a is not None and active and message:
            a["message"] = message
            events[-1] = events[-1][:9] + (message,) + events[-1][10:]
        await self._commit(changes, gone, events)

    # ------------------------------------------------------------------ operator actions
    def _get(self, aid: str) -> dict:
        a = self.alarms.get(aid)
        if a is None:
            raise ApiError(404, "NOT_FOUND", f"no alarm {aid} (it may have returned to normal)")
        return a

    async def ack(self, ids: list[str], user: str, comment: str | None = None) -> int:
        now = now_ms()
        changes, gone, events = {}, [], []
        for aid in ids:
            a = self.alarms.get(aid)
            if a is None or a["acked"]:
                continue
            a.update(acked=True, acked_at=ms_to_iso(now), acked_by=user)
            events.append(self._event(now, a, "ack", user, a.get("value"), comment))
            if not a["active"] and not a.get("shelved_until"):
                self.alarms.pop(aid, None)
                gone.append(aid)
            else:
                changes[aid] = a
        await self._commit(changes, gone, events)
        return len(events)

    async def shelve(self, aid: str, minutes: float, reason: str, user: str) -> dict:
        a = self._get(aid)
        if not isinstance(minutes, (int, float)) or isinstance(minutes, bool) or not 1 <= minutes <= MAX_SHELVE_MIN:
            raise ApiError(422, "SHELVE_INVALID", f"minutes: 1 to {MAX_SHELVE_MIN} (7 days)")
        if not isinstance(reason, str) or len(reason.strip()) < 3:
            raise ApiError(422, "SHELVE_INVALID", "a reason is required to shelve an alarm")
        if PRIORITIES.get(a["priority"]) == 1 and minutes > 8 * 60:
            raise ApiError(422, "SHELVE_INVALID", "a critical alarm can be shelved for at most 8 hours")
        now = now_ms()
        a.update(shelved_until=now + int(minutes * 60000), shelved_by=user, shelve_reason=reason.strip(), shelved_at=ms_to_iso(now))
        await self._commit({aid: a}, [], [self._event(now, a, "shelved", user, a.get("value"), f"{minutes:g} min: {reason.strip()}")])
        return self.view(a)

    async def unshelve(self, aid: str, user: str) -> dict:
        a = self._get(aid)
        if not a.get("shelved_until"):
            raise ApiError(409, "NOT_SHELVED", "the alarm is not shelved")
        changes, gone, events = {}, [], []
        self._unshelve(a, user, None, now_ms(), changes, gone, events)
        await self._commit(changes, gone, events)
        return self.view(a)

    def _unshelve(self, a, user, comment, now, changes, gone, events) -> None:
        aid = a["alarm_id"]
        a.update(shelved_until=None, shelved_by=None, shelve_reason=None, shelved_at=None)
        events.append(self._event(now, a, "unshelved", user, a.get("value"), comment))
        if not a["active"] and a["acked"]:
            self.alarms.pop(aid, None)
            gone.append(aid)
        else:
            changes[aid] = a

    async def comment(self, aid: str, text: str, user: str) -> None:
        a = self._get(aid)
        if not isinstance(text, str) or not text.strip() or len(text) > 1000:
            raise ApiError(422, "COMMENT_INVALID", "a comment of 1-1000 characters")
        await self._commit({}, [], [self._event(now_ms(), a, "comment", user, a.get("value"), text.strip())])

    # ------------------------------------------------------------------ reading
    def view(self, a: dict) -> dict:
        now = now_ms()
        rule = self.rules.get(a["rule_id"])
        chatter = sum(1 for t, x in self.recent if x == a["alarm_id"] and t >= now - 60_000) >= CHATTER_PER_MIN
        return {k: a.get(k) for k in ("alarm_id", "rule_id", "tag_id", "asset_id", "asset_name", "asset_name_ar", "area", "area_ar", "priority", "name", "name_ar", "message", "message_ar",
                                     "value", "unit", "active", "acked", "activated", "cleared", "acked_at", "acked_by", "count",
                                     "shelved_by", "shelve_reason", "shelved_at")} | {
            "state": isa_state(a), "priority_rank": PRIORITIES.get(a["priority"], 9), "chattering": chatter,
            "shelved": bool(a.get("shelved_until")), "shelved_until": ms_to_iso(a["shelved_until"]) if a.get("shelved_until") else None,
            "condition": rule.doc["condition"] if rule else None}

    def summary_of(self, views: list[dict]) -> dict:
        """The summary of some alarms (a tenant's, 7.1), in the shape of summary()."""
        ids = {a["alarm_id"] for a in views}
        last10 = sum(1 for t, x in self.recent if t >= now_ms() - 600_000 and x in ids)
        shown = [a for a in views if not a.get("shelved_until")]
        by_p = {p: {"active": 0, "unacked": 0} for p in PRIORITIES}
        for a in shown:
            p = by_p.setdefault(a["priority"], {"active": 0, "unacked": 0})
            p["active"] += a["active"]
            p["unacked"] += not a["acked"]
        return {"shown": len(shown), "active": sum(a["active"] for a in shown), "unacked": sum(not a["acked"] for a in shown),
                "shelved": len(views) - len(shown), "by_priority": by_p, "rate_10min": last10, "flood": last10 > FLOOD_PER_10MIN, "pending": None}

    def summary(self) -> dict:
        now = now_ms()
        shown = [a for a in self.alarms.values() if not a.get("shelved_until")]
        by_p = {p: {"active": 0, "unacked": 0} for p in PRIORITIES}
        for a in shown:
            p = by_p.setdefault(a["priority"], {"active": 0, "unacked": 0})
            p["active"] += a["active"]
            p["unacked"] += not a["acked"]
        last10 = sum(1 for t, _ in self.recent if t >= now - 600_000)
        return {"shown": len(shown), "active": sum(a["active"] for a in shown), "unacked": sum(not a["acked"] for a in shown),
                "shelved": len(self.alarms) - len(shown), "by_priority": by_p, "rate_10min": last10, "flood": last10 > FLOOD_PER_10MIN,
                "pending": len(self.pending)}

    def list(self, qp) -> dict:
        items = list(self.alarms.values())
        shelved = qp.get("shelved") in ("1", "true", "only")
        if qp.get("shelved") == "only":
            items = [a for a in items if a.get("shelved_until")]
        elif not shelved:
            items = [a for a in items if not a.get("shelved_until")]
        for param, key in (("priority", "priority"), ("asset", "asset_id"), ("rule", "rule_id"), ("tag", "tag_id")):
            if qp.get(param):
                items = [a for a in items if (a.get(key) or "") == qp.get(param)]
        if qp.get("area"):
            items = [a for a in items if (a.get("area") or "") == qp.get("area")]
        if qp.get("state"):
            items = [a for a in items if isa_state(a) == qp.get("state")]
        q = (qp.get("q") or "").lower()
        if q:
            items = [a for a in items if q in (a.get("message") or "").lower() or q in a["tag_id"] or q in (a.get("asset_name") or "").lower()]
        items.sort(key=lambda a: (PRIORITIES.get(a["priority"], 9), a["acked"], -(a.get("activated_ms") or 0)))
        limit = max(1, min(int(qp.get("limit") or 2000), 10000))
        return {"alarms": [self.view(a) for a in items[:limit]], "total": len(items), "summary": self.summary()}

    async def kpis(self, hours: float = 24) -> dict:
        now = now_ms()
        since = now - int(hours * 3600_000)
        acts = await self.store.run(self.store.alarm_activations, since)
        buckets: dict[int, int] = {}
        per_alarm: dict[str, list[int]] = {}
        per_rule: dict[str, int] = {}
        by_p = {p: 0 for p in PRIORITIES}
        for ts, aid, rid, pr in acts:
            buckets[ts // 600_000] = buckets.get(ts // 600_000, 0) + 1
            per_alarm.setdefault(aid, []).append(ts)
            per_rule[rid] = per_rule.get(rid, 0) + 1
            by_p[pr] = by_p.get(pr, 0) + 1
        n10 = max(1, int(hours * 6))
        chattering = []
        for aid, ts in per_alarm.items():
            j = 0
            for i in range(len(ts)):
                while ts[i] - ts[j] > 60_000:
                    j += 1
                if i - j + 1 >= CHATTER_PER_MIN:
                    chattering.append(aid)
                    break
        standing = [self.view(a) for a in self.alarms.values() if a["active"] and a.get("activated_ms") and now - a["activated_ms"] > 24 * 3600_000]
        total = len(acts)
        return {"hours": hours, "activations": total, "per_hour": round(total / hours, 2), "per_10min_avg": round(total / n10, 2),
                "per_10min_max": max(buckets.values(), default=0),
                "flood_pct": round(100 * sum(1 for c in buckets.values() if c > FLOOD_PER_10MIN) / n10, 2),
                "priority_mix_pct": {p: round(100 * c / total, 1) if total else 0 for p, c in by_p.items()},
                "top": [{"alarm_id": a, "count": len(t), "message": (self.alarms.get(a) or {}).get("message")}
                        for a, t in sorted(per_alarm.items(), key=lambda kv: -len(kv[1]))[:10]],
                "top_rules": [{"rule_id": r, "name": self.rules[r].name if r in self.rules else r, "count": c}
                              for r, c in sorted(per_rule.items(), key=lambda kv: -kv[1])[:10]],
                "chattering": chattering[:50], "standing": standing[:50],
                "shelved": [self.view(a) for a in self.alarms.values() if a.get("shelved_until")][:50],
                "targets": {"per_10min_avg": "≤ 1 (ISA-18.2: very likely acceptable)", "flood_pct": "< 1 %", "priority_mix_pct": "about 5 / 15 / 80 % high to low"}}

    # ------------------------------------------------------------------ rules
    async def clean(self, doc: dict, rule_id: str | None, templates) -> dict:
        if not isinstance(doc, dict):
            raise ApiError(400, "BAD_REQUEST", "body must be an object")
        errors = []
        rid = rule_id or str(doc.get("rule_id") or "").strip()
        if not RULE_RE.match(rid):
            errors.append(f"rule_id: '{rid}' — 2-100 lower-case letters, digits, dot, dash or underscore")
        target = doc.get("target") or {}
        cond = doc.get("condition") or {}
        if not isinstance(target, dict) or ("tag" in target) == ("template" in target):
            errors.append("target: {tag} or {template, role}")
        elif "tag" in target:
            if not await self.store.run(self.store.known_tags, [str(target["tag"])]):
                errors.append(f"target: tag {target['tag']} is not configured")
            target = {"tag": str(target["tag"])}
        else:
            t = (await templates.all()).get(str(target.get("template")))
            if t is None:
                errors.append(f"target: template {target.get('template')} does not exist")
            elif target.get("role") not in {r["role"] for r in t["roles"]}:
                errors.append(f"target: {t['name']} has no role '{target.get('role')}'")
            target = {"template": str(target.get("template")), "role": str(target.get("role"))}
        ctype = cond.get("type") if isinstance(cond, dict) else None
        clean_cond: dict = {"type": ctype}
        if ctype not in CONDITIONS:
            errors.append(f"condition/type: one of {', '.join(CONDITIONS)}")
        elif ctype in NUMERIC:
            lim, db = cond.get("limit"), cond.get("deadband", 0)
            if isinstance(lim, bool) or not isinstance(lim, (int, float)):
                errors.append("condition/limit: a number")
            if isinstance(db, bool) or not isinstance(db, (int, float)) or db < 0:
                errors.append("condition/deadband: a number ≥ 0")
            clean_cond.update(limit=lim, deadband=db)
        elif ctype in ("equals", "not_equals"):
            if not isinstance(cond.get("value"), (bool, int, float, str)):
                errors.append("condition/value: true, false, a number or a text")
            clean_cond["value"] = cond.get("value")
        pr = doc.get("priority", "medium")
        if pr not in PRIORITIES:
            errors.append(f"priority: one of {', '.join(PRIORITIES)}")
        delays = {}
        for k in ("on_delay_s", "off_delay_s"):
            d = doc.get(k, 0) or 0
            if isinstance(d, bool) or not isinstance(d, (int, float)) or not 0 <= d <= 3600:
                errors.append(f"{k}: 0 to 3600 seconds")
            delays[k] = d
        msg = str(doc.get("message") or "")[:300]
        extra = {k: str(doc[k])[:300 if k == "message_ar" else 120] for k in ("message_ar", "name_ar") if doc.get(k)}
        if errors:
            raise ApiError(422, "RULE_INVALID", errors[0], details=errors)
        return {"rule_id": rid, "name": str(doc.get("name") or rid).strip()[:120], "target": target, "condition": clean_cond, "priority": pr,
                **delays, "message": msg, **extra, "enabled": doc.get("enabled", True) is not False, "description": str(doc.get("description") or "")[:1000]}

    async def save_rule(self, doc: dict, user: str) -> dict:
        await self.store.run(self.store.save_alarm_rule, doc, user)
        await self.rebuild()
        covered = [t for t, entries in self.index.items() if any(r.id == doc["rule_id"] for r, _ in entries)]
        await self.reevaluate(covered)
        return {**doc, "tags": len(covered)}

    async def reevaluate(self, tags: list[str]) -> None:
        """Evaluate rules against the current values of their tags (a new or changed rule takes effect at once)."""
        if not tags:
            return
        latest = await self.store.run(self.store.latest_of, tags)
        await self.process([{"t": t, "v": v, "q": q, "ts": ms_to_iso(ts)} for t, (v, q, ts) in latest.items()])

    async def delete_rule(self, rule_id: str) -> None:
        if rule_id not in self.rules:
            raise ApiError(404, "NOT_FOUND", f"alarm rule {rule_id} not found")
        await self.store.run(self.store.delete_alarm_rule, rule_id)
        for aid in [a for a in self.alarms if a.startswith(rule_id + "|")]:
            self.alarms.pop(aid, None)
            self.pending.pop(aid, None)
            self.publish({"type": "alarm", "alarm_id": aid, "normal": True})
        await self.rebuild()
