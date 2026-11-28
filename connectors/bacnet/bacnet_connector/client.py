"""Asyncio BACnet/IP client: one UDP socket for all devices, confirmed requests with invoke ids, retries, reassembly
of segmented answers (one segment per window, acknowledged with SegmentACK), routed devices (DNET/DADR), and COV
notifications (unconfirmed, or confirmed and answered with SimpleACK).

Every outgoing APDU passes the read-only guard first (spec 12 and 15.10).
"""
from __future__ import annotations

import asyncio
import socket
from dataclasses import dataclass

from opcare_connector_sdk import ConnectorError, ReadOnlyGuard

from . import apdu as A
from . import tags as T


@dataclass(frozen=True)
class Peer:
    host: str
    port: int = 47808
    network: int | None = None
    mac: bytes | None = None

    def __str__(self) -> str:
        via = f" network {self.network} MAC {self.mac.hex()}" if self.network is not None else ""
        return f"{self.host}:{self.port}{via}"


class BacnetError(Exception):
    """Error PDU, Reject or Abort from the device."""

    def __init__(self, kind: str, error_class: int | None = None, error_code: int | None = None, reason: int | None = None):
        self.kind, self.error_class, self.error_code, self.reason = kind, error_class, error_code, reason
        super().__init__(self.text)

    @property
    def text(self) -> str:
        if self.kind == "error":
            return f"{A.ERROR_CLASSES.get(self.error_class, self.error_class)}:{A.ERROR_CODES.get(self.error_code, self.error_code)}"
        names = A.REJECT_REASONS if self.kind == "reject" else A.ABORT_REASONS
        return f"{self.kind} {names.get(self.reason, self.reason)}"


class _Pending:
    def __init__(self, loop: asyncio.AbstractEventLoop, service: int):
        self.service = service
        self.future = loop.create_future()
        self.segments: dict[int, bytes] = {}
        self.next_seq = 0
        self.progress = loop.create_future()          # set when a segment arrives (restarts the timeout)


class _Protocol(asyncio.DatagramProtocol):
    def __init__(self, client: "BacnetClient"):
        self.client = client

    def datagram_received(self, data: bytes, addr) -> None:
        self.client._received(data, addr)

    def error_received(self, exc) -> None:                 # ICMP port unreachable etc.: the request times out
        pass


