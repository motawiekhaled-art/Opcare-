"""Portfolio and multi-site (roadmap step 9.1): one view over many compounds, for developers, facility-management
companies and Opcare itself.

Two kinds of site in one view:
    local    sites this platform runs itself (a site asset, usually made by an industry pack): their figures are
             computed here
    remote   compounds on their own on-premise servers. Each one links out to the portfolio server, the way remote
             support links to Opcare's desk (outbound HTTPS, signed with the compound's key, nothing connects in):
             every few minutes it sends its sites' figures and its high and critical alarms

The figures of a site (the last 30 days unless said otherwise):
    uptime_pct              the server's uptime (pilot monitor: sources connected and data arriving)
    alarm_response_pct      high and critical alarms acknowledged within 30 minutes
    active_alarms           high and critical alarms active now
    work_orders_open        open work orders on the site's equipment;  work_orders_done: closed in the 30 days
    energy_per_unit         the site's energy indicator for the last complete month (kWh per villa, per m², per bed)
    sources_down            of sources_total
    leaks_found, water_saved_m3   villa leaks the leak model found and water saved (only on a server with one site)
    villas                  villas in the site's asset tree
    gate8                   the site's Gate 8 status
Benchmarks: for each figure, the best and the worst site (higher is better for uptime and alarm response; lower for the
rest), and each site's place.

Who sees what: Opcare staff see every site; a customer's people see their tenant's local sites and the remote members
given to their tenant (a member may be given to several tenants: the FM company and its client).

The monthly portfolio report (PDF, English and Arabic): every site's month (from daily snapshots kept here), the
benchmarks, the alarm counts. Sent on the 2nd of the month to the people named, through the notification outbox.

Rollout: a new compound set up from the industry pack with an existing compound's answers (its size and parts), changed
where it differs. On another server: the existing compound's rollout template (JSON) applied there.
"""
from __future__ import annotations

import asyncio
import hashlib
import hmac
import io
import json
import logging
import re
import secrets
import time
import urllib.request
import uuid
import weakref
from datetime import date, datetime, timedelta, timezone

from .services import ApiError
from .vault import Vault, VaultError

log = logging.getLogger("daq_platform.portfolio")
DAY = 86_400_000
HOUR = 3_600_000
SKEW_MS = 5 * 60_000
MAX_REPORT = 512 * 1024
MAX_LINKS = 3
STALE_MS = 15 * 60_000
ID_RE = re.compile(r"^[a-z0-9][a-z0-9-]{1,39}$")
KPIS = {  # key: (label, label_ar, unit, higher is better)
    "uptime_pct": ("Uptime", "التشغيل", "%", True),
    "alarm_response_pct": ("Alarms acknowledged within 30 min", "الإنذارات المُقرّة خلال 30 دقيقة", "%", True),
    "active_alarms": ("High and critical alarms active", "الإنذارات العالية والحرجة النشطة", "", False),
    "work_orders_open": ("Work orders open", "أوامر العمل المفتوحة", "", False),
    "energy_per_unit": ("Energy per unit", "الطاقة لكل وحدة", "", False),
    "sources_down": ("Sources down", "مصادر متوقفة", "", False),
}


def _sign(key: str, body: bytes, ts: int) -> str:
    return hmac.new(key.encode(), f"{ts}\nportfolio\n".encode() + body, hashlib.sha256).hexdigest()


def _num(v):
    return v if isinstance(v, (int, float)) and not isinstance(v, bool) else None


