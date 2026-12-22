"""Tenants and roles per asset (roadmap step 7.1).

One platform serves several customers (tenants). A tenant owns:
    sites   the site names its sources publish under (a tag's site is the part of its id before the first dot)
    roots   the asset ids of its asset trees (usually its site assets)
and its people, who sign in with a local password or through the tenant's single sign-on (OIDC, SAML, LDAP; sso.py).

A tenant's user holds roles on assets: [{"asset": "<asset id>" | "*", "role": viewer|operator|engineer|admin}].
A role on an asset holds for everything under it (an operator on the pump station operates its pumps); "*" is the
whole tenant. The user's role somewhere is the highest that applies there; nowhere means they do not see it.
A tag is seen through the asset it is bound to; a tag bound to no asset needs a tenant-wide role (or one on a root), and
belongs to the site its source publishes under (tags.site_id: tag ids need not start with the site's name).
An admin of the whole tenant ("*") manages the tenant's own users.

Opcare staff (users with no tenant, and the API tokens of machines) see every tenant, with their platform role.

Deny by default: a route serves customer accounts only when it was written to filter by tenant (auth(...,
tenant=True)); every other route answers 403 to them. test_tenancy.py calls every route as one tenant and checks that
nothing of another tenant comes back.
"""
from __future__ import annotations

import re
import time

from .services import ApiError

ROLES = {"viewer": 1, "operator": 2, "engineer": 3, "admin": 4}
TENANT_ID = re.compile(r"[a-z0-9][a-z0-9-]{1,39}")


class Scope:
    """What one person may see and do."""
    everything = False

    def __init__(self, tenant: dict, assignments: list[dict], tree: "Tree"):
        self.tenant = tenant
        self.tenant_id = tenant["tenant_id"]
        self.sites = set(tenant.get("sites") or [])
        self.roots = set(tenant.get("roots") or [])
        self.assignments = assignments
        self.tree = tree
        self._cache: dict[str, int] = {}
        self.wide = max((ROLES[a["role"]] for a in assignments if a["asset"] == "*" or a["asset"] in self.roots), default=0)

    # -- assets
    def mine(self, aid: str | None) -> bool:
        """The asset is in one of the tenant's trees."""
        return bool(aid) and self.tree.root_of(aid) in self.roots

    def level(self, aid: str | None) -> int:
        if not aid or not self.mine(aid):
            return 0
        if aid not in self._cache:
            chain = set(self.tree.ancestors(aid))
            self._cache[aid] = max((ROLES[a["role"]] for a in self.assignments if a["asset"] == "*" or a["asset"] in chain), default=0)
        return self._cache[aid]

    def asset(self, aid: str | None, need: str = "viewer") -> bool:
        return self.level(aid) >= ROLES[need]

    # -- sites and tags
    def site(self, site: str | None, need: str = "viewer") -> bool:
        """A site of the tenant, with a role on all of it (or on one of the tenant's roots)."""
        return bool(site) and site in self.sites and self.wide >= ROLES[need]

    def site_visible(self, site: str | None) -> bool:
        """The site is the tenant's and the person has a role somewhere in it."""
        return bool(site) and site in self.sites and bool(self.assignments)

    def tag(self, tag: str | None, need: str = "viewer", site: str | None = None) -> bool:
        if not tag:
            return False
        aid = self.tree.asset_of_tag(tag)
        if aid:                                          # bound: the asset decides (it is in one of the tenant's trees or not)
            return self.level(aid) >= ROLES[need]
        return (site or self.tree.site_of(tag)) in self.sites and self.wide >= ROLES[need]

    def tags(self, items, key="tag_id", need: str = "viewer") -> list:
        return [x for x in items if (self.tag(x.get(key), need, x.get("site_id") or x.get("site")) if isinstance(x, dict) else self.tag(x, need))]

    def max_role(self) -> str | None:
        best = max((ROLES[a["role"]] for a in self.assignments), default=0)
        return next((r for r, n in ROLES.items() if n == best), None)


class All:
    """Opcare staff and machines: everything."""
    everything = True
    tenant_id = None
    tenant = None

    def mine(self, aid):
        return True

    def asset(self, aid, need="viewer"):
        return True

    def site(self, site, need="viewer"):
        return True

    def site_visible(self, site):
        return True

    def tag(self, tag, need="viewer"):
        return True

    def tags(self, items, key="tag_id", need="viewer"):
        return list(items)


ALL = All()


