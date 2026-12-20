"""OPC UA control: writes the Value attribute of the variables the control document lists, or calls the method the
control document names for a point.

- Write: the variable's current value is read first (Read is a read-only request) and the new value is sent with the
  same built-in type, so a Float stays a Float and an Int16 an Int16. The value carries no timestamps (servers set
  them). The server's status for the write decides: anything but Good fails the command (Bad_NotWritable,
  Bad_UserAccessDenied, Bad_TypeMismatch, Bad_OutOfRange ...).
- Call: the point's control entry has `call` {object_node, method_node}; the value is the list of input arguments,
  each sent as Double, Boolean, Int64 or String by its JSON type, unless the method's InputArguments say otherwise
  (not read here: give numbers the server accepts). The output arguments are returned as the read-back.
- No other service: the control guard allows Write and Call on top of the read allow-list, never AddNodes,
  DeleteNodes, HistoryUpdate or TransferSubscriptions.
"""
from __future__ import annotations

from opcare_connector_sdk import ConnectorError, Point
from opcare_control import ControlGuard

from opcua_connector import uabin as U
from opcua_connector.client import ATTR_VALUE, UaClient, UaServiceError, status_name
from opcua_connector.connector import OpcUaConnector
from opcua_connector.uabin import DataValue, NodeId, Variant

from .services import registered

INT_TYPES = {U.SBYTE: (-128, 127), U.BYTE: (0, 255), U.INT16: (-32768, 32767), U.UINT16: (0, 65535),
             U.INT32: (-2**31, 2**31 - 1), U.UINT32: (0, 2**32 - 1), U.INT64: (-2**63, 2**63 - 1), U.UINT64: (0, 2**64 - 1)}


def variant_like(current: Variant | None, value) -> Variant:
    t = current.type if current and current.type else None
    if t is None:
        t = U.BOOLEAN if isinstance(value, bool) else U.DOUBLE if isinstance(value, (int, float)) else U.STRING
    if t == U.BOOLEAN:
        if not isinstance(value, bool):
            raise ConnectorError("TYPE_MISMATCH", "the variable is a Boolean")
        return Variant(t, value)
    if t in INT_TYPES:
        if isinstance(value, bool) or not isinstance(value, (int, float)) or float(value) != int(value):
            raise ConnectorError("TYPE_MISMATCH", f"the variable is a {U.TYPE_NAMES.get(t)}: give a whole number")
        lo, hi = INT_TYPES[t]
        if not lo <= int(value) <= hi:
            raise ConnectorError("TYPE_MISMATCH", f"{value} does not fit {U.TYPE_NAMES.get(t)}")
        return Variant(t, int(value))
    if t in (U.FLOAT, U.DOUBLE):
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            raise ConnectorError("TYPE_MISMATCH", "the variable takes a number")
        return Variant(t, float(value))
    if t == U.STRING:
        return Variant(t, str(value))
    raise ConnectorError("OP_UNSUPPORTED", f"writing a {U.TYPE_NAMES.get(t, t)} is not supported")


def argument(v) -> Variant:
    if isinstance(v, bool):
        return Variant(U.BOOLEAN, v)
    if isinstance(v, int):
        return Variant(U.INT64, v)
    if isinstance(v, float):
        return Variant(U.DOUBLE, v)
    if isinstance(v, str):
        return Variant(U.STRING, v)
    raise ConnectorError("TYPE_MISMATCH", "method arguments are numbers, true / false or text")


class OpcUaControlConnector(OpcUaConnector):
    def _client(self, config: dict) -> UaClient:
        c = super()._client(config)
        c.guard = ControlGuard.for_protocol("opcua", on_block=self._blocked)    # Write and Call on top of the reads
        return c

    async def write(self, point: Point, value, ctl: dict) -> dict:
        c = self.client
        if c is None or self.state != "connected":
            raise ConnectorError("CONN_CLOSED", "no session with the server")
        try:
            with registered():
                return await self._write(c, point, value, ctl)
        except UaServiceError as exc:
            raise exc.as_connector_error() from None

    async def _write(self, c, point: Point, value, ctl: dict) -> dict:
        if ctl.get("call"):
            obj, meth = NodeId.parse(ctl["call"]["object_node"]), NodeId.parse(ctl["call"]["method_node"])
            res = await c.request("CallRequest", {"methods_to_call": [{"object_id": c.resolve(obj), "method_id": c.resolve(meth),
                                                                       "input_arguments": [argument(a) for a in value]}]})
            r = (res.get("results") or [{}])[0]
            if r.get("status_code", 0) & 0x80000000:
                raise ConnectorError("PROTOCOL_ERROR", f"the server refused the call: {status_name(r['status_code'])}")
            outs = [o.value for o in (r.get("output_arguments") or [])]
            return {"steps": ["Call"], "readback": outs}
        node = NodeId.parse((ctl.get("command") or {}).get("node_id") or point.address["node_id"])
        current = (await c.read([node]))[0]
        raw = value if isinstance(value, (bool, str)) else (float(value) - point.offset) / (point.gain or 1.0)
        var = variant_like(current.value, raw)
        res = await c.request("WriteRequest", {"nodes_to_write": [{"node_id": c.resolve(node), "attribute_id": ATTR_VALUE,
                                                                   "value": DataValue(var)}]})
        st = (res.get("results") or [0x80000000])[0]
        if st & 0x80000000:
            raise ConnectorError("PROTOCOL_ERROR", f"the server refused the write: {status_name(st)}")
        out = {"steps": ["Read", "Write"], "readback": None}
        if ctl.get("readback", True):
            dv = (await c.read([node]))[0]
            if dv.value is not None and not (dv.status & 0x80000000):
                out["readback"], _q, _f = point.convert(dv.value.value)
            out["steps"].append("Read")
        return out
