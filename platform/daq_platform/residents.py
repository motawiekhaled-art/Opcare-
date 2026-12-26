"""The residents' app (roadmap step 9.2): each villa's residents see their own meters, get leak alerts on their villa,
send service requests that become work orders, read the owners' association's notices and give visitors gate passes.

Residents are not platform users: they have their own accounts (one or more per villa), their own sign-in and their
own token, and see their villa only. They sign in with
    a phone code      a 6-digit code by SMS (or WhatsApp) to the number the association registered: 10 minutes,
                      5 tries, at most 5 codes an hour per number; the answer never says whether a number is known
    e-mail+password   the association invites the resident by e-mail (a link valid 7 days to set the password);
                      after that, e-mail and password
A session lasts 90 days on that phone; signing out, a deactivated account or a new password ends it.

The association (the platform's admins and engineers of the site) manages the residents (by hand or a CSV of villa,
name, phone, e-mail, language), invites them, and writes notices. Security at the gate checks visitor passes.

Meters: the villa's own bindings (template "villa": electricity_energy, water_volume, gas_volume counters, the power
now, a leak flag): today, this month, last month and 30 days of daily use, from the hourly and daily rollups, in the
site's time zone.

Leak alerts: a leak the leak model found on the villa (an insight), or the villa meter's own leak flag: once per leak,
in the app and as a push notification to the villa's residents' phones.

Gate passes: a resident names a visitor, a day and how long; the pass is a code (and its QR) the guard checks once.

Licence: the residents' add-on, counted by villas with an active resident account (resident_villas).
"""
from __future__ import annotations

import asyncio
import base64
import collections
import copy
import hmac
import json
import logging
import re
import secrets
import time
import uuid
from datetime import date, datetime, timedelta

from .accounts import _DUMMY_HASH as _DUMMY
from .accounts import hash_password, password_problem, token_hash, verify_password
from .services import ApiError
from .store import iso_to_ms

log = logging.getLogger("daq_platform.residents")
SEEN_SAVE_MS = 5 * 60_000
METERS_CACHE_MS = 30_000
CACHE_MS = 30_000
PW_FAILURES, PW_LOCK_S = 5, 300
DAY = 86_400_000
CODE_TTL_MS = 10 * 60_000
CODE_TRIES = 5
CODES_PER_HOUR = 5
SESSION_MS = 90 * DAY
INVITE_MS = 7 * DAY
MAX_PHOTO = 4 * 1024 * 1024
PASS_ALPHABET = "ABCDEFGHJKLMNPQRSTUVWXYZ23456789"
PHONE_RE = re.compile(r"^\+?[0-9]{8,15}$")
EMAIL_RE = re.compile(r"^[^@\s]{1,64}@[^@\s]{1,190}\.[^@\s]{2,24}$")
LANGS = ("ar", "en")
METERS = (("electricity", "electricity_energy", "kWh"), ("water", "water_volume", "m³"), ("gas", "gas_volume", "m³"))


def norm_phone(p) -> str:
    p = re.sub(r"[\s\-()]", "", str(p or ""))
    if p.startswith("00"):
        p = "+" + p[2:]
    return p


def _txt(v, n: int) -> str:
    return str(v or "").strip()[:n]



def _span(rows: list) -> float | None:
    """A meter's use over rollup rows: the last reading minus the first (rows: tag, bucket, n, sum, min, max, first_ts,
    first_v, last_ts, last_v)."""
    if not rows:
        return None
    return round(max(rows, key=lambda x: x[8])[9] - min(rows, key=lambda x: x[6])[7], 3)