class BacnetClient:
    def __init__(self, guard: ReadOnlyGuard, *, local_host: str = "0.0.0.0", local_port: int = 0, timeout: float = 3.0,
                 retries: int = 2, on_cov=None, max_apdu: int = 1476):
        self.guard, self.local_host, self.local_port = guard, local_host, local_port
        self.timeout, self.retries, self.on_cov, self.max_apdu = timeout, retries, on_cov, max_apdu
        self.transport = None
        self.invoke = 0
        self.pending: dict[tuple[str, int], _Pending] = {}
        self.addresses: dict[str, str] = {}               # host name -> IP
        self.stats = {"requests": 0, "retries": 0, "timeouts": 0, "segments": 0, "cov_notifications": 0,
                      "errors": 0, "rejects": 0, "aborts": 0, "bad_datagrams": 0}

    # ------------------------------------------------------------ socket
    async def open(self) -> None:
        loop = asyncio.get_running_loop()
        try:
            self.transport, _ = await loop.create_datagram_endpoint(
                lambda: _Protocol(self), local_addr=(self.local_host, self.local_port), family=socket.AF_INET)
        except OSError as exc:
            raise ConnectorError("CONN_REFUSED", f"cannot use UDP port {self.local_port}: {exc.strerror or exc}") from None

    async def close(self) -> None:
        if self.transport:
            self.transport.close()
            self.transport = None
        for p in self.pending.values():
            if not p.future.done():
                p.future.set_exception(ConnectorError("CONN_CLOSED", "client closed"))
                p.future.exception()
        self.pending.clear()

    @property
    def port(self) -> int:
        return self.transport.get_extra_info("sockname")[1] if self.transport else 0

    async def _ip(self, host: str) -> str:
        if host not in self.addresses:
            try:
                infos = await asyncio.get_running_loop().getaddrinfo(host, None, family=socket.AF_INET, type=socket.SOCK_DGRAM)
            except OSError as exc:
                raise ConnectorError("ADDR_INVALID", f"cannot resolve {host}: {exc.strerror or exc}") from None
            self.addresses[host] = infos[0][4][0]
        return self.addresses[host]

    def _send(self, ip: str, peer: Peer, apdu: bytes, expecting_reply: bool) -> None:
        self.guard.check(A.guard_name(apdu))                   # spec 12: checked before anything is sent
        if self.transport is None:
            raise ConnectorError("CONN_CLOSED", "BACnet client is not open")
        mac = peer.mac if peer.network is not None else None
        self.transport.sendto(A.bvlc(A.npdu(apdu, peer.network, mac, expecting_reply)), (ip, peer.port))

    # ------------------------------------------------------------ requests
    def _invoke_id(self, ip: str) -> int:
        for _ in range(256):
            self.invoke = (self.invoke + 1) % 256
            if (ip, self.invoke) not in self.pending:
                return self.invoke
        raise ConnectorError("DEVICE_BUSY", "256 requests outstanding")

    async def request(self, peer: Peer, service: int, data: bytes) -> bytes:
        """Sends a confirmed request and returns the service data of the (reassembled) ComplexACK, or b"" for a
        SimpleACK. Raises BacnetError for Error, Reject and Abort answers, CONN_TIMEOUT when nothing comes back."""
        ip = await self._ip(peer.host)
        invoke = self._invoke_id(ip)
        p = _Pending(asyncio.get_running_loop(), service)
        self.pending[(ip, invoke)] = p
        apdu = A.confirmed_request(invoke, service, data, self.max_apdu)
        try:
            for attempt in range(self.retries + 1):
                if attempt:
                    self.stats["retries"] += 1
                self._send(ip, peer, apdu, True)
                self.stats["requests"] += 1
                while True:                                 # each arriving segment restarts the wait
                    p.progress = asyncio.get_running_loop().create_future()
                    done, _ = await asyncio.wait({p.future, p.progress}, timeout=self.timeout,
                                                 return_when=asyncio.FIRST_COMPLETED)
                    if p.future in done:
                        return p.future.result()
                    if not done:
                        break
                if p.segments:                              # lost in the middle of a segmented answer: no retry
                    break
            self.stats["timeouts"] += 1
            raise ConnectorError("CONN_TIMEOUT", f"no answer from BACnet device {peer} within "
                                                 f"{self.timeout * 1000:.0f} ms ({self.retries + 1} attempt(s))")
        finally:
            self.pending.pop((ip, invoke), None)

    async def read_property(self, peer: Peer, obj_type: int, instance: int, prop: int,
                            index: int | None = None) -> list:
        data = await self.request(peer, A.READ_PROPERTY, A.read_property(obj_type, instance, prop, index))
        return A.parse_read_property_ack(data).values

    async def read_multiple(self, peer: Peer, specs) -> list[A.ObjectResult]:
        data = await self.request(peer, A.READ_PROPERTY_MULTIPLE, A.read_property_multiple(specs))
        return A.parse_read_property_multiple_ack(data)

    async def subscribe_cov(self, peer: Peer, pid: int, obj_type: int, instance: int, confirmed: bool,
                            lifetime: int) -> None:
        await self.request(peer, A.SUBSCRIBE_COV, A.subscribe_cov(pid, obj_type, instance, confirmed, lifetime))

    async def cancel_cov(self, peer: Peer, pid: int, obj_type: int, instance: int) -> None:
        await self.request(peer, A.SUBSCRIBE_COV, A.subscribe_cov(pid, obj_type, instance))

    # ------------------------------------------------------------ receiving
    def _received(self, data: bytes, addr) -> None:
        try:
            fn, npdu_bytes, original = A.parse_bvlc(data)
            if fn not in (0x0A, 0x0B, 0x04):
                return                                       # BVLC-Result and BBMD functions: nothing to do
            n = A.parse_npdu(npdu_bytes)
            if n.network_message is not None or not n.apdu:
                return                                       # network-layer messages (router announcements)
            a = A.parse_apdu(n.apdu)
        except (A.ApduError, T.TagError, IndexError):
            self.stats["bad_datagrams"] += 1
            return
        ip, port = original or (addr[0], addr[1])
        source = Peer(ip, port, n.snet, bytes(n.sadr) if n.sadr is not None else None)
        if a.type in (A.UNCONFIRMED, A.CONFIRMED):
            self._service_request(a, ip, source)
            return
        p = self.pending.get((ip, a.invoke)) or self.pending.get((addr[0], a.invoke))
        if p is None or p.future.done():
            return
        if a.type == A.SIMPLE_ACK:
            p.future.set_result(b"")
        elif a.type == A.COMPLEX_ACK:
            if not a.segmented:
                p.future.set_result(a.data)
                return
            self.stats["segments"] += 1
            if a.seq != p.next_seq:                          # lost or duplicate segment: ask again from the last good
                self._send(ip, source, A.segment_ack(a.invoke, (p.next_seq - 1) % 256, 1, nak=True), False)
                return
            p.segments[a.seq] = a.data
            p.next_seq = (p.next_seq + 1) % 256
            self._send(ip, source, A.segment_ack(a.invoke, a.seq, 1), False)
            if not p.progress.done():
                p.progress.set_result(True)
            if not a.more:
                p.future.set_result(b"".join(p.segments[k] for k in sorted(p.segments)))
        elif a.type == A.ERROR:
            self.stats["errors"] += 1
            p.future.set_exception(BacnetError("error", *a.error))
        elif a.type == A.REJECT:
            self.stats["rejects"] += 1
            p.future.set_exception(BacnetError("reject", reason=a.reason))
        elif a.type == A.ABORT:
            self.stats["aborts"] += 1
            p.future.set_exception(BacnetError("abort", reason=a.reason))

    def _service_request(self, a: A.Apdu, ip: str, source: Peer) -> None:
        if a.service == (A.CONFIRMED_COV_NOTIFICATION if a.type == A.CONFIRMED else A.UNCONFIRMED_COV_NOTIFICATION):
            try:
                note = A.parse_cov_notification(a.data)
            except (A.ApduError, T.TagError, IndexError):
                self.stats["bad_datagrams"] += 1
                return
            if a.type == A.CONFIRMED:                        # the only answer the client ever sends to a device
                self._send(ip, source, A.simple_ack(a.invoke, a.service), False)
            self.stats["cov_notifications"] += 1
            if self.on_cov:
                self.on_cov(source, note)
        # every other request from a device (Who-Is, I-Am, time sync, writes ...) is ignored: the client serves nothing
