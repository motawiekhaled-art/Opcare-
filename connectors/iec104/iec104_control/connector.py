"""IEC 104 control: commands for the points the control document lists.

- Direct execute: activation (S/E = 0), the station's confirmation, then its termination.
- Select-before-operate (mode 'sbo'): select (S/E = 1) and its confirmation, then execute within the select timeout,
  its confirmation and its termination. A negative confirmation at either step stops the command; an execute is never
  sent without a positive select.
- Commands go to the control document's `command` address {ioa, ca?, type?, qu?}. Without one, they go to the point's
  own IOA, with the command type that matches its monitored type (single point -> single command, double point ->
  double command, measured values -> set-points of the same kind).
- Read-back: a read command on the point's own IOA after the termination. Stations without read support give None.
- No clock synchronisation and no other command type: the control guard allows exactly the five command types, and
  the read-only requests.
"""
from __future__ import annotations

import asyncio
import time

from opcare_connector_sdk import ConnectorError, Point
from opcare_control import ControlGuard

from iec104_connector import asdu as A
from iec104_connector import apci as P
from iec104_connector.client import Iec104Client
from iec104_connector.connector import Iec104Connector, tls_context, zone

from . import commands as C


class Iec104ControlClient(Iec104Client):
    def __init__(self, *a, **kw):
        super().__init__(*a, **kw)
        self.cmd_wait: dict[tuple, asyncio.Queue] = {}
        self._selects: dict[tuple, float] = {}               # (ca, ioa, type) -> when the station confirmed the select

    async def send_asdu(self, asdu: bytes, name: str | None = None) -> None:
        self.guard.check(name or A.guard_name(asdu))         # spec 12 rule 1: commands carry their control request name
        while P.seq_distance(self.ack, self.vs) >= self.k:
            self.window.clear()
            done = asyncio.ensure_future(self.closed.wait())
            win = asyncio.ensure_future(self.window.wait())
            await asyncio.wait({done, win}, timeout=self.t1, return_when=asyncio.FIRST_COMPLETED)
            done.cancel()
            win.cancel()
            if self.closed.is_set():
                raise self.close_reason or ConnectorError("CONN_CLOSED", "connection closed")
        self._write(P.i_frame(self.vs, self.vr, asdu))
        self.sent.append((self.vs, time.monotonic()))
        self.vs = (self.vs + 1) % P.MOD
        self.recv_unacked, self.first_unacked_rx = 0, None
        self.stats["i_tx"] += 1

    def _dispatch(self, a: A.Asdu) -> None:
        if a.type_id in C.NAMES:
            q = self.cmd_wait.get((a.ca, a.ioa, a.type_id))
            if q is not None:
                q.put_nowait(a)
            self.stats["asdus"] += 1
            return
        super()._dispatch(a)

    async def command(self, tid: int, ca: int, ioa: int, value, select: bool, qu: int, timeout: float) -> list[str]:
        """One activation and its answers. Returns the causes seen; raises when the station refuses or is silent."""
        q: asyncio.Queue = asyncio.Queue()
        self.cmd_wait[(ca, ioa, tid)] = q
        mode = "SELECT" if select else ("EXECUTE" if self._selected(ca, ioa, tid) else "DIRECT")
        seen = []
        try:
            await self.send_asdu(C.build(tid, ca, ioa, value, select, qu, self.oa), f"{C.NAMES[tid]}:{mode}")
            end = asyncio.get_running_loop().time() + timeout
            while True:
                left = end - asyncio.get_running_loop().time()
                try:
                    a = await asyncio.wait_for(q.get(), max(left, 0.01))
                except asyncio.TimeoutError:
                    if seen and not select:                  # confirmed; no termination in time: done
                        return seen
                    raise ConnectorError("TIMEOUT", f"no confirmation of the {mode.lower()} from the station") from None
                if a.negative:
                    raise ConnectorError("PROTOCOL_ERROR", f"the station refused the {mode.lower()} ({A.cot_name(a.cot)})")
                seen.append(A.cot_name(a.cot))
                if a.cot == A.ACTCON and select:
                    self._selects[(ca, ioa, tid)] = time.monotonic()
                    return seen
                if a.cot == A.ACTTERM:
                    return seen
                if a.cot == A.ACTCON:
                    end = min(end, asyncio.get_running_loop().time() + 2.0)      # wait a little for the termination
        finally:
            self.cmd_wait.pop((ca, ioa, tid), None)
            if not select:
                self._selects.pop((ca, ioa, tid), None)

    def _selected(self, ca, ioa, tid) -> bool:
        return (ca, ioa, tid) in self._selects


