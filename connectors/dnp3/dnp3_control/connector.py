"""DNP3 control: control relay output blocks (g12v1) and analog output blocks (g41) for the points the control
document lists.

- Select-before-operate (mode 'sbo'): SELECT with the object, the outstation's echo with status SUCCESS, then OPERATE
  with the same object and a new sequence number, within the select timeout. Direct (mode 'direct'): DIRECT_OPERATE.
  A status other than SUCCESS stops the command (LOCAL, NO_SELECT, NOT_AUTHORIZED ...), and nothing is operated
  without a successful select.
- Target: the control document's `command` {index, group: 12|41, variation?}. Without it, a binary output status
  point (binary_output_status, group 10) is controlled by a CROB at its own index and an analog output status point
  (analog_output_status, group 40) by an analog
  output block (variation 1 for integers, 3 for floats).
- Booleans on a CROB: latch on / latch off. With pulse_ms: pulse on for that time (true only). With command
  `trip_close: true`: CLOSE or TRIP pulse (true = close).
- Read-back: a READ of the point after the command.
- Nothing else: no WRITE beyond the read-only connector's restart-bit clear, no freeze, no time set, no cold or warm
  restart (the control guard allows FC3, FC4 and FC5 on top of the read allow-list).
"""
from __future__ import annotations

import asyncio
import time

from opcare_connector_sdk import ConnectorError, Point
from opcare_control import ControlGuard

from dnp3_connector import app as A
from dnp3_connector.connector import Dnp3Connector, tls_context
from dnp3_connector.master import Dnp3Master

from . import objects as O


class _Keep:
    """Wraps the link-layer reassembly to keep each response fragment's bytes (the echoed control objects)."""

    def __init__(self, inner, sink: dict):
        self.inner, self.sink = inner, sink

    def add(self, data):
        frag = self.inner.add(data)
        if frag is not None and len(frag) >= 2 and frag[1] == A.FC_RESPONSE:
            self.sink[frag[0] & 0x0F] = frag
        return frag

    def __getattr__(self, k):
        return getattr(self.inner, k)


class Dnp3ControlMaster(Dnp3Master):
    def __init__(self, *a, **kw):
        super().__init__(*a, **kw)
        self.raw: dict[int, bytes] = {}
        self.reasm = _Keep(self.reasm, self.raw)

    async def _exchange(self, build) -> list[A.Fragment]:
        """Dnp3Master.request without taking the lock (the caller holds it), so that SELECT and OPERATE go out back
        to back with consecutive sequence numbers and no poll between them (IEEE 1815 4.4.4.4.2)."""
        seq = self.aseq
        self.aseq = (self.aseq + 1) & 0x0F
        frag = build(seq)
        self._guard_fragment(frag)                       # spec 12 rule 1
        while not self.pending.empty():
            self.pending.get_nowait()
        self._send_fragment(frag)
        self.stats["requests"] += 1
        out = []
        while True:
            try:
                item = await asyncio.wait_for(self.pending.get(), self.timeout)
            except asyncio.TimeoutError:
                self.stats["timeouts"] += 1
                raise ConnectorError("TIMEOUT", f"no answer from outstation {self.outstation}") from None
            if isinstance(item, Exception):
                raise item
            if item.seq != seq:
                continue
            out.append(item)
            if item.con:
                self.send_confirm(item.seq, False)
            if item.fin:
                return out

    async def _one(self, fc: int, group: int, variation: int, index: int, obj: bytes) -> tuple[int, str]:
        seen = {}

        def build(seq):
            seen["seq"] = seq
            return O.request(fc, seq, group, variation, index, obj)
        await self._exchange(build)
        frag = self.raw.pop(seen["seq"], None)
        if frag is None:
            raise ConnectorError("PROTOCOL_ERROR", "the outstation's answer could not be read")
        try:
            _iin, g, i, status = O.echo_status(frag)
        except ValueError as exc:
            raise ConnectorError("PROTOCOL_ERROR", f"the outstation did not echo the control: {exc}") from None
        if (g, i) != (group, index):
            raise ConnectorError("PROTOCOL_ERROR", "the outstation echoed another object")
        return status, O.STATUS.get(status, f"STATUS_{status}")

    async def control(self, sbo: bool, group: int, variation: int, index: int, obj: bytes, select_timeout_s: float) -> list:
        """[(function name, status, status name)]: SELECT then OPERATE under one lock, or DIRECT_OPERATE."""
        async with self.lock:
            if not sbo:
                st, name = await self._one(O.FC_DIRECT_OPERATE, group, variation, index, obj)
                return [("DIRECT_OPERATE", st, name)]
            t0 = time.monotonic()
            st, name = await self._one(O.FC_SELECT, group, variation, index, obj)
            out = [("SELECT", st, name)]
            if st != 0:
                return out
            if time.monotonic() - t0 > select_timeout_s:
                raise ConnectorError("TIMEOUT", "the select took longer than the select timeout; not operated")
            st, name = await self._one(O.FC_OPERATE, group, variation, index, obj)
            return out + [("OPERATE", st, name)]


