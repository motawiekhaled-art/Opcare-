"""Notifications (roadmap 2.2): who is told about an alarm, how, and what happens when nobody acknowledges it.

People   name, e-mail, mobile (E.164), WhatsApp number, language (en / ar), optional platform user name.
Rotas    who is on call now: weekly shifts (guards: 3 x 8 h, several people per shift, shifts may cross midnight) or a
         rotation (maintenance: one person a week, handover at 08:00), with cover overrides and a fallback.
Policies which alarms (priorities, areas, rules, assets) and a ladder of steps: at minute 0 tell the guards on shift by
         WhatsApp and SMS; at minute 5, if nobody has acknowledged, the facility manager; at minute 15 the general
         manager; optionally repeat the last step every N minutes until somebody acknowledges.
Channels one configuration per channel (notify_channels.py); passwords and tokens are secrets, named not stored here.

An alarm that a policy matches opens a "page". Each step sends messages; acknowledging the alarm (on the screen, from the
link in the message, or by replying "ACK") closes its pages and tells the people who were paged. Messages go through an
outbox: retried 3 times, every attempt logged with its delay. Several messages for one person within the group window
(default 30 s) are sent as one, so a power cut to 50 villas is one WhatsApp, not 50.
"""
from __future__ import annotations

import asyncio
import html
import logging
import re
import secrets as pysecrets
import time
import uuid
from datetime import date, datetime, timedelta, time as dtime
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from .notify_channels import CHANNELS, PROVIDERS, SendError, make_sender
from .services import ApiError
from .store import Store, iso_to_ms, ms_to_iso

log = logging.getLogger("opcare.notify")

DAYS = ["mon", "tue", "wed", "thu", "fri", "sat", "sun"]
PRIORITIES = ("critical", "high", "medium", "low")
ID_RE = re.compile(r"[a-z0-9][a-z0-9-]{0,63}")
E164 = re.compile(r"\+[1-9]\d{7,14}")
EMAIL = re.compile(r"[^@\s]+@[^@\s]+\.[^@\s]+")
HHMM = re.compile(r"([01]\d|2[0-3]):[0-5]\d")
ACK_WORDS = {"ack", "ok", "1", "yes", "y", "done", "تم", "نعم", "حاضر", "اوك"}
RETRY_S = (5, 20)                      # waits before the 2nd and 3rd attempt
GROUP_S = 30
MAX_STEPS = 6

TEXT = {
    "en": {"critical": "CRITICAL", "high": "HIGH", "medium": "MEDIUM", "low": "LOW", "escalation": "ESCALATION, not acknowledged for {n} min",
           "repeat": "REMINDER, still not acknowledged", "ack_link": "Acknowledge", "acked": "Acknowledged by {who} at {at}", "alarms": "{n} alarms",
           "more": "and {n} more", "test": "Opcare test message: notifications to you by {channel} work.", "at": "at", "nobody": "nobody on call"},
    "ar": {"critical": "حرج", "high": "عالٍ", "medium": "متوسط", "low": "منخفض", "escalation": "تصعيد: لم يتم الإقرار منذ {n} دقيقة",
           "repeat": "تذكير: لم يتم الإقرار بعد", "ack_link": "للإقرار", "acked": "تم الإقرار بواسطة {who} الساعة {at}", "alarms": "{n} إنذارات",
           "more": "و{n} أخرى", "test": "رسالة تجريبية من Opcare: الإشعارات عبر {channel} تعمل.", "at": "الساعة", "nobody": "لا أحد مناوب"},
}


def now_ms() -> int:
    return int(time.time() * 1000)


def _err(msg: str, details=None):
    return ApiError(422, "NOTIFY_INVALID", msg, details=details)


def _hm(s: str) -> dtime:
    h, m = s.split(":")
    return dtime(int(h), int(m))


# ------------------------------------------------------------------ validation
def clean_person(doc: dict, pid: str) -> dict:
    if not isinstance(doc, dict):
        raise _err("body must be an object")
    errs = []
    if not ID_RE.fullmatch(pid or ""):
        errs.append("person_id: lower-case letters, digits and dashes")
    name = str(doc.get("name") or "").strip()
    if not name:
        errs.append("name: required")
    out = {"person_id": pid, "name": name[:80], "name_ar": str(doc.get("name_ar") or "").strip()[:80] or None, "enabled": doc.get("enabled", True) is not False,
           "language": doc.get("language") if doc.get("language") in TEXT else "en"}
    for key, rx, what in (("email", EMAIL, "an e-mail address"), ("phone", E164, "international format, e.g. +201001234567"),
                          ("whatsapp", E164, "international format, e.g. +201001234567")):
        v = str(doc.get(key) or "").replace(" ", "").strip()
        if v and not rx.fullmatch(v):
            errs.append(f"{key}: {what}")
        out[key] = v or None
    if not (out["email"] or out["phone"] or out["whatsapp"]):
        errs.append("give at least one of e-mail, mobile or WhatsApp")
    out["username"] = str(doc.get("username") or "").strip() or None
    out["role"] = str(doc.get("role") or "").strip()[:60] or None
    if errs:
        raise _err(errs[0], errs)
    return out


