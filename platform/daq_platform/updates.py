"""Updates (roadmap step 8.3): the v1.x update channel.

The feed
    Opcare publishes one signed feed per channel. "stable" lists the releases for customers; "preview" lists the same
    plus release candidates (1.1.0-rc.1) for pilot sites and partners a few weeks earlier. Each entry: the version,
    when it was published, whether it fixes a security problem, a summary in English and Arabic, the release notes'
    address, the oldest version it upgrades from, the images pinned by digest, the offline update file and its SHA-256,
    and the date its 1.x line stops getting fixes (12 months after the minor release: docs/release/support-policy.md).

        {"feed": {"channel": "stable", "issued": "2027-01-15T10:00:00Z", "versions": [ … ]},
         "key_id": "opcare-release-1", "signature": "<Ed25519 over the canonical JSON of feed>"}

    The signature is checked with the keys in release_keys.py; a feed older than the last one accepted is refused
    (nobody can replay an old feed to hide a security release).

Where it comes from
    - the feed address set under Admin → Updates (any https address that serves the file), or, when remote support
      is on, Opcare's support desk (GET /api/updates/feeds/<channel>, served by the same platform at Opcare);
    - remote support: the desk's answer to each heartbeat names the latest version of the site's channel, and the
      site checks the feed at once when it is newer than what it knows;
    - offline: an update file (opcare-update-<version>.tar: update.json signed like the feed, and images.tar) copied
      into the updates folder's "incoming" directory on the server; the platform checks its signature and SHA-256.

Installing
    The admin presses Install. The platform writes the request (the signed entry, or the offline file's name) into
    the updates folder, which the host's updater (deploy/updater.py, a systemd timer or the Windows/macOS launcher)
    watches. The updater checks the signature itself, backs up the database and secrets, pulls the images by digest
    (or loads them from the offline file), restarts, checks the platform comes back on the new version, and rolls back
    to the previous version and the backup if it does not. Its result appears under Admin → Updates and in the audit.
    Where no updater runs (Kubernetes: helm upgrade; Windows: the new bundle's install.ps1), the page says so.
"""
from __future__ import annotations

import asyncio
import base64
import hashlib
import json
import logging
import os
import pathlib
import re
import tarfile
import time
import urllib.request
import uuid

from .services import ApiError

log = logging.getLogger("daq_platform.updates")
CHANNELS = ("stable", "preview")
VERSION_RE = re.compile(r"^(\d+)\.(\d+)\.(\d+)(?:-([0-9A-Za-z.]+))?$")
UPDATE_RULE = {"rule_id": "platform.security-update", "name": "Security update available", "name_ar": "تحديث أمني متاح", "priority": "medium",
               "message": "Opcare published a release that fixes a security problem: install it (Admin → Updates)."}


def parse_version(v: str) -> tuple:
    m = VERSION_RE.match(str(v or "").strip())
    if not m:
        raise ValueError(f"not a version: {v!r}")
    major, minor, patch, pre = m.groups()
    # a release sorts after its candidates: (1,1,0,(0,'rc',1)) < (1,1,0,(1,))
    pre_key = (1,) if not pre else (0,) + tuple(int(x) if x.isdigit() else x for x in pre.split("."))
    return (int(major), int(minor), int(patch), pre_key)


def newer(a: str, b: str) -> bool:
    return parse_version(a) > parse_version(b)


