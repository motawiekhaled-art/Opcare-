"""The partner portal (roadmap step 7.3).

A partner (a system integrator) is an organisation that owns some of the installation's customers (tenants). Opcare's
staff create partners, give them customers and add their people. A partner's people sign in like everyone else and get:

    their partner's page        tier, customers, team, certificates of the team
    each customer's usage       sites, tags per site, sources and how many are connected, people
    the customer's people       add, change roles, disable (only in the customers their partner owns)
    licence requests            ask for a customer's licence (sites, tiers, add-ons, period); Opcare's staff issue it by
                                attaching a licence file signed offline (checked against the trusted keys), or refuse it
                                with a reason; the partner downloads the issued file

A partner person is stored as a person of the pseudo-tenant "partner:<id>". No real tenant has that id (tenant ids allow
no colon), so on every other route they are a customer account of a tenant with no sites: they see nothing, and every
staff route refuses them (deny by default, 7.1). Only the /api/partner routes, the manuals and training serve them.
"""
from __future__ import annotations

import re
import secrets

from .services import ApiError

PARTNER_ID = re.compile(r"[a-z0-9][a-z0-9-]{1,39}")
TIERS = ("registered", "certified", "premier")
PARTNER_ROLES = ("admin", "engineer")
PREFIX = "partner:"


def partner_of(who: dict) -> str | None:
    """The partner id of a partner's person, else None (staff, machines, customers)."""
    sc = who.get("scope")
    tid = getattr(sc, "tenant_id", None) if sc is not None and not sc.everything else None
    return tid[len(PREFIX):] if tid and tid.startswith(PREFIX) else None