def clean_rota(doc: dict, rid: str, people: set) -> dict:
    if not isinstance(doc, dict):
        raise _err("body must be an object")
    errs = []
    if not ID_RE.fullmatch(rid or ""):
        errs.append("rota_id: lower-case letters, digits and dashes")
    out = {"rota_id": rid, "name": str(doc.get("name") or rid).strip()[:80], "name_ar": str(doc.get("name_ar") or "").strip()[:80] or None,
           "mode": doc.get("mode", "weekly")}
    tz = doc.get("timezone")
    if tz:
        try:
            ZoneInfo(tz)
            out["timezone"] = tz
        except (ZoneInfoNotFoundError, ValueError):
            errs.append(f"timezone: unknown '{tz}'")

    def who(lst, where):
        ids = [str(x) for x in (lst or [])]
        bad = [x for x in ids if x not in people]
        if bad:
            errs.append(f"{where}: no person '{bad[0]}'")
        return ids
    if out["mode"] == "weekly":
        shifts = doc.get("shifts") or []
        if not isinstance(shifts, list) or not 1 <= len(shifts) <= 50:
            errs.append("shifts: 1 to 50 shifts")
            shifts = []
        out["shifts"] = []
        for i, sh in enumerate(shifts):
            sh = sh if isinstance(sh, dict) else {}
            days = [d for d in (sh.get("days") or []) if d in DAYS]
            if not days:
                errs.append(f"shifts[{i}].days: one or more of {', '.join(DAYS)}")
            if not (HHMM.fullmatch(str(sh.get("from", ""))) and HHMM.fullmatch(str(sh.get("to", "")))):
                errs.append(f"shifts[{i}]: from and to as HH:MM")
            ppl = who(sh.get("people"), f"shifts[{i}].people")
            if not ppl:
                errs.append(f"shifts[{i}].people: at least one person")
            out["shifts"].append({"name": str(sh.get("name") or "").strip()[:40] or None, "days": days, "from": sh.get("from"), "to": sh.get("to"), "people": ppl})
    elif out["mode"] == "rotation":
        out["members"] = who(doc.get("members"), "members")
        if not out["members"]:
            errs.append("members: at least one person")
        try:
            date.fromisoformat(str(doc.get("start")))
            out["start"] = str(doc.get("start"))
        except ValueError:
            errs.append("start: the first handover date, YYYY-MM-DD")
        out["handover"] = doc.get("handover", "08:00")
        if not HHMM.fullmatch(str(out["handover"])):
            errs.append("handover: HH:MM")
        try:
            out["length_days"] = int(doc.get("length_days", 7))
            if not 1 <= out["length_days"] <= 28:
                raise ValueError
        except (TypeError, ValueError):
            errs.append("length_days: 1 to 28")
    else:
        errs.append("mode: weekly or rotation")
    out["overrides"] = []
    for i, o in enumerate(doc.get("overrides") or []):
        o = o if isinstance(o, dict) else {}
        try:
            f, t = iso_to_ms(o["from"]), iso_to_ms(o["to"])
            if t <= f:
                raise ValueError
        except (KeyError, TypeError, ValueError):
            errs.append(f"overrides[{i}]: from and to as date-times, to after from")
            continue
        out["overrides"].append({"from": ms_to_iso(f), "to": ms_to_iso(t), "people": who(o.get("people"), f"overrides[{i}].people"),
                                 "note": str(o.get("note") or "")[:120] or None})
    out["fallback"] = who(doc.get("fallback"), "fallback")
    if errs:
        raise _err(errs[0], errs)
    return out


def clean_policy(doc: dict, pid: str, people: set, rotas: set) -> dict:
    if not isinstance(doc, dict):
        raise _err("body must be an object")
    errs = []
    if not ID_RE.fullmatch(pid or ""):
        errs.append("policy_id: lower-case letters, digits and dashes")
    m = doc.get("match") or {}
    match = {"priorities": [p for p in (m.get("priorities") or []) if p in PRIORITIES],
             "areas": [str(a) for a in (m.get("areas") or []) if str(a).strip()],
             "rules": [str(r) for r in (m.get("rules") or []) if str(r).strip()],
             "assets": [str(a) for a in (m.get("assets") or []) if str(a).strip()]}
    if len(match["priorities"]) != len(m.get("priorities") or []):
        errs.append("match.priorities: critical, high, medium, low")
    steps, last = [], -1.0
    raw = doc.get("steps") or []
    if not isinstance(raw, list) or not 1 <= len(raw) <= MAX_STEPS:
        errs.append(f"steps: 1 to {MAX_STEPS} steps")
        raw = []
    for i, st in enumerate(raw):
        st = st if isinstance(st, dict) else {}
        try:
            after = float(st.get("after_min", 0))
            if after < 0 or after > 10080 or after <= last:
                raise ValueError
        except (TypeError, ValueError):
            errs.append(f"steps[{i}].after_min: minutes after the alarm, each step later than the one before")
            after = last + 1
        last = after
        targets = []
        for t in st.get("targets") or []:
            if isinstance(t, dict) and t.get("rota") in rotas:
                targets.append({"rota": t["rota"]})
            elif isinstance(t, dict) and t.get("person") in people:
                targets.append({"person": t["person"]})
            elif isinstance(t, dict) and t.get("webhook"):
                targets.append({"webhook": True})
            else:
                errs.append(f"steps[{i}].targets: no rota or person {t!r}")
        if not targets:
            errs.append(f"steps[{i}].targets: at least one rota or person")
        chans = [c for c in (st.get("channels") or []) if c in CHANNELS and c != "webhook"]
        if not chans and not any("webhook" in t for t in targets):
            errs.append(f"steps[{i}].channels: one or more of whatsapp, sms, email, push")
        steps.append({"after_min": after, "targets": targets, "channels": chans})
    try:
        repeat = float(doc.get("repeat_min") or 0)
        if repeat and not 1 <= repeat <= 1440:
            raise ValueError
    except (TypeError, ValueError):
        errs.append("repeat_min: 0 (no) or 1 to 1440 minutes")
        repeat = 0
    if errs:
        raise _err(errs[0], errs)
    return {"policy_id": pid, "name": str(doc.get("name") or pid).strip()[:80], "name_ar": str(doc.get("name_ar") or "").strip()[:80] or None,
            "enabled": doc.get("enabled", True) is not False,
            "match": match, "steps": steps, "repeat_min": repeat, "stop_when_cleared": bool(doc.get("stop_when_cleared")),
            "notify_ack": doc.get("notify_ack", True) is not False}