class Residents:
    def __init__(self, store, platform, clock=lambda: int(time.time() * 1000)):
        self.store, self.p, self.clock = store, platform, clock
        self._task = None
        self._seen_leaks: set[str] = set()
        self._seen: collections.deque = collections.deque(maxlen=500_000)   # (ms, resident) of each answer: Gate 9 counts these
        self._saved_seen: dict[str, int] = {}
        self._emails: dict[str, str] | None = None
        self._pw_fails: dict[str, list[float]] = {}
        self._meters_cache: dict[str, tuple[int, dict]] = {}
        self._sessions: dict[str, tuple[str, int, int]] = {}      # token hash: (resident, expires, read at)
        self._records: dict[str, tuple[dict | None, int]] = {}

    # ================================================================== the association: residents
    async def list(self, site: str | None = None) -> list[dict]:
        rs = await self.store.run(self.store.list_records, "resident", site, 20000)
        return sorted((self.view(r) for r in rs), key=lambda r: (r["site"], r["villa"], r["name"].lower()))

    @staticmethod
    def view(r: dict) -> dict:
        return {k: r.get(k) for k in ("resident_id", "site", "villa", "villa_name", "name", "phone", "email", "language", "active", "created",
                                      "last_seen", "invited")} | {"password_set": bool(r.get("password"))}

    async def _villas(self) -> dict[str, dict]:
        return {a["asset_id"]: a for a in await self.store.run(self.store.list_assets) if a.get("template") == "villa"}

    def _site_of(self, villa_id: str) -> str | None:
        return self.p.tenancy.tree.root_of(villa_id)

    async def _check_licence(self, villa: str, exclude: str | None = None) -> None:
        lic = self.p.licensing
        lic.require("residents")
        limit = lic.resident_villas()
        if limit is None:
            return
        villas = {r["villa"] for r in await self.store.run(self.store.list_records, "resident", None, 20000)
                  if r.get("active") and r["resident_id"] != exclude}
        if villa not in villas and len(villas) >= limit:
            raise ApiError(403, "LICENCE_LIMIT", f"the licence covers resident accounts for {limit} villas: ask Opcare to add more")

    async def save(self, rid: str | None, body: dict, user: str) -> dict:
        body = body if isinstance(body, dict) else {}
        cur = await self.store.run(self.store.get_record, "resident", rid) if rid else None
        if rid and not cur:
            raise ApiError(404, "NOT_FOUND", f"no resident {rid}")
        await self.p.tenancy.tree.ready()
        villas = await self._villas()
        villa = body.get("villa", (cur or {}).get("villa"))
        if villa not in villas:
            raise ApiError(400, "BAD_REQUEST", f"villa: no villa {villa} (the villa's asset id)")
        name = _txt(body.get("name", (cur or {}).get("name")), 120)
        if len(name) < 2:
            raise ApiError(400, "BAD_REQUEST", "name: the resident's name")
        phone = norm_phone(body.get("phone", (cur or {}).get("phone")))
        email = _txt(body.get("email", (cur or {}).get("email")), 254).lower()
        if phone and not PHONE_RE.fullmatch(phone):
            raise ApiError(400, "BAD_REQUEST", "phone: an international number, e.g. +201001234567")
        if email and not EMAIL_RE.fullmatch(email):
            raise ApiError(400, "BAD_REQUEST", "email: an e-mail address")
        if not phone and not email:
            raise ApiError(400, "BAD_REQUEST", "a phone number or an e-mail address, to sign in with")
        others = [r for r in await self.store.run(self.store.list_records, "resident", None, 20000) if r["resident_id"] != rid]
        if phone and any(r.get("phone") == phone for r in others):
            raise ApiError(409, "TAKEN", f"{phone} already belongs to another resident")
        if email and any(r.get("email") == email for r in others):
            raise ApiError(409, "TAKEN", f"{email} already belongs to another resident")
        active = bool(body.get("active", (cur or {}).get("active", True)))
        if active:
            await self._check_licence(villa, rid)
        rid = rid or "res-" + uuid.uuid4().hex[:10]
        doc = {**(cur or {}), "resident_id": rid, "site": self._site_of(villa) or "", "villa": villa, "villa_name": villas[villa]["name"],
               "name": name, "phone": phone or None, "email": email or None, "active": active,
               "language": body.get("language") if body.get("language") in LANGS else (cur or {}).get("language", "ar")}
        if not cur:
            doc.update(created=self.clock(), by=user)
        if cur and not active:
            await self._end_sessions(rid)
        await self.store.run(self.store.save_record, "resident", rid, doc["site"], doc)
        self._records.pop(rid, None)
        self._emails = None
        await self.store.run(self.store.audit, user, "resident.save", rid, f"{villa} {name} active={active}")
        return self.view(doc)

    async def delete(self, rid: str, user: str) -> None:
        if not await self.store.run(self.store.get_record, "resident", rid):
            raise ApiError(404, "NOT_FOUND", f"no resident {rid}")
        await self._end_sessions(rid)
        await self.store.run(self.store.delete_record, "resident", rid)
        self._records.pop(rid, None)
        self._emails = None
        await self.store.run(self.store.audit, user, "resident.delete", rid, "")

    async def import_csv(self, text: str, user: str, allow=None) -> dict:
        """villa,name,phone,email,language (a header row); each line added or, for a known phone/e-mail, updated."""
        import csv
        import io
        rows = list(csv.DictReader(io.StringIO(str(text or "").lstrip("\ufeff"))))
        if not rows or "villa" not in (rows[0] or {}):
            raise ApiError(400, "BAD_REQUEST", "a CSV with the columns villa,name,phone,email,language")
        if len(rows) > 2000:
            raise ApiError(413, "TOO_LARGE", "at most 2,000 residents in one file (split a larger compound into several)")
        known = await self.store.run(self.store.list_records, "resident", None, 20000)
        done, failed = 0, []
        for n, r in enumerate(rows, 2):
            phone, email = norm_phone(r.get("phone")), _txt(r.get("email"), 254).lower()
            same = next((k for k in known if (phone and k.get("phone") == phone) or (email and k.get("email") == email)), None)
            if allow and not (allow((r.get("villa") or "").strip()) and (not same or allow(same["villa"]))):
                failed.append({"line": n, "why": "not a villa of a site you administer"})
                continue
            try:
                await self.save(same["resident_id"] if same else None, {k: (r.get(k) or "").strip() for k in ("villa", "name", "phone", "email", "language")}, user)
                done += 1
            except ApiError as e:
                failed.append({"line": n, "why": e.message})
        return {"saved": done, "failed": failed[:200]}

    async def invite(self, rid: str, user: str) -> dict:
        r = await self.store.run(self.store.get_record, "resident", rid)
        if not r or not r.get("email"):
            raise ApiError(400 if r else 404, "BAD_REQUEST" if r else "NOT_FOUND", "the resident needs an e-mail address to be invited")
        tok = secrets.token_urlsafe(24)
        await self.store.run(self.store.save_record, "resident_invite", token_hash(tok), rid, {"resident_id": rid, "expires": self.clock() + INVITE_MS})
        r["invited"] = self.clock()
        await self._save_resident(r)
        n = self.p.notify
        link = f"{(n.public_url or '').rstrip('/')}/resident/#invite={tok}"
        ar = r.get("language") == "ar"
        subject = "دعوة إلى تطبيق السكان" if ar else "Your invitation to the residents' app"
        text = (f"مرحبًا {r['name']}، افتح هذا الرابط خلال 7 أيام لتعيين كلمة المرور: {link}" if ar
                else f"Hello {r['name']}, open this link within 7 days to set your password: {link}")
        n.queue_report(None, "email", r["email"], {"subject": subject, "text": text, "html": None, "params": [r["name"], link, "", "-"],
                                                    "payload": {"type": "resident-invite"}, "template_key": "report_template"})
        n.wake()
        await self.store.run(self.store.audit, user, "resident.invite", rid, r["email"])
        return {"invited": True, "link": link if not n.public_url else None}

    # ================================================================== notices
    async def notices(self, site: str | None = None) -> list[dict]:
        now = self.clock()
        out = [x for x in await self.store.run(self.store.list_records, "resident_notice", site, 500) if not x.get("until") or x["until"] > now]
        return sorted(out, key=lambda x: -x["at"])

    async def save_notice(self, body: dict, user: str) -> dict:
        body = body if isinstance(body, dict) else {}
        site = _txt(body.get("site"), 40)
        if not site or not any(a["asset_id"] == site and a.get("kind") == "site" for a in await self.store.run(self.store.list_assets)):
            raise ApiError(400, "BAD_REQUEST", "site: the compound's site id")
        title = _txt(body.get("title"), 160)
        if not title:
            raise ApiError(400, "BAD_REQUEST", "title")
        nid = uuid.uuid4().hex[:10]
        doc = {"notice_id": nid, "site": site, "title": title, "title_ar": _txt(body.get("title_ar"), 160) or None, "text": _txt(body.get("text"), 4000),
               "text_ar": _txt(body.get("text_ar"), 4000) or None, "at": self.clock(), "by": user,
               "until": int(body["until"]) if isinstance(body.get("until"), (int, float)) else None}
        await self.store.run(self.store.save_record, "resident_notice", nid, site, doc)
        await self.store.run(self.store.audit, user, "resident.notice", nid, title)
        for r in await self.store.run(self.store.list_records, "resident", site, 20000):
            if r.get("active"):
                await self._push(r["resident_id"], doc["title_ar"] if r.get("language") == "ar" and doc["title_ar"] else title,
                                 (doc["text_ar"] if r.get("language") == "ar" and doc["text_ar"] else doc["text"])[:300], "#notices", f"notice-{nid}")
        return doc

    async def delete_notice(self, nid: str, user: str) -> None:
        await self.store.run(self.store.delete_record, "resident_notice", nid)
        await self.store.run(self.store.audit, user, "resident.notice-delete", nid, "")

    # ================================================================== sign-in
    async def _issue(self, r: dict) -> dict:
        tok = "rs_" + secrets.token_urlsafe(32)
        key = token_hash(tok)
        await self.store.run(self.store.save_record, "resident_session", key, r["resident_id"],
                             {"key": key, "resident_id": r["resident_id"], "expires": self.clock() + SESSION_MS, "created": self.clock()})
        r["last_seen"] = self.clock()
        await self._save_resident(r)
        return {"token": tok, "resident": self.me_view(r)}

    async def _end_sessions(self, rid: str) -> None:
        for s in await self.store.run(self.store.list_records, "resident_session", rid, 1000):
            await self.store.run(self.store.delete_record, "resident_session", token_hash_of(s))
            self._sessions.pop(token_hash_of(s), None)
        for k in [k for k, v in self._sessions.items() if v[0] == rid]:
            self._sessions.pop(k, None)

    async def session(self, token: str | None) -> dict:
        if not token or not token.startswith("rs_"):
            raise ApiError(401, "UNAUTHORIZED", "please sign in")
        key, now = token_hash(token), self.clock()
        hit = self._sessions.get(key)                          # kept 30 s: two database reads less on every answer (Gate 9)
        if hit and now - hit[2] < CACHE_MS:
            rid, expires = hit[0], hit[1]
        else:
            s = await self.store.run(self.store.get_record, "resident_session", key)
            rid, expires = (s["resident_id"], s["expires"]) if s else (None, 0)
            if s:
                self._sessions[key] = (rid, expires, now)
                if len(self._sessions) > 50_000:
                    self._sessions.clear()
        if not rid or expires < now:
            self._sessions.pop(key, None)
            raise ApiError(401, "UNAUTHORIZED", "please sign in again")
        r = await self._resident(rid)
        if not r or not r.get("active"):
            raise ApiError(401, "UNAUTHORIZED", "this account is not active: ask your owners' association")
        self._seen.append((now, r["resident_id"]))
        if now - max(self._saved_seen.get(r["resident_id"], 0), r.get("last_seen") or 0) > SEEN_SAVE_MS:     # who used the app today
            r["last_seen"] = self._saved_seen[r["resident_id"]] = now
            await self._save_resident(r)
        return r

    async def _resident(self, rid: str) -> dict | None:
        """A resident's record, kept 30 s and dropped whenever it is saved (a copy: callers may change it)."""
        now = self.clock()
        hit = self._records.get(rid)
        if hit and now - hit[1] < CACHE_MS:
            return copy.deepcopy(hit[0]) if hit[0] else None
        r = await self.store.run(self.store.get_record, "resident", rid)
        self._records[rid] = (copy.deepcopy(r) if r else None, now)
        if len(self._records) > 50_000:
            self._records.clear()
        return r

    async def _save_resident(self, r: dict) -> None:
        await self.store.run(self.store.save_record, "resident", r["resident_id"], r["site"], r)
        self._records.pop(r["resident_id"], None)

    async def _by_email(self, email: str) -> dict | None:
        """The resident with this e-mail: an index of e-mail to resident, rebuilt after any change to residents."""
        if self._emails is None:
            rows = await self.store.run(self.store.list_records, "resident", None, 20000)
            self._emails = {x["email"]: x["resident_id"] for x in rows if x.get("email")}
        rid = self._emails.get(email)
        return await self.store.run(self.store.get_record, "resident", rid) if rid else None

    def seen_between(self, f: int, t: int) -> int:
        """How many residents this server answered between f and t (Gate 9 checks a load run's claim with it)."""
        return len({rid for ms, rid in self._seen if f <= ms <= t})

    async def logout(self, token: str) -> None:
        await self.store.run(self.store.delete_record, "resident_session", token_hash(token or ""))
        self._sessions.pop(token_hash(token or ""), None)

    async def send_code(self, phone) -> dict:
        """A sign-in code to the phone, if it belongs to an active resident. The answer is the same either way."""
        phone = norm_phone(phone)
        if not PHONE_RE.fullmatch(phone):
            raise ApiError(400, "BAD_REQUEST", "phone: the number your owners' association registered")
        now = self.clock()
        rec = await self.store.run(self.store.get_record, "resident_otp", phone) or {"phone": phone, "sent": []}
        rec["sent"] = [t for t in rec.get("sent", []) if t > now - 3_600_000]
        if len(rec["sent"]) >= CODES_PER_HOUR:
            raise ApiError(429, "TOO_MANY", "too many codes for this number: try again in an hour")
        r = next((x for x in await self.store.run(self.store.list_records, "resident", None, 20000) if x.get("phone") == phone and x.get("active")), None)
        rec["sent"].append(now)
        if r:
            code = f"{secrets.randbelow(1_000_000):06d}"
            rec.update(code=token_hash(f"{phone}:{code}"), expires=now + CODE_TTL_MS, tries=0)
            n = self.p.notify
            ch = "sms" if (n.channels.get("sms") or {}).get("enabled") else "whatsapp"
            ar = r.get("language") == "ar"
            text = f"رمز الدخول إلى تطبيق السكان: {code} (صالح 10 دقائق)" if ar else f"Your residents' app code: {code} (valid 10 minutes)"
            n.queue_report(None, ch, phone, {"subject": text, "text": text, "html": None, "params": [code, "", "", "-"],
                                             "payload": {"type": "resident-code"}, "template_key": "otp_template"})
            n.wake()
            self.last_code = code                              # tests and the twin's demo only read this; never sent anywhere
        await self.store.run(self.store.save_record, "resident_otp", phone, None, rec)
        return {"sent": True, "note": "If the number is registered for a villa, a code is on its way."}

    async def verify_code(self, phone, code) -> dict:
        phone = norm_phone(phone)
        rec = await self.store.run(self.store.get_record, "resident_otp", phone)
        now = self.clock()
        if not rec or not rec.get("code") or rec.get("expires", 0) < now or rec.get("tries", 0) >= CODE_TRIES:
            raise ApiError(401, "UNAUTHORIZED", "the code is wrong or no longer valid: ask for a new one")
        rec["tries"] = rec.get("tries", 0) + 1
        ok = hmac.compare_digest(rec["code"], token_hash(f"{phone}:{str(code or '').strip()}"))
        if ok:
            rec.pop("code", None)
        await self.store.run(self.store.save_record, "resident_otp", phone, None, rec)
        if not ok:
            raise ApiError(401, "UNAUTHORIZED", "the code is wrong or no longer valid: ask for a new one")
        r = next((x for x in await self.store.run(self.store.list_records, "resident", None, 20000) if x.get("phone") == phone and x.get("active")), None)
        if not r:
            raise ApiError(401, "UNAUTHORIZED", "this account is not active: ask your owners' association")
        return await self._issue(r)

    async def login_password(self, email, password) -> dict:
        email = _txt(email, 254).lower()
        now = time.monotonic()
        fails = [t for t in self._pw_fails.get(email, []) if now - t < PW_LOCK_S]
        self._pw_fails[email] = fails
        if len(fails) >= PW_FAILURES:                            # as staff accounts: 5 wrong, locked 5 minutes
            raise ApiError(429, "LOCKED", f"too many wrong passwords: try again in {PW_LOCK_S // 60} minutes")
        r = await self._by_email(email)
        # scrypt off the event loop: 300 residents signing in together must not stall everyone else's answers (Gate 9)
        ok = await asyncio.to_thread(verify_password, str(password or ""), (r or {}).get("password") or _DUMMY)
        if not r or not r.get("password") or not r.get("active") or not ok:
            self._pw_fails.setdefault(email, []).append(now)
            if len(self._pw_fails) > 50_000:
                self._pw_fails.clear()
            await asyncio.sleep(0.3)
            raise ApiError(401, "UNAUTHORIZED", "wrong e-mail or password")
        return await self._issue(r)

    async def accept_invite(self, token, password) -> dict:
        inv = await self.store.run(self.store.get_record, "resident_invite", token_hash(str(token or "")))
        if not inv or inv["expires"] < self.clock():
            raise ApiError(401, "UNAUTHORIZED", "the invitation is no longer valid: ask your owners' association for a new one")
        r = await self.store.run(self.store.get_record, "resident", inv["resident_id"])
        if not r or not r.get("active"):
            raise ApiError(401, "UNAUTHORIZED", "this account is not active: ask your owners' association")
        await self._set_password(r, password)
        await self.store.run(self.store.delete_record, "resident_invite", token_hash(str(token)))
        return await self._issue(r)

    async def _set_password(self, r: dict, password) -> None:
        bad = password_problem(str(password or ""), r.get("email") or "")
        if bad:
            raise ApiError(400, "WEAK_PASSWORD", bad)
        await self._end_sessions(r["resident_id"])
        r["password"] = await asyncio.to_thread(hash_password, str(password))
        await self._save_resident(r)

    async def change_password(self, r: dict, body: dict) -> dict:
        body = body if isinstance(body, dict) else {}
        if r.get("password") and not await asyncio.to_thread(verify_password, str(body.get("old") or ""), r["password"]):
            raise ApiError(401, "UNAUTHORIZED", "the current password is wrong")
        await self._set_password(r, body.get("new"))
        return await self._issue(r)

    # ================================================================== the resident's own villa
    def me_view(self, r: dict) -> dict:
        return {"resident_id": r["resident_id"], "name": r["name"], "villa": r["villa"], "villa_name": r.get("villa_name"), "site": r["site"],
                "language": r.get("language", "ar"), "email": r.get("email"), "phone": r.get("phone"), "password_set": bool(r.get("password"))}

    async def me(self, r: dict) -> dict:
        site = await self.store.run(self.store.get_asset, r["site"]) or {}           # one asset, not the compound's 4,000
        return {**self.me_view(r), "site_name": site.get("name"), "site_name_ar": site.get("name_ar")}

    async def meters(self, r: dict) -> dict:
        """The villa's meters: today, this month, last month and the last 30 days. Two queries for all the villa's meters
        (daily figures for the months, hourly only for today), and the answer kept 30 s for the villa: 300 residents
        opening it together stay quick (Gate 9)."""
        now = self.clock()
        hit = self._meters_cache.get(r["villa"])
        if hit and now - hit[0] < METERS_CACHE_MS:
            return hit[1]
        tz = self.p.performance.tz
        binds = (await self.store.run(self.store.asset_tags, [r["villa"]])).get(r["villa"], [])
        by_role = {b["role"]: b for b in binds}
        today = datetime.fromtimestamp(now / 1000, tz).date()
        loc = lambda d: int(datetime(d.year, d.month, d.day, tzinfo=tz).timestamp() * 1000)      # noqa: E731
        first = today.replace(day=1)
        prev = (first - timedelta(days=1)).replace(day=1)
        start = min(loc(prev), loc(today - timedelta(days=30)))
        out = {"villa": r["villa"], "villa_name": r.get("villa_name"), "meters": []}
        tags = [by_role[role]["tag_id"] for _, role, _ in METERS if by_role.get(role)]
        all_days = await self.store.run(self.store.rollups, "rollup_1d", tags, start, loc(today)) if tags else []      # the villa's meters together
        all_hours = await self.store.run(self.store.rollups, "rollup_1h", tags, loc(today), now) if tags else []
        for key, role, unit in METERS:
            b = by_role.get(role)
            if not b:
                continue
            tag = b["tag_id"]
            days = [x for x in all_days if x[0] == tag and x[7] is not None and x[9] is not None]
            hours = [x for x in all_hours if x[0] == tag and x[7] is not None and x[9] is not None]
            m = {"meter": key, "unit": b.get("unit") or unit, "reading": b.get("v"), "today": _span(hours),
                 "this_month": _span([x for x in days if x[1] >= loc(first)] + hours),
                 "last_month": _span([x for x in days if loc(prev) <= x[1] < loc(first)])}
            m["days"] = [{"day": datetime.fromtimestamp(x[1] / 1000, tz).date().isoformat(), "use": round(x[9] - x[7], 3)}
                         for x in sorted(days, key=lambda x: x[1]) if x[1] >= loc(today - timedelta(days=30))]
            out["meters"].append(m)
        if by_role.get("electricity_power"):
            out["power_kw"] = by_role["electricity_power"].get("v")
        if by_role.get("supply_on"):
            out["supply_on"] = by_role["supply_on"].get("v")
        if by_role.get("water_leak"):
            out["leak_flag"] = bool(by_role["water_leak"].get("v"))
        self._meters_cache[r["villa"]] = (now, out)
        if len(self._meters_cache) > 5000:
            self._meters_cache.clear()
        return out

    # -- alerts
    async def alerts(self, r: dict) -> list[dict]:
        out = await self.store.run(self.store.list_records, "resident_alert", r["villa"], 200)
        return sorted(out, key=lambda a: -a["at"])

    async def read_alert(self, r: dict, aid: str) -> None:
        a = await self.store.run(self.store.get_record, "resident_alert", aid)
        if not a or a["villa"] != r["villa"]:
            raise ApiError(404, "NOT_FOUND", "no such alert")
        a.setdefault("read_by", [])
        if r["resident_id"] not in a["read_by"]:
            a["read_by"].append(r["resident_id"])
            await self.store.run(self.store.save_record, "resident_alert", aid, r["villa"], a)

    async def scan_leaks(self) -> int:
        """New leaks on residents' villas (leak-model insights, the meter's leak flag): one alert each, pushed."""
        villas = {}
        for x in await self.store.run(self.store.list_records, "resident", None, 20000):
            if x.get("active"):
                villas.setdefault(x["villa"], []).append(x)
        if not villas:
            return 0
        found = []
        an = getattr(self.p, "analytics", None)
        for i in (getattr(an, "insights", {}) or {}).values():
            if i.get("kind") != "leak" or i.get("verdict") == "dismissed":
                continue
            target = str(i.get("target") or "").lower()
            v = next((vid for vid in villas if target and (target == vid.lower() or vid.lower().endswith(target) or f"-{target}" in vid.lower())), None)
            if v:
                found.append((f"leak-{i.get('insight_id') or i.get('id') or target}-{i.get('first_ms')}", v, (i.get("extra") or {}).get("lph")))
        binds = await self.store.run(self.store.asset_tags, list(villas))
        for vid, bs in binds.items():
            flag = next((b for b in bs if b["role"] == "water_leak" and b.get("v")), None)
            if flag:
                ts = flag.get("ts")
                ms = iso_to_ms(ts) if isinstance(ts, str) else int(ts or 0)
                found.append((f"flag-{vid}-{ms // DAY}", vid, None))
        n = 0
        for key, vid, lph in found:
            if key in self._seen_leaks:
                continue
            self._seen_leaks.add(key)
            aid = token_hash(key)[:16]
            if await self.store.run(self.store.get_record, "resident_alert", aid):
                continue
            doc = {"alert_id": aid, "villa": vid, "kind": "leak", "at": self.clock(), "lph": lph,
                   "text": "Water has been running in your villa all night: please check taps, toilets and the garden irrigation." + (f" About {lph:g} litres an hour." if lph else ""),
                   "text_ar": "المياه تجري في الفيلا طوال الليل: يرجى فحص الصنابير والمراحيض وري الحديقة." + (f" حوالي {lph:g} لتر في الساعة." if lph else ""),
                   "read_by": []}
            await self.store.run(self.store.save_record, "resident_alert", aid, vid, doc)
            for res in villas[vid]:
                ar = res.get("language") == "ar"
                await self._push(res["resident_id"], "تنبيه تسريب مياه" if ar else "Water leak alert", doc["text_ar"] if ar else doc["text"], "#alerts", f"leak-{vid}")
            n += 1
        return n

    # -- service requests
    async def requests(self, r: dict) -> list[dict]:
        out = []
        for w in await self.store.run(lambda: self.store.work_orders(asset_id=r["villa"], limit=1000)):
            if w.get("asset_id") == r["villa"] and (w.get("resident") or {}).get("villa") == r["villa"]:
                out.append({"wo_id": w["wo_id"], "title": w["title"], "description": w.get("description"), "state": w["state"],
                            "created": w.get("created_ms"), "updated": w.get("updated_ms"), "closed": w.get("closed_ms"), "result": w.get("result") or None,
                            "by": (w.get("resident") or {}).get("name"), "photos": len(w.get("photos") or [])})
        return sorted(out, key=lambda w: -(w["created"] or 0))

    async def request(self, r: dict, body: dict) -> dict:
        body = body if isinstance(body, dict) else {}
        title = _txt(body.get("title"), 160)
        if len(title) < 3:
            raise ApiError(400, "BAD_REQUEST", "title: what is wrong")
        photo = None
        if body.get("photo"):
            try:
                photo = base64.b64decode(str(body["photo"]).split(",", 1)[-1], validate=False)
            except (ValueError, TypeError) as e:
                raise ApiError(400, "BAD_REQUEST", "photo: a JPEG or PNG in base64") from e
            if len(photo) > MAX_PHOTO:
                raise ApiError(413, "TOO_LARGE", "a photo up to 4 MB")
        mine = await self.requests(r)
        if sum(1 for w in mine if w["created"] and w["created"] > self.clock() - DAY) >= 10:
            raise ApiError(429, "TOO_MANY", "at most 10 requests a day from a villa: call the owners' association")
        who = f"resident:{r['resident_id']}"
        w = await self.p.field.create({"title": title, "description": _txt(body.get("text"), 2000), "asset_id": r["villa"], "priority": "medium",
                                       "resident": {"resident_id": r["resident_id"], "name": r["name"], "villa": r["villa"]}}, who)
        if photo:
            mime = "image/png" if photo[:8] == b"\x89PNG\r\n\x1a\n" else "image/jpeg" if photo[:3] == b"\xff\xd8\xff" else "image/webp" if photo[8:12] == b"WEBP" else ""
            await self.p.field.add_photo(w["wo_id"], photo, mime, who, "from the resident")
        await self.store.run(self.store.audit, who, "resident.request", str(w["wo_id"]), title)
        return next(x for x in await self.requests(r) if x["wo_id"] == w["wo_id"])

    # -- visitor passes
    async def passes(self, r: dict) -> list[dict]:
        now = self.clock()
        out = [p for p in await self.store.run(self.store.list_records, "resident_pass", r["villa"], 500) if p["valid_until"] > now - 7 * DAY]
        return sorted(out, key=lambda p: -p["valid_from"])

    async def make_pass(self, r: dict, body: dict) -> dict:
        body = body if isinstance(body, dict) else {}
        visitor = _txt(body.get("visitor"), 80)
        if len(visitor) < 2:
            raise ApiError(400, "BAD_REQUEST", "visitor: the visitor's name")
        tz = self.p.performance.tz
        try:
            day = date.fromisoformat(str(body.get("day") or datetime.fromtimestamp(self.clock() / 1000, tz).date().isoformat()))
        except ValueError as e:
            raise ApiError(400, "BAD_REQUEST", "day: YYYY-MM-DD") from e
        today = datetime.fromtimestamp(self.clock() / 1000, tz).date()
        if not today <= day <= today + timedelta(days=30):
            raise ApiError(400, "BAD_REQUEST", "day: today or within 30 days")
        hours = max(1, min(24, int(body.get("hours") or 12)))
        start = max(int(datetime(day.year, day.month, day.day, tzinfo=tz).timestamp() * 1000), self.clock() - 60_000) if day == today \
            else int(datetime(day.year, day.month, day.day, tzinfo=tz).timestamp() * 1000)
        active = [p for p in await self.passes(r) if p["valid_until"] > self.clock() and not p.get("used_at")]
        if len(active) >= 20:
            raise ApiError(429, "TOO_MANY", "at most 20 open passes for a villa")
        code = "-".join("".join(secrets.choice(PASS_ALPHABET) for _ in range(4)) for _ in range(3))
        doc = {"pass_id": code, "code": code, "villa": r["villa"], "villa_name": r.get("villa_name"), "site": r["site"], "resident_id": r["resident_id"],
               "by": r["name"], "visitor": visitor, "plate": _txt(body.get("plate"), 20).upper() or None, "valid_from": start,
               "valid_until": start + hours * 3_600_000 if day == today else int(datetime(day.year, day.month, day.day, tzinfo=tz).timestamp() * 1000) + hours * 3_600_000,
               "created": self.clock(), "used_at": None}
        await self.store.run(self.store.save_record, "resident_pass", code, r["villa"], doc)
        await self.store.run(self.store.audit, f"resident:{r['resident_id']}", "resident.pass", code, f"{visitor} {day}")
        return doc

    async def cancel_pass(self, r: dict, code: str) -> None:
        p = await self.store.run(self.store.get_record, "resident_pass", code)
        if not p or p["villa"] != r["villa"]:
            raise ApiError(404, "NOT_FOUND", "no such pass")
        p["valid_until"] = min(p["valid_until"], self.clock())
        p["cancelled"] = True
        await self.store.run(self.store.save_record, "resident_pass", code, r["villa"], p)

    async def check_pass(self, code: str, user: str, use: bool = True) -> dict:
        """At the gate: valid now, for which villa and visitor; used once."""
        code = re.sub(r"[^A-Z0-9-]", "", str(code or "").upper())
        p = await self.store.run(self.store.get_record, "resident_pass", code) if code else None
        now = self.clock()
        if not p:
            return {"valid": False, "why": "unknown pass"}
        base = {k: p.get(k) for k in ("code", "visitor", "plate", "villa", "villa_name", "by", "valid_from", "valid_until", "used_at")}
        if p.get("cancelled"):
            return {"valid": False, "why": "cancelled by the resident", **base}
        if p.get("used_at"):
            return {"valid": False, "why": "already used", **base}
        if not p["valid_from"] <= now <= p["valid_until"]:
            return {"valid": False, "why": "not valid at this time", **base}
        if use:
            p["used_at"], p["used_by"] = now, user
            await self.store.run(self.store.save_record, "resident_pass", code, p["villa"], p)
            await self.store.run(self.store.audit, user, "resident.pass-used", code, f"{p['visitor']} → {p['villa']}")
        return {"valid": True, **base, "used_at": p.get("used_at")}

    @staticmethod
    def qr_svg(text: str) -> bytes:
        try:
            import segno
        except ImportError as e:
            raise ApiError(501, "NOT_AVAILABLE", "QR codes need segno (pip install segno)") from e
        import io
        buf = io.BytesIO()
        segno.make(text, error="m").save(buf, kind="svg", scale=8, border=2)
        return buf.getvalue()

    # -- push to the residents' phones
    async def subscribe(self, r: dict, sub: dict) -> None:
        if not isinstance(sub, dict) or not str(sub.get("endpoint") or "").startswith("https://") or not isinstance(sub.get("keys"), dict):
            raise ApiError(400, "BAD_REQUEST", "subscription: {endpoint, keys}")
        await self.store.run(self.store.save_push_subscription, sub["endpoint"], f"resident:{r['resident_id']}", {"endpoint": sub["endpoint"], "keys": sub["keys"]})

    async def subscribe_native(self, r: dict, body: dict) -> None:
        """The store app's push registration: an FCM token (Android, or iOS through Firebase)."""
        body = body if isinstance(body, dict) else {}
        token, plat = str(body.get("token") or ""), body.get("platform")
        if plat not in ("android", "ios") or not re.fullmatch(r"[A-Za-z0-9:_\-]{20,4096}", token):
            raise ApiError(400, "BAD_REQUEST", "platform: android or ios, and token: the app's FCM registration token")
        await self.store.run(self.store.save_push_subscription, f"fcm:{token}", f"resident:{r['resident_id']}", {"fcm": token, "platform": plat})

    def _fcm(self):
        cfg = self.p.notify.channels.get("push") or {}
        raw = self.p.read_secret(cfg.get("fcm_key_ref")) if cfg.get("fcm_project") else None
        if not raw:
            return None
        try:
            return json.loads(raw), cfg["fcm_project"], cfg.get("fcm_api_base")
        except ValueError:
            log.warning("resident push: the FCM service account secret is not JSON")
            return None

    async def _push(self, rid: str, title: str, body: str, url: str, tag: str) -> int:
        from . import webpush
        subs = await self.store.run(self.store.push_subscriptions, f"resident:{rid}")
        if not subs:
            return 0
        n = self.p.notify
        ok = 0
        native = [s for s in subs if s.get("fcm")]
        if native:
            fcm_cfg = self._fcm()
            from . import fcm
            for sub in native if fcm_cfg else []:
                try:
                    await asyncio.to_thread(fcm.send, fcm_cfg[0], fcm_cfg[1], sub["fcm"], title, body, {"url": url, "tag": tag}, fcm_cfg[2])
                    ok += 1
                except fcm.FcmError as e:
                    if e.gone:
                        await self.store.run(self.store.delete_push_subscription, sub["endpoint"])
                    else:
                        log.warning("resident push (app): %s", e)
            subs = [s for s in subs if not s.get("fcm")]
            if not subs:
                return ok
        vapid = await n.vapid()
        subject = (n.channels.get("push") or {}).get("subject") or "mailto:info@opcareservices.com"
        for sub in subs:
            try:
                await asyncio.to_thread(webpush.send, sub, {"title": title, "body": body, "url": f"/resident/{url}", "tag": tag}, vapid, subject)
                ok += 1
            except webpush.PushError as e:
                if e.gone:
                    await self.store.run(self.store.delete_push_subscription, sub["endpoint"])
            except OSError as e:
                log.warning("resident push: %s", e)
        return ok

    # ================================================================== loop
    def start(self) -> None:
        self._task = asyncio.get_running_loop().create_task(self._loop())

    async def stop(self) -> None:
        if self._task:
            self._task.cancel()
            await asyncio.gather(self._task, return_exceptions=True)

    async def _loop(self) -> None:
        while True:
            await asyncio.sleep(60)
            try:
                await self.scan_leaks()
            except Exception:                                 # noqa: BLE001 – the loop must keep running
                log.exception("residents loop")
            try:
                await self.p.bills.tick(self.p.payments.villas_of_site)      # the month's utility bill drafts, on the 1st
            except Exception:                                 # noqa: BLE001
                log.exception("utility bills")
            try:
                await self.p.fees.tick(self.p.payments.villas_of_site)       # recurring charges; reminders once a day
            except Exception:                                 # noqa: BLE001
                log.exception("fees")


