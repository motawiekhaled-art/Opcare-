"""Asset model (roadmap step 1.1): the ISA-95 equipment hierarchy the operation is organised by, and the tags bound to
each asset under a role ("outlet_pressure", "running").

    enterprise > site > area > unit (line, cell, process unit) > equipment (> equipment: sub-equipment)

Every change is validated as a whole (ids, kinds, parents, no cycles, tags that exist and are bound only once) and
written in one transaction; imports of thousands of assets go in one call.
"""
from __future__ import annotations

import csv
import io
import re

from .services import ApiError
from .store import Store

KINDS = ["enterprise", "site", "area", "unit", "equipment"]
KIND_TEXT = {"enterprise": "Enterprise", "site": "Site", "area": "Area", "unit": "Unit / line / cell", "equipment": "Equipment"}
PARENTS = {"enterprise": {None}, "site": {None, "enterprise"}, "area": {"site"}, "unit": {"area"}, "equipment": {"area", "unit", "equipment"}}
ID_RE = re.compile(r"^[a-z0-9][a-z0-9._-]{0,99}$")
ROLE_RE = re.compile(r"^[a-z][a-z0-9_]{0,63}$")
ATTR_KEY_RE = re.compile(r"^[A-Za-z][A-Za-z0-9_ .-]{0,63}$")
MAX_IMPORT = 50000


def slug(text: str) -> str:
    s = re.sub(r"[^a-z0-9]+", "-", str(text).lower()).strip("-")
    return (s or "asset")[:60]