class Iec104ControlConnector(Iec104Connector):
    def _make_client(self, config: dict, host: dict, on_asdu=None) -> Iec104Client:
        conn = config["connection"]
        tls = conn.get("tls") or {}
        ctx = None
        if tls.get("enabled"):
            ctx = tls_context(self.secret(tls["ca_cert_ref"]) if tls.get("ca_cert_ref") else None,
                              self.secret(tls["client_cert_ref"]) if tls.get("client_cert_ref") else None,
                              self.secret(tls["client_key_ref"]) if tls.get("client_key_ref") else None,
                              tls.get("insecure_skip_verify", False))
        c = Iec104ControlClient(host["host"], host.get("port", 2404), ControlGuard.for_protocol("iec104", on_block=self._blocked),
                                k=conn.get("k", 12), w=conn.get("w", 8), t0=conn.get("t0_s", 30), t1=conn.get("t1_s", 15),
                                t2=conn.get("t2_s", 10), t3=conn.get("t3_s", 20), oa=conn.get("originator_address", 0),
                                tls=ctx, tz=zone(conn.get("device_time_zone", "UTC")), on_asdu=on_asdu)
        return c

    def _target(self, point: Point, ctl: dict) -> tuple[int, int, int, int]:
        cmd = ctl.get("command") or {}
        ca, ioa = cmd.get("ca", point.address["ca"]), cmd.get("ioa", point.address["ioa"])
        if cmd.get("type"):
            if cmd["type"] not in C.IDS:
                raise ConnectorError("OP_UNSUPPORTED", f"command type {cmd['type']} is not one this connector sends")
            tid = C.IDS[cmd["type"]]
        else:
            mon = point.address.get("type")
            fam = A.family(mon) if mon else {"bool": "SP"}.get(point.data_type, "NC")
            if fam not in C.FOR_FAMILY:
                raise ConnectorError("OP_UNSUPPORTED", f"{point.tag_id}: no command sets a {fam} point; give the command type")
            tid = C.FOR_FAMILY[fam]
        return ca, ioa, tid, int(cmd.get("qu", 0))

    async def write(self, point: Point, value, ctl: dict) -> dict:
        ca, ioa, tid, qu = self._target(point, ctl)
        if tid == 46 and not isinstance(value, bool) and value in (1, 2):
            value = value == 2                                # a double point's own values: 1 off, 2 on
        if tid in (45, 46) and not isinstance(value, bool):
            raise ConnectorError("TYPE_MISMATCH", f"{C.NAMES[tid]} takes true or false")
        if tid in (48, 49, 50) and isinstance(value, bool):
            raise ConnectorError("TYPE_MISMATCH", f"{C.NAMES[tid]} takes a number")
        raw = value if isinstance(value, bool) else (float(value) - point.offset) / (point.gain or 1.0)
        try:
            C.build(tid, ca, ioa, raw, False, qu)
        except ValueError as exc:
            raise ConnectorError("TYPE_MISMATCH", str(exc)) from None
        c = self.client
        if c is None or c.closed.is_set() or self.state != "connected":
            raise ConnectorError("CONN_CLOSED", "not connected to the station")
        timeout = max(c.t1, 5)
        steps = []
        if ctl.get("mode") == "sbo":
            seen = await c.command(tid, ca, ioa, raw, True, qu, timeout)
            steps.append(f"{C.NAMES[tid]}:SELECT ({', '.join(seen)})")
            seen = await c.command(tid, ca, ioa, raw, False, qu, timeout)
            steps.append(f"{C.NAMES[tid]}:EXECUTE ({', '.join(seen)})")
        else:
            seen = await c.command(tid, ca, ioa, raw, False, qu, timeout)
            steps.append(f"{C.NAMES[tid]}:DIRECT ({', '.join(seen)})")
        out = {"steps": steps, "readback": None}
        if ctl.get("readback", True):
            a = await c.read(point.address["ca"], point.address["ioa"], timeout=3)
            if a is not None and a.objects:
                o = a.objects[0]
                out["readback"], _q, _f = point.convert(o.value)
                out["steps"].append("C_RD_NA_1")
        return out