def alarm_visible(sc, a: dict, need: str = "viewer") -> bool:
    """An alarm is seen through its tag, or the asset it was raised on."""
    return sc.everything or sc.tag(a.get("tag_id"), need) or bool(a.get("asset_id") and sc.asset(a.get("asset_id"), need))


def insight_visible(sc, i: dict) -> bool:
    if sc.everything:
        return True
    targets = i.get("members") or [i.get("target")]
    return any(sc.tag(t) or sc.asset(t) or sc.asset(f"villa-{t}") for t in targets if t)


class Tree:
    """The asset tree, the tag bindings and the tags named unlike their site, read from the store. A change through the
    platform (assets, bindings, sources) marks it dirty: it is read again before the next check. Every TTL seconds it
    is also read again in the background (a safety net), while checks go on with what is loaded."""
    TTL = 300.0

    def __init__(self, store):
        self.store = store
        self.at = 0.0
        self.dirty = True
        self._bg = None
        self.parent: dict[str, str | None] = {}
        self.bound: dict[str, str] = {}
        self.odd_site: dict[str, str] = {}            # tags whose id does not start with their site

    def fresh(self) -> "Tree":
        if self.dirty or time.monotonic() - self.at > self.TTL:
            self.dirty = False
            assets = self.store.list_assets()
            self.parent = {a["asset_id"]: a.get("parent_id") for a in assets}
            self.bound = self.store.all_tag_assets()
            self.odd_site = self.store.tag_site_exceptions()
            self.at = time.monotonic()
        return self

    def site_of(self, tag: str) -> str:
        return self.odd_site.get(tag) or tag.split(".", 1)[0]

    def invalidate(self) -> None:
        self.dirty = True

    async def ready(self) -> "Tree":
        """Up to date for a check: read now if dirty; if only old, read again in the background."""
        import asyncio
        if self.dirty:
            await self.store.run(self.fresh)
        elif time.monotonic() - self.at > self.TTL and (self._bg is None or self._bg.done()):
            self.at = time.monotonic()                   # one background read at a time
            self.dirty = False

            async def again():
                self.at = 0.0
                await self.store.run(self.fresh)
            self._bg = asyncio.ensure_future(again())
        return self

    def ancestors(self, aid: str) -> list[str]:
        out, seen = [], set()
        while aid and aid not in seen:
            out.append(aid)
            seen.add(aid)
            aid = self.parent.get(aid)
        return out

    def root_of(self, aid: str) -> str | None:
        chain = self.ancestors(aid)
        return chain[-1] if chain and aid in self.parent else None

    def asset_of_tag(self, tag: str) -> str | None:
        return self.bound.get(tag)


