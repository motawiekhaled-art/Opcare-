"""Control from the platform (roadmap step 5.1, connector spec 12a).

The platform keeps each control-capable source's control document: which of its points may be written, their limits,
and direct or select-before-operate. It publishes the document retained on opcare/v1/{site}/control/{source}, where
two components read it:
- the edge agent, which runs the source's control image while the document is enabled;
- the control connector, which refuses every write the document does not allow.

Each point may also carry what only the platform uses (step 5.2, commands.py): `critical` (a second person approves),
`interlocks` (conditions checked before sending) and `asset_id` (the equipment, for alarm and lock-out interlocks and
for control permissions). The platform keeps them and strips them from the document it publishes.

Writing goes through the command service (commands.py): permissions, interlocks, four-eyes approval for critical
points, audit. `send()` here is its last step:
- the command is checked against the document;
- it goes to the connector as admin op `write`, with the command id and an expiry one minute ahead;
- the connector checks again, sends it and reads the point back.
"""
from __future__ import annotations

import json
import time
from datetime import datetime, timezone

from .services import SPEC, ApiError

CONTROL_TYPES = ("modbus", "opcua", "iec104", "dnp3")
PLATFORM_ONLY = ("critical", "interlocks", "asset_id")     # kept by the platform, not published to the connector
REFUSED = {"OP_FORBIDDEN", "OP_UNSUPPORTED", "TYPE_MISMATCH", "POINT_NOT_FOUND", "CFG_INVALID", "ADDR_INVALID"}


