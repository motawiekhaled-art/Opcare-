"""Remote support (roadmap step 8.2): the site tells Opcare how it is; nothing connects into the site.

At the site (Admin → Remote support), the link:
    The platform sends its health to Opcare every few minutes as one HTTPS POST, out through the site's firewall:
    version, sources connected and down, active and unacknowledged alarms, the licence, free disk, uptime over the last
    24 hours, errors logged in the last hour, commissioning and Gate 8 state. The body is signed with the site's key
    (HMAC-SHA256), which Opcare issued for this site. Opcare's answer may ask for a support bundle. With bundles "ask"
    (the default) the site's admin sees the request and sends it with one press; with "auto" it goes at once; with
    "never" requests are refused. The admin can also download the same bundle to send it some other way.

    A support bundle is a zip: what the health says, the platform's settings and source configurations with every
    password, secret, key, token and certificate replaced by "***", the alarm rules, the last 2,000 log lines and the
    last 500 audit records. No history, no people's contact details.

At Opcare (the same platform, run by Opcare as its support desk; Admin → Support desk):
    Opcare's admin registers each site and gets its key once. The desk receives the heartbeats (POST
    /api/support/heartbeat, signed, no account), keeps the last 288 of each site, shows every site's health, and raises
    the alarm "support.site-silent" when a site has sent nothing for three intervals. Opcare asks a site for a bundle
    and downloads it when it arrives (POST /api/support/bundle, signed, at most 10 MB).
"""
from __future__ import annotations

import asyncio
import base64
import collections
import hashlib
import hmac
import io
import json
import logging
import re
import secrets
import threading
import time
import urllib.error
import urllib.request
import uuid
import weakref
import zipfile

from .services import ApiError
from .vault import Vault, VaultError

log = logging.getLogger("daq_platform.support")
SECRET_KEYS = re.compile(r"pass(word)?|passphrase|secret|token|private|api[_-]?key|^key$|_key$|cert|pem|credential|auth|community|psk|"
                         r"cookie|subscription|session|bearer|dsn|signature", re.I)
URL_USERINFO = re.compile(r"(?i)\b([a-z][a-z0-9+.-]*://)\S*@")                          # rtsp://admin:p@ss@cam → rtsp://***@cam
_NAME = r"(?:pass(?:word|wd|phrase)?|pwd|secret|token|api[_-]?key|apikey|access[_-]?key|private[_-]?key|key|auth|credentials?|community|psk|cookie)"
# name = value, the name alone or with a prefix (db_password, MQTT_PASSWORD, client_secret, auth_token), quoted or not,
# as Python, JSON, YAML, query strings and connection strings write it; a quoted value to its closing quote
INLINE_SECRET = re.compile(r"(?i)([\"']?\b[\w.-]*?" + _NAME + r"[\"']?)(\s*[=:]\s*)(?:([\"'])[^\"'\n]*\3|[^\s,&\"'}\]]+)")
SPACED_SECRET = re.compile(r"(?i)\b((?:pass(?:word|wd|phrase)?|secret|api[_-]?key|apikey)\s+)[^\s,;]{6,}")   # "apikey hunter2xx"
BEARER = re.compile(r"(?i)\b(bearer|basic|negotiate)\s+[A-Za-z0-9._~+/=-]{8,}")
DIGEST = re.compile(r"(?i)\b(digest)\s+\S.*")
PEM = re.compile(r"-----BEGIN ([A-Z0-9 ]+)-----.*?(-----END \1-----|$)", re.S)
_TS_LOCK = threading.Lock()
_LAST_TS = 0
SKEW_MS = 5 * 60_000
ROTATE_GRACE_MS = 7 * 86_400_000            # a signed message more than 5 minutes off the desk's clock is refused (no replay)
MAX_HEARTBEAT = 256 * 1024
SILENT_RULE = {"rule_id": "support.site-silent", "name": "Site silent (remote support)", "name_ar": "موقع صامت (الدعم عن بعد)", "priority": "high",
               "message": "A site has not sent its health for three intervals: its platform, its internet or its link to Opcare is down."}