class Tenancy:
    def __init__(self, store, licensing=None):
        self.store = store
        self.licensing = licensing
        self.tree = Tree(store)
        self.tenants: dict[str, dict] = {}
        self.access: dict[str, dict] = {}

    async def load(self) -> None:
        self.tenants = {t["tenant_id"]: t for t in await self.store.run(self.store.list_tenants)}
        self.access = {a["username"]: a for a in await self.store.run(self.store.list_access)}

    def scope(self, username: str | None, kind: str = "user"):
        """ALL for staff and machines; a Scope for a tenant's person (an unknown tenant: nothing)."""
        if kind == "token" or not username:
            return ALL
        acc = self.access.get(username)
        if not acc or not acc.get("tenant"):
            return ALL
        t = self.tenants.get(acc["tenant"]) or {"tenant_id": acc["tenant"], "sites": [], "roots": []}
        return Scope(t, acc.get("assignments") or [], self.tree)

    async def scope_async(self, username: str | None, kind: str = "user"):
        if kind != "token" and (self.access.get(username) or {}).get("tenant"):
            await self.tree.ready()
        return self.scope(username, kind)

    # -- tenants (Opcare staff)
    def view(self, t: dict) -> dict:
        users = [u for u, a in self.access.items() if a.get("tenant") == t["tenant_id"]]
        return {**{k: v for k, v in t.items() if k != "sso"}, "users": len(users),
                "sso": [{k: v for k, v in p.items() if k not in ("client_secret", "bind_password")} | {"has_secret": bool(p.get("client_secret") or p.get("bind_password"))}
                        for p in t.get("sso") or []]}

    async def save_tenant(self, tid: str, body: dict, user: str) -> dict:
        if not TENANT_ID.fullmatch(tid or ""):
            raise ApiError(400, "BAD_REQUEST", "tenant id: 2 to 40 lowercase letters, digits and dashes")
        if self.licensing and tid not in self.tenants:
            self.licensing.require("multisite")                # roadmap 7.2: an add-on of the licence
        if self.licensing and (body or {}).get("sso") and not (self.tenants.get(tid) or {}).get("sso"):
            self.licensing.require("sso")
        if not isinstance(body, dict) or not str(body.get("name") or "").strip():
            raise ApiError(400, "BAD_REQUEST", "name")
        sites = [str(s) for s in body.get("sites") or []]
        roots = [str(r) for r in body.get("roots") or []]
        for other in self.tenants.values():
            if other["tenant_id"] == tid:
                continue
            clash = (set(sites) & set(other.get("sites") or [])) | (set(roots) & set(other.get("roots") or []))
            if clash:
                raise ApiError(409, "TAKEN", f"{', '.join(sorted(clash))} already belong to tenant {other['tenant_id']}")
        cur = self.tenants.get(tid, {})
        doc = {"tenant_id": tid, "name": str(body["name"]).strip()[:120], "name_ar": str(body.get("name_ar") or "").strip()[:120] or None,
               "sites": sites, "roots": roots, "sso": cur.get("sso") or [], "active": bool(body.get("active", True))}
        if "sso" in body:
            from .sso import check_providers
            doc["sso"] = check_providers(body["sso"], cur.get("sso") or [])
        await self.store.run(self.store.save_tenant, tid, doc, user)
        await self.store.run(self.store.audit, user, "tenant.save", tid, f"sites {sites}, roots {roots}, sso {[p['id'] for p in doc['sso']]}")
        self.tenants[tid] = doc
        return self.view(doc)

    async def delete_tenant(self, tid: str, user: str) -> None:
        if tid not in self.tenants:
            raise ApiError(404, "NOT_FOUND", f"no tenant {tid}")
        if any(a.get("tenant") == tid for a in self.access.values()):
            raise ApiError(409, "IN_USE", "the tenant still has users: remove them first")
        await self.store.run(self.store.delete_tenant, tid)
        await self.store.run(self.store.audit, user, "tenant.delete", tid, "")
        self.tenants.pop(tid, None)

    # -- a person's tenant and roles
    def check_assignments(self, tenant: dict, items) -> list[dict]:
        if not isinstance(items, list) or not items:
            raise ApiError(400, "BAD_REQUEST", "roles: at least one {asset, role}")
        tree = self.tree                                  # callers make it ready() first
        out = []
        for a in items:
            if not isinstance(a, dict) or a.get("role") not in ROLES or not a.get("asset"):
                raise ApiError(400, "BAD_REQUEST", "each role: {asset: an asset id or *, role: viewer|operator|engineer|admin}")
            if a["asset"] != "*" and tree.root_of(a["asset"]) not in set(tenant.get("roots") or []):
                raise ApiError(400, "BAD_REQUEST", f"asset {a['asset']} is not in the tenant's trees")
            out.append({"asset": str(a["asset"]), "role": a["role"]})
        return out

    async def set_access(self, username: str, tenant_id: str | None, assignments, by: str, by_scope, source: str = "local", external_id: str | None = None) -> dict | None:
        """A person's tenant and roles (None: Opcare staff). By staff, or by an admin of the whole tenant for its own people."""
        if not by_scope.everything:
            if tenant_id != by_scope.tenant_id or not any(a["asset"] == "*" and a["role"] == "admin" for a in by_scope.assignments):
                raise ApiError(403, "FORBIDDEN", "only an admin of the whole tenant manages its people")
        if tenant_id is None:
            await self.store.run(self.store.delete_access, username)
            self.access.pop(username, None)
            await self.store.run(self.store.audit, by, "user.access", username, "Opcare staff (all tenants)")
            return None
        t = self.tenants.get(tenant_id)
        if not t:
            raise ApiError(400, "BAD_REQUEST", f"no tenant {tenant_id}")
        await self.tree.ready()
        asg = self.check_assignments(t, assignments)
        doc = {"username": username, "tenant": tenant_id, "assignments": asg, "source": source, "external_id": external_id}
        await self.store.run(self.store.save_access, doc)
        self.access[username] = doc
        await self.store.run(self.store.audit, by, "user.access", username, f"tenant {tenant_id}: " + ", ".join(f"{a['role']} on {a['asset']}" for a in asg))
        return doc

    @staticmethod
    def top_role(assignments: list[dict]) -> str:
        best = max((ROLES[a["role"]] for a in assignments), default=1)
        return next(r for r, n in ROLES.items() if n == best)