def canonical(doc) -> bytes:
    return json.dumps(doc, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode()


def signed_bytes(what: str, doc) -> bytes:
    """What the signature covers: the kind of document and the document (a feed cannot pass for an update file)."""
    return canonical({"kind": what, "doc": doc})


def verify_signed(doc: dict, what: str = "feed") -> tuple[dict, str]:
    """The signed part of a feed or update file, and the kind of key, or ApiError 400."""
    from cryptography.exceptions import InvalidSignature
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey
    from .release_keys import trusted
    if not isinstance(doc, dict) or not isinstance(doc.get(what), dict):
        raise ApiError(400, "UPDATE_INVALID", f"not an Opcare release {what}")
    key = trusted(doc.get("key_id"))
    if not key:
        raise ApiError(400, "UPDATE_INVALID", f"signed with a key this installation does not trust ({doc.get('key_id')})")
    try:
        Ed25519PublicKey.from_public_bytes(base64.b64decode(key[0])).verify(base64.b64decode(str(doc.get("signature") or "")), signed_bytes(what, doc[what]))
    except (InvalidSignature, ValueError):
        raise ApiError(400, "UPDATE_INVALID", f"the signature does not match: the {what} was changed or not made by Opcare") from None
    return doc[what], key[1]


def check_feed(feed: dict) -> None:
    if feed.get("channel") not in CHANNELS or not isinstance(feed.get("versions"), list) or not feed.get("issued"):
        raise ApiError(400, "UPDATE_INVALID", "the feed has no channel, issued time or versions")
    for e in feed["versions"]:
        check_entry(e)
        if feed["channel"] == "stable" and parse_version(e["version"])[3] != (1,):
            raise ApiError(400, "UPDATE_INVALID", f"{e['version']} is a preview: not in the stable channel")


def check_entry(e: dict) -> None:
    try:
        parse_version(e.get("version"))
        parse_version(e.get("min_from") or "1.0.0")
    except ValueError as err:
        raise ApiError(400, "UPDATE_INVALID", str(err)) from None
    imgs = e.get("images") or {}
    for k in ("platform", "edge"):
        if not re.fullmatch(r"[\w./:-]+@sha256:[0-9a-f]{64}", str(imgs.get(k) or "")):
            raise ApiError(400, "UPDATE_INVALID", f"{e.get('version')}: the {k} image must be pinned by digest (name@sha256:…)")


def _iso(ms: int) -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(ms / 1000))


