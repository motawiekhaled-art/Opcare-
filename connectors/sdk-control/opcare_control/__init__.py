"""Opcare control SDK: what turns a read-only connector into a control connector (spec 12a, step 5.1).

Only the control images copy this package. The read-only images never contain it, and nothing in
opcare_connector_sdk refers to it, so the read-only images stay exactly as they were
(docs/connector-spec/readonly-images.json).

- ControlGuard: the read allow-list plus the protocol's control requests (ALLOW_CONTROL). The read-only guard's
  rules still hold for everything else.
- ControlRuntime: the connector runtime plus:
  - the retained control document (topic opcare/v1/{site}/control/{source_id}), which lists the points that may be
    written and their limits;
  - admin op `write`.
  Each write is checked before any request reaches the device:
  - control enabled;
  - the point listed in the control document;
  - a reason given;
  - the command not expired;
  - its id not seen before;
  - the value within the point's limits or allowed values.
  The result is published as event control.executed, control.refused or control.failed, with the operator, the
  reason and the value.
- run_control(connector): the container entry point of a control image.

A control connector subclasses its read-only connector and adds:
    async def write(self, point, value, ctl) -> dict     # ctl: the point's entry in the control document
returning {"readback": value-or-None, "steps": [request names sent]}.
"""
from __future__ import annotations

import asyncio
import json
import sys
import time
from datetime import datetime, timezone
from typing import Any

from opcare_connector_sdk import ConnectorError, ReadOnlyGuard, Runtime
from opcare_connector_sdk.core import ALLOW

CONTROL_SPEC = "draft.23"
REFUSALS = {"OP_FORBIDDEN", "OP_UNSUPPORTED", "TYPE_MISMATCH", "ADDR_INVALID"}   # raised by a connector's write() before it sends

# Requests a control image may send on top of the read allow-list (spec 12a and 15.x "Control requests").
ALLOW_CONTROL = {
    "modbus": frozenset({"FC5", "FC6", "FC15", "FC16"}),
    "opcua": frozenset({"Write", "Call"}),
    # IEC 104 command types; ':SELECT' / ':EXECUTE' for select-before-operate, ':DIRECT' for direct execute
    "iec104": frozenset(f"{t}:{m}" for t in ("C_SC_NA_1", "C_DC_NA_1", "C_SE_NA_1", "C_SE_NB_1", "C_SE_NC_1")
                        for m in ("SELECT", "EXECUTE", "DIRECT")),
    # DNP3 function codes 3 SELECT, 4 OPERATE, 5 DIRECT_OPERATE, with g12v1 (CROB) or g41v1 / g41v2 / g41v3 (analog output)
    "dnp3": frozenset({"FC3", "FC4", "FC5"}),
}


class ControlGuard(ReadOnlyGuard):
    """The guard of a control image: reads as before, plus the control requests of its protocol only."""

    @classmethod
    def for_protocol(cls, protocol: str, on_block=None) -> "ControlGuard":
        g = cls(protocol, frozenset(ALLOW[protocol]) | ALLOW_CONTROL[protocol])
        if on_block:
            g.on_block = on_block
        return g


def _ts(s: str) -> float:
    return datetime.fromisoformat(s.replace("Z", "+00:00")).timestamp()