def clean_channel(doc: dict, cid: str) -> dict:
    if cid not in CHANNELS:
        raise ApiError(404, "NOT_FOUND", f"no channel '{cid}': whatsapp, sms, email, webhook or push")
    if not isinstance(doc, dict):
        raise _err("body must be an object")
    provider = doc.get("provider") or PROVIDERS[cid][0]
    if provider not in PROVIDERS[cid]:
        raise _err(f"provider: {' or '.join(PROVIDERS[cid])}")
    need = {("email", "smtp"): ("host", "sender"), ("sms", "twilio"): ("account_sid", "auth_token_ref", "sender"), ("sms", "http"): ("url",),
            ("sms", "cequens"): ("sender", "token_ref"), ("sms", "victorylink"): ("username", "password_ref", "sender"),
            ("sms", "smsmisr"): ("username", "password_ref", "sender"),
            ("whatsapp", "meta"): ("phone_number_id", "access_token_ref"), ("whatsapp", "twilio"): ("account_sid", "auth_token_ref", "sender"),
            ("webhook", "webhook"): ("url",), ("push", "webpush"): ("subject",)}[(cid, provider)]
    missing = [k for k in need if not str(doc.get(k) or "").strip()]
    if missing:
        raise _err(f"{missing[0]}: required for {cid} by {provider}", [f"{k}: required" for k in missing])
    for k in ("url", "api_base", "fcm_api_base"):
        if doc.get(k) and not re.match(r"https?://", str(doc[k])):
            raise _err(f"{k}: an http:// or https:// address")
    for k, v in doc.items():
        if k.endswith("_ref") and v and not re.fullmatch(r"[A-Za-z0-9._-]{1,128}", str(v)):
            raise _err(f"{k}: the name of a stored secret")
        if re.search(r"(password|token|secret|key)$", k) and not k.endswith("_ref") and v:
            raise _err(f"{k}: do not put passwords or tokens here; store them as a secret and give its name in {k}_ref")
    if cid == "push" and not re.match(r"(mailto:|https://)", str(doc.get("subject"))):
        raise _err("subject: a contact for the push services, mailto:someone@company.com or https://…")
    if doc.get("number_format", "local") not in ("local", "international"):
        raise _err("number_format: local (01…) or international (201…)")
    if provider == "smsmisr" and str(doc.get("environment", 1)) not in ("1", "2"):
        raise _err("environment: 1 (live) or 2 (SMS Misr test mode)")
    limit = {"cequens": 11, "victorylink": 12}.get(provider)
    if cid == "sms" and limit and len(str(doc.get("sender"))) > limit and not str(doc["sender"]).isdigit():
        raise _err(f"sender: the sender name registered with the provider, at most {limit} characters")
    if cid == "email" and doc.get("security", "starttls") not in ("starttls", "ssl", "none"):
        raise _err("security: starttls, ssl or none")
    keep = {"provider": provider, "enabled": doc.get("enabled", True) is not False}
    for k, v in doc.items():
        if k not in keep and isinstance(v, (str, int, float, bool, dict, list)) and k not in ("channel", "updated", "updated_by"):
            keep[k] = v
    return keep


# ------------------------------------------------------------------ on call
def _local(ms: int, tz: ZoneInfo) -> datetime:
    return datetime.fromtimestamp(ms / 1000, tz)


