"""Licences (roadmap step 7.2): per site, with a tag tier, plus add-ons.

A licence is a JSON document Opcare signs with Ed25519 (tools/licensing/opcare_licence.py):

    {"licence": {"format": 1, "licence_id": "OPC-2027-0042", "customer": "Zq Developments",
                 "issued": "2027-01-10", "valid_from": "2027-01-10", "valid_until": "2027-12-31",
                 "installation_id": "<optional: binds the licence to one installation>",
                 "deployment": "on-premise",                     # informational: edge, on-premise, cloud, windows
                 "sites": [{"site": "gc", "tier": "5k"}, {"site": "*", "count": 2, "tier": "1k"}],
                 "add_ons": ["analytics", "predictive", "assistant", "sso", "multisite", "residents"],
                 "resident_villas": 300,                          # villas with resident accounts (the residents' app, 9.2)
                 "grace_days": 30,
                 "renewal": {"url": "https://licences.opcareservices.com/api/licence/renew", "every_days": 7}},
     "key_id": "opcare-1", "signature": "<base64 Ed25519 signature of the canonical JSON of licence>"}

A site entry names a site, or "*" with a count: any that many further sites. The tier is the most tags a site may
have (tags of its sources; calculated tags are free): 1k, 5k, 20k, 100k or unlimited.

It works offline: the signature is checked against the public keys in licence_keys.py. Where the site has internet
and the licence names a renewal address, the platform also asks Opcare's licence server for a newer licence every
few days (the renewal is signed the same way, so a forged answer is refused) and reports its usage.

What happens when the installation goes beyond its licence (more sites, more tags than a tier, expired, another
installation, the evaluation over):
    warning    nothing wrong yet: the licence ends within 30 days, or a site passed 90 % of its tier
    grace      something is beyond the licence: banners, audit, but everything works, for grace_days (30)
    restricted after the grace: no new sources, no source changes that add points or enable one; unlicensed add-ons
               stop. Data collection, viewing, alarms, notifications and control never stop.
Add-ons not in the licence are off from the start (evaluation: all on).

No licence installed: a 60-day evaluation from the first start, 2 sites of 5k tags, all add-ons; then the grace.
"""
from __future__ import annotations

import asyncio
import base64
import json
import logging
import os
import time
import urllib.error
import urllib.request
import uuid
from datetime import date, datetime, timezone

from .licence_keys import DEV_MAX_DAYS, TRUSTED
from .services import ApiError
from .security import web_url

log = logging.getLogger("daq.licence")

TIERS = {"1k": 1_000, "5k": 5_000, "20k": 20_000, "100k": 100_000, "unlimited": None}
ADD_ONS = {"analytics": "Anomaly detection and forecasting", "predictive": "Predictive maintenance", "assistant": "Operations assistant",
           "sso": "Single sign-on", "multisite": "Customers (multi-site)", "residents": "Residents' app"}
EVALUATION = {"licence_id": "EVALUATION", "customer": "Evaluation", "sites": [{"site": "*", "count": 2, "tier": "5k"}],
              "add_ons": list(ADD_ONS), "grace_days": 30}
EVALUATION_DAYS = 60
WARN_DAYS = 30
WARN_SHARE = 0.9
DAY_MS = 86_400_000