class ControlRuntime(Runtime):
    MAX_SKEW_S = 120                              # an expiry further ahead than this is refused (a command lives minutes)

    def __init__(self, connector, *a, **kw):
        super().__init__(connector, *a, **kw)
        self.control: dict | None = None
        self._seen: dict[str, float] = {}
        self._write_lock = asyncio.Lock()         # one write at a time per source
        self.writes = {"executed": 0, "refused": 0, "failed": 0}
        self._ctl_subscribed = False

    # ------------------------------------------------------------ the control document
    def set_state(self, state: str) -> None:
        super().set_state(state)
        if state == "waiting_config" and not self._ctl_subscribed:     # main() has just subscribed config and admin
            self._ctl_subscribed = True
            self.client.subscribe(self.env.topic("control"), 1)

    def _on_message(self, topic: str, payload: bytes) -> None:
        if topic == self.env.topic("control"):
            if self._loop:
                self._loop.call_soon_threadsafe(self.on_control, payload)
            return
        super()._on_message(topic, payload)

    def on_control(self, payload: bytes) -> None:
        if not payload:
            self.control = None
            self.log("warn", "control document removed: every write is refused")
            return
        try:
            doc = json.loads(payload)
        except ValueError:
            self.log("error", "control document is not JSON: ignored, writes refused")
            self.control = None
            return
        errs = self.validate_schema("control/control-config.schema.json", doc) if isinstance(doc, dict) else ["not an object"]
        if not errs and doc["source_id"] != self.env.source_id:
            errs = [f"source_id {doc['source_id']} does not match {self.env.source_id}"]
        if errs:
            self.control = None
            self.log("error", "control document invalid: writes refused", errors=errs[:5])
            self.event("control.invalid", "high", "Control document invalid; every write is refused", attrs={"errors": errs[:5]})
            return
        self.control = {**doc, "_points": {p["tag_id"]: p for p in doc["points"]}}
        self.log("info", "control document", revision=doc["revision"], enabled=doc["enabled"], points=len(doc["points"]))

    # ------------------------------------------------------------ admin op write
    async def _dispatch(self, op: str, args: dict) -> dict:
        if op == "write":
            return await self.write(args)
        if op == "get_diagnostics":
            out = await super()._dispatch(op, args)
            out["control"] = {"enabled": bool(self.control and self.control["enabled"]), "revision": (self.control or {}).get("revision"),
                              "points": len((self.control or {}).get("points", [])), **self.writes}
            return out
        return await super()._dispatch(op, args)

    def _refuse(self, args: dict, code: str, why: str, requested_by: str | None = None) -> None:
        self.writes["refused"] += 1
        self.event("control.refused", "medium", f"Write refused: {why}", tag=args.get("tag_id") if isinstance(args.get("tag_id"), str) else None,
                   attrs={"command_id": args.get("command_id"), "value": args.get("value"), "reason": args.get("reason"),
                          "requested_by": requested_by, "why": why})
        raise ConnectorError(code, why)

    async def write(self, args: dict, requested_by: str | None = None) -> dict:
        requested_by = requested_by or args.get("_requested_by")
        args = {k: v for k, v in args.items() if not k.startswith("_")}
        errs = self.validate_schema("control/control-request.schema.json", args)
        if errs:
            self._refuse(args, "CFG_INVALID", "; ".join(errs)[:300], requested_by)
        ctl = self.control
        if not ctl or not ctl["enabled"]:
            self._refuse(args, "OP_FORBIDDEN", "control is not enabled for this source", requested_by)
        now = time.time()
        exp = _ts(args["expires"])
        if exp <= now:
            self._refuse(args, "OP_FORBIDDEN", "the command has expired", requested_by)
        if exp > now + self.MAX_SKEW_S:
            self._refuse(args, "OP_FORBIDDEN", "the command expires too far ahead", requested_by)
        self._seen = {k: t for k, t in self._seen.items() if t > now - 3600}
        if args["command_id"] in self._seen:
            self._refuse(args, "OP_FORBIDDEN", "this command has already been received", requested_by)
        self._seen[args["command_id"]] = now
        cp = ctl["_points"].get(args["tag_id"])
        point = self.table.points.get(args["tag_id"]) if self.table else None
        if cp is None:
            self._refuse(args, "POINT_NOT_FOUND", f"{args['tag_id']} is not writable (not in the control document)", requested_by)
        if point is None:
            self._refuse(args, "POINT_NOT_FOUND", f"{args['tag_id']} is not a point of this source", requested_by)
        value = self.check_value(args, point, cp, requested_by)
        async with self._write_lock:
            try:
                res = await self.c.write(point, value, {**cp, "select_timeout_ms": cp.get("select_timeout_ms", ctl.get("select_timeout_ms", 10000))})
            except ConnectorError as exc:
                if exc.code in REFUSALS:                # the connector refused it before sending anything
                    self._refuse(args, exc.code, exc.message, requested_by)
                self.writes["failed"] += 1
                self.event("control.failed", "high", f"Write failed: {exc.message}", tag=args["tag_id"],
                           attrs={"command_id": args["command_id"], "value": value, "reason": args["reason"], "requested_by": requested_by,
                                  "code": exc.code})
                raise
        self.writes["executed"] += 1
        self.event("control.executed", "info", f"{args['tag_id']} set to {value}", tag=args["tag_id"],
                   attrs={"command_id": args["command_id"], "value": value, "reason": args["reason"], "requested_by": requested_by,
                          "readback": res.get("readback"), "steps": res.get("steps")})
        self.log("info", "write executed", tag=args["tag_id"], value=value, requested_by=requested_by, command_id=args["command_id"])
        return {"tag_id": args["tag_id"], "value": value, "readback": res.get("readback"), "steps": res.get("steps", []), "command_id": args["command_id"]}

    def check_value(self, args: dict, point, cp: dict, requested_by) -> Any:
        v, dt = args["value"], point.data_type
        if cp.get("call"):
            if not isinstance(v, list) or len(v) > 32:
                self._refuse(args, "TYPE_MISMATCH", "a method call takes a list of arguments (at most 32)", requested_by)
            return v
        if dt == "bool":
            if not isinstance(v, bool):
                self._refuse(args, "TYPE_MISMATCH", f"{point.tag_id} takes true or false", requested_by)
        elif dt == "enum":
            if not isinstance(v, (bool, int)):
                self._refuse(args, "TYPE_MISMATCH", f"{point.tag_id} takes one of its states", requested_by)
        elif dt == "string":
            if not isinstance(v, str) or len(v) > 1000:
                self._refuse(args, "TYPE_MISMATCH", f"{point.tag_id} takes text", requested_by)
        else:
            if isinstance(v, bool) or not isinstance(v, (int, float)):
                self._refuse(args, "TYPE_MISMATCH", f"{point.tag_id} takes a number", requested_by)
            if dt.startswith(("int", "uint")) and float(v) != int(v):
                self._refuse(args, "TYPE_MISMATCH", f"{point.tag_id} takes a whole number", requested_by)
            if "min" in cp and v < cp["min"] or "max" in cp and v > cp["max"]:
                self._refuse(args, "OP_FORBIDDEN", f"{v} is outside {cp.get('min', '-inf')} .. {cp.get('max', 'inf')}", requested_by)
        if "values" in cp and v not in cp["values"]:
            self._refuse(args, "OP_FORBIDDEN", f"{v} is not one of {cp['values']}", requested_by)
        return int(v) if dt.startswith(("int", "uint")) else v

    async def on_admin(self, payload: bytes) -> None:
        # keep who asked: requested_by is outside args in the admin request
        try:
            req = json.loads(payload)
            if req.get("op") == "write" and isinstance(req.get("args"), dict):
                req["args"]["_requested_by"] = req.get("requested_by")
                payload = json.dumps(req).encode()
        except (ValueError, TypeError):
            pass
        await super().on_admin(payload)


def run_control(connector) -> None:
    """Entry point of a control image: python -m modbus_control"""
    sys.exit(asyncio.run(ControlRuntime(connector).main()))