class Portfolio:
    def __init__(self, store, platform, clock=lambda: int(time.time() * 1000)):
        self.store, self.p, self.clock = store, platform, clock
        self.settings = {"links": [], "interval_s": 300, "reports": []}
        self.vault = Vault()
        self._task = None
        self._locks = weakref.WeakValueDictionary()
        self._last_ts = 0

    # ================================================================== settings
    async def load(self) -> None:
        s = await self.store.run(self.store.get_setting, "portfolio")
        if isinstance(s, dict):
            self.settings.update({k: v for k, v in s.items() if k in self.settings})
        changed = False
        for ln in self.settings["links"]:                     # a key written in plain (no data key then) sealed now
            if ln.get("key") and not Vault.sealed(ln["key"]) and not self.vault.plain:
                ln["key"] = self.vault.seal(ln["key"], f"portfolio.link:{ln['link_id']}")
                changed = True
        if changed:
            await self.store.run(self.store.set_setting, "portfolio", self.settings, "platform")

    async def _save(self, user: str) -> None:
        await self.store.run(self.store.set_setting, "portfolio", self.settings, user)

    def _lock(self, key: str) -> asyncio.Lock:
        lock = self._locks.get(key)
        if lock is None:
            lock = self._locks[key] = asyncio.Lock()
        return lock

    # ================================================================== a site's figures (computed here)
    async def local_sites(self) -> list[dict]:
        return [{"site": a["asset_id"], "name": a["name"], "name_ar": a.get("name_ar"), "type": (a.get("attrs") or {}).get("Building type")}
                for a in await self.store.run(self.store.list_assets) if a.get("kind") == "site"]

    async def site_kpis(self, site: str) -> dict:
        now = self.clock()
        f = now - 30 * DAY
        kit = self.p.sitekit
        mine, _ = await kit._site_assets(site)
        ids = {a["asset_id"] for a in mine}
        out: dict = {"villas": sum(1 for a in mine if a.get("template") == "villa")}
        try:
            w = await self.p.pilot.window(f, now)
            out["uptime_pct"] = w.get("uptime")
        except Exception:                                     # noqa: BLE001 – a figure missing never stops the view
            out["uptime_pct"] = None
        acted = await kit._alarms_acted(ids, f, now)
        out["alarm_response_pct"] = acted.get("share")
        out["alarms_high_30d"] = acted.get("total")
        out["active_alarms"] = len(self.site_alarms(site, ids))
        wos_open = await self.store.run(self.store.work_orders, None, None, None, None, 5000)
        out["work_orders_open"] = sum(1 for o in wos_open if o.get("asset_id") in ids and o.get("state") not in ("done", "cancelled"))
        done = await self.store.run(self.store.work_orders, "done", f, now, None, 5000)
        out["work_orders_done"] = sum(1 for o in done if o.get("asset_id") in ids and o.get("closed_ms") and f <= o["closed_ms"] < now)
        srcs = [s for s in await self.store.run(self.store.list_sources) if s.get("site") == site]
        out["sources_total"] = len(srcs)
        out["sources_down"] = sum(1 for s in srcs if s.get("enabled") and s.get("state") not in ("running", "connected"))
        out["energy_per_unit"], out["energy_unit"] = await self._energy(site)
        out["leaks_found"] = out["water_saved_m3"] = None
        if len(await self.local_sites()) == 1:
            try:
                wm = await self.p.benefit.water_month(f, now)
                out["leaks_found"], out["water_saved_m3"] = wm["leaks_found"], wm["saved_m3"]
            except Exception:                                 # noqa: BLE001
                pass
        try:
            out["gate8"] = (await kit.gate8(site)).get("status")
        except Exception:                                     # noqa: BLE001
            out["gate8"] = None
        return out

    async def _energy(self, site: str):
        perf = getattr(self.p, "performance", None)
        ids = [e for e in (perf.enpis if perf else {}) if e.startswith(f"{site}-")]
        if not ids:
            return None, None
        today = date.today()
        first = today.replace(day=1)
        prev_end = first - timedelta(days=1)
        try:
            r = await perf.enpi_values(prev_end.replace(day=1), prev_end, "month", ids[:1])
        except Exception:                                     # noqa: BLE001
            return None, None
        e = (r.get("enpis") or [{}])[0]
        return _num(e.get("value")), e.get("unit")

    async def alarms_of(self, site: str) -> list[dict]:
        mine, _ = await self.p.sitekit._site_assets(site)
        return self.site_alarms(site, {a["asset_id"] for a in mine})

    def site_alarms(self, site: str, ids: set[str] | None = None) -> list[dict]:
        """High and critical alarms active now on the site, most serious first."""
        eng = self.p.alarms
        tree = self.p.tenancy.tree
        out = []
        for a in eng.alarms.values():
            if not a.get("active") or a.get("priority") not in ("critical", "high") or a.get("shelved_until"):
                continue
            aid = a.get("asset_id")
            mine = (aid in ids) if ids is not None and aid else (tree.root_of(aid) == site if aid else str(a.get("tag_id") or "").split(".")[0] == site)
            if not mine:
                continue
            v = eng.view(a)
            out.append({k: v.get(k) for k in ("alarm_id", "priority", "name", "name_ar", "message", "message_ar", "asset_id", "asset_name",
                                              "asset_name_ar", "activated", "acked")})
        return sorted(out, key=lambda x: ({"critical": 0, "high": 1}[x["priority"]], x.get("activated") or ""))[:50]

    async def snapshot(self) -> dict:
        """What a compound sends to its portfolio servers: each of its sites, their figures and alarms."""
        from . import __version__
        sites = []
        for s in await self.local_sites():
            sites.append({**s, "kpis": await self.site_kpis(s["site"]), "alarms": await self.alarms_of(s["site"])})
        pub = getattr(getattr(self.p, "notify", None), "public_url", None)
        return {"at": self.clock(), "version": __version__, "url": pub, "sites": sites}

    # ================================================================== the compound's links out
    def link_view(self, ln: dict) -> dict:
        return {k: v for k, v in ln.items() if k != "key"} | {"key_set": bool(ln.get("key"))}

    async def save_link(self, body: dict, user: str) -> dict:
        body = body if isinstance(body, dict) else {}
        lid = str(body.get("link_id") or "") or uuid.uuid4().hex[:8]
        links = self.settings["links"]
        cur = next((x for x in links if x["link_id"] == lid), None)
        if cur is None and len(links) >= MAX_LINKS:
            raise ApiError(409, "TOO_MANY", f"at most {MAX_LINKS} portfolio links")
        url = str(body.get("url", (cur or {}).get("url", "")) or "").strip().rstrip("/")
        if not (re.fullmatch(r"https://[\w.-]+(:\d+)?(/[\w./%-]*)?", url) or re.fullmatch(r"http://(127\.0\.0\.1|localhost)(:\d+)?(/[\w./%-]*)?", url)):
            raise ApiError(400, "BAD_REQUEST", "url: the portfolio server's https address")
        key_id = str(body.get("key_id", (cur or {}).get("key_id", "")) or "").strip()
        if not key_id:
            raise ApiError(400, "BAD_REQUEST", "key_id: the member id the portfolio server gave")
        ln = {**(cur or {}), "link_id": lid, "url": url, "key_id": key_id, "name": str(body.get("name", (cur or {}).get("name", "")) or url)[:80],
              "enabled": bool(body.get("enabled", (cur or {}).get("enabled", True)))}
        if body.get("key"):
            ln["key"] = self.vault.seal(str(body["key"]).strip()[:200], f"portfolio.link:{lid}")
        if not ln.get("key"):
            raise ApiError(400, "BAD_REQUEST", "key: the key the portfolio server gave")
        self.settings["links"] = [x for x in links if x["link_id"] != lid] + [ln]
        await self._save(user)
        await self.store.run(self.store.audit, user, "portfolio.link", lid, f"{url} as {key_id}")
        return self.link_view(ln)

    async def delete_link(self, lid: str, user: str) -> None:
        if not any(x["link_id"] == lid for x in self.settings["links"]):
            raise ApiError(404, "NOT_FOUND", f"no link {lid}")
        self.settings["links"] = [x for x in self.settings["links"] if x["link_id"] != lid]
        await self._save(user)
        await self.store.run(self.store.audit, user, "portfolio.link-delete", lid, "")

    def _post(self, url: str, key_id: str, key: str, body: bytes) -> dict:
        from .support import _TS_LOCK
        with _TS_LOCK:                                         # strictly increasing signed times
            ts = self._last_ts = max(int(time.time() * 1000), self._last_ts + 1)
        req = urllib.request.Request(url + "/api/portfolio/report", data=body, method="POST", headers={
            "Content-Type": "application/json", "X-Opcare-Member": key_id, "X-Opcare-Time": str(ts),
            "X-Opcare-Signature": _sign(key, body, ts), "User-Agent": "opcare-platform-portfolio"})
        with urllib.request.urlopen(req, timeout=20) as r:    # nosec B310 – https (or localhost), the admin's setting
            return json.loads(r.read() or b"{}")

    async def send(self, lid: str | None = None) -> list[dict]:
        links = [x for x in self.settings["links"] if (x["link_id"] == lid if lid else x.get("enabled"))]
        if lid and not links:
            raise ApiError(404, "NOT_FOUND", f"no link {lid}")
        if not links:
            return []
        body = json.dumps(await self.snapshot(), default=str).encode()
        out = []
        for ln in links:
            try:
                key = self.vault.open(ln["key"], f"portfolio.link:{ln['link_id']}")
                async with self._lock("send:" + ln["link_id"]):
                    await asyncio.to_thread(self._post, ln["url"], ln["key_id"], key, body)
                ln.update(last_at=self.clock(), last_ok=True, last_error=None)
            except (VaultError, OSError, ValueError) as e:
                ln.update(last_at=self.clock(), last_ok=False, last_error=str(e)[:200])
            out.append(self.link_view(ln))
        await self._save("platform")
        return out

    # ================================================================== the portfolio server: members
    def _member_view(self, d: dict) -> dict:
        last = d.get("last") or {}
        return {"member_id": d["member_id"], "name": d["name"], "tenants": d.get("tenants") or [], "created": d.get("created"),
                "last_received": last.get("received"), "version": last.get("version"), "url": last.get("url"),
                "sites": [s.get("site") for s in last.get("sites") or []], "stale": not last or self.clock() - last.get("received", 0) > STALE_MS,
                "key_sealed": Vault.sealed(d.get("key"))}

    async def members(self) -> list[dict]:
        return sorted((await self.store.run(self.store.list_records, "portfolio_member", None, 2000)), key=lambda d: d["name"].lower())

    async def register(self, body: dict, user: str) -> dict:
        body = body if isinstance(body, dict) else {}
        name = str(body.get("name") or "").strip()[:120]
        if len(name) < 2:
            raise ApiError(400, "BAD_REQUEST", "name: the compound's name")
        tenants = self._tenants(body.get("tenants"))
        mid = "pm-" + uuid.uuid4().hex[:10]
        key = secrets.token_urlsafe(32)
        doc = {"member_id": mid, "name": name, "tenants": tenants, "key": self.vault.seal(key, f"portfolio_member:{mid}"), "created": self.clock(), "by": user}
        await self.store.run(self.store.save_record, "portfolio_member", mid, None, doc)
        await self.store.run(self.store.audit, user, "portfolio.member-add", mid, name)
        return {"member_id": mid, "key": key, "name": name,
                "note": "On the compound's server: Admin → Portfolio, add a link with this server's address, the member id and the key. The key is not shown again."}

    def _tenants(self, raw) -> list[str]:
        out = []
        for t in raw or []:
            t = str(t)
            if t not in self.p.tenancy.tenants:
                raise ApiError(400, "BAD_REQUEST", f"tenants: no tenant {t}")
            out.append(t)
        return sorted(set(out))

    async def update_member(self, mid: str, body: dict, user: str) -> dict:
        async with self._lock(mid):
            d = await self.store.run(self.store.get_record, "portfolio_member", mid)
            if not d:
                raise ApiError(404, "NOT_FOUND", f"no member {mid}")
            body = body if isinstance(body, dict) else {}
            if "name" in body:
                d["name"] = str(body["name"]).strip()[:120] or d["name"]
            if "tenants" in body:
                d["tenants"] = self._tenants(body["tenants"])
            await self.store.run(self.store.save_record, "portfolio_member", mid, None, d)
        await self.store.run(self.store.audit, user, "portfolio.member", mid, f"tenants {d['tenants']}")
        return self._member_view(d)

    async def delete_member(self, mid: str, user: str) -> None:
        if not await self.store.run(self.store.get_record, "portfolio_member", mid):
            raise ApiError(404, "NOT_FOUND", f"no member {mid}")
        await self.store.run(self.store.delete_record, "portfolio_member", mid)
        await self.store.run(self.store.audit, user, "portfolio.member-delete", mid, "")

    async def receive(self, mid: str | None, signature: str | None, body: bytes, ts: str | None) -> dict:
        """A compound's report: signed with its key and time (no replay), at most 512 KB."""
        if len(body) > MAX_REPORT:
            raise ApiError(413, "TOO_LARGE", "a portfolio report is at most 512 KB")
        try:
            t = int(ts or "")
        except ValueError:
            t = None
        d = await self.store.run(self.store.get_record, "portfolio_member", mid or "") if mid else None
        if not d or not signature or t is None:
            raise ApiError(401, "UNAUTHORIZED", "unknown member or bad signature")
        async with self._lock(mid):
            d = await self.store.run(self.store.get_record, "portfolio_member", mid)
            try:
                key = self.vault.open(d["key"], f"portfolio_member:{mid}")
            except VaultError as e:
                log.error("portfolio: %s", e)
                raise ApiError(401, "UNAUTHORIZED", "unknown member or bad signature") from e
            if not hmac.compare_digest(_sign(key, body, t), str(signature)):
                raise ApiError(401, "UNAUTHORIZED", "unknown member or bad signature")
            now = int(time.time() * 1000)
            if abs(now - t) > SKEW_MS or t <= int(d.get("last_ts") or 0):
                raise ApiError(401, "UNAUTHORIZED", "the report is too old or was already received (check the compound's clock)")
            try:
                msg = json.loads(body)
            except ValueError as e:
                raise ApiError(400, "BAD_REQUEST", "JSON") from e
            sites = []
            for s in (msg.get("sites") if isinstance(msg.get("sites"), list) else [])[:50]:
                if not isinstance(s, dict) or not s.get("site"):
                    continue
                sites.append({"site": str(s["site"])[:40], "name": str(s.get("name") or s["site"])[:120], "name_ar": str(s.get("name_ar") or "")[:120] or None,
                              "type": str(s.get("type") or "")[:60] or None,
                              "kpis": {k: v for k, v in (s.get("kpis") or {}).items() if isinstance(k, str) and (v is None or isinstance(v, (int, float, str)))},
                              "alarms": [{k: (str(a.get(k))[:200] if a.get(k) is not None else None) for k in
                                          ("alarm_id", "priority", "name", "name_ar", "message", "message_ar", "asset_name", "asset_name_ar", "activated")}
                                         | {"acked": bool(a.get("acked"))} for a in (s.get("alarms") or [])[:50] if isinstance(a, dict)]})
            url = str(msg.get("url") or "")[:200]
            d["last"] = {"received": self.clock(), "version": str(msg.get("version") or "")[:20], "url": url if url.startswith(("https://", "http://")) else None,
                         "sites": sites}
            d["last_ts"] = t
            await self.store.run(self.store.save_record, "portfolio_member", mid, None, d)
        for s in sites:
            await self._keep_day(f"{mid}:{s['site']}", s["name"], s["kpis"], len(s["alarms"]))
        return {"ok": True, "sites": len(sites)}

    # ================================================================== the view
    def _visible_member(self, scope, d: dict) -> bool:
        return scope.everything or getattr(scope, "tenant_id", None) in (d.get("tenants") or [])

    async def view(self, scope, lang: str = "en") -> dict:
        rows, queue = [], []
        for s in await self.local_sites():
            if not scope.everything and not scope.site_visible(s["site"]):
                continue
            k = await self.site_kpis(s["site"])
            rows.append({"key": s["site"], "site": s["site"], "name": s["name"], "name_ar": s.get("name_ar"), "type": s.get("type"),
                         "where": "local", "stale": False, "kpis": k})
            for a in await self.alarms_of(s["site"]):
                queue.append({**a, "site_key": s["site"], "site_name": s["name"], "site_name_ar": s.get("name_ar"), "where": "local", "open": "#alarms"})
        for d in await self.members():
            if not self._visible_member(scope, d):
                continue
            last = d.get("last") or {}
            stale = not last or self.clock() - last.get("received", 0) > STALE_MS
            for s in last.get("sites") or []:
                key = f"{d['member_id']}:{s['site']}"
                rows.append({"key": key, "site": s["site"], "name": s["name"], "name_ar": s.get("name_ar"), "type": s.get("type"), "where": "remote",
                             "member_id": d["member_id"], "member": d["name"], "url": last.get("url"), "received": last.get("received"),
                             "stale": stale, "kpis": s.get("kpis") or {}})
                for a in s.get("alarms") or []:
                    queue.append({**a, "site_key": key, "site_name": s["name"], "site_name_ar": s.get("name_ar"), "where": "remote", "stale": stale,
                                  "open": f"{last['url']}/#alarms" if last.get("url") else None})
            if not last:
                rows.append({"key": d["member_id"], "site": None, "name": d["name"], "where": "remote", "member_id": d["member_id"], "member": d["name"],
                             "stale": True, "never": True, "kpis": {}})
        queue.sort(key=lambda a: ({"critical": 0, "high": 1}.get(a.get("priority"), 2), str(a.get("activated") or "")))
        return {"at": self.clock(), "sites": rows, "benchmarks": benchmarks(rows), "alarms": queue[:300],
                "kpis": [{"key": k, "label": v[0], "label_ar": v[1], "unit": v[2], "higher_is_better": v[3]} for k, v in KPIS.items()]}

    # ================================================================== daily snapshots and the monthly report
    async def _keep_day(self, key: str, name: str, kpis: dict, alarms_now: int) -> None:
        day = datetime.fromtimestamp(self.clock() / 1000, timezone.utc).date().isoformat()
        rid = f"{key}|{day}"
        cur = await self.store.run(self.store.get_record, "portfolio_day", rid) or {"key": key, "day": day, "name": name, "samples": 0, "sums": {}, "last": {}}
        cur["name"], cur["samples"] = name, cur["samples"] + 1
        for k, v in kpis.items():
            if _num(v) is not None:
                cur["sums"][k] = cur["sums"].get(k, 0) + v
                cur["last"][k] = v
        cur["last"]["alarms_now"] = alarms_now
        await self.store.run(self.store.save_record, "portfolio_day", rid, key, cur)

    async def keep_local_days(self) -> None:
        for s in await self.local_sites():
            await self._keep_day(s["site"], s["name"], await self.site_kpis(s["site"]), len(await self.alarms_of(s["site"])))

    @staticmethod
    def month_bounds(month: str | None) -> tuple[str, date, date]:
        if month:
            if not re.fullmatch(r"\d{4}-\d{2}", month):
                raise ApiError(400, "BAD_REQUEST", "month: YYYY-MM")
            f = date.fromisoformat(month + "-01")
        else:
            f = (date.today().replace(day=1) - timedelta(days=1)).replace(day=1)
        t = (f.replace(day=28) + timedelta(days=4)).replace(day=1)
        return f.strftime("%Y-%m"), f, t

    async def month(self, scope, month: str | None = None) -> dict:
        label, f, t = self.month_bounds(month)
        now_view = await self.view(scope)
        keys = {r["key"]: r for r in now_view["sites"] if not r.get("never")}
        days = [d for d in await self.store.run(self.store.list_records, "portfolio_day", None, 100_000) if f.isoformat() <= d["day"] < t.isoformat()]
        per: dict[str, dict] = {}
        for d in days:
            if d["key"] not in keys:
                continue
            p = per.setdefault(d["key"], {"days": 0, "sums": {}, "n": {}, "last": {}, "last_day": ""})
            p["days"] += 1
            for k, v in d["sums"].items():
                p["sums"][k] = p["sums"].get(k, 0) + v / max(1, d["samples"])
                p["n"][k] = p["n"].get(k, 0) + 1
            if d["day"] >= p["last_day"]:
                p["last"], p["last_day"] = d["last"], d["day"]
        rows = []
        for key, r in keys.items():
            p = per.get(key)
            k = {kk: round(p["sums"][kk] / p["n"][kk], 2) for kk in p["sums"]} if p else {}
            if p:                                              # counts are the month's last figure, not an average
                for kk in ("work_orders_done", "alarms_high_30d", "leaks_found", "water_saved_m3", "energy_per_unit"):
                    if kk in p["last"]:
                        k[kk] = p["last"][kk]
            rows.append({**{x: r.get(x) for x in ("key", "site", "name", "name_ar", "where", "member")}, "days": p["days"] if p else 0, "kpis": k})
        return {"month": label, "from": f.isoformat(), "to": (t - timedelta(days=1)).isoformat(), "sites": rows, "benchmarks": benchmarks(rows),
                "kpis": now_view["kpis"]}

    async def pdf(self, scope, month: str | None = None, lang: str = "en", title: str | None = None) -> bytes:
        return await asyncio.to_thread(portfolio_pdf, await self.month(scope, month), lang, title)

    # ================================================================== monthly delivery
    async def save_reports(self, body, user: str) -> list[dict]:
        items = body.get("reports") if isinstance(body, dict) else None
        if not isinstance(items, list) or len(items) > 50:
            raise ApiError(400, "BAD_REQUEST", "reports: a list of at most 50")
        out = []
        people = getattr(getattr(self.p, "notify", None), "people", {}) or {}
        for x in items:
            if not isinstance(x, dict):
                continue
            rid = str(x.get("report_id") or uuid.uuid4().hex[:8])
            ten = x.get("tenant")
            if ten and ten not in self.p.tenancy.tenants:
                raise ApiError(400, "BAD_REQUEST", f"tenant: no tenant {ten}")
            pids = [str(p) for p in x.get("people") or []]
            unknown = [p for p in pids if p not in people]
            if unknown:
                raise ApiError(400, "BAD_REQUEST", f"people: unknown {', '.join(unknown)}")
            out.append({"report_id": rid, "name": str(x.get("name") or "Portfolio report")[:120], "tenant": ten or None, "people": pids,
                        "last_month": next((r.get("last_month") for r in self.settings["reports"] if r["report_id"] == rid), None)})
        self.settings["reports"] = out
        await self._save(user)
        await self.store.run(self.store.audit, user, "portfolio.reports", "", f"{len(out)} monthly reports")
        return out

    def _scope_for(self, tenant: str | None):
        from .tenancy import ALL, Scope
        if not tenant:
            return ALL
        t = self.p.tenancy.tenants.get(tenant)
        return Scope(t, [{"asset": "*", "role": "viewer"}], self.p.tenancy.tree)

    async def send_reports(self, force_month: str | None = None) -> list[dict]:
        """On the 2nd of the month (or now, for force_month): last month's report to each report's people, in their
        language, through the notification outbox. Each report goes once a month."""
        today = date.today()
        label, _, _ = self.month_bounds(force_month)
        if not force_month and today.day < 2:
            return []
        n = getattr(self.p, "notify", None)
        out = []
        for r in self.settings["reports"]:
            if not force_month and r.get("last_month") == label:
                continue
            files = {}
            for pid in r["people"]:
                person = (n.people if n else {}).get(pid)
                if not person or not person.get("email"):
                    out.append({"report_id": r["report_id"], "person_id": pid, "status": "skipped", "reason": "no e-mail address"})
                    continue
                lang = person.get("language") if person.get("language") in ("en", "ar") else "en"
                if lang not in files:
                    files[lang] = await self.pdf(self._scope_for(r["tenant"]), label, lang, r["name"])
                subject = f"{r['name']} · {label}"
                n.queue_report(pid, "email", person["email"], {"subject": subject, "text": subject, "html": None, "params": [r["name"], label, "", "-"],
                                                               "payload": {"type": "portfolio", "report_id": r["report_id"], "month": label},
                                                               "template_key": "report_template",
                                                               "attachments": [(f"portfolio-{label}.pdf", files[lang], "application/pdf")]})
                out.append({"report_id": r["report_id"], "person_id": pid, "status": "queued", "language": lang})
            r["last_month"] = label
        if out:
            await self._save("platform")
            if n:
                n.wake()
        return out

    # ================================================================== rollout
    async def rollout_template(self, site: str) -> dict:
        rec = await self.store.run(self.store.get_record, "pack_site", site)
        if not rec:
            raise ApiError(404, "NOT_FOUND", f"{site} was not set up from an industry pack here")
        return {"pack": rec.get("pack", "buildings"), "type": rec["kind"], "from_site": site, "name": rec.get("name"), "answers": rec.get("answers") or {},
                "main_meter_tag": rec.get("main_meter_tag")}

    async def rollout(self, body: dict, user: str, preview: bool = False) -> dict:
        """A new compound from the pack, starting from an existing compound's answers (from_site here, or a template
        exported from another server) and the changes given."""
        body = body if isinstance(body, dict) else {}
        tpl = body.get("template") if isinstance(body.get("template"), dict) else None
        if body.get("from_site"):
            tpl = await self.rollout_template(str(body["from_site"]))
        if not tpl:
            raise ApiError(400, "BAD_REQUEST", "from_site (a compound here) or template (one exported from another server)")
        kind = str(tpl.get("type") or "")
        answers = {**(tpl.get("answers") or {}), **(body.get("answers") if isinstance(body.get("answers"), dict) else {})}
        req = {"site_id": body.get("site_id"), "name": body.get("name"), "name_ar": body.get("name_ar"), "answers": answers}
        if body.get("main_meter_tag"):
            req["main_meter_tag"] = body["main_meter_tag"]
        if preview:
            return {"from": tpl.get("from_site"), **(await self.p.industry.preview(kind, req))}
        res = await self.p.industry.apply(kind, req, user)
        await self.store.run(self.store.audit, user, "portfolio.rollout", str(body.get("site_id")), f"from {tpl.get('from_site')}")
        return {"from": tpl.get("from_site"), **res}

    # ================================================================== loop
    def start(self) -> None:
        self._task = asyncio.get_running_loop().create_task(self._loop())

    async def stop(self) -> None:
        if self._task:
            self._task.cancel()
            await asyncio.gather(self._task, return_exceptions=True)

    async def _loop(self) -> None:
        last_day = None
        while True:
            await asyncio.sleep(float(self.settings["interval_s"]))
            try:
                if self.settings["links"]:
                    await self.send()
                hour = int(self.clock() // HOUR)
                if last_day != hour:                          # local sites' figures kept once an hour for the month
                    last_day = hour
                    await self.keep_local_days()
                await self.send_reports()
            except Exception:                                 # noqa: BLE001 – the loop must keep running
                log.exception("portfolio loop")


def benchmarks(rows: list[dict]) -> dict:
    """For each figure: the best and the worst site, and each site's place (1 = best)."""
    out = {}
    for k, (_, _, _, higher) in KPIS.items():
        vals = [(r["key"], _num((r.get("kpis") or {}).get(k))) for r in rows]
        vals = [(key, v) for key, v in vals if v is not None]
        if len(vals) < 2:
            continue
        ordered = sorted(vals, key=lambda x: -x[1] if higher else x[1])
        out[k] = {"best": ordered[0][0], "worst": ordered[-1][0], "places": {key: i + 1 for i, (key, _) in enumerate(ordered)},
                  "spread": round(abs(ordered[0][1] - ordered[-1][1]), 2)}
    return out


WORDS = {
    "en": {"title": "Portfolio report", "sites": "Sites", "site": "Site", "where": "Where", "local": "this server", "remote": "linked",
           "days": "Days reported", "best": "Best", "worst": "Worst", "bench": "Benchmarks", "figure": "Figure", "none": "No site reported this month.",
           "note": "Monthly averages of the figures each site reported; counts are the month's last figure (30 days).",
           "done": "Work orders closed (30 days)", "energy": "Energy per unit, last month"},
    "ar": {"title": "تقرير المحفظة", "sites": "المواقع", "site": "الموقع", "where": "المكان", "local": "هذا الخادم", "remote": "مرتبط",
           "days": "أيام الإبلاغ", "best": "الأفضل", "worst": "الأسوأ", "bench": "المقارنات", "figure": "المؤشر", "none": "لم يرسل أي موقع بيانات هذا الشهر.",
           "note": "متوسطات شهرية لما أبلغ عنه كل موقع؛ الأعداد هي آخر قيمة في الشهر (30 يومًا).",
           "done": "أوامر العمل المغلقة (30 يومًا)", "energy": "الطاقة لكل وحدة، الشهر الماضي"},
}


def portfolio_pdf(doc: dict, lang: str = "en", title: str | None = None) -> bytes:
    """The month's portfolio report (A4 landscape), in English or Arabic, with the platform's report fonts."""
    from reportlab.lib import colors
    from reportlab.lib.pagesizes import A4, landscape
    from reportlab.lib.styles import ParagraphStyle
    from reportlab.lib.units import mm
    from reportlab.pdfbase import pdfmetrics
    from reportlab.pdfbase.ttfonts import TTFont
    from reportlab.platypus import Paragraph, SimpleDocTemplate, Spacer, Table, TableStyle
    from .report_files import FONTS, visual
    if "Plex" not in pdfmetrics.getRegisteredFontNames():
        pdfmetrics.registerFont(TTFont("Plex", str(FONTS / "IBMPlexSansArabic-Regular.ttf"), shapable=False))
        pdfmetrics.registerFont(TTFont("Plex-Bold", str(FONTS / "IBMPlexSansArabic-Bold.ttf"), shapable=False))
    rtl = lang == "ar"
    W = WORDS["ar" if rtl else "en"]
    tx = lambda s: visual(str(s), rtl) if rtl else str(s)                       # noqa: E731
    al = 2 if rtl else 0
    NAVY, LINE, HEAD = colors.HexColor("#1F3B5C"), colors.HexColor("#C9D3DE"), colors.HexColor("#E8EEF8")
    st = {n: ParagraphStyle(n, fontName=f, fontSize=z, leading=z * 1.3, textColor=c, alignment=al)
          for n, f, z, c in (("body", "Plex", 9, colors.black), ("note", "Plex", 8, colors.HexColor("#4A5568")), ("title", "Plex-Bold", 18, NAVY),
                             ("h2", "Plex-Bold", 12, NAVY), ("cell", "Plex", 8, colors.black), ("head", "Plex-Bold", 8, NAVY))}
    buf = io.BytesIO()
    d = SimpleDocTemplate(buf, pagesize=landscape(A4), leftMargin=14 * mm, rightMargin=14 * mm, topMargin=14 * mm, bottomMargin=14 * mm,
                          title=f"{title or W['title']} {doc['month']}", author="Opcare DAQ")
    kp = doc["kpis"]
    nm = lambda r: (r.get("name_ar") if rtl and r.get("name_ar") else r.get("name")) or r.get("key")    # noqa: E731
    lab = lambda k: k["label_ar"] if rtl else k["label"]                                               # noqa: E731

    def fmt(v, unit=""):
        if v is None:
            return "—"
        return f"{v:,.1f}{(' ' + unit) if unit else ''}" if isinstance(v, float) else f"{v:,}{(' ' + unit) if unit else ''}"

    def table(rows, widths):
        data = [[Paragraph(tx(c), st["head" if i == 0 else "cell"]) for c in (r[::-1] if rtl else r)] for i, r in enumerate(rows)]
        tb = Table(data, colWidths=widths[::-1] if rtl else widths, hAlign="RIGHT" if rtl else "LEFT", repeatRows=1)
        tb.setStyle(TableStyle([("BACKGROUND", (0, 0), (-1, 0), HEAD), ("GRID", (0, 0), (-1, -1), 0.4, LINE), ("VALIGN", (0, 0), (-1, -1), "TOP")]))
        return tb
    head = [W["site"], W["where"], W["days"]] + [lab(k) + (f" ({k['unit']})" if k["unit"] else "") for k in kp] + [W["done"]]
    rows = [head]
    for r in doc["sites"]:
        k = r["kpis"]
        marks = {kk: ("▲" if doc["benchmarks"].get(kk, {}).get("best") == r["key"] else "▼" if doc["benchmarks"].get(kk, {}).get("worst") == r["key"] else "")
                 for kk in KPIS}
        cells = [nm(r), W["local"] if r.get("where") == "local" else f"{W['remote']} · {r.get('member') or ''}", str(r.get("days") or 0)]
        for kd in kp:
            v = k.get(kd["key"])
            unit = k.get("energy_unit") if kd["key"] == "energy_per_unit" else ""
            cells.append(f"{fmt(v, unit or '')} {marks[kd['key']]}".strip())
        cells.append(fmt(k.get("work_orders_done")))
        rows.append(cells)
    n = len(head)
    widths = [44 * mm, 30 * mm, 16 * mm] + [(269 - 44 - 30 - 16 - 24) * mm / (n - 4)] * (n - 4) + [24 * mm]
    from .report_files import logo_flowable
    story = [logo_flowable(34, lang == "ar"), Spacer(1, 3 * mm), Paragraph(tx(f"{title or W['title']} · {doc['month']}"), st["title"]), Spacer(1, 3 * mm),
             Paragraph(tx(f"{doc['from']} – {doc['to']} · {len(doc['sites'])} {W['sites']}"), st["body"]), Spacer(1, 4 * mm)]
    story.append(table(rows, widths) if len(rows) > 1 else Paragraph(tx(W["none"]), st["body"]))
    story += [Spacer(1, 2 * mm), Paragraph(tx(W["note"] + " ▲ " + W["best"] + " · ▼ " + W["worst"]), st["note"])]
    names = {r["key"]: nm(r) for r in doc["sites"]}
    bench = [[W["figure"], W["best"], W["worst"]]] + [[lab(next(k for k in kp if k["key"] == kk)), names.get(b["best"], b["best"]), names.get(b["worst"], b["worst"])]
                                                      for kk, b in doc["benchmarks"].items()]
    if len(bench) > 1:
        story += [Spacer(1, 6 * mm), Paragraph(tx(W["bench"]), st["h2"]), Spacer(1, 2 * mm), table(bench, [90 * mm, 80 * mm, 80 * mm])]
    d.build(story)
    return buf.getvalue()