def canonical(doc: dict) -> bytes:
    return json.dumps(doc, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode()


def _day(s: str) -> date:
    return date.fromisoformat(str(s)[:10])


def verify(file: dict) -> tuple[dict, str]:
    """The licence in a signed file and the kind of key that signed it, or ApiError 400."""
    from cryptography.exceptions import InvalidSignature
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey
    if not isinstance(file, dict) or not isinstance(file.get("licence"), dict):
        raise ApiError(400, "LICENCE_INVALID", "not an Opcare licence file")
    key = TRUSTED.get(str(file.get("key_id")))
    if not key:
        raise ApiError(400, "LICENCE_INVALID", f"signed with an unknown key ({file.get('key_id')})")
    try:
        Ed25519PublicKey.from_public_bytes(base64.b64decode(key[0])).verify(base64.b64decode(str(file.get("signature") or "")), canonical(file["licence"]))
    except (InvalidSignature, ValueError):
        raise ApiError(400, "LICENCE_INVALID", "the signature does not match: the file was changed or not made by Opcare") from None
    lic = file["licence"]
    for k in ("licence_id", "customer", "issued", "valid_from", "valid_until", "sites"):
        if not lic.get(k):
            raise ApiError(400, "LICENCE_INVALID", f"the licence has no {k}")
    try:
        start, end = _day(lic["valid_from"]), _day(lic["valid_until"])
    except ValueError:
        raise ApiError(400, "LICENCE_INVALID", "dates must be YYYY-MM-DD") from None
    for s in lic["sites"]:
        if s.get("tier") not in TIERS or not s.get("site"):
            raise ApiError(400, "LICENCE_INVALID", f"site entry {s}: site and tier ({', '.join(TIERS)})")
    if key[1] == "development" and (end - start).days > DEV_MAX_DAYS:
        raise ApiError(400, "LICENCE_INVALID", f"a development licence runs at most {DEV_MAX_DAYS} days")
    return lic, key[1]


def sign(lic: dict, private_key_pem: bytes, key_id: str) -> dict:
    """Opcare's side (tools/licensing/opcare_licence.py and the licence server)."""
    from cryptography.hazmat.primitives import serialization
    key = serialization.load_pem_private_key(private_key_pem, password=None)
    return {"licence": lic, "key_id": key_id, "signature": base64.b64encode(key.sign(canonical(lic))).decode()}


class Licensing:
    def __init__(self, store, platform, clock=None):
        self.store, self.p = store, platform
        self.clock = clock or (lambda: int(time.time() * 1000))   # wall time: never the store's simulated clock
        self.file: dict | None = None
        self.lic: dict | None = None
        self.kind = None
        self.installation_id = None
        self.first_start = None
        self.problems_seen: dict[str, int] = {}
        self.renewal: dict = {}
        self._usage: tuple[float, dict] | None = None
        self._status: dict | None = None
        self._task = None
        self.http_post = self._post                               # tests replace it

    async def load(self) -> None:
        st = self.store
        # settings are JSON objects: PostgreSQL's jsonb returns a bare string or number already decoded
        inst = await st.run(st.get_setting, "licence.installation") or {}
        self.installation_id, self.first_start = inst.get("id"), inst.get("first_start_ms")
        if not self.installation_id or not self.first_start:
            self.installation_id = self.installation_id or str(uuid.uuid4())
            self.first_start = self.first_start or self.clock()
            await st.run(st.set_setting, "licence.installation", {"id": self.installation_id, "first_start_ms": self.first_start}, "platform")
        self.problems_seen = await st.run(st.get_setting, "licence.problems") or {}
        self.renewal = await st.run(st.get_setting, "licence.renewal") or {}
        f = await st.run(st.get_setting, "licence.file")
        path = os.environ.get("OPCARE_LICENCE_FILE")       # a file handed to the installation (Helm, Windows installer)
        if path and os.path.isfile(path):
            try:
                given = json.loads(open(path, encoding="utf-8").read())
                if not f or given.get("signature") != f.get("signature"):
                    lic, _ = verify(given)
                    if not f or lic["issued"] >= (f.get("licence") or {}).get("issued", ""):
                        await st.run(st.set_setting, "licence.file", given, "installer")
                        await st.run(st.audit, "installer", "licence.install", lic["licence_id"], f"file {path}")
                        f = given
            except (ApiError, ValueError, OSError) as e:
                log.error("licence file %s not installed: %s", path, getattr(e, "message", e))
        if f:
            try:
                self.lic, self.kind = verify(f)
                self.file = f
            except ApiError as e:
                log.error("the installed licence is not valid (%s): running as unlicensed", e.message)

    def start(self) -> None:
        self._task = asyncio.create_task(self._loop())

    async def stop(self) -> None:
        if self._task:
            self._task.cancel()
            await asyncio.gather(self._task, return_exceptions=True)

    async def _loop(self) -> None:
        await asyncio.sleep(20)
        while True:
            try:
                await self.status(fresh=True)
                every = ((self.lic or {}).get("renewal") or {}).get("every_days") or 7
                if (self.lic or {}).get("renewal", {}).get("url") and self.clock() - (self.renewal.get("last_check") or 0) > every * DAY_MS:
                    await self.renew("schedule")
            except Exception as exc:                               # noqa: BLE001 - keep running
                log.warning("licence check failed: %s", exc)
            await asyncio.sleep(3600)

    # ---------------------------------------------------------------- usage
    def _count(self) -> dict:
        st = self.store
        tags = dict(st._q("""SELECT t.site_id, COUNT(*) FROM tags t JOIN sources s ON s.source_id = t.source_id
                             WHERE t.source_id <> 'calc' GROUP BY t.site_id"""))
        sites = sorted({s["site"] for s in st.list_sources() if s.get("enabled", True) and s.get("site")})
        tenants = st.list_tenants()
        used = {"analytics": bool(getattr(self.p.analytics, "settings", {}).get("enabled")),
                "predictive": bool(self.p.predictive and self.p.predictive.settings.get("enabled")),
                "assistant": self._assistant_on(),
                "sso": any(t.get("sso") for t in tenants), "multisite": bool(tenants),
                "residents": bool(st.list_records("resident", None, 1))}
        return {"sites": sites, "tags": {s: tags.get(s, 0) for s in sorted(set(sites) | set(tags))}, "add_ons_used": used}

    def _assistant_on(self) -> bool:
        try:
            return bool(self.p.assistant.settings.get("enabled") and (self.p.assistant.model_override or self.p.assistant.model()))
        except Exception:                                        # noqa: BLE001 - not configured
            return False

    async def usage(self, fresh: bool = False) -> dict:
        if fresh or not self._usage or time.monotonic() - self._usage[0] > 60:
            self._usage = (time.monotonic(), await self.store.run(self._count))
        return self._usage[1]

    # ---------------------------------------------------------------- the licence in force
    def current(self) -> tuple[dict, bool]:
        """(the licence terms in force, is it the evaluation)."""
        if self.lic:
            return self.lic, False
        end = datetime.fromtimestamp((self.first_start + EVALUATION_DAYS * DAY_MS) / 1000, timezone.utc).date().isoformat()
        start = datetime.fromtimestamp(self.first_start / 1000, timezone.utc).date().isoformat()
        return {**EVALUATION, "valid_from": start, "valid_until": end, "issued": start}, True

    @staticmethod
    def allocate(lic: dict, usage: dict) -> tuple[list[dict], list[str]]:
        """Each site in use with its tier (named entries first, then the "*" entries, largest site to largest tier)."""
        named = {s["site"]: s["tier"] for s in lic["sites"] if s["site"] != "*"}
        pool = sorted([s["tier"] for s in lic["sites"] if s["site"] == "*" for _ in range(int(s.get("count") or 1))],
                      key=lambda t: TIERS[t] if TIERS[t] is not None else 10 ** 12, reverse=True)
        rows, unlicensed = [], []
        for site in sorted(usage["sites"], key=lambda s: (s not in named, -usage["tags"].get(s, 0))):
            tags = usage["tags"].get(site, 0)
            tier = named.get(site) or (pool.pop(0) if pool else None)
            if tier is None:
                unlicensed.append(site)
            limit = TIERS.get(tier) if tier else 0
            rows.append({"site": site, "tags": tags, "tier": tier, "limit": limit,
                         "share": None if limit is None else round(tags / limit, 3) if limit else None})
        return rows, unlicensed

    async def status(self, fresh: bool = False) -> dict:
        lic, evaluation = self.current()
        now = self.clock()
        today = datetime.fromtimestamp(now / 1000, timezone.utc).date()
        usage = await self.usage(fresh)
        rows, unlicensed = self.allocate(lic, usage)
        problems: dict[str, str] = {}
        end = _day(lic["valid_until"])
        if today > end:
            problems["expired"] = ("The evaluation ended" if evaluation else "The licence expired") + f" on {end.isoformat()}"
        if today < _day(lic["valid_from"]):
            problems["not_yet"] = f"The licence starts on {lic['valid_from']}"
        if lic.get("installation_id") and lic["installation_id"] != self.installation_id:
            problems["installation"] = "The licence is for another installation"
        for s in unlicensed:
            problems[f"site:{s}"] = f"Site {s} is not in the licence"
        for r in rows:
            if r["tier"] and r["limit"] is not None and r["tags"] > r["limit"]:
                problems[f"tags:{r['site']}"] = f"Site {r['site']} has {r['tags']:,} tags; its tier allows {r['limit']:,}"
        changed = False
        for k in problems:
            if k not in self.problems_seen:
                self.problems_seen[k] = now
                changed = True
        for k in [k for k in self.problems_seen if k not in problems]:
            self.problems_seen.pop(k)
            changed = True
        if changed:
            await self.store.run(self.store.set_setting, "licence.problems", self.problems_seen, "platform")
        grace = int(lic.get("grace_days") or 30)
        plist = [{"key": k, "text": t, "since": self.problems_seen[k], "grace_until": self.problems_seen[k] + grace * DAY_MS,
                  "days_left": max(0, -(-(self.problems_seen[k] + grace * DAY_MS - now) // DAY_MS))} for k, t in problems.items()]
        days_to_end = (end - today).days
        notes = []
        if not problems and days_to_end <= WARN_DAYS:
            notes.append(("The evaluation ends" if evaluation else "The licence ends") + f" in {days_to_end} days ({end.isoformat()})")
        for r in rows:
            if r["share"] is not None and WARN_SHARE <= r["share"] <= 1:
                notes.append(f"Site {r['site']} uses {r['share']:.0%} of its tier ({r['tags']:,} of {r['limit']:,} tags)")
        if any(p["grace_until"] <= now for p in plist):
            state = "restricted"
        elif plist:
            state = "grace"
        elif notes:
            state = "warning"
        else:
            state = "ok"
        prev = (self._status or {}).get("state")
        if prev and prev != state:
            await self.store.run(self.store.audit, "platform", "licence.state", lic["licence_id"], f"{prev} -> {state}")
        add_ons = {a: {"name": n, "licensed": a in (lic.get("add_ons") or []), "used": usage["add_ons_used"].get(a, False)} for a, n in ADD_ONS.items()}
        self._status = {
            "state": state, "evaluation": evaluation, "development": self.kind == "development",
            "licence": {k: lic.get(k) for k in ("licence_id", "customer", "issued", "valid_from", "valid_until", "deployment", "installation_id", "grace_days")},
            "licensed_sites": lic["sites"], "sites": rows, "add_ons": add_ons, "problems": plist, "notes": notes,
            "days_to_end": days_to_end, "installation_id": self.installation_id,
            "renewal": {"url": (lic.get("renewal") or {}).get("url"), **self.renewal}, "banner": self._banner(state, plist, notes, evaluation)}
        return self._status

    def _banner(self, state, plist, notes, evaluation):
        if state == "restricted":
            return "Licence: " + plist[0]["text"] + ". New sources and unlicensed add-ons are locked; data collection goes on. Install a licence under Admin → Licence."
        if state == "grace":
            p = min(plist, key=lambda x: x["days_left"])
            return f"Licence: {p['text']}. Everything works for {p['days_left']} more days; then new sources lock (data collection goes on)."
        if state == "warning":
            return "Licence: " + notes[0] + "."
        if evaluation:
            return "Evaluation licence."
        return None

    def state(self) -> str:
        return (self._status or {}).get("state") or "ok"

    def allows(self, add_on: str) -> bool:
        """Add-ons in the licence work, even restricted; the others are off (evaluation: all are in)."""
        return add_on in (self.current()[0].get("add_ons") or [])

    def resident_villas(self) -> int | None:
        """How many villas may have resident accounts (the residents' app is priced per villa per year, step 9.2);
        None: no limit (the evaluation, or a licence that names none)."""
        lic, evaluation = self.current()
        n = lic.get("resident_villas")
        return None if evaluation or n is None else int(n)

    def require(self, add_on: str) -> None:
        if not self.allows(add_on):
            raise ApiError(403, "LICENCE_ADD_ON", f"{ADD_ONS[add_on]} is not in this installation's licence: ask Opcare to add it")

    def check_source_change(self, doc: dict, create: bool, previous: dict | None) -> None:
        """Restricted: no new sources, no changes that add points or enable a source (disabling, deleting and other changes go on)."""
        if self.state() != "restricted":
            return
        if create:
            raise ApiError(403, "LICENCE_RESTRICTED", "the licence is exceeded beyond its grace: new sources are locked (data collection goes on)")
        prev_points, new_points = len((previous or {}).get("points") or []), len(doc.get("points") or [])
        if new_points > prev_points or (doc.get("enabled", True) and not (previous or {}).get("enabled", True)):
            raise ApiError(403, "LICENCE_RESTRICTED", "the licence is exceeded beyond its grace: adding points or enabling sources is locked")

    # ---------------------------------------------------------------- installing and renewing
    async def install(self, file: dict, user: str, how: str = "upload") -> dict:
        lic, kind = verify(file)
        if lic.get("installation_id") and lic["installation_id"] != self.installation_id:
            raise ApiError(400, "LICENCE_INVALID", f"this licence is for installation {lic['installation_id']}; this one is {self.installation_id}")
        if self.lic and how == "renewal" and (lic["licence_id"] != self.lic["licence_id"] or lic["issued"] < self.lic["issued"]):
            raise ApiError(400, "LICENCE_INVALID", "the renewal is not a newer issue of this licence")
        await self.store.run(self.store.set_setting, "licence.file", file, user)
        self.file, self.lic, self.kind = file, lic, kind
        await self.store.run(self.store.audit, user, "licence.install", lic["licence_id"],
                             f"{how}: {lic['customer']}, until {lic['valid_until']}, sites {json.dumps(lic['sites'])}, add-ons {lic.get('add_ons')}")
        return await self.status(fresh=True)

    async def _post(self, url: str, body: dict) -> dict:
        def go():
            req = urllib.request.Request(web_url(url), data=json.dumps(body).encode(), headers={"Content-Type": "application/json"}, method="POST")
            try:
                with urllib.request.urlopen(req, timeout=20) as r:
                    return json.loads(r.read())
            except urllib.error.HTTPError as e:                      # the server's own reason, for the admin
                try:
                    msg = json.loads(e.read())["error"]["message"]
                except (ValueError, KeyError, TypeError):
                    msg = f"HTTP {e.code}"
                raise ApiError(502, "RENEWAL_REFUSED", f"the licence server refused: {msg}") from None
        return await asyncio.to_thread(go)

    async def renew(self, trigger: str = "manual", user: str = "platform") -> dict:
        """Ask Opcare's licence server for a newer issue of this licence, and report usage."""
        url = ((self.lic or {}).get("renewal") or {}).get("url")
        if not url or not self.file:
            raise ApiError(400, "NO_RENEWAL", "this licence has no online renewal: install a new licence file")
        now = self.clock()
        usage = await self.usage(True)
        self.renewal["last_check"] = now
        try:
            ans = await self.http_post(url, {"licence_id": self.lic["licence_id"], "signature": self.file["signature"],
                                             "installation_id": self.installation_id, "usage": usage})
            if ans.get("licence") and ans["licence"].get("signature") != self.file["signature"]:
                await self.install(ans["licence"], user, "renewal")
                self.renewal.update(last_ok=now, error=None, last_result="a newer licence was installed")
            else:
                self.renewal.update(last_ok=now, error=None, last_result="the licence is up to date")
        except ApiError as e:
            self.renewal.update(error=e.message)
        except (urllib.error.URLError, OSError, ValueError, TimeoutError) as e:
            self.renewal.update(error=f"the licence server could not be reached: {e}")
        await self.store.run(self.store.set_setting, "licence.renewal", self.renewal, user)
        if trigger == "manual" and self.renewal.get("error"):
            raise ApiError(502, "RENEWAL_FAILED", self.renewal["error"])
        return await self.status(fresh=True)