def _iso(ts: float) -> str:
    return datetime.fromtimestamp(ts, timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z")


class ControlService:
    def __init__(self, store, platform):
        self.store, self.platform = store, platform
        self._validate = None

    def validate(self, rel: str, doc: dict) -> list[str]:
        if self._validate is None:
            from opcare_connector_sdk import SchemaValidator
            from opcare_connector_sdk.testing import find_schemas
            self._validate = SchemaValidator(find_schemas().parent)               # schemas/ and schemas-control/
        return self._validate(rel, doc)

    async def _source(self, sid: str) -> dict:
        cfg = await self.store.run(self.store.get_source, sid)
        if not cfg:
            raise ApiError(404, "NOT_FOUND", f"source {sid} not found")
        return cfg

    async def get(self, sid: str) -> dict:
        cfg = await self._source(sid)
        doc = await self.store.run(self.store.get_setting, f"control:{sid}")
        return doc or {"spec": SPEC, "revision": 0, "source_id": sid, "enabled": False, "points": [],
                       "control_types": list(CONTROL_TYPES), "type": cfg["type"]}

    async def save(self, sid: str, body: dict, user: str) -> dict:
        cfg = await self._source(sid)
        if cfg["type"] not in CONTROL_TYPES:
            raise ApiError(422, "NOT_CONTROLLABLE", f"{cfg['type']} sources are read-only; control exists for {', '.join(CONTROL_TYPES)}")
        if not isinstance(body, dict):
            raise ApiError(400, "BAD_REQUEST", "body must be an object")
        old = await self.store.run(self.store.get_setting, f"control:{sid}")
        pts = body.get("points") or []
        if not isinstance(pts, list) or not all(isinstance(p, dict) for p in pts):
            raise ApiError(422, "CFG_INVALID", "points: a list of objects")
        extras = []
        for p in pts:
            extras.append({k: p[k] for k in PLATFORM_ONLY if k in p})
        doc = {"spec": SPEC, "revision": (old or {}).get("revision", 0) + 1, "source_id": sid,
               "enabled": bool(body.get("enabled")), "points": [{k: v for k, v in p.items() if k not in PLATFORM_ONLY} for p in pts]}
        if "select_timeout_ms" in body:
            doc["select_timeout_ms"] = body["select_timeout_ms"]
        errs = self.validate("control/control-config.schema.json", doc)
        if errs:
            raise ApiError(422, "CFG_INVALID", "control document is not valid", errs)
        tags = {p["tag_id"] for p in cfg["points"]}
        unknown = [p["tag_id"] for p in doc["points"] if p["tag_id"] not in tags]
        if unknown:
            raise ApiError(422, "CFG_INVALID", "these tags are not points of the source", unknown[:50])
        dup = sorted({p["tag_id"] for p in doc["points"] if [q["tag_id"] for q in doc["points"]].count(p["tag_id"]) > 1})
        if dup:
            raise ApiError(422, "CFG_INVALID", "a tag is listed twice", dup)
        for p in doc["points"]:
            if cfg["type"] == "modbus" and p.get("mode") == "sbo":
                raise ApiError(422, "CFG_INVALID", f"{p['tag_id']}: Modbus has no select-before-operate")
            if "min" in p and "max" in p and p["min"] > p["max"]:
                raise ApiError(422, "CFG_INVALID", f"{p['tag_id']}: min is above max")
        names = await self.store.run(self.store.asset_names)
        for p, x in zip(doc["points"], extras):
            await self.platform.commands.check_point_extras(x, names, p["tag_id"])
        full = {**doc, "points": [{**p, **x} for p, x in zip(doc["points"], extras)]}
        await self.store.run(self.store.set_setting, f"control:{sid}", full, user)
        self.platform.bus.publish(f"opcare/v1/{cfg['site']}/control/{sid}", json.dumps(self.published(full)), retain=True)
        doc = full
        await self.store.run(self.store.audit, user, "control.document", sid,
                             f"revision {doc['revision']}: {'enabled' if doc['enabled'] else 'disabled'}, {len(doc['points'])} writable points")
        return doc

    async def clear(self, sid: str, site: str, user: str) -> None:
        """When a source is deleted: no control document is left behind."""
        if await self.store.run(self.store.get_setting, f"control:{sid}"):
            await self.store.run(self.store.set_setting, f"control:{sid}", None, user)
        self.platform.bus.publish(f"opcare/v1/{site}/control/{sid}", b"", retain=True)

    async def republish(self) -> None:
        """At start: the retained control documents again (a broker restarted without its retained store)."""
        for cfg in await self.store.run(self.store.list_sources):
            doc = await self.store.run(self.store.get_setting, f"control:{cfg['source_id']}")
            if doc:
                self.platform.bus.publish(f"opcare/v1/{cfg['site']}/control/{cfg['source_id']}", json.dumps(self.published(doc)), retain=True)

    @staticmethod
    def published(doc: dict) -> dict:
        """The document as the connector gets it: without what only the platform uses."""
        return {**doc, "points": [{k: v for k, v in p.items() if k not in PLATFORM_ONLY} for p in doc["points"]]}

    async def point(self, sid: str, tag: str) -> tuple[dict, dict | None, dict | None]:
        """(source config, control document, the point's entry) — entry None when the point is not writable."""
        cfg = await self._source(sid)
        doc = await self.store.run(self.store.get_setting, f"control:{sid}")
        p = next((p for p in (doc or {}).get("points", []) if p["tag_id"] == tag), None)
        return cfg, doc, p

    async def send(self, sid: str, tag: str, value, reason: str, command_id: str, requested_by: str) -> dict:
        """The last step of a command: to the connector, and its answer. Raises ApiError when refused or failed."""
        cfg, doc, p = await self.point(sid, tag)
        if not doc or not doc.get("enabled"):
            raise ApiError(409, "CONTROL_DISABLED", f"control is not enabled for {sid}")
        if p is None:
            raise ApiError(409, "NOT_WRITABLE", f"{tag} is not in the control document of {sid}")
        cmd = {"command_id": command_id, "tag_id": tag, "value": value, "reason": reason[:500], "expires": _iso(time.time() + 60)}
        res = await self.platform._relay(cfg["site"], sid, "write", cmd, requested_by, 20000)
        if res.get("ok"):
            return {"ok": True, **res["result"]}
        err = res.get("error") or {}
        raise ApiError(409 if err.get("code") in REFUSED else 502, err.get("code") or "FAILED", err.get("message") or "the write failed")