MAX_BUNDLE = 10 * 1024 * 1024


class RingLog(logging.Handler):
    """The last lines the platform logged (for support bundles) and the errors of the last hour."""

    def __init__(self, n: int = 2000):
        super().__init__(logging.INFO)
        self.lines: collections.deque = collections.deque(maxlen=n)
        self.errors: collections.deque = collections.deque(maxlen=500)

    def emit(self, record: logging.LogRecord) -> None:
        try:
            line = f"{time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime(record.created))} {record.levelname} {record.name}: {record.getMessage()}"
            self.lines.append(line[:2000])
            if record.levelno >= logging.ERROR:
                self.errors.append(record.created)
        except Exception:                                  # noqa: BLE001 – logging must never fail
            pass

    def errors_last_hour(self) -> int:
        cut = time.time() - 3600
        return sum(1 for t in self.errors if t >= cut)


RING = RingLog()
logging.getLogger("daq_platform").addHandler(RING)


def redact_text(t: str) -> str:
    """Secrets out of free text (log lines, audit details): URL credentials, PEM blocks, Bearer/Basic/Digest values,
    name = value pairs whose name says secret, and "password <value>"."""
    t = PEM.sub(lambda m: f"-----BEGIN {m.group(1)}----- *** -----END {m.group(1)}-----", t)
    t = URL_USERINFO.sub(r"\1***@", t)
    t = DIGEST.sub(lambda m: m.group(1) + " ***", t)
    t = BEARER.sub(lambda m: m.group(1) + " ***", t)
    t = INLINE_SECRET.sub(lambda m: m.group(1) + m.group(2) + (f"{m.group(3)}***{m.group(3)}" if m.group(3) else "***"), t)
    return SPACED_SECRET.sub(lambda m: m.group(1) + "***", t)


def redact(x):
    if isinstance(x, dict):
        return {k: ("***" if SECRET_KEYS.search(str(k)) and v not in (None, "", False) else redact(v)) for k, v in x.items()}
    if isinstance(x, list):
        out, hide = [], False
        for v in x:                          # ["--password", "x"]: the value after a secret's name is hidden too
            out.append("***" if hide and isinstance(v, str) else redact(v))
            hide = isinstance(v, str) and bool(SECRET_KEYS.search(v)) and len(v) < 40
        return out
    if isinstance(x, str):
        return redact_text(x)
    return x


def sign(key: str, body: bytes, ts: int | None = None, request_id: str = "") -> str:
    """HMAC-SHA256 over the time, the bundle request's id and the body: a captured message cannot be replayed later,
    nor a bundle sent to answer another request."""
    msg = body if ts is None else f"{ts}\n{request_id}\n".encode() + body
    return hmac.new(key.encode(), msg, hashlib.sha256).hexdigest()