def token_hash_of(session: dict) -> str:
    """A session record is stored under the token's hash; list_records gives the documents only, so the hash is kept in
    the document too (see _issue)."""
    return session.get("key") or ""


WELCOME = {
    "en": {"title": "Welcome to the residents' app", "intro": "The {site} owners' association brings each villa its own page on your phone: no app store, nothing to pay.",
           "open": "Scan the code with your phone's camera, or type the address:", "signin": "Sign in",
           "steps": ["Open the address. It works in any phone browser.",
                     "Sign in with your mobile number: you get a 6-digit code by SMS. Or use the link in the invitation e-mail from your association to set a password.",
                     "Add it to your home screen: on iPhone, Share then Add to Home Screen; on Android, the menu then Install app."],
           "can": "What you can do", "items": ["See your villa's electricity, water and gas use: today, this month and last month.",
                                                "Get an alert when your water meter shows a leak.",
                                                "Ask the management for a repair, with a photo, and follow it until it is done.",
                                                "Read the association's notices.",
                                                "Make a pass for a visitor: the gate checks its code, and it works once."],
           "data": "Your data", "data_text": "Only your villa's residents see your villa's figures. The management sees your requests. When a villa is sold, the association closes its accounts.",
           "help": "Help", "help_none": "Ask your owners' association's office.", "by": "The app runs on the compound's own server and is provided by Opcare Smart Services."},
    "ar": {"title": "مرحبًا بكم في تطبيق السكان", "intro": "تقدّم جمعية ملاك {site} لكل فيلا صفحتها على هاتفك: بدون متجر تطبيقات وبدون أي رسوم.",
           "open": "امسح الرمز بكاميرا الهاتف، أو اكتب العنوان:", "signin": "تسجيل الدخول",
           "steps": ["افتح العنوان. يعمل على متصفح أي هاتف.",
                     "سجّل الدخول برقم هاتفك المحمول: يصلك رمز من 6 أرقام برسالة نصية. أو استخدم الرابط في رسالة الدعوة من جمعيتك لتعيين كلمة مرور.",
                     "أضفه إلى الشاشة الرئيسية: على آيفون، مشاركة ثم إضافة إلى الشاشة الرئيسية؛ على أندرويد، القائمة ثم تثبيت التطبيق."],
           "can": "ماذا يمكنك أن تفعل", "items": ["متابعة استهلاك الفيلا من الكهرباء والمياه والغاز: اليوم وهذا الشهر والشهر الماضي.",
                                                   "تنبيه عندما يُظهر عداد المياه تسريبًا.",
                                                   "طلب إصلاح من الإدارة مع صورة، ومتابعته حتى ينتهي.",
                                                   "قراءة إعلانات الجمعية.",
                                                   "إصدار تصريح لزائر: تتحقق البوابة من رمزه، ويعمل مرة واحدة."],
           "data": "بياناتك", "data_text": "لا يرى أرقام الفيلا إلا سكانها. ترى الإدارة طلباتك. وعند بيع الفيلا تغلق الجمعية حساباتها.",
           "help": "المساعدة", "help_none": "اسأل مكتب جمعية الملاك.", "by": "يعمل التطبيق على خادم المجمع نفسه، وتقدّمه أوبكير للخدمات الذكية."},
}