class Updates:
    def __init__(self, store, platform, clock=lambda: int(time.time() * 1000)):
        from . import __version__
        self.store, self.p, self.clock = store, platform, clock
        self.current = os.environ.get("OPCARE_VERSION_OVERRIDE") or __version__        # the override is for tests only
        self.dir = pathlib.Path(os.environ.get("OPCARE_UPDATES_DIR") or "")
        self.updater = os.environ.get("OPCARE_UPDATER", "")                 # "compose" where deploy/updater.py runs
        self.settings = {"channel": "stable", "feed_url": "", "auto_check": True}
        # where the host's updater installs, the channel is the server's (OPCARE_UPDATE_CHANNEL in deploy/.env): the
        # platform follows it, so an admin can never pick a channel whose updates the updater would refuse
        ch = os.environ.get("OPCARE_UPDATE_CHANNEL", "stable") if self.updater == "compose" else None
        self.server_channel = ch if ch in CHANNELS else None
        # where the updates come from on this server (OPCARE_UPDATE_SOURCE in deploy/.env): "offline" (the default on
        # customer servers: Opcare's images are private, no registry token on site) takes signed offline files only;
        # "online" also installs from the feed by pulling the images by digest
        src = os.environ.get("OPCARE_UPDATE_SOURCE", "online" if self.updater != "compose" else "offline")
        self.source = src if src in ("online", "offline") else "offline"
        if self.server_channel:
            self.settings["channel"] = self.server_channel
        self.state = {"checked_at": None, "error": None, "issued": None, "feed": None, "kind": None, "hint": None, "history": []}
        self._task = None

    async def load(self) -> None:
        s = await self.store.run(self.store.get_setting, "updates")
        if isinstance(s, dict):
            self.settings.update({k: v for k, v in s.items() if k in self.settings})
        if self.server_channel:
            self.settings["channel"] = self.server_channel
        st = await self.store.run(self.store.get_record, "updates", "state")
        if st:
            self.state.update(st)
        await self.read_result()

    async def _save_state(self) -> None:
        await self.store.run(self.store.save_record, "updates", "state", None, self.state)

    # ------------------------------------------------------------------ settings and status
    def feed_url(self) -> str | None:
        if self.settings["feed_url"]:
            return self.settings["feed_url"]
        sup = getattr(self.p, "support", None)
        if sup and sup.settings.get("enabled") and sup.settings.get("url"):
            return f"{sup.settings['url']}/api/updates/feeds/{self.settings['channel']}"
        return None

    def available(self) -> list[dict]:
        feed = self.state.get("feed") or {}
        out = []
        for e in feed.get("versions") or []:
            try:
                if newer(e["version"], self.current) and not newer(e.get("min_from") or "1.0.0", self.current):
                    out.append(e)
            except ValueError:
                continue
        return sorted(out, key=lambda e: parse_version(e["version"]), reverse=True)

    def mine(self) -> dict | None:
        """The feed's entry for the version this installation runs (for its support date)."""
        for e in (self.state.get("feed") or {}).get("versions") or []:
            if e.get("version") == self.current:
                return e
        return None

    async def status(self) -> dict:
        req = self._read_json("request.json")
        res = self._read_json("result.json")
        return {"current": self.current, "settings": self.settings, "feed_url": self.feed_url(), "checked_at": self.state["checked_at"],
                "error": self.state["error"], "issued": self.state["issued"], "development_feed": self.state.get("kind") == "development",
                "available": self.available(), "supported_until": (self.mine() or {}).get("support_until"),
                "one_click": self.updater == "compose" and bool(self.dir and self.dir.is_dir()), "installer": self.updater or None,
                "server_channel": self.server_channel, "source": self.source,
                "offline": await asyncio.to_thread(self.offline_files), "request": req, "result": res, "history": self.state["history"][-20:]}

    async def save(self, body: dict, user: str) -> dict:
        body = body if isinstance(body, dict) else {}
        new = dict(self.settings)
        if "channel" in body:
            if body["channel"] not in CHANNELS:
                raise ApiError(400, "BAD_REQUEST", "channel: stable or preview")
            if self.server_channel and body["channel"] != self.server_channel:
                raise ApiError(409, "CHANNEL_FIXED", f"this server's updater installs from the {self.server_channel} channel: to change it, set "
                               f"OPCARE_UPDATE_CHANNEL={body['channel']} in deploy/.env (admin manual, chapter 10)")
            if body["channel"] != new["channel"]:
                self.state.update(feed=None, issued=None)          # the other channel's feed is checked afresh
            new["channel"] = body["channel"]
        if "feed_url" in body:
            url = str(body["feed_url"] or "").strip()
            if url and not re.fullmatch(r"https://[\w.-]+(:\d+)?(/[\w./%-]*)?", url) and not re.fullmatch(r"http://(127\.0\.0\.1|localhost)(:\d+)?(/[\w./%-]*)?", url):
                raise ApiError(400, "BAD_REQUEST", "feed_url: an https address")
            new["feed_url"] = url
        if "auto_check" in body:
            new["auto_check"] = bool(body["auto_check"])
        self.settings = new
        await self.store.run(self.store.set_setting, "updates", new, user)
        await self.store.run(self.store.audit, user, "updates.settings", new["channel"], new["feed_url"] or "(the support desk)")
        await self._save_state()
        return await self.status()

    # ------------------------------------------------------------------ the feed
    async def check(self, user: str = "platform") -> dict:
        url = self.feed_url()
        if not url:
            raise ApiError(409, "NO_FEED", "no feed address: set one, or turn on remote support (Admin → Remote support)")
        now = self.clock()
        try:
            doc = await asyncio.to_thread(self._get, url)
            await self.accept_feed(doc)
            self.state["error"] = None
        except ApiError as e:
            self.state["error"] = e.message
        except Exception as e:                              # noqa: BLE001 – shown to the admin
            self.state["error"] = f"cannot read the feed: {str(e)[:160]}"
        self.state["checked_at"] = now
        await self._save_state()
        return await self.status()

    @staticmethod
    def _get(url: str) -> dict:
        req = urllib.request.Request(url, headers={"User-Agent": "opcare-platform-updates", "Accept": "application/json"})
        with urllib.request.urlopen(req, timeout=20) as r:             # nosec B310 – https (or localhost), the admin's setting
            return json.loads(r.read(5 * 1024 * 1024))

    async def accept_feed(self, doc: dict) -> None:
        feed, kind = verify_signed(doc, "feed")
        check_feed(feed)
        if feed["channel"] != self.settings["channel"]:
            raise ApiError(400, "UPDATE_INVALID", f"the feed is for the {feed['channel']} channel, this installation follows {self.settings['channel']}")
        if self.state.get("issued") and feed["issued"] < self.state["issued"]:
            raise ApiError(400, "UPDATE_INVALID", f"the feed was issued {feed['issued']}, before the one already seen ({self.state['issued']}): refused")
        before = {e["version"] for e in self.available()}
        self.state.update(feed=feed, issued=feed["issued"], kind=kind)
        fresh = [e for e in self.available() if e["version"] not in before]
        for e in fresh:
            await self.store.run(self.store.audit, "platform", "updates.available", e["version"], "security" if e.get("security") else "")
        await self._security_alarm()

    async def _security_alarm(self) -> None:
        sec = [e for e in self.available() if e.get("security")]
        al = self.p.alarms
        if sec and UPDATE_RULE["rule_id"] not in al.external:
            al.register_external(UPDATE_RULE)
        if UPDATE_RULE["rule_id"] in al.external:
            await al.raise_external(UPDATE_RULE["rule_id"], "platform", None, bool(sec),
                                    f"Security update {sec[0]['version']} available: install it (Admin → Updates)." if sec else None)

    async def hint(self, latest: str | None) -> None:
        """Remote support: the desk names the latest version of this site's channel."""
        if not latest:
            return
        try:
            known = max([e["version"] for e in (self.state.get("feed") or {}).get("versions") or []] + [self.current], key=parse_version)
            if newer(latest, known) and latest != self.state.get("hint"):
                self.state["hint"] = latest
                await self.check()
        except (ValueError, ApiError):
            pass

    # ------------------------------------------------------------------ the desk (at Opcare)
    async def desk_put(self, channel: str, doc: dict, user: str) -> dict:
        if channel not in CHANNELS:
            raise ApiError(404, "NOT_FOUND", "channel: stable or preview")
        feed, kind = verify_signed(doc, "feed")
        check_feed(feed)
        if feed["channel"] != channel:
            raise ApiError(400, "UPDATE_INVALID", f"this feed is for the {feed['channel']} channel")
        old = await self.store.run(self.store.get_record, "update_feed", channel)
        if old and old["feed"]["issued"] > feed["issued"]:
            raise ApiError(409, "UPDATE_INVALID", "a newer feed is already published for this channel")
        await self.store.run(self.store.save_record, "update_feed", channel, None, doc)
        latest = max((e["version"] for e in feed["versions"]), key=parse_version, default=None)
        await self.store.run(self.store.audit, user, "updates.feed-publish", channel, f"{latest} ({kind} key)")
        return {"channel": channel, "issued": feed["issued"], "latest": latest, "kind": kind}

    async def desk_get(self, channel: str) -> dict:
        doc = await self.store.run(self.store.get_record, "update_feed", channel) if channel in CHANNELS else None
        if not doc:
            raise ApiError(404, "NOT_FOUND", f"no {channel} feed published here")
        return doc

    async def desk_latest(self) -> dict:
        out = {}
        for ch in CHANNELS:
            doc = await self.store.run(self.store.get_record, "update_feed", ch)
            if doc:
                out[ch] = max((e["version"] for e in doc["feed"]["versions"]), key=parse_version, default=None)
        return out

    # ------------------------------------------------------------------ offline files
    def offline_files(self) -> list[dict]:
        inc = self.dir / "incoming" if self.dir and str(self.dir) else None
        if not inc or not inc.is_dir():
            return []
        out = []
        cache, keep = getattr(self, "_inspected", {}), {}
        for f in sorted(inc.glob("opcare-update-*.tar"))[:20]:
            try:
                st = f.lstat()
            except OSError:
                continue
            key = (f.name, st.st_size, st.st_mtime_ns)           # each file is hashed once, not on every page load
            keep[key] = cache.get(key) or self.inspect_file(f)
            out.append(keep[key])
        self._inspected = keep
        return out

    def inspect_file(self, f: pathlib.Path) -> dict:
        """An offline update file: its signed update.json, and images.tar matching its SHA-256."""
        info = {"file": f.name, "bytes": f.stat().st_size, "ok": False}
        try:
            with tarfile.open(f) as t:
                names = t.getnames()
                if "update.json" not in names or "images.tar" not in names:
                    raise ApiError(400, "UPDATE_INVALID", "not an Opcare update file (update.json and images.tar)")
                doc = json.loads(t.extractfile("update.json").read(1024 * 1024))
                entry, kind = verify_signed(doc, "update")
                check_entry(entry)
                h = hashlib.sha256()
                src = t.extractfile("images.tar")
                for chunk in iter(lambda: src.read(1 << 20), b""):
                    h.update(chunk)
                if h.hexdigest() != (entry.get("offline") or {}).get("images_sha256"):
                    raise ApiError(400, "UPDATE_INVALID", "images.tar does not match the signed SHA-256: the file is damaged or was changed")
            info.update(ok=True, version=entry["version"], kind=kind, security=bool(entry.get("security")), summary=entry.get("summary"),
                        summary_ar=entry.get("summary_ar"), upgrade=newer(entry["version"], self.current))
        except ApiError as e:
            info["error"] = e.message
        except (tarfile.TarError, ValueError, KeyError, OSError) as e:
            info["error"] = f"cannot read the file: {e}"
        return info

    # ------------------------------------------------------------------ install (the host's updater does it)
    def _read_json(self, name: str) -> dict | None:
        try:
            return json.loads((self.dir / name).read_text()) if self.dir and str(self.dir) and (self.dir / name).is_file() else None
        except (OSError, ValueError):
            return None

    async def install(self, body: dict, user: str) -> dict:
        body = body if isinstance(body, dict) else {}
        if not (self.updater == "compose" and self.dir and self.dir.is_dir()):
            raise ApiError(409, "NO_UPDATER", "one-click update needs the host's updater (deploy/updater.py install); "
                                              "on Kubernetes use helm upgrade, on Windows run the new bundle's install.ps1")
        req = self._read_json("request.json")
        res = self._read_json("result.json")
        if req and (not res or res.get("request_id") != req.get("request_id")):
            raise ApiError(409, "UPDATE_RUNNING", f"an update to {req.get('version')} is already waiting for the updater")
        version, file = str(body.get("version") or ""), body.get("file")
        if file:
            info = await asyncio.to_thread(self.inspect_file, self.dir / "incoming" / pathlib.Path(str(file)).name)
            if not info["ok"]:
                raise ApiError(400, "UPDATE_INVALID", info.get("error") or "the file is not valid")
            version = info["version"]
            signed = None
        else:
            if self.source == "offline":
                raise ApiError(409, "OFFLINE_ONLY", "this server takes updates from offline files only (OPCARE_UPDATE_SOURCE=offline in deploy/.env): "
                                                    f"ask Opcare for opcare-update-{version}.tar and put it in deploy/updates/incoming")
            e = next((x for x in self.available() if x["version"] == version), None)
            if not e:
                raise ApiError(404, "NOT_FOUND", f"{version} is not an update available to this installation")
            signed = await self._signed_entry(version)
        if not newer(version, self.current):
            raise ApiError(409, "NOT_NEWER", f"{version} is not newer than {self.current}: going back to an older release is refused")
        rid = uuid.uuid4().hex[:12]
        doc = {"request_id": rid, "version": version, "from": self.current, "file": pathlib.Path(str(file)).name if file else None,
               "signed_feed": signed, "requested_by": user, "requested_at": _iso(self.clock())}
        tmp = self.dir / "request.json.tmp"
        tmp.write_text(json.dumps(doc, indent=1))
        tmp.replace(self.dir / "request.json")
        self.state["history"] = (self.state["history"] + [{"request_id": rid, "version": version, "from": self.current, "by": user,
                                                           "at": self.clock(), "status": "requested"}])[-50:]
        await self._save_state()
        await self.store.run(self.store.audit, user, "updates.install", version, f"from {self.current}" + (f" (offline {doc['file']})" if file else ""))
        return await self.status()

    async def _signed_entry(self, version: str) -> dict | None:
        """The signed feed the entry came from, for the updater to check itself (it trusts no word of the platform)."""
        url = self.feed_url()
        if not url:
            return None
        try:
            doc = await asyncio.to_thread(self._get, url)
            feed, _ = verify_signed(doc, "feed")
            if any(e.get("version") == version for e in feed.get("versions") or []):
                return doc
        except Exception:                                   # noqa: BLE001 – the updater refuses without it
            return None
        return None

    async def read_result(self) -> None:
        """The updater's result: recorded once in the history and the audit."""
        res = self._read_json("result.json")
        if not res:
            return
        for h in self.state["history"]:
            if h.get("request_id") == res.get("request_id") and h.get("status") == "requested":
                h.update(status=res.get("status"), finished=res.get("finished"), detail=str(res.get("detail") or "")[:300])
                await self.store.run(self.store.audit, "updater", f"updates.{res.get('status')}", res.get("version") or "", h["detail"])
                await self._save_state()

    # ------------------------------------------------------------------ loop
    def start(self) -> None:
        self._task = asyncio.get_running_loop().create_task(self._loop())

    async def stop(self) -> None:
        if self._task:
            self._task.cancel()
            await asyncio.gather(self._task, return_exceptions=True)

    async def _loop(self) -> None:
        n = 0
        while True:
            await asyncio.sleep(60)
            n += 1
            try:
                await self.read_result()
                if self.settings["auto_check"] and n % 360 == 1 and self.feed_url():          # every 6 hours, and soon after start
                    await self.check()
            except Exception:                              # noqa: BLE001 – try again later
                log.exception("updates: round failed")