class Dnp3ControlConnector(Dnp3Connector):
    def _make_master(self, config: dict, on_unsolicited=None) -> Dnp3Master:
        conn = config["connection"]
        tls = conn.get("tls") or {}
        ctx = None
        if tls.get("enabled"):
            ctx = tls_context(self.secret(tls["ca_cert_ref"]) if tls.get("ca_cert_ref") else None,
                              self.secret(tls["client_cert_ref"]) if tls.get("client_cert_ref") else None,
                              self.secret(tls["client_key_ref"]) if tls.get("client_key_ref") else None,
                              tls.get("insecure_skip_verify", False))
        return Dnp3ControlMaster(conn["host"], conn.get("port", 20000), conn.get("master_address", 1), conn["outstation_address"],
                                 ControlGuard.for_protocol("dnp3", on_block=self._blocked),
                                 conn.get("response_timeout_ms", 5000) / 1000, conn.get("keep_alive_s", 60), ctx, on_unsolicited)

    def _object(self, point: Point, value, ctl: dict) -> tuple[int, int, int, bytes]:
        cmd = ctl.get("command") or {}
        group = cmd.get("group") or {"binary_output_status": 12, "analog_output_status": 41}.get(point.address["group"])
        index = cmd.get("index", point.address["index"])
        if group not in (12, 41):
            raise ConnectorError("OP_UNSUPPORTED", f"{point.tag_id}: give the command's group (12 or 41) and index")
        if group == 12:
            if not isinstance(value, bool):
                raise ConnectorError("TYPE_MISMATCH", "a control relay output block takes true or false")
            if cmd.get("trip_close"):
                code = (O.CLOSE if value else O.TRIP) | O.PULSE_ON
                return 12, 1, index, O.crob(code, ctl.get("pulse_ms", 1000))
            if ctl.get("pulse_ms"):
                if not value:
                    raise ConnectorError("OP_FORBIDDEN", "a pulse output only takes true")
                return 12, 1, index, O.crob(O.PULSE_ON, ctl["pulse_ms"])
            return 12, 1, index, O.crob(O.LATCH_ON if value else O.LATCH_OFF)
        if isinstance(value, bool):
            raise ConnectorError("TYPE_MISMATCH", "an analog output takes a number")
        var = cmd.get("variation") or (3 if point.data_type == "float" else 1)
        if var not in O.AO:
            raise ConnectorError("OP_UNSUPPORTED", f"g41v{var} is not supported")
        raw = (float(value) - point.offset) / (point.gain or 1.0)
        try:
            return 41, var, index, O.analog(var, raw)
        except ValueError as exc:
            raise ConnectorError("TYPE_MISMATCH", str(exc)) from None

    async def write(self, point: Point, value, ctl: dict) -> dict:
        group, var, index, obj = self._object(point, value, ctl)
        m = self.master
        if m is None or m.closed.is_set() or self.state != "connected":
            raise ConnectorError("CONN_CLOSED", "not connected to the outstation")
        res = await m.control(ctl.get("mode") == "sbo", group, var, index, obj, ctl.get("select_timeout_ms", 10000) / 1000)
        steps = [f"{fn} g{group}v{var} #{index}: {name}" for fn, _st, name in res]
        fn, st, name = res[-1]
        if st != 0:
            raise ConnectorError("PROTOCOL_ERROR", f"the outstation refused the {fn.lower().replace('_', ' ')}: {name}")
        out = {"steps": steps, "readback": None}
        if ctl.get("readback", True):
            await asyncio.sleep(0.05)
            static = A.KINDS[point.address["group"]][0]
            frags = await m.read_points([(static, point.address["index"], point.address["index"])])
            for f in frags:
                for o in f.objects:
                    if getattr(o, "index", None) == point.address["index"] and not isinstance(o, tuple):
                        out["readback"], _q, _f = point.convert(o.value)
            steps.append("READ")
        return out