def welcome_pdf(site_name: str, url: str, lang: str = "en", contact: str | None = None) -> bytes:
    """The residents' welcome letter (A4, one page) for the owners' association to hand out: the app's address with its
    QR code, how to sign in and install it, what it does, whose data is whose, and the association's contact."""
    import io

    import segno
    from reportlab.lib import colors
    from reportlab.lib.pagesizes import A4
    from reportlab.lib.styles import ParagraphStyle
    from reportlab.lib.units import mm
    from reportlab.pdfbase import pdfmetrics
    from reportlab.pdfbase.ttfonts import TTFont
    from reportlab.platypus import Image, Paragraph, SimpleDocTemplate, Spacer, Table, TableStyle
    from .report_files import FONTS, visual
    if "Plex" not in pdfmetrics.getRegisteredFontNames():
        pdfmetrics.registerFont(TTFont("Plex", str(FONTS / "IBMPlexSansArabic-Regular.ttf"), shapable=False))
        pdfmetrics.registerFont(TTFont("Plex-Bold", str(FONTS / "IBMPlexSansArabic-Bold.ttf"), shapable=False))
    from reportlab.pdfbase.pdfmetrics import stringWidth
    rtl = lang == "ar"
    W = WELCOME["ar" if rtl else "en"]
    al = 2 if rtl else 0
    TEXT_W = 170 * mm

    def tx(s, font="Plex", size=10.5, width=TEXT_W):
        """Arabic: wrapped in reading order first, then each line laid out right to left (visual() works a line at a time)."""
        s = str(s)
        if not rtl:
            return s.replace("&", "&amp;").replace("<", "&lt;")
        lines, cur = [], ""
        for w in s.split():
            t = f"{cur} {w}".strip()
            if cur and stringWidth(visual(t, True), font, size) > width - 2:
                lines.append(cur)
                cur = w
            else:
                cur = t
        lines.append(cur)
        return "<br/>".join(visual(x, True).replace("&", "&amp;").replace("<", "&lt;") for x in lines)
    NAVY, TEAL = colors.HexColor("#0B1F4D"), colors.HexColor("#0A6FC2")      # the logo's navy and blue
    st = {n: ParagraphStyle(n, fontName=f, fontSize=z, leading=z * 1.4, textColor=c, alignment=al, spaceAfter=sa)
          for n, f, z, c, sa in (("title", "Plex-Bold", 22, NAVY, 2), ("site", "Plex-Bold", 13, TEAL, 6), ("body", "Plex", 10.5, colors.black, 3),
                                 ("h2", "Plex-Bold", 12.5, NAVY, 3), ("url", "Plex-Bold", 12, NAVY, 0), ("note", "Plex", 8.5, colors.HexColor("#4A5568"), 0))}
    qr = io.BytesIO()
    segno.make(url, error="m").save(qr, kind="png", scale=10, border=2)
    qr.seek(0)
    buf = io.BytesIO()
    doc = SimpleDocTemplate(buf, pagesize=A4, leftMargin=20 * mm, rightMargin=20 * mm, topMargin=18 * mm, bottomMargin=15 * mm,
                            title=W["title"], author=site_name)
    img = Image(qr, width=45 * mm, height=45 * mm)
    side = [Paragraph(tx(W["open"], width=100 * mm), st["body"]), Spacer(1, 2 * mm), Paragraph(url.replace("&", "&amp;"), ParagraphStyle("u", parent=st["url"], alignment=al))]
    row = [[side, img]] if not rtl else [[img, side]]
    box = Table(row, colWidths=[115 * mm, 55 * mm] if not rtl else [55 * mm, 115 * mm])
    box.setStyle(TableStyle([("VALIGN", (0, 0), (-1, -1), "MIDDLE"), ("BOX", (0, 0), (-1, -1), 0.8, TEAL),
                             ("BACKGROUND", (0, 0), (-1, -1), colors.HexColor("#F0F7F8")), ("LEFTPADDING", (0, 0), (-1, -1), 8), ("RIGHTPADDING", (0, 0), (-1, -1), 8)]))
    def items(texts, marks):
        """A list whose marks (1. 2. or •) stand in their own column, on the right in Arabic."""
        mk = ParagraphStyle("mk", parent=st["body"], alignment=2 if rtl else 0)
        rows = []
        for m, t in zip(marks, texts):
            cells = [Paragraph(m, mk), Paragraph(tx(t, width=160 * mm), st["body"])]
            rows.append(cells[::-1] if rtl else cells)
        tb = Table(rows, colWidths=[160 * mm, 10 * mm] if rtl else [10 * mm, 160 * mm])
        tb.setStyle(TableStyle([("VALIGN", (0, 0), (-1, -1), "TOP"), ("LEFTPADDING", (0, 0), (-1, -1), 0), ("RIGHTPADDING", (0, 0), (-1, -1), 0),
                                ("TOPPADDING", (0, 0), (-1, -1), 0), ("BOTTOMPADDING", (0, 0), (-1, -1), 2)]))
        return tb
    from .report_files import logo_flowable
    story = [logo_flowable(42, rtl), Spacer(1, 5 * mm), Paragraph(tx(W["title"], "Plex-Bold", 22), st["title"]), Paragraph(tx(site_name, "Plex-Bold", 13), st["site"]),
             Paragraph(tx(W["intro"].format(site=site_name)), st["body"]), Spacer(1, 4 * mm), box, Spacer(1, 5 * mm),
             Paragraph(tx(W["signin"], "Plex-Bold", 12.5), st["h2"]), items(W["steps"], [f"{i}." for i in range(1, 4)]),
             Spacer(1, 3 * mm), Paragraph(tx(W["can"], "Plex-Bold", 12.5), st["h2"]), items(W["items"], ["•"] * len(W["items"])),
             Spacer(1, 3 * mm), Paragraph(tx(W["data"], "Plex-Bold", 12.5), st["h2"]), Paragraph(tx(W["data_text"]), st["body"]),
             Spacer(1, 3 * mm), Paragraph(tx(W["help"], "Plex-Bold", 12.5), st["h2"]), Paragraph(tx((contact or "").strip() or W["help_none"]), st["body"]),
             Spacer(1, 6 * mm), Paragraph(tx(W["by"].format(site=site_name), "Plex", 8.5), st["note"])]
    doc.build(story)
    return buf.getvalue()