class Support:
    def __init__(self, store, platform, clock=lambda: int(time.time() * 1000)):
        self.store, self.p, self.clock = store, platform, clock
        self.settings = {"enabled": False, "url": "", "key_id": "", "interval_s": 300, "bundles": "ask"}
        self.key = ""
        self.vault = Vault()                    # site keys and the link key encrypted at rest (step 9.0, review L7)
        self.state = {"last_at": None, "last_ok": None, "last_error": None, "sent": 0, "failed": 0, "pending": None, "history": []}
        self.desk_sites: dict = {}
        self._task = None
        self._wake = asyncio.Event()

    async def load(self) -> None:
        s = await self.store.run(self.store.get_setting, "support.link")
        if isinstance(s, dict):
            raw = s.pop("key", "") or ""
            try:
                self.key = self.vault.open(raw, "support.link")
            except VaultError as e:
                log.error("remote support: %s", e)
                self.key = ""
            self.settings.update({k: v for k, v in s.items() if k in self.settings})
            if self.key and not self.vault.plain and not Vault.sealed(raw):      # written before 9.0: seal it now
                await self.store.run(self.store.set_setting, "support.link", {**self.settings, "key": self.vault.seal(self.key, "support.link")}, "platform")
        st = await self.store.run(self.store.get_record, "support", "link-state")
        if st:
            self.state.update(st)
        if any(a["rule_id"] == SILENT_RULE["rule_id"] for a in self.p.alarms.alarms.values()):
            self._silent_rule()                            # an alarm from before a restart must still clear
        await self.seal_desk_keys()

    def _silent_rule(self) -> None:
        """Registered when first needed, like the platform's own alarms: installations with no desk never list it."""
        if SILENT_RULE["rule_id"] not in self.p.alarms.external:
            self.p.alarms.register_external(SILENT_RULE)

    async def _silent(self, key_id: str, active: bool, message: str | None = None) -> None:
        if not active and SILENT_RULE["rule_id"] not in self.p.alarms.external:
            return
        self._silent_rule()
        await self.p.alarms.raise_external(SILENT_RULE["rule_id"], key_id, None, active, message)

    # ================================================================== the site's link
    def link_status(self) -> dict:
        s, st = self.settings, self.state
        ok = bool(s["enabled"] and st["last_ok"] and st["last_at"] and self.clock() - st["last_at"] <= 3 * s["interval_s"] * 1000)
        detail = ("off" if not s["enabled"] else f"last sent {_ago(self.clock() - st['last_at'])} ago, " + ("accepted" if st["last_ok"] else f"failed: {st['last_error']}")
                  if st["last_at"] else "on, nothing sent yet")
        return {"ok": ok, "detail": detail, "settings": {**s, "key_set": bool(self.key)}, **{k: v for k, v in st.items() if k != "history"},
                "history": st["history"][-20:]}

    async def save_link(self, body: dict, user: str) -> dict:
        body = body if isinstance(body, dict) else {}
        new = dict(self.settings)
        if "enabled" in body:
            new["enabled"] = bool(body["enabled"])
        if "url" in body:
            url = str(body["url"] or "").strip().rstrip("/")
            if url and not re.fullmatch(r"https://[A-Za-z0-9.-]+(:\d+)?(/[\w./-]*)?", url) and not re.fullmatch(r"http://(127\.0\.0\.1|localhost)(:\d+)?(/[\w./-]*)?", url):
                raise ApiError(400, "BAD_REQUEST", "url: Opcare's support desk address, https://…")
            new["url"] = url
        if "key_id" in body:
            new["key_id"] = str(body["key_id"] or "").strip()[:40]
        if "interval_s" in body:
            try:
                new["interval_s"] = max(60, min(3600, int(body["interval_s"])))
            except (TypeError, ValueError) as e:
                raise ApiError(400, "BAD_REQUEST", "interval_s: 60 to 3600 seconds") from e
        if "bundles" in body:
            if body["bundles"] not in ("ask", "auto", "never"):
                raise ApiError(400, "BAD_REQUEST", "bundles: ask, auto or never")
            new["bundles"] = body["bundles"]
        if body.get("key"):
            self.key = str(body["key"]).strip()[:200]
        if new["enabled"] and not (new["url"] and new["key_id"] and self.key):
            raise ApiError(422, "SUPPORT_INVALID", "to turn the link on: the desk's address, the site's key id and its key")
        self.settings = new
        await self.store.run(self.store.set_setting, "support.link", {**new, "key": self.vault.seal(self.key, "support.link")}, user)
        await self.store.run(self.store.audit, user, "support.link", new["key_id"], f"enabled={new['enabled']} url={new['url']} bundles={new['bundles']}")
        self._wake.set()
        return self.link_status()

    async def health(self) -> dict:
        now = self.clock()
        from . import __version__
        srcs = await self.store.run(self.store.list_sources)
        enabled = [s for s in srcs if s.get("enabled")]
        down = [s["source_id"] for s in enabled if s.get("state") not in ("running", "connected")]
        al = self.p.alarms.summary()
        lic = await self.p.licensing.status()
        day = await self.p.pilot.window(now - 86_400_000, now)
        disk = None
        sw = getattr(self.p, "selfwatch", None)
        if sw and sw.data_dir():
            import shutil
            try:
                u = shutil.disk_usage(sw.data_dir())
                disk = round(100 * u.free / u.total, 1)
            except OSError:
                disk = None
        sites = []
        kit = getattr(self.p, "sitekit", None)
        if kit:
            for x in await kit.live_sites():
                try:
                    g = await kit.gate8(x["site"])
                    sites.append({"site": x["site"], "went_live": (x["went_live"] or {}).get("at"), "gate8": g["status"]})
                except ApiError:
                    pass
        upd = getattr(self.p, "updates", None)
        return {"at": now, "version": upd.current if upd else __version__, "installation_id": self.p.licensing.installation_id,
                "updates": {"channel": upd.settings["channel"], "available": [e["version"] for e in upd.available()][:3],
                            "supported_until": (upd.mine() or {}).get("support_until")} if upd else None,
                "sources": {"enabled": len(enabled), "down": down[:50]},
                "alarms": {"active": al.get("active", 0), "unacked": al.get("unacked", 0), "by_priority": al.get("by_priority") or al.get("priority")},
                "licence": {"state": lic["state"], "customer": lic["licence"].get("customer"), "days_to_end": lic["days_to_end"], "evaluation": lic["evaluation"]},
                "uptime_24h": day["uptime"], "disk_free_pct": disk, "errors_last_hour": RING.errors_last_hour(), "sites": sites}

    async def send(self) -> dict:
        s = self.settings
        if not (s["enabled"] and s["url"] and self.key):
            raise ApiError(409, "SUPPORT_OFF", "remote support is not set up")
        body = json.dumps({"key_id": s["key_id"], "health": await self.health()}).encode()
        now = self.clock()
        if not hasattr(self, "_send_lock"):
            self._send_lock = asyncio.Lock()
        try:
            # one heartbeat at a time: the desk refuses a heartbeat signed before the last one it received, so the
            # loop's heartbeat and an admin's "send now" must not overtake each other on the way
            async with self._send_lock:
                resp = await asyncio.to_thread(self._post, s["url"] + "/api/support/heartbeat", body, "application/json")
            ok, err = True, None
        except Exception as e:                             # noqa: BLE001 – recorded and shown to the admin
            resp, ok, err = {}, False, str(e)[:200]
        st = self.state
        st.update(last_at=now, last_ok=ok, last_error=err)
        st["sent" if ok else "failed"] += 1
        st["history"] = (st["history"] + [{"at": now, "ok": ok, "error": err}])[-100:]
        upd = getattr(self.p, "updates", None)
        if ok and upd and isinstance((resp or {}).get("latest"), dict):
            await upd.hint(resp["latest"].get(upd.settings["channel"]))
        req = (resp or {}).get("bundle_request")
        if req and req != (st.get("pending") or {}).get("request_id") and req not in {h.get("request_id") for h in st.get("bundles_sent", [])}:
            st["pending"] = {"request_id": req, "at": now, "note": str(resp.get("note") or "")[:200]}
            await self.store.run(self.store.audit, "platform", "support.bundle-requested", req, st["pending"]["note"])
        await self.store.run(self.store.save_record, "support", "link-state", None, st)
        if st.get("pending") and s["bundles"] == "auto":
            await self.send_bundle("platform")
        elif st.get("pending") and s["bundles"] == "never":
            st["pending"] = None
        return self.link_status()

    def _post(self, url: str, body: bytes, ctype: str, query: str = "", request_id: str = "") -> dict:
        with _TS_LOCK:                                      # strictly increasing, even two messages in one millisecond
            global _LAST_TS
            ts = _LAST_TS = max(int(time.time() * 1000), _LAST_TS + 1)
        req = urllib.request.Request(url + query, data=body, method="POST", headers={
            "Content-Type": ctype, "X-Opcare-Key": self.settings["key_id"], "X-Opcare-Time": str(ts),
            "X-Opcare-Signature": sign(self.key, body, ts, request_id), "User-Agent": "opcare-platform-support"})
        with urllib.request.urlopen(req, timeout=20) as r:              # nosec B310 – https (or localhost), the admin's setting
            return json.loads(r.read() or b"{}")

    async def bundle(self) -> bytes:
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
            z.writestr("health.json", json.dumps(await self.health(), indent=1, default=str))
            srcs = []
            for s in await self.store.run(self.store.list_sources):
                srcs.append({"status": {k: s.get(k) for k in ("source_id", "type", "enabled", "state", "revision")},
                             "config": redact(await self.store.run(self.store.get_source, s["source_id"]))})
            z.writestr("sources.json", json.dumps(srcs, indent=1, default=str))
            rules = [getattr(r, "doc", r) for r in self.p.alarms.rules.values()]
            z.writestr("alarm-rules.json", json.dumps(rules, indent=1, default=str))
            z.writestr("licence.json", json.dumps(redact(await self.p.licensing.status()), indent=1, default=str))
            z.writestr("log.txt", "\n".join(redact_text(line) for line in RING.lines))
            audit = await self.store.run(self.store.audit_log, 500)
            z.writestr("audit.json", json.dumps(redact(audit), indent=1, default=str))
            z.writestr("README.txt", "Opcare platform support bundle. Passwords, secrets, keys, tokens and certificates are replaced by ***.\n")
        return buf.getvalue()

    async def send_bundle(self, user: str) -> dict:
        st = self.state
        if not st.get("pending"):
            raise ApiError(409, "NO_REQUEST", "Opcare has not asked for a bundle")
        if self.settings["bundles"] == "never":
            raise ApiError(409, "BUNDLES_OFF", "support bundles are turned off at this site")
        data = await self.bundle()
        rid = st["pending"]["request_id"]
        await asyncio.to_thread(self._post, self.settings["url"] + "/api/support/bundle", data, "application/zip", f"?request={rid}", rid)
        st.setdefault("bundles_sent", []).append({"request_id": rid, "at": self.clock(), "by": user, "bytes": len(data)})
        st["bundles_sent"] = st["bundles_sent"][-20:]
        st["pending"] = None
        await self.store.run(self.store.save_record, "support", "link-state", None, st)
        await self.store.run(self.store.audit, user, "support.bundle-sent", rid, f"{len(data)} bytes")
        return self.link_status()

    # ================================================================== Opcare's support desk
    async def desk_sites_list(self) -> list[dict]:
        now = self.clock()
        out = []
        for d in await self.store.run(self.store.list_records, "support_site", None, 1000):
            last = d.get("last") or {}
            silent = bool(last) and now - last.get("received", 0) > 3 * d.get("interval_s", 300) * 1000
            h = last.get("health") or {}
            state = "never" if not last else "silent" if silent else "warning" if (h.get("sources", {}).get("down") or h.get("errors_last_hour")
                                                                                  or (h.get("licence") or {}).get("state") not in (None, "ok")) else "ok"
            out.append({"key_id": d["key_id"], "name": d["name"], "customer": d.get("customer"), "created": d["created"], "state": state,
                        "rotated": d.get("rotated"), "old_key_until": d.get("old_key_until") if int(d.get("old_key_until") or 0) > now else None,
                        "key_sealed": Vault.sealed(d.get("key")),
                        "channel": (h.get("updates") or {}).get("channel"), "behind": bool((h.get("updates") or {}).get("available")),
                        "last": last, "pending": d.get("pending"), "bundles": [{k: b[k] for k in ("bundle_id", "at", "bytes", "request_id")} for b in d.get("bundles", [])][-10:],
                        "history": [{"at": x["received"], "sources_down": len((x.get("health") or {}).get("sources", {}).get("down") or []),
                                     "unacked": (x.get("health") or {}).get("alarms", {}).get("unacked")} for x in d.get("history", [])][-48:]})
        return sorted(out, key=lambda x: x["name"].lower())

    async def desk_status(self) -> dict:
        """The desk at a glance (step 9.0): how many sites in each state, which are silent or behind on updates, which
        versions run where, bundles asked for, keys still in plain or in a rotation. Also what an outside monitor
        polls: `ok` is false while any site is silent."""
        sites = await self.desk_sites_list()
        by_state: dict[str, int] = {}
        versions: dict[str, list[str]] = {}
        for x in sites:
            by_state[x["state"]] = by_state.get(x["state"], 0) + 1
            v = ((x.get("last") or {}).get("health") or {}).get("version")
            if v:
                versions.setdefault(v, []).append(x["name"])
        pick = lambda f: [{"key_id": x["key_id"], "name": x["name"], "last": (x.get("last") or {}).get("received")} for x in sites if f(x)]  # noqa: E731
        return {"at": self.clock(), "sites": len(sites), "by_state": by_state, "ok": by_state.get("silent", 0) == 0,
                "silent": pick(lambda x: x["state"] == "silent"), "never": pick(lambda x: x["state"] == "never"),
                "behind": pick(lambda x: x["behind"]), "bundles_asked": pick(lambda x: x["pending"]),
                "rotating": pick(lambda x: x["old_key_until"]), "keys_in_plain": len([x for x in sites if not x["key_sealed"]]),
                "data_key": not self.vault.plain, "versions": {v: sorted(n) for v, n in sorted(versions.items())}}

    async def desk_register(self, body: dict, user: str) -> dict:
        body = body if isinstance(body, dict) else {}
        name = str(body.get("name") or "").strip()[:120]
        if len(name) < 2:
            raise ApiError(400, "BAD_REQUEST", "name: the site's name")
        key_id = "site-" + uuid.uuid4().hex[:10]
        key = secrets.token_urlsafe(32)
        doc = {"key_id": key_id, "name": name, "customer": str(body.get("customer") or "")[:120], "key": self.vault.seal(key, f"support_site:{key_id}"),
               "created": self.clock(), "by": user,
               "interval_s": 300, "history": [], "bundles": []}
        await self.store.run(self.store.save_record, "support_site", key_id, None, doc)
        await self.store.run(self.store.audit, user, "support.site-register", key_id, name)
        return {"key_id": key_id, "key": key, "name": name, "note": "Give the key to the site's engineer now: it is not shown again."}

    async def desk_delete(self, key_id: str, user: str) -> None:
        if not await self.store.run(self.store.get_record, "support_site", key_id):
            raise ApiError(404, "NOT_FOUND", f"site {key_id} not found")
        await self.store.run(self.store.delete_record, "support_site", key_id)
        await self._silent(key_id, False)
        await self.store.run(self.store.audit, user, "support.site-delete", key_id, "")

    def _lock(self, key_id: str) -> asyncio.Lock:
        """One change at a time per site: a heartbeat and a bundle arriving together must not lose each other's change.
        Held weakly: a lock lives only while a request uses it, so junk key ids sent by anyone cannot pile up in memory."""
        if not hasattr(self, "_locks"):
            self._locks = weakref.WeakValueDictionary()
        lock = self._locks.get(key_id)
        if lock is None:
            lock = self._locks[key_id] = asyncio.Lock()
        return lock

    async def _verify(self, key_id: str | None, signature: str | None, body: bytes, ts: str | None, request_id: str = "",
                      kind: str = "heartbeat") -> dict:
        """Signature, then time. Heartbeats and bundles keep their own last time, so one never makes the other look
        replayed; a bundle is signed when its upload starts, so it may arrive later by the time a slow (16 kbit/s) link
        needs for its size. A bundle cannot be replayed anyway: its request is used up when it arrives."""
        d = await self.store.run(self.store.get_record, "support_site", key_id or "") if key_id else None
        try:
            t = int(ts or "")
        except ValueError:
            t = None
        now = int(time.time() * 1000)
        which = None
        if d and signature and t is not None:
            for field_ in ("key", "old_key"):
                if field_ == "old_key" and int(d.get("old_key_until") or 0) < now:
                    continue
                try:
                    k = self.vault.open(d.get(field_) or "", f"support_site:{d['key_id']}")
                except VaultError as e:
                    log.error("support desk: %s", e)
                    continue
                if k and hmac.compare_digest(sign(k, body, t, request_id or ""), str(signature)):
                    which = field_
                    break
        if not which:
            raise ApiError(401, "UNAUTHORIZED", "unknown site or bad signature")
        late = SKEW_MS + (len(body) // 2 if kind == "bundle" else 0)
        field = "last_ts" if kind == "heartbeat" else f"last_ts_{kind}"
        if t - now > SKEW_MS or now - t > late or t <= int(d.get(field) or 0):
            raise ApiError(401, "UNAUTHORIZED", "the message is too old or was already received (check the site's clock)")
        d[field] = t
        if which == "key" and d.get("old_key"):                  # the site uses its new key: the old one stops now
            d.pop("old_key", None)
            d.pop("old_key_until", None)
        return d

    async def desk_rotate(self, key_id: str, user: str) -> dict:
        """A new key for a site, shown once. The old key keeps working for 7 days or until the site sends with the
        new one, so heartbeats never stop while the site's engineer enters it."""
        async with self._lock(key_id):
            d = await self.store.run(self.store.get_record, "support_site", key_id)
            if not d:
                raise ApiError(404, "NOT_FOUND", f"site {key_id} not found")
            key = secrets.token_urlsafe(32)
            d["old_key"], d["old_key_until"] = d["key"], self.clock() + ROTATE_GRACE_MS
            d["key"] = self.vault.seal(key, f"support_site:{key_id}")
            d["rotated"] = {"at": self.clock(), "by": user}
            await self.store.run(self.store.save_record, "support_site", key_id, None, d)
            await self.store.run(self.store.audit, user, "support.site-rotate-key", key_id, d["name"])
        return {"key_id": key_id, "key": key, "old_key_until": d["old_key_until"],
                "note": "Give the new key to the site's engineer now: it is not shown again. The old key works for 7 days or until the site uses the new one."}

    async def seal_desk_keys(self) -> int:
        """Site keys written before 9.0 (in plain) sealed with the data key; how many."""
        if self.vault.plain:
            return 0
        n = 0
        for listed in await self.store.run(self.store.list_records, "support_site", None, 10000):
            if not any(listed.get(f) and not Vault.sealed(listed[f]) for f in ("key", "old_key")):
                continue
            async with self._lock(listed["key_id"]):                # read again under the lock: a heartbeat may have saved
                d = await self.store.run(self.store.get_record, "support_site", listed["key_id"])
                if not d:
                    continue
                for f in ("key", "old_key"):
                    if d.get(f) and not Vault.sealed(d[f]):
                        d[f] = self.vault.seal(d[f], f"support_site:{d['key_id']}")
                await self.store.run(self.store.save_record, "support_site", d["key_id"], None, d)
            n += 1
        if n:
            log.info("support desk: sealed %d site keys with the data key", n)
        return n

    async def desk_heartbeat(self, key_id: str | None, signature: str | None, body: bytes, ts: str | None = None) -> dict:
        if len(body) > MAX_HEARTBEAT:
            raise ApiError(413, "TOO_LARGE", "a heartbeat is at most 256 KB")
        async with self._lock(str(key_id)):
            return await self._heartbeat(key_id, signature, body, ts)

    async def _heartbeat(self, key_id, signature, body, ts) -> dict:
        d = await self._verify(key_id, signature, body, ts)
        try:
            msg = json.loads(body)
        except ValueError as e:
            raise ApiError(400, "BAD_REQUEST", "JSON") from e
        now = self.clock()
        rec = {"received": now, "health": msg.get("health") if isinstance(msg.get("health"), dict) else {}}
        d["last"] = rec
        d["history"] = (d.get("history", []) + [rec])[-288:]
        await self.store.run(self.store.save_record, "support_site", d["key_id"], None, d)
        await self._silent(d["key_id"], False)
        p = d.get("pending")
        upd = getattr(self.p, "updates", None)
        return {"ok": True, "bundle_request": p["request_id"] if p else None, "note": (p or {}).get("note"),
                "latest": await upd.desk_latest() if upd else {}}

    async def desk_request_bundle(self, key_id: str, body: dict, user: str) -> dict:
        async with self._lock(key_id):
            return await self._request_bundle(key_id, body, user)

    async def _request_bundle(self, key_id: str, body: dict, user: str) -> dict:
        d = await self.store.run(self.store.get_record, "support_site", key_id)
        if not d:
            raise ApiError(404, "NOT_FOUND", f"site {key_id} not found")
        d["pending"] = {"request_id": uuid.uuid4().hex[:12], "at": self.clock(), "by": user, "note": str((body or {}).get("note") or "")[:200]}
        await self.store.run(self.store.save_record, "support_site", key_id, None, d)
        await self.store.run(self.store.audit, user, "support.bundle-request", key_id, d["pending"]["note"])
        return d["pending"]

    async def desk_bundle(self, key_id: str | None, signature: str | None, request_id: str | None, body: bytes, ts: str | None = None) -> dict:
        if len(body) > MAX_BUNDLE:
            raise ApiError(413, "TOO_LARGE", "a bundle is at most 10 MB")
        async with self._lock(str(key_id)):
            return await self._bundle_in(key_id, signature, request_id, body, ts)

    async def _bundle_in(self, key_id, signature, request_id, body, ts) -> dict:
        d = await self._verify(key_id, signature, body, ts, request_id or "", kind="bundle")
        if not d.get("pending") or d["pending"]["request_id"] != request_id:
            raise ApiError(409, "NO_REQUEST", "no such bundle request")
        try:
            await asyncio.to_thread(lambda: zipfile.ZipFile(io.BytesIO(body)).testzip())
        except zipfile.BadZipFile as e:
            raise ApiError(400, "BAD_REQUEST", "a zip file") from e
        bid = uuid.uuid4().hex[:12]
        await self.store.run(self.store.save_record, "support_bundle", bid, d["key_id"], {"bundle_id": bid, "data": base64.b64encode(body).decode()})
        d.setdefault("bundles", []).append({"bundle_id": bid, "at": self.clock(), "bytes": len(body), "request_id": request_id})
        d["bundles"] = d["bundles"][-20:]
        d["pending"] = None
        await self.store.run(self.store.save_record, "support_site", d["key_id"], None, d)
        await self.store.run(self.store.audit, d["key_id"], "support.bundle-received", bid, f"{len(body)} bytes")
        return {"ok": True, "bundle_id": bid}

    async def desk_get_bundle(self, key_id: str, bid: str) -> bytes:
        b = await self.store.run(self.store.get_record, "support_bundle", bid)
        d = await self.store.run(self.store.get_record, "support_site", key_id)
        if not b or not d or bid not in {x["bundle_id"] for x in d.get("bundles", [])}:
            raise ApiError(404, "NOT_FOUND", "bundle not found")
        return base64.b64decode(b["data"])

    async def desk_check(self) -> None:
        now = self.clock()
        for d in await self.store.run(self.store.list_records, "support_site", None, 1000):
            last = d.get("last")
            if last and now - last["received"] > 3 * d.get("interval_s", 300) * 1000:
                await self._silent(d["key_id"], True,
                                   f"{d['name']}: no health from the site since {time.strftime('%Y-%m-%d %H:%M', time.gmtime(last['received'] / 1000))} UTC")

    # ================================================================== loop
    def start(self) -> None:
        self._task = asyncio.get_running_loop().create_task(self._loop())

    async def stop(self) -> None:
        if self._task:
            self._task.cancel()
            await asyncio.gather(self._task, return_exceptions=True)

    async def _loop(self) -> None:
        while True:
            try:
                await asyncio.wait_for(self._wake.wait(), timeout=float(self.settings["interval_s"]))
            except asyncio.TimeoutError:
                pass
            self._wake.clear()
            try:
                if self.settings["enabled"]:
                    await self.send()
                await self.desk_check()
            except Exception:                              # noqa: BLE001 – try again next interval
                log.exception("remote support: round failed")


def _ago(ms: int) -> str:
    s = max(0, ms // 1000)
    return f"{s} s" if s < 120 else f"{s // 60} min" if s < 7200 else f"{s // 3600} h"