class Partners:
    def __init__(self, store, platform, accounts=None):
        self.store, self.p, self.accounts = store, platform, accounts

    @staticmethod
    def _now() -> int:
        import time
        return int(time.time() * 1000)

    # ------------------------------------------------------------------ partners (Opcare staff)
    async def list(self) -> list[dict]:
        return [await self.view(p) for p in await self.store.run(self.store.list_records, "partner", None)]

    async def get(self, pid: str) -> dict | None:
        return await self.store.run(self.store.get_record, "partner", pid)

    async def must(self, pid: str) -> dict:
        p = await self.get(pid)
        if not p:
            raise ApiError(404, "NOT_FOUND", f"no partner {pid}")
        return p

    async def view(self, p: dict) -> dict:
        team = [u for u, a in self.p.tenancy.access.items() if a.get("tenant") == PREFIX + p["partner_id"]]
        return {**p, "team": sorted(team), "customers": [{"tenant_id": t, "name": (self.p.tenancy.tenants.get(t) or {}).get("name", t)} for t in p["tenants"]]}

    async def save(self, pid: str, body: dict, by: str) -> dict:
        if not PARTNER_ID.fullmatch(pid or ""):
            raise ApiError(400, "BAD_REQUEST", "partner id: 2 to 40 lowercase letters, digits and dashes")
        if not isinstance(body, dict) or not str(body.get("name") or "").strip():
            raise ApiError(400, "BAD_REQUEST", "name")
        tier = body.get("tier", "registered")
        if tier not in TIERS:
            raise ApiError(400, "BAD_REQUEST", f"tier: one of {', '.join(TIERS)}")
        tenants = [str(t) for t in body.get("tenants") or []]
        for t in tenants:
            if t not in self.p.tenancy.tenants:
                raise ApiError(400, "BAD_REQUEST", f"no customer {t}")
        for other in await self.store.run(self.store.list_records, "partner", None):
            if other["partner_id"] != pid and set(tenants) & set(other["tenants"]):
                raise ApiError(409, "TAKEN", f"{', '.join(sorted(set(tenants) & set(other['tenants'])))} already belong to partner {other['partner_id']}")
        cur = await self.get(pid) or {}
        doc = {"partner_id": pid, "name": str(body["name"]).strip()[:120], "tier": tier, "country": str(body.get("country") or "")[:60],
               "contact_email": str(body.get("contact_email") or "")[:120], "tenants": tenants, "active": bool(body.get("active", True)),
               "since": cur.get("since") or body.get("since")}
        await self.store.run(self.store.save_record, "partner", pid, pid, doc)
        await self.store.run(self.store.audit, by, "partner.save", pid, f"tier {tier}, customers {tenants}")
        return await self.view(doc)

    async def delete(self, pid: str, by: str) -> None:
        p = await self.must(pid)
        if any(a.get("tenant") == PREFIX + pid for a in self.p.tenancy.access.values()):
            raise ApiError(409, "IN_USE", "the partner still has people: remove them first")
        await self.store.run(self.store.delete_record, "partner", p["partner_id"])
        await self.store.run(self.store.audit, by, "partner.delete", pid, "")

    async def add_person(self, pid: str, body: dict, by: str) -> dict:
        """A partner's person (by Opcare staff, or by an admin of that partner)."""
        await self.must(pid)
        role = (body or {}).get("partner_role", "engineer")
        if role not in PARTNER_ROLES:
            raise ApiError(400, "BAD_REQUEST", f"partner_role: one of {', '.join(PARTNER_ROLES)}")
        data = {k: body.get(k) for k in ("username", "name", "email", "password", "must_change_password") if k in body}
        data["role"] = role
        u = await self.accounts.create_user(by, data)
        doc = {"username": u["username"], "tenant": PREFIX + pid, "assignments": [], "source": "local", "external_id": None}
        await self.store.run(self.store.save_access, doc)
        self.p.tenancy.access[u["username"]] = doc
        await self.store.run(self.store.audit, by, "user.access", u["username"], f"partner {pid}: {role}")
        return {"username": u["username"], "name": u.get("name"), "partner": pid, "partner_role": role}

    # ------------------------------------------------------------------ what a partner's person sees
    async def mine(self, pid: str) -> dict:
        p = await self.must(pid)
        if not p["active"]:
            raise ApiError(403, "PARTNER_INACTIVE", "this partner account is not active; contact Opcare")
        usage = await self.p.licensing.usage(fresh=True)
        sources = await self.store.run(self.store.list_sources)
        customers = []
        for tid in p["tenants"]:
            t = self.p.tenancy.tenants.get(tid) or {"tenant_id": tid, "name": tid, "sites": []}
            sites = []
            for s in t.get("sites") or []:
                src = [x for x in sources if x["site"] == s]
                sites.append({"site": s, "tags": usage["tags"].get(s, 0), "sources": len(src),
                              "connected": sum(1 for x in src if x["state"] == "running")})
            people = [{"username": u, "roles": a["assignments"]} for u, a in self.p.tenancy.access.items() if a.get("tenant") == tid]
            customers.append({"tenant_id": tid, "name": t.get("name"), "name_ar": t.get("name_ar"), "sites": sites, "people": people,
                              "roots": t.get("roots") or []})
        team = [u for u, a in self.p.tenancy.access.items() if a.get("tenant") == PREFIX + pid]
        certs = []
        for u in team:
            certs += [{k: c.get(k) for k in ("cert_id", "name", "title", "issued", "valid_until", "revoked")}
                      for c in await self.store.run(self.store.list_records, "certificate", u)]
        reqs = [self._req_view(r) for r in await self.store.run(self.store.list_records, "licence_request", pid)]
        return {"partner": {k: p[k] for k in ("partner_id", "name", "tier", "country", "contact_email")}, "customers": customers,
                "team": sorted(team), "certificates": certs, "licence_requests": reqs}

    def owns(self, p: dict, tid: str) -> None:
        if tid not in p["tenants"]:
            raise ApiError(404, "NOT_FOUND", f"customer {tid} not found")

    async def add_customer_person(self, pid: str, tid: str, body: dict, by: str) -> dict:
        p = await self.must(pid)
        self.owns(p, tid)
        t = self.p.tenancy.tenants[tid]
        await self.p.tenancy.tree.ready()
        roles = self.p.tenancy.check_assignments(t, (body or {}).get("roles"))
        data = {k: body.get(k) for k in ("username", "name", "email", "password", "must_change_password") if k in body}
        data["role"] = self.p.tenancy.top_role(roles)
        u = await self.accounts.create_user(by, data)
        from .tenancy import ALL
        await self.p.tenancy.set_access(u["username"], tid, roles, by, ALL)
        return {"username": u["username"], "tenant": tid, "roles": roles}

    async def set_customer_person(self, pid: str, tid: str, username: str, body: dict, by: str) -> dict:
        p = await self.must(pid)
        self.owns(p, tid)
        acc = self.p.tenancy.access.get(username)
        if not acc or acc.get("tenant") != tid:
            raise ApiError(404, "NOT_FOUND", f"user {username} not found")
        from .tenancy import ALL
        out = {"username": username, "tenant": tid}
        if "roles" in (body or {}):
            doc = await self.p.tenancy.set_access(username, tid, body["roles"], by, ALL)
            await self.accounts.update_user(by, username, {"role": self.p.tenancy.top_role(doc["assignments"])})
            out["roles"] = doc["assignments"]
        if "active" in (body or {}):
            await self.accounts.update_user(by, username, {"active": bool(body["active"])})
            out["active"] = bool(body["active"])
        return out

    # ------------------------------------------------------------------ licence requests
    @staticmethod
    def _req_view(r: dict) -> dict:
        return {k: v for k, v in r.items() if k != "licence_file"} | {"has_file": bool(r.get("licence_file"))}

    async def request_licence(self, pid: str, body: dict, by: str) -> dict:
        p = await self.must(pid)
        tid = str((body or {}).get("tenant") or "")
        self.owns(p, tid)
        from .licensing import ADD_ONS, TIERS as LIC_TIERS
        sites = body.get("sites")
        if not isinstance(sites, list) or not sites:
            raise ApiError(400, "BAD_REQUEST", "sites: [{site, tier}]")
        clean = []
        for s in sites:
            if not isinstance(s, dict) or s.get("tier") not in LIC_TIERS or not str(s.get("site") or "").strip():
                raise ApiError(400, "BAD_REQUEST", f"each site: {{site, tier: one of {', '.join(LIC_TIERS)}}}")
            clean.append({"site": str(s["site"])[:40], "tier": s["tier"]})
        add_ons = [a for a in body.get("add_ons") or []]
        if any(a not in ADD_ONS for a in add_ons):
            raise ApiError(400, "BAD_REQUEST", f"add_ons: some of {', '.join(ADD_ONS)}")
        months = body.get("months", 12)
        if not isinstance(months, int) or isinstance(months, bool) or not 1 <= months <= 60:
            raise ApiError(400, "BAD_REQUEST", "months: 1 to 60")
        rid = "LR-" + secrets.token_hex(4).upper()
        doc = {"request_id": rid, "partner_id": pid, "tenant": tid, "sites": clean, "add_ons": add_ons, "months": months,
               "installation_id": str(body.get("installation_id") or "")[:80] or None, "note": str(body.get("note") or "")[:500],
               "state": "requested", "requested_by": by, "requested_ms": self._now(), "decided_by": None, "decided_ms": None,
               "reason": None, "licence_id": None, "licence_file": None}
        await self.store.run(self.store.save_record, "licence_request", rid, pid, doc)
        await self.store.run(self.store.audit, by, "licence.request", rid, f"partner {pid}, customer {tid}, {clean}, {add_ons}, {months} months")
        return self._req_view(doc)

    async def all_requests(self) -> list[dict]:
        return [self._req_view(r) for r in await self.store.run(self.store.list_records, "licence_request", None)]

    async def decide(self, rid: str, body: dict, by: str) -> dict:
        """Opcare staff: issue (with a licence file signed offline) or refuse (with a reason)."""
        r = await self.store.run(self.store.get_record, "licence_request", rid)
        if not r:
            raise ApiError(404, "NOT_FOUND", "no such request")
        if r["state"] != "requested":
            raise ApiError(409, "DECIDED", f"the request is already {r['state']}")
        action = (body or {}).get("action")
        if action == "refuse":
            reason = str(body.get("reason") or "").strip()
            if len(reason) < 3:
                raise ApiError(400, "BAD_REQUEST", "reason: at least 3 characters")
            r.update(state="refused", reason=reason[:500])
        elif action == "issue":
            from .licensing import verify
            f = body.get("licence")
            lic, kind = verify(f)                             # 400 LICENCE_INVALID unless signed with a trusted key
            r.update(state="issued", licence_id=lic.get("licence_id"), licence_file=f, development=kind == "development")
        else:
            raise ApiError(400, "BAD_REQUEST", "action: issue (with licence) or refuse (with reason)")
        r.update(decided_by=by, decided_ms=self._now())
        await self.store.run(self.store.save_record, "licence_request", rid, r["partner_id"], r)
        await self.store.run(self.store.audit, by, f"licence.request.{r['state']}", rid, r.get("licence_id") or r.get("reason") or "")
        return self._req_view(r)

    async def licence_file(self, pid: str | None, rid: str) -> dict:
        r = await self.store.run(self.store.get_record, "licence_request", rid)
        if not r or (pid is not None and r["partner_id"] != pid):
            raise ApiError(404, "NOT_FOUND", "no such request")
        if r["state"] != "issued":
            raise ApiError(409, "NOT_ISSUED", "the licence is not issued yet")
        return r["licence_file"]