class AssetService:
    def __init__(self, store: Store):
        self.store = store

    # ------------------------------------------------------------------ reading
    async def tree(self) -> dict:
        assets = await self.store.run(self.store.list_assets)
        return {"assets": assets, "count": len(assets), "kinds": [{"id": k, "name": KIND_TEXT[k], "parents": sorted(p or "" for p in PARENTS[k])}
                                                                     for k in KINDS]}

    async def detail(self, asset_id: str) -> dict:
        assets = {a["asset_id"]: a for a in await self.store.run(self.store.list_assets)}
        a = assets.get(asset_id)
        if a is None:
            raise ApiError(404, "NOT_FOUND", f"asset {asset_id} not found")
        path, p = [], a["parent_id"]
        while p and p in assets and len(path) < 50:
            path.insert(0, {"asset_id": p, "name": assets[p]["name"], "kind": assets[p]["kind"]})
            p = assets[p]["parent_id"]
        children = [{"asset_id": c["asset_id"], "name": c["name"], "kind": c["kind"], "tags": c["tags"]}
                    for c in assets.values() if c["parent_id"] == asset_id]
        tags = (await self.store.run(self.store.asset_tags, [asset_id])).get(asset_id, [])
        return {**a, "path": path, "children": sorted(children, key=lambda c: c["name"].lower()), "tag_bindings": tags,
                "allowed_children": [k for k in KINDS if a["kind"] in PARENTS[k]]}

    async def export(self) -> dict:
        assets = await self.store.run(self.store.list_assets)
        tags = await self.store.run(self.store.asset_tags, None)
        return {"format": "opcare-assets/1", "assets": [
            {k: a[k] for k in ("asset_id", "parent_id", "kind", "name", "description", "attrs", "sort", "template") if a.get(k) not in (None, "", {})}
            | ({"tags": [{"role": b["role"], "tag_id": b["tag_id"]} for b in tags[a["asset_id"]]]} if a["asset_id"] in tags else {})
            for a in assets]}

    # ------------------------------------------------------------------ validation
    @staticmethod
    def _clean(doc: dict, path: str, errors: list) -> dict:
        if not isinstance(doc, dict):
            errors.append(f"{path}: an asset is an object")
            return {}
        a = {"asset_id": str(doc.get("asset_id") or "").strip(), "parent_id": (str(doc["parent_id"]).strip() or None) if doc.get("parent_id") else None,
             "kind": str(doc.get("kind") or "").strip(), "name": str(doc.get("name") or "").strip(),
             "description": str(doc.get("description") or "").strip(), "attrs": doc.get("attrs") or {},
             "sort": doc.get("sort") or 0, "template": doc.get("template") or None}
        if not ID_RE.match(a["asset_id"]):
            errors.append(f"{path}/asset_id: '{a['asset_id']}' — 1-100 lower-case letters, digits, dot, dash or underscore")
        if a["kind"] not in KINDS:
            errors.append(f"{path}/kind: '{a['kind']}' is not one of {', '.join(KINDS)}")
        if not a["name"] or len(a["name"]) > 200:
            errors.append(f"{path}/name: 1-200 characters")
        if len(a["description"]) > 2000:
            errors.append(f"{path}/description: at most 2000 characters")
        if not isinstance(a["attrs"], dict) or len(a["attrs"]) > 100:
            errors.append(f"{path}/attrs: an object with at most 100 attributes")
        else:
            for k, v in a["attrs"].items():
                if not ATTR_KEY_RE.match(str(k)):
                    errors.append(f"{path}/attrs: '{k}' is not an attribute name")
                elif not isinstance(v, (str, int, float, bool)) or (isinstance(v, str) and len(v) > 500):
                    errors.append(f"{path}/attrs/{k}: text (up to 500 characters), a number or true / false")
        if not isinstance(a["sort"], int):
            errors.append(f"{path}/sort: a whole number")
        if "tags" in doc:
            tags = doc["tags"]
            if not isinstance(tags, list):
                errors.append(f"{path}/tags: a list of {{role, tag_id}}")
            else:
                a["tags"] = []
                for i, b in enumerate(tags):
                    role, tag = (b.get("role"), b.get("tag_id")) if isinstance(b, dict) else (None, None)
                    if not isinstance(role, str) or not ROLE_RE.match(role):
                        errors.append(f"{path}/tags/{i}/role: '{role}' — lower-case letters, digits and _, starting with a letter")
                    elif not isinstance(tag, str) or not tag:
                        errors.append(f"{path}/tags/{i}/tag_id: required")
                    else:
                        a["tags"].append({"role": role, "tag_id": tag})
                roles = [b["role"] for b in a["tags"]]
                if len(roles) != len(set(roles)):
                    errors.append(f"{path}/tags: a role is given twice")
        return a

    async def _check(self, changed: dict[str, dict], deleted: set[str]) -> None:
        """Check the whole model as it would be after the change; ApiError 422 with every problem found."""
        current = {a["asset_id"]: a for a in await self.store.run(self.store.list_assets)}
        after = {k: v for k, v in current.items() if k not in deleted}
        after.update(changed)
        errors: list[str] = []
        for aid, a in changed.items():
            p = a.get("parent_id")
            if p is not None and p not in after:
                errors.append(f"{aid}: parent '{p}' does not exist")
                continue
            pk = after[p]["kind"] if p is not None else None
            if a["kind"] in PARENTS and pk not in PARENTS[a["kind"]]:
                need = " or ".join(x or "nothing (top level)" for x in sorted(PARENTS[a["kind"]], key=lambda x: x or ""))
                errors.append(f"{aid}: a {a['kind']} belongs under {need}, not under {pk or 'nothing'}")
        for aid in changed:                                       # no cycles
            seen, p = {aid}, after[aid].get("parent_id")
            while p is not None and p in after:
                if p in seen:
                    errors.append(f"{aid}: moving it there makes a loop")
                    break
                seen.add(p)
                p = after[p].get("parent_id")
        orphans = [k for k, v in after.items() if v.get("parent_id") in deleted]
        if orphans:
            errors.append(f"assets still under a deleted asset: {', '.join(sorted(orphans)[:10])}")
        bound = [b["tag_id"] for a in changed.values() for b in a.get("tags", [])]
        if len(bound) != len(set(bound)):
            dup = sorted({t for t in bound if bound.count(t) > 1})
            errors.append(f"tags bound to two assets: {', '.join(dup[:10])}")
        if bound:
            known = await self.store.run(self.store.known_tags, sorted(set(bound)))
            unknown = sorted(set(bound) - known)
            if unknown:
                errors.append(f"tags not configured in any source: {', '.join(unknown[:10])}{' …' if len(unknown) > 10 else ''}")
        if errors:
            raise ApiError(422, "ASSET_INVALID", f"{len(errors)} problem(s): {errors[0]}", details=errors[:200])

    async def _write(self, changed: dict[str, dict], user: str, deleted: set[str] | None = None) -> None:
        bindings = {aid: a["tags"] for aid, a in changed.items() if "tags" in a}
        await self.store.run(self.store.save_assets, list(changed.values()), user, bindings, sorted(deleted or []))
        n = len(changed)
        await self.store.run(self.store.audit, user, "assets.save", ",".join(list(changed)[:20]) + (" …" if n > 20 else ""),
                             f"{n} saved, {len(deleted or [])} deleted")

    # ------------------------------------------------------------------ changes
    async def create(self, doc: dict, user: str) -> dict:
        errors: list[str] = []
        if isinstance(doc, dict) and not doc.get("asset_id") and doc.get("name"):
            existing = {a["asset_id"] for a in await self.store.run(self.store.list_assets)}
            base = slug(doc["name"])
            aid, n = base, 2
            while aid in existing:
                aid, n = f"{base}-{n}", n + 1
            doc = {**doc, "asset_id": aid}
        a = self._clean(doc, "asset", errors)
        if errors:
            raise ApiError(422, "ASSET_INVALID", errors[0], details=errors)
        if await self.store.run(self.store.get_asset, a["asset_id"]):
            raise ApiError(409, "EXISTS", f"asset {a['asset_id']} already exists")
        await self._check({a["asset_id"]: a}, set())
        await self._write({a["asset_id"]: a}, user)
        return await self.detail(a["asset_id"])

    async def update(self, asset_id: str, doc: dict, user: str) -> dict:
        old = await self.store.run(self.store.get_asset, asset_id)
        if old is None:
            raise ApiError(404, "NOT_FOUND", f"asset {asset_id} not found")
        if not isinstance(doc, dict):
            raise ApiError(400, "BAD_REQUEST", "body must be an object")
        if doc.get("asset_id", asset_id) != asset_id:
            raise ApiError(400, "BAD_REQUEST", "an asset's id cannot change (create a new one and move its children)")
        merged = {**old, **{k: v for k, v in doc.items() if k in ("parent_id", "kind", "name", "description", "attrs", "sort", "template", "tags")}}
        errors: list[str] = []
        a = self._clean(merged, asset_id, errors)
        if errors:
            raise ApiError(422, "ASSET_INVALID", errors[0], details=errors)
        if a["kind"] != old["kind"]:                              # children must still fit under the new kind
            kids = [c for c in await self.store.run(self.store.list_assets) if c["parent_id"] == asset_id]
            bad = [c["asset_id"] for c in kids if a["kind"] not in PARENTS[c["kind"]]]
            if bad:
                raise ApiError(422, "ASSET_INVALID", f"{len(bad)} child(ren) cannot be under a {a['kind']}: {', '.join(bad[:5])}")
        await self._check({asset_id: a}, set())
        await self._write({asset_id: a}, user)
        return await self.detail(asset_id)

    async def set_tags(self, asset_id: str, tags: list, user: str) -> dict:
        return await self.update(asset_id, {"tags": tags}, user)

    async def delete(self, asset_id: str, user: str, recursive: bool = False) -> int:
        assets = await self.store.run(self.store.list_assets)
        if asset_id not in {a["asset_id"] for a in assets}:
            raise ApiError(404, "NOT_FOUND", f"asset {asset_id} not found")
        kids: dict[str, list[str]] = {}
        for a in assets:
            kids.setdefault(a["parent_id"], []).append(a["asset_id"])
        if kids.get(asset_id) and not recursive:
            raise ApiError(409, "HAS_CHILDREN", f"asset {asset_id} has {len(kids[asset_id])} child(ren): delete them first or delete with everything under it")
        gone, todo = set(), [asset_id]
        while todo:
            x = todo.pop()
            gone.add(x)
            todo.extend(kids.get(x, []))
        await self._write({}, user, gone)
        return len(gone)

    async def import_(self, doc: dict, user: str) -> dict:
        """{"assets": [...]} (the export format) or {"csv": "<text>"}; mode "merge" (default) or "replace" (the import
        becomes the whole model). Everything is checked first; nothing is written if anything is wrong."""
        if not isinstance(doc, dict):
            raise ApiError(400, "BAD_REQUEST", "body must be {assets: [...]} or {csv: \"...\"}")
        errors: list[str] = []
        rows = self._from_csv(doc["csv"], errors) if isinstance(doc.get("csv"), str) else doc.get("assets")
        if errors:
            raise ApiError(422, "ASSET_INVALID", f"{len(errors)} problem(s): {errors[0]}", details=errors[:200])
        if not isinstance(rows, list) or not rows:
            raise ApiError(400, "BAD_REQUEST", "nothing to import")
        if len(rows) > MAX_IMPORT:
            raise ApiError(413, "TOO_LARGE", f"at most {MAX_IMPORT} assets per import")
        changed: dict[str, dict] = {}
        for i, r in enumerate(rows):
            a = self._clean(r, f"row {i + 1}" if "csv" in doc else f"assets/{i}", errors)
            if a.get("asset_id") in changed:
                errors.append(f"row {i + 1}: asset_id '{a['asset_id']}' appears twice")
            if a:
                changed[a["asset_id"]] = a
        if errors:
            raise ApiError(422, "ASSET_INVALID", f"{len(errors)} problem(s): {errors[0]}", details=errors[:200])
        deleted: set[str] = set()
        if doc.get("mode") == "replace":
            deleted = {a["asset_id"] for a in await self.store.run(self.store.list_assets)} - set(changed)
        await self._check(changed, deleted)
        await self._write(changed, user, deleted)
        return {"imported": len(changed), "deleted": len(deleted)}

    @staticmethod
    def _from_csv(text: str, errors: list) -> list[dict]:
        """Columns asset_id, parent_id, kind, name, description, tags ("role=tag_id; role=tag_id"), and any others as
        attributes. A header row is required; ',' or ';' separated."""
        sample = text[:4096]
        delim = ";" if sample.count(";") > sample.count(",") else ","
        reader = csv.DictReader(io.StringIO(text.lstrip("﻿")), delimiter=delim)
        fields = [f.strip() for f in reader.fieldnames or []]
        for need in ("asset_id", "kind", "name"):
            if need not in fields:
                errors.append(f"the header has no '{need}' column (columns: asset_id, parent_id, kind, name, description, tags, attributes…)")
        if errors:
            return []
        out = []
        for n, row in enumerate(reader, start=2):
            row = {(k or "").strip(): (v or "").strip() for k, v in row.items()}
            if not any(row.values()):
                continue
            tags = []
            for part in filter(None, (p.strip() for p in (row.get("tags") or "").replace("\n", ";").split("|" if "|" in (row.get("tags") or "") else ";"))):
                role, _, tag = part.partition("=")
                if not tag:
                    errors.append(f"line {n}: tags: '{part}' is not role=tag_id")
                tags.append({"role": role.strip(), "tag_id": tag.strip()})
            attrs = {k: v for k, v in row.items() if k not in ("asset_id", "parent_id", "kind", "name", "description", "tags", "sort") and k and v}
            a = {"asset_id": row["asset_id"], "parent_id": row.get("parent_id") or None, "kind": row["kind"].lower(), "name": row["name"],
                 "description": row.get("description", ""), "attrs": attrs}
            if row.get("sort"):
                try:
                    a["sort"] = int(row["sort"])
                except ValueError:
                    errors.append(f"line {n}: sort is not a whole number")
            if "tags" in row:
                a["tags"] = tags
            out.append(a)
        return out