def on_call(rota: dict, at_ms: int, tz: ZoneInfo) -> list[str]:
    """Person ids on call at a moment (overrides first, then shifts / rotation, then the fallback)."""
    tz = ZoneInfo(rota["timezone"]) if rota.get("timezone") else tz
    cover = [p for o in rota.get("overrides", []) if iso_to_ms(o["from"]) <= at_ms < iso_to_ms(o["to"]) for p in o["people"]]
    if cover:
        return list(dict.fromkeys(cover))
    now = _local(at_ms, tz)
    found: list[str] = []
    if rota["mode"] == "weekly":
        for sh in rota["shifts"]:
            f, t = _hm(sh["from"]), _hm(sh["to"])
            for back in (0, 1):                     # a shift that started yesterday may run past midnight
                day = now.date() - timedelta(days=back)
                if DAYS[day.weekday()] not in sh["days"]:
                    continue
                start = datetime.combine(day, f, tzinfo=tz)
                end = datetime.combine(day if t > f else day + timedelta(days=1), t, tzinfo=tz)
                if start <= now < end:
                    found += sh["people"]
    else:
        start = datetime.combine(date.fromisoformat(rota["start"]), _hm(rota["handover"]), tzinfo=tz)
        # count handovers in local days, so a DST change does not move the handover hour
        days = (now.date() - start.date()).days - (1 if now.timetz().replace(tzinfo=None) < start.time() else 0)
        idx = (days // rota["length_days"]) % len(rota["members"]) if now >= start else 0
        found = [rota["members"][idx]]
    return list(dict.fromkeys(found)) or list(rota.get("fallback") or [])


def next_change(rota: dict, at_ms: int, tz: ZoneInfo, horizon_days: int = 8) -> int | None:
    """When the people on call next change (for "until 16:00" on the screen)."""
    tzr = ZoneInfo(rota["timezone"]) if rota.get("timezone") else tz
    now = _local(at_ms, tzr)
    times = set()
    for d in range(horizon_days + 1):
        day = now.date() + timedelta(days=d)
        for sh in rota.get("shifts", []):
            for hm in (sh["from"], sh["to"]):
                times.add(int(datetime.combine(day, _hm(hm), tzinfo=tzr).timestamp() * 1000))
        if rota["mode"] == "rotation":
            times.add(int(datetime.combine(day, _hm(rota["handover"]), tzinfo=tzr).timestamp() * 1000))
    for o in rota.get("overrides", []):
        times.update((iso_to_ms(o["from"]), iso_to_ms(o["to"])))
    current = on_call(rota, at_ms, tz)
    for t in sorted(x for x in times if x > at_ms):
        if on_call(rota, t, tz) != current:
            return t
    return None


# ------------------------------------------------------------------ engine
class Notifier:
    def __init__(self, store: Store, secret=None, publish=None, ack=None, tz: str | None = None):
        """secret(name) -> value of a stored secret; ack(alarm_ids, user, comment) acknowledges alarms (AlarmEngine.ack)."""
        self.store = store
        self.secret = secret or (lambda name: None)
        self.publish = publish or (lambda msg: None)
        self.ack_alarms = ack
        self.tz = ZoneInfo(tz or store.tz_name)
        self.clock = now_ms
        self.people: dict[str, dict] = {}
        self.rotas: dict[str, dict] = {}
        self.policies: dict[str, dict] = {}
        self.channels: dict[str, dict] = {}
        self.settings: dict = {}
        self.pages: dict[str, dict] = {}            # open pages
        self._closed: dict[str, dict] = {}          # recently closed pages (texts of "acknowledged" messages)
        self.links: dict[str, dict] = {}            # token -> {"person": id, "pages": [page ids]}
        self.outbox: list[dict] = []                # messages waiting to be sent or retried
        self.last_sent: dict[tuple, int] = {}       # (person, channel) -> ms of the last alert sent (group window)
        self.inbox: list = []
        self._wake = asyncio.Event()
        self._task: asyncio.Task | None = None
        self._busy: set = set()
        self.stats = {"sent": 0, "failed": 0, "grouped": 0}

    # -------------------------------------------------------------- configuration
    async def load(self) -> None:
        docs = await self.store.run(self.store.notify_docs)
        self.people = {d["id"]: d["doc"] for d in docs if d["kind"] == "person"}
        self.rotas = {d["id"]: d["doc"] for d in docs if d["kind"] == "rota"}
        self.policies = {d["id"]: d["doc"] for d in docs if d["kind"] == "policy"}
        self.channels = {d["id"]: {**d["doc"], "updated": d["updated"], "updated_by": d["updated_by"]} for d in docs if d["kind"] == "channel"}
        self.settings = next((d["doc"] for d in docs if d["kind"] == "settings" and d["id"] == "general"), {})
        if not self.pages:
            for p in await self.store.run(self.store.open_pages):
                self.pages[p["page_id"]] = p
            for p in self.pages.values():
                for tok, l in p.get("links", {}).items():
                    self.links[tok] = l

    @property
    def group_s(self) -> float:
        return float(self.settings.get("group_window_s", GROUP_S))

    @property
    def public_url(self) -> str | None:
        return (self.settings.get("public_url") or "").rstrip("/") or None

    async def save_doc(self, kind: str, id_: str, doc: dict, user: str) -> dict:
        if kind == "person":
            doc = clean_person(doc, id_)
        elif kind == "rota":
            doc = clean_rota(doc, id_, set(self.people))
        elif kind == "policy":
            doc = clean_policy(doc, id_, set(self.people), set(self.rotas))
        elif kind == "channel":
            doc = clean_channel(doc, id_)
        elif kind == "settings":
            url = str(doc.get("public_url") or "").strip().rstrip("/")
            if url and not re.match(r"https?://[^/\s]+", url):
                raise _err("public_url: the address people use to reach this platform, e.g. https://opcare.example.com")
            try:
                g = float(doc.get("group_window_s", GROUP_S))
                if not 0 <= g <= 300:
                    raise ValueError
            except (TypeError, ValueError):
                raise _err("group_window_s: 0 to 300 seconds") from None
            doc = {"public_url": url or None, "group_window_s": g}
        await self.store.run(self.store.save_notify_doc, kind, id_, doc, user)
        await self.load()
        return doc

    async def delete_doc(self, kind: str, id_: str) -> None:
        if kind == "person":
            used = [f"rota {r}" for r, d in self.rotas.items() if id_ in str(d)] + \
                   [f"policy {p}" for p, d in self.policies.items() if {"person": id_} in [t for s in d["steps"] for t in s["targets"]]]
            if used:
                raise ApiError(409, "IN_USE", f"{id_} is used by {used[0]}; take them out first", details=used)
        if kind == "rota":
            used = [p for p, d in self.policies.items() if {"rota": id_} in [t for s in d["steps"] for t in s["targets"]]]
            if used:
                raise ApiError(409, "IN_USE", f"rota {id_} is used by policy {used[0]}", details=used)
        if not await self.store.run(self.store.delete_notify_doc, kind, id_):
            raise ApiError(404, "NOT_FOUND", f"no {kind} '{id_}'")
        await self.load()

    def on_call_now(self) -> list[dict]:
        now = self.clock()
        out = []
        for rid, r in self.rotas.items():
            ids = on_call(r, now, self.tz)
            nxt = next_change(r, now, self.tz)
            out.append({"rota_id": rid, "name": r["name"], "name_ar": r.get("name_ar"), "people": [self._person(i) for i in ids],
                        "until": ms_to_iso(nxt) if nxt else None, "override": any(iso_to_ms(o["from"]) <= now < iso_to_ms(o["to"]) for o in r.get("overrides", []))})
        return out

    # -------------------------------------------------------------- alarm events in
    def on_alarm_events(self, events: list) -> None:
        """AlarmEngine listener (runs inside the engine's commit): queue, handled in order by the worker."""
        self.inbox.extend(events)
        self._wake.set()

    def matches(self, policy: dict, a: dict) -> bool:
        m = policy["match"]
        return policy["enabled"] and (not m["priorities"] or a.get("priority") in m["priorities"]) \
            and (not m["areas"] or a.get("area") in m["areas"]) and (not m["rules"] or a.get("rule_id") in m["rules"]) \
            and (not m["assets"] or any((a.get("asset_id") or "").startswith(x) for x in m["assets"]))

    async def _handle(self, event: str, a: dict) -> None:
        now = self.clock()
        if event == "active":
            open_for = {p["policy_id"] for p in self.pages.values() if p["alarm_id"] == a["alarm_id"]}
            for pol in self.policies.values():
                if pol["policy_id"] in open_for or not self.matches(pol, a):
                    continue
                page = {"page_id": uuid.uuid4().hex[:12], "alarm_id": a["alarm_id"], "policy_id": pol["policy_id"], "policy_name": pol["name"], "policy_name_ar": pol.get("name_ar"),
                        "state": "open", "created_ms": now, "alarm_ms": a.get("event_ms") or now, "step": -1, "last_sent_ms": None,
                        "alarm": {k: a.get(k) for k in ("rule_id", "tag_id", "asset_id", "asset_name", "asset_name_ar", "area", "area_ar", "priority", "message", "message_ar", "value", "unit")},
                        "paged": [], "channels_used": {}, "links": {}, "steps_sent": []}
                self.pages[page["page_id"]] = page
                await self._advance(page, now)
        elif event == "ack":
            await self._close(a["alarm_id"], "acked", a.get("event_user"), now)
        elif event == "shelved":
            await self._close(a["alarm_id"], "shelved", a.get("event_user"), now)
        elif event == "cleared":
            for p in [p for p in self.pages.values() if p["alarm_id"] == a["alarm_id"]]:
                if self.policies.get(p["policy_id"], {}).get("stop_when_cleared"):
                    await self._close_page(p, "cleared", None, now)
        if a.get("state") == "normal":
            await self._close(a["alarm_id"], "normal", a.get("event_user"), now)

    # -------------------------------------------------------------- pages
    def _due(self, page: dict, pol: dict) -> int | None:
        steps, i = pol["steps"], page["step"]
        if i + 1 < len(steps):
            return page["alarm_ms"] + int(steps[i + 1]["after_min"] * 60000)
        if pol.get("repeat_min") and page["last_sent_ms"]:
            return page["last_sent_ms"] + int(pol["repeat_min"] * 60000)
        return None

    async def _advance(self, page: dict, now: int) -> None:
        pol = self.policies.get(page["policy_id"])
        if not pol:
            await self._close_page(page, "policy deleted", None, now)
            return
        changed = False
        while page["state"] == "open":
            due = self._due(page, pol)
            if due is None or due > now:
                break
            if page["step"] + 1 < len(pol["steps"]):
                page["step"] += 1
                kind = "alert" if page["step"] == 0 else "escalation"
            else:
                kind = "repeat"
            self._send_step(page, pol, page["step"], kind, now)
            page["last_sent_ms"] = now
            changed = True
        page["next_ms"] = self._due(page, pol)
        if changed:
            await self.store.run(self.store.save_pages, [page])
            self.publish({"type": "notify", "page": self.page_view(page)})
            self._wake.set()

    def recipients(self, step: dict, now: int) -> list[str]:
        ids = []
        for t in step["targets"]:
            if "rota" in t and t["rota"] in self.rotas:
                ids += on_call(self.rotas[t["rota"]], now, self.tz)
            elif "person" in t:
                ids.append(t["person"])
        return [i for i in dict.fromkeys(ids) if self.people.get(i, {}).get("enabled", False)]

    def _link(self, page: dict, person: str) -> str | None:
        tok = next((t for t, l in page["links"].items() if l["person"] == person), None)
        if not tok:
            tok = pysecrets.token_urlsafe(12)
            page["links"][tok] = {"person": person, "pages": [page["page_id"]]}
            self.links[tok] = page["links"][tok]
        return f"{self.public_url}/a/{tok}" if self.public_url else None

    def _send_step(self, page: dict, pol: dict, idx: int, kind: str, now: int) -> None:
        step = pol["steps"][idx]
        people = self.recipients(step, now)
        page["steps_sent"].append({"step": idx, "kind": kind, "at": ms_to_iso(now), "people": people})
        for pid in people:
            if pid not in page["paged"]:
                page["paged"].append(pid)
            person = self.people[pid]
            for ch in step["channels"]:
                addr = self._address(person, ch)
                if addr:
                    page["channels_used"].setdefault(pid, ch)
                    self._queue(page, pid, ch, addr, kind, now, idx)
        if any("webhook" in t for t in step["targets"]) and self.channels.get("webhook", {}).get("enabled"):
            self._queue(page, None, "webhook", self.channels["webhook"]["url"], kind, now, idx)
        if not people and not any("webhook" in t for t in step["targets"]):
            self.outbox.append({"ts_ms": now, "page_id": page["page_id"], "alarm_id": page["alarm_id"], "person_id": None, "channel": "-",
                                "address": "-", "kind": kind, "status": "failed", "text": TEXT["en"]["nobody"], "error": "nobody on call for this step",
                                "due_ms": now, "attempts": 0, "step": idx})

    @staticmethod
    def _address(person: dict, ch: str) -> str | None:
        return {"whatsapp": person.get("whatsapp"), "sms": person.get("phone"), "email": person.get("email"),
                "push": person.get("username")}.get(ch)

    def queue_report(self, pid: str, ch: str, addr: str, content: dict) -> None:
        """A report (roadmap 2.4) for one person on one channel: the content is ready (in the person's language); it goes
        through the outbox like an alarm message, with its retries and its line in the log."""
        now = self.clock()
        self.outbox.append({"ts_ms": now, "page_id": None, "alarm_id": None, "person_id": pid, "channel": ch, "address": addr, "kind": "report",
                            "status": "queued", "due_ms": now, "attempts": 0, "step": None, "content": content, "text": content["subject"][:2000]})

    def wake(self) -> None:
        self._wake.set()

    def _queue(self, page, pid, ch, addr, kind, now, idx) -> None:
        self.outbox.append({"ts_ms": now, "page_id": page["page_id"], "alarm_id": page["alarm_id"], "person_id": pid, "channel": ch,
                            "address": addr, "kind": kind, "status": "queued", "due_ms": now, "attempts": 0, "step": idx})

    async def _close(self, alarm_id: str, reason: str, user: str | None, now: int) -> None:
        for p in [p for p in self.pages.values() if p["alarm_id"] == alarm_id]:
            await self._close_page(p, reason, user, now)

    async def _close_page(self, page: dict, reason: str, user: str | None, now: int) -> None:
        page.update(state="closed", close_reason=reason, closed_by=user, closed_ms=now, next_ms=None)
        self.pages.pop(page["page_id"], None)
        self._closed[page["page_id"]] = page
        while len(self._closed) > 5000:
            self._closed.pop(next(iter(self._closed)))
        for tok in page.get("links", {}):
            self.links.pop(tok, None)
        # messages still waiting for this page are not sent any more
        for m in self.outbox:
            if m["page_id"] == page["page_id"] and m["status"] in ("queued", "retrying") and m["kind"] != "ack":
                m["status"], m["error"] = "cancelled", f"alarm {reason} before sending"
        pol = self.policies.get(page["policy_id"], {})
        if reason == "acked" and pol.get("notify_ack", True):
            for pid in page["paged"]:
                ch = page["channels_used"].get(pid)
                person = self.people.get(pid)
                if ch and person and self._address(person, ch):
                    self.outbox.append({"ts_ms": now, "page_id": page["page_id"], "alarm_id": page["alarm_id"], "person_id": pid, "channel": ch,
                                        "address": self._address(person, ch), "kind": "ack", "status": "queued", "due_ms": now, "attempts": 0,
                                        "who": self._who(user), "step": None})
        await self.store.run(self.store.save_pages, [page])
        self.publish({"type": "notify", "page": self.page_view(page)})
        self._wake.set()

    def _who(self, user: str | None) -> str:
        if not user:
            return "?"
        p = next((p for p in self.people.values() if p.get("username") == user), None)
        return p["name"] if p else user

    def page_view(self, p: dict) -> dict:
        return {k: p.get(k) for k in ("page_id", "alarm_id", "policy_id", "policy_name", "policy_name_ar", "state", "step", "alarm", "steps_sent", "close_reason", "closed_by")} | {
            "created": ms_to_iso(p["created_ms"]), "next": ms_to_iso(p["next_ms"]) if p.get("next_ms") else None,
            "closed": ms_to_iso(p["closed_ms"]) if p.get("closed_ms") else None,
            "paged": [self._person(i) for i in p["paged"]]}

    def _person(self, pid: str) -> dict:
        person = self.people.get(pid, {})
        return {"person_id": pid, "name": person.get("name", pid), "name_ar": person.get("name_ar")}

    # -------------------------------------------------------------- texts
    def _time(self, ms: int) -> str:
        return _local(ms, self.tz).strftime("%H:%M")

    def _alarm_line(self, page: dict, lang: str = "en") -> str:
        a = page["alarm"]
        if lang == "ar" and a.get("message_ar"):
            return a["message_ar"]
        return a.get("message") or f"{a.get('rule_id')}: {a.get('asset_name') or a.get('tag_id')}"

    def compose(self, msgs: list[dict], lang: str) -> dict:
        """One message (or a group of messages for one person on one channel) -> subject, text, html, template params."""
        T = TEXT[lang]
        first = msgs[0]
        page = self._page_any(first["page_id"])
        if first["kind"] == "report":
            return first["content"]
        if first["kind"] == "test":
            t = T["test"].format(channel=first["channel"])
            return {"subject": "Opcare test", "text": t, "html": None, "params": ["TEST", t, self._time(self.clock()), "-"], "payload": {"type": "test", "text": t}}
        if first["kind"] == "ack":
            acked = [self._page_any(m["page_id"]) for m in msgs]
            what = self._alarm_line(page, lang) if len(acked) == 1 else f"{T['alarms'].format(n=len(acked))}: " + "; ".join(self._alarm_line(p, lang) for p in acked[:3]) \
                + (f"; {T['more'].format(n=len(acked) - 3)}" if len(acked) > 3 else "")
            whos = ", ".join(dict.fromkeys(m.get("who", "?") for m in msgs))
            t = f"{T['acked'].format(who=whos, at=self._time(first['ts_ms']))}: {what}"
            return {"subject": t[:150], "text": t, "html": None, "params": ["OK", t, self._time(first["ts_ms"]), "-"],
                    "payload": {"type": "acknowledged", "alarm_ids": [p["alarm_id"] for p in acked], "by": whos, "text": t}}
        pages = [self._page_any(m["page_id"]) for m in msgs]
        prios = sorted({p["alarm"]["priority"] for p in pages}, key=PRIORITIES.index)
        top = T[prios[0]]
        link = None
        if first.get("person_id") and first["channel"] != "webhook":
            if len(pages) == 1:
                link = self._link(pages[0], first["person_id"])
            elif self.public_url:
                tok = pysecrets.token_urlsafe(12)
                self.links[tok] = {"person": first["person_id"], "pages": [p["page_id"] for p in pages]}
                for p in pages:
                    p["links"][tok] = self.links[tok]
                link = f"{self.public_url}/a/{tok}"
        if len(pages) == 1:
            p = pages[0]
            prefix = ""
            if first["kind"] == "escalation":
                steps = self.policies.get(p["policy_id"], {}).get("steps") or []
                n = int(steps[first["step"]]["after_min"]) if first.get("step") is not None and first["step"] < len(steps) else 0
                prefix = T["escalation"].format(n=n) + ": "
            elif first["kind"] == "repeat":
                prefix = T["repeat"] + ": "
            where = f" · {p['alarm']['area']}" if p["alarm"].get("area") and p["alarm"]["area"] not in self._alarm_line(p, lang) else ""
            body = f"{prefix}{self._alarm_line(p, lang)}{where} · {self._time(p['alarm_ms'])}"
            text = f"[{top}] {body}" + (f". {T['ack_link']}: {link}" if link else "")
            params = [top, f"{prefix}{self._alarm_line(p, lang)}{where}", self._time(p["alarm_ms"]), link or "-"]
            subject = f"[{top}] {self._alarm_line(p, lang)}"[:150]
        else:
            counts = ", ".join(f"{T[pr]} ×{sum(1 for p in pages if p['alarm']['priority'] == pr)}" for pr in prios)
            lines = [self._alarm_line(p, lang) for p in sorted(pages, key=lambda p: PRIORITIES.index(p["alarm"]["priority"]))]
            shown = "; ".join(lines[:3]) + (f"; {T['more'].format(n=len(lines) - 3)}" if len(lines) > 3 else "")
            body = f"{T['alarms'].format(n=len(pages))} ({counts}): {shown}"
            text = f"[{top}] {body}" + (f". {T['ack_link']}: {link}" if link else "")
            params = [top, body, self._time(min(p["alarm_ms"] for p in pages)), link or "-"]
            subject = f"[{top}] {T['alarms'].format(n=len(pages))}: {lines[0]}"[:150]
        html_body = None
        if first["channel"] == "email":
            items = [self._alarm_line(p, lang) for p in pages]
            rows = "".join(f"<li>{html.escape(x)}</li>" for x in items[:50]) + (f"<li>… {len(items) - 50}</li>" if len(items) > 50 else "")
            color = {"critical": "#B42318", "high": "#C4320A", "medium": "#A15C07", "low": "#175CD3"}[prios[0]]
            button = f'<p><a href="{html.escape(link)}" style="background:{color};color:#fff;padding:10px 18px;border-radius:6px;text-decoration:none;font-weight:bold">{T["ack_link"]}</a></p>' if link else ""
            dirn = ' dir="rtl"' if lang == "ar" else ""
            html_body = (f'<div{dirn} style="font-family:Segoe UI,Arial,sans-serif;font-size:15px">'
                         f'<p style="color:{color};font-weight:bold;font-size:17px">{html.escape(text.split(". " + T["ack_link"])[0])}</p>'
                         f'<ul>{rows}</ul>{button}<p style="color:#5B6B7B;font-size:12px">Opcare DAQ · {html.escape(pages[0]["policy_name"])}</p></div>')
        payload = {"type": "alarm-notification", "kind": first["kind"], "text": text, "ack_url": link,
                   "alarms": [{"alarm_id": p["alarm_id"], **p["alarm"], "activated": ms_to_iso(p["alarm_ms"]), "policy": p["policy_id"]} for p in pages]}
        return {"subject": subject, "text": text, "html": html_body, "params": params, "payload": payload}

    def _page_any(self, page_id: str | None) -> dict:
        if page_id in self.pages:
            return self.pages[page_id]
        return self._closed.get(page_id) or {"page_id": page_id, "alarm_id": None, "alarm": {"priority": "low", "message": ""}, "alarm_ms": self.clock(),
                                            "policy_id": None, "policy_name": "", "links": {}}

    # -------------------------------------------------------------- outbox
    async def _flush(self) -> None:
        """Log new messages, group them per person and channel, send what is due."""
        now = self.clock()
        new = [m for m in self.outbox if "id" not in m]
        if new:
            ids = await self.store.run(self.store.log_messages, new)
            for m, i in zip(new, ids):
                m["id"] = i
                if m["status"] == "failed":
                    await self._update(i, error=m.get("error"))
        for m in [m for m in self.outbox if m["status"] == "cancelled"]:
            await self._update(m["id"], status="cancelled", error=m.get("error"))
        self.outbox = [m for m in self.outbox if m["status"] in ("queued", "retrying")]
        groups: dict[tuple, list] = {}
        for m in self.outbox:
            if m["due_ms"] <= now and m["id"] not in self._busy:
                cls = "alert" if m["kind"] in ("alert", "escalation", "repeat") else "ack" if m["kind"] == "ack" else f"one-{m['id']}"
                groups.setdefault((m["person_id"], m["channel"], m["address"], cls), []).append(m)
        for (pid, ch, addr, cls), msgs in groups.items():
            if cls in ("alert", "ack") and pid and self.group_s > 0:
                last = self.last_sent.get((pid, ch, cls))
                fresh = [m for m in msgs if m["attempts"] == 0]
                if last and now - last < self.group_s * 1000 and fresh:
                    hold = last + int(self.group_s * 1000)        # inside the window: wait, then send all together
                    for m in fresh:
                        m["due_ms"] = max(m["due_ms"], hold)
                    msgs = [m for m in msgs if m["attempts"] > 0]
                    if not msgs:
                        continue
                self.last_sent[(pid, ch, cls)] = now
                batches = [msgs]
            else:
                batches = [[m] for m in msgs]
            for batch in batches:
                for m in batch:
                    self._busy.add(m["id"])
                asyncio.get_running_loop().create_task(self._deliver(batch))

    async def _update(self, id_: int, **fields) -> None:
        await self.store.run(lambda: self.store.update_message(id_, **fields))

    async def _deliver(self, batch: list[dict]) -> None:
        first = batch[0]
        try:
            cfg = self.channels.get(first["channel"])
            lang = self.people.get(first["person_id"] or "", {}).get("language", "en")
            content = self.compose(batch, lang)
            if first.get("page_id") in self.pages:
                await self.store.run(self.store.save_pages, [self.pages[first["page_id"]]])     # its new link tokens
            for m in batch:
                m["attempts"] += 1
            if not cfg or not cfg.get("enabled", True):
                raise SendError(f"the {first['channel']} channel is not set up")
            if first["channel"] == "push":
                ref = await self._push(first["address"], content, cfg)
            else:
                sender = make_sender(first["channel"], cfg, self.secret, self.public_url)
                msg = {"to": first["address"], "language": lang, **content}
                ref = await asyncio.to_thread(sender.send, msg)
            done = self.clock()
            first.update(ref=ref, latency_ms=done - first["ts_ms"], error=None)
            for i, m in enumerate(batch):
                latency = done - m["ts_ms"]
                if i == 0:
                    await self._update(m["id"], status="sent", attempts=m["attempts"], latency_ms=latency,
                                         provider_ref=ref, text=content["text"][:2000], error=None)
                else:
                    await self._update(m["id"], status="grouped", attempts=m["attempts"], latency_ms=latency,
                                         error=f"sent together with #{first['id']}")
                m["status"] = "sent" if i == 0 else "grouped"
            self.stats["sent"] += 1
            self.stats["grouped"] += len(batch) - 1
        except Exception as exc:                                   # SendError, or a bug: never lose the message silently
            reason = str(exc) if isinstance(exc, SendError) else f"{type(exc).__name__}: {exc}"
            first["error"] = reason
            for m in batch:
                if m["attempts"] <= len(RETRY_S) and isinstance(exc, SendError):
                    m["status"], m["due_ms"] = "retrying", self.clock() + RETRY_S[m["attempts"] - 1] * 1000
                else:
                    m["status"] = "failed"
                    self.stats["failed"] += 1
                await self._update(m["id"], status=m["status"], attempts=m["attempts"], error=reason[:500])
            log.warning("notify %s to %s: %s", first["channel"], first["address"], reason)
        finally:
            for m in batch:
                self._busy.discard(m["id"])
            self._wake.set()

    # -------------------------------------------------------------- push to the technician app (roadmap 2.4)
    async def vapid(self) -> dict:
        """The server's push key pair, made on first use and kept in the settings."""
        from . import webpush
        v = await self.store.run(self.store.get_setting, "push.vapid")
        if not v:
            v = webpush.new_vapid()
            await self.store.run(self.store.set_setting, "push.vapid", v, "system")
        return v

    async def _push(self, username: str, content: dict, cfg: dict) -> str:
        from . import webpush
        subs = await self.store.run(self.store.push_subscriptions, username)
        if not subs:
            raise SendError(f"no phone of {username} has the app's alerts turned on")
        vapid = await self.vapid()
        p = content.get("payload") or {}
        message = {"title": content["subject"], "body": content["text"][:400], "tag": p.get("alarms", [{}])[0].get("alarm_id") if p.get("alarms") else p.get("type"),
                   "url": "/app/#alarms", "priority": (p.get("alarms") or [{}])[0].get("priority")}
        ok, errors = 0, []
        for sub in subs:
            try:
                await asyncio.to_thread(webpush.send, sub, message, vapid, cfg["subject"])
                ok += 1
            except webpush.PushError as e:
                errors.append(str(e))
                if e.gone:
                    await self.store.run(self.store.delete_push_subscription, sub["endpoint"])
        if not ok:
            raise SendError("; ".join(errors)[:300])
        return f"push:{ok}"

    # -------------------------------------------------------------- worker
    def start(self) -> None:
        self._task = asyncio.get_running_loop().create_task(self._run())

    async def stop(self) -> None:
        if self._task:
            self._task.cancel()
            try:
                await self._task
            except asyncio.CancelledError:
                pass

    async def _run(self) -> None:
        while True:
            try:
                await asyncio.wait_for(self._wake.wait(), 1.0)
            except asyncio.TimeoutError:
                pass
            self._wake.clear()
            try:
                await self.step()
            except Exception as exc:
                log.warning("notify: %s", exc)

    async def step(self) -> None:
        """Handle alarm events, advance escalations that are due, send the outbox."""
        while self.inbox:
            event, a = self.inbox.pop(0)
            await self._handle(event, a)
        now = self.clock()
        for page in list(self.pages.values()):
            if page.get("next_ms") and page["next_ms"] <= now:
                await self._advance(page, now)
        await self._flush()

    # -------------------------------------------------------------- operator-facing
    async def test(self, person_id: str, channel: str, user: str) -> dict:
        person = self.people.get(person_id)
        if not person:
            raise ApiError(404, "NOT_FOUND", f"no person '{person_id}'")
        addr = self._address(person, channel) if channel != "webhook" else self.channels.get("webhook", {}).get("url")
        if not addr:
            raise _err(f"{person['name']} has no {channel} address")
        m = {"ts_ms": self.clock(), "page_id": None, "alarm_id": None, "person_id": person_id, "channel": channel, "address": addr,
             "kind": "test", "status": "queued", "due_ms": self.clock(), "attempts": 0, "step": None}
        m["id"] = (await self.store.run(self.store.log_messages, [m]))[0]
        m["attempts"] = len(RETRY_S)                  # a test is tried once and the answer shown at once
        self._busy.add(m["id"])
        await self._deliver([m])
        return {"status": m["status"], "latency_ms": m.get("latency_ms"), "error": m.get("error"), "provider_ref": m.get("ref")}

    def link_info(self, token: str) -> dict | None:
        l = self.links.get(token)
        if not l:
            return None
        pages = [self.pages[p] for p in l["pages"] if p in self.pages]
        return {"person": self.people.get(l["person"], {}).get("name", l["person"]), "language": self.people.get(l["person"], {}).get("language", "en"),
                "alarms": [{"alarm_id": p["alarm_id"], "priority": p["alarm"]["priority"], "message": self._alarm_line(p, self.people.get(l["person"], {}).get("language", "en")), "at": self._time(p["alarm_ms"])} for p in pages]}

    async def ack_by(self, person_id: str, page_ids: list[str], how: str) -> int:
        """Acknowledge the alarms of these pages as this person (link or reply)."""
        person = self.people.get(person_id, {})
        user = person.get("username") or f"{person.get('name', person_id)} ({how})"
        alarm_ids = list(dict.fromkeys(self.pages[p]["alarm_id"] for p in page_ids if p in self.pages))
        if not alarm_ids or not self.ack_alarms:
            return 0
        n = await self.ack_alarms(alarm_ids, user, f"acknowledged by {how}")
        await self.store.run(self.store.audit, user, "alarms.ack", ",".join(alarm_ids)[:300], f"by {how}")
        return n

    async def ack_link(self, token: str) -> int:
        l = self.links.get(token)
        if not l:
            return 0
        return await self.ack_by(l["person"], l["pages"], "link")

    async def reply(self, address: str, channel_prefix: str, body: str) -> int:
        """An SMS or WhatsApp reply: "ACK" (or OK, 1, تم …) acknowledges what was last sent to that number."""
        if (body or "").strip().lower().strip(".!") not in ACK_WORDS:
            return 0
        last = await self.store.run(self.store.last_message_to, address, channel_prefix)
        if not last or not last["person_id"]:
            return 0
        pages = [p for p in self.pages.values() if last["person_id"] in p["paged"]] or []
        return await self.ack_by(last["person_id"], [p["page_id"] for p in pages], "reply")

    async def receipt(self, ref: str, status: str, error: str | None = None) -> bool:
        """A delivery receipt from Twilio, Meta or an Egyptian SMS aggregator: delivered, read, failed, undelivered."""
        m = await self.store.run(self.store.message_by_ref, ref)
        if not m:
            return False
        order = ["sent", "delivered", "read"]
        new = {"delivered": "delivered", "read": "read", "failed": "undelivered", "undelivered": "undelivered"}.get(status)
        if not new or (new in order and m["status"] in order and order.index(new) <= order.index(m["status"])):
            return True
        await self._update(m["id"], status=new, **({"error": error[:500]} if error else {}))
        return True

    def summary(self) -> dict:
        return {"open_pages": len(self.pages), "queued": sum(1 for m in self.outbox if m["status"] in ("queued", "retrying")), **self.stats,
                "channels": {c: bool(self.channels.get(c, {}).get("enabled")) for c in CHANNELS}, "people": len(self.people),
                "rotas": len(self.rotas), "policies": len(self.policies), "public_url": self.public_url}
