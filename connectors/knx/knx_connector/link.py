"""KNXnet/IP links: tunnelling over UDP (one tunnel connection on a KNX IP interface or router) and routing
(the KNX IP multicast group). Both deliver received group telegrams to a callback and send A_GroupValue_Read only.

Every outgoing frame passes ReadOnlyGuard: CONNECT, CONNECTIONSTATE, DISCONNECT, DESCRIPTION, TUNNEL_ACK and
GROUP_READ are the whole list.
"""
from __future__ import annotations

import asyncio
import ipaddress
import socket
import struct
import time

from opcare_connector_sdk import ConnectorError, ReadOnlyGuard

from . import knxip as K


class _Proto(asyncio.DatagramProtocol):
    def __init__(self, owner):
        self.owner = owner

    def datagram_received(self, data, addr):
        self.owner._datagram(data, addr)

    def error_received(self, exc):
        self.owner._error(exc)


class Link:
    kind = "?"

    def __init__(self, guard: ReadOnlyGuard, on_telegram, on_lost=None, reads_per_s: float = 5.0):
        self.guard, self.on_telegram, self.on_lost = guard, on_telegram, on_lost
        self.transport: asyncio.DatagramTransport | None = None
        self.gap = 1.0 / max(0.1, reads_per_s)
        self._last_read = 0.0
        self._read_lock = asyncio.Lock()
        self.stats = {"telegrams": 0, "reads_sent": 0, "acks_sent": 0, "duplicates": 0, "bad_frames": 0, "secure_frames": 0}
        self.individual_address: int | None = None
        self.up = False

    def _error(self, exc):
        pass

    async def _pace(self) -> None:
        """Keep the bus load low: at most reads_per_s group reads (KNX TP1 carries about 50 telegrams/s)."""
        wait = self._last_read + self.gap - time.monotonic()
        if wait > 0:
            await asyncio.sleep(wait)
        self._last_read = time.monotonic()

    def _deliver(self, cemi: bytes) -> None:
        try:
            t = K.parse_cemi(cemi)
        except K.KnxIpError:
            self.stats["bad_frames"] += 1
            return
        if t.code == K.L_DATA_CON or not t.group:
            return
        self.stats["telegrams"] += 1
        self.on_telegram(t)

    def _lost(self, why: str) -> None:
        if self.up:
            self.up = False
            if self.on_lost:
                self.on_lost(why)


class TunnelLink(Link):
    """One KNXnet/IP tunnelling connection (link layer) over UDP (03_08_04)."""
    kind = "tunnel"

    def __init__(self, guard, on_telegram, host: str, port: int = K.PORT, nat: bool = True, on_lost=None,
                 reads_per_s: float = 5.0, heartbeat_s: float = 60.0, timeout_s: float = 3.0):
        super().__init__(guard, on_telegram, on_lost, reads_per_s)
        self.host, self.port, self.nat, self.heartbeat_s, self.timeout_s = host, port, nat, heartbeat_s, timeout_s
        self.server: tuple[str, int] = (host, port)
        self.channel = 0
        self.seq_out = 0
        self.seq_in = 0
        self._waiters: dict[tuple, asyncio.Future] = {}
        self._hb: asyncio.Task | None = None
        self.description: dict = {}

    # ---------------------------------------------------------------- socket
    async def _open_socket(self) -> None:
        loop = asyncio.get_running_loop()
        try:
            probe = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
            try:
                probe.connect((self.host, self.port))      # which local address routes to the interface
                self.local_ip, self.peer_ip = probe.getsockname()[0], probe.getpeername()[0]
            finally:
                probe.close()
            self.transport, _ = await loop.create_datagram_endpoint(lambda: _Proto(self), local_addr=("0.0.0.0", 0))
        except OSError as exc:
            raise ConnectorError("CONN_REFUSED", f"{self.host}:{self.port}: {exc}") from None

    def _local(self) -> tuple[str, int]:
        if self.nat:
            return ("0.0.0.0", 0)                    # "route back": answer to the address the request came from
        return (self.local_ip, self.transport.get_extra_info("sockname")[1])

    def _send(self, request: str, data: bytes, to: tuple[str, int] | None = None) -> None:
        self.guard.check(request)
        if self.transport is None:
            raise ConnectorError("CONN_CLOSED", "the KNXnet/IP link is closed")
        self.transport.sendto(data, to or (self.host, self.port))

    def _expect(self, key: tuple) -> asyncio.Future:
        f = asyncio.get_running_loop().create_future()
        self._waiters[key] = f
        return f

    async def _wait(self, key: tuple, fut: asyncio.Future, what: str, timeout: float | None = None):
        try:
            return await asyncio.wait_for(fut, timeout or self.timeout_s)
        except asyncio.TimeoutError:
            raise ConnectorError("CONN_TIMEOUT", f"{self.host}:{self.port}: no {what}") from None
        finally:
            self._waiters.pop(key, None)

    def _resolve(self, key: tuple, value) -> None:
        f = self._waiters.get(key)
        if f and not f.done():
            f.set_result(value)

    def _datagram(self, data: bytes, addr) -> None:
        if addr[0] not in (self.peer_ip, self.server[0]):
            self.stats["bad_frames"] += 1                  # only the interface we connected to is listened to
            return
        try:
            service, body = K.parse_frame(data)
        except K.KnxIpError:
            self.stats["bad_frames"] += 1
            return
        if service == K.DESCRIPTION_RESPONSE:
            self._resolve(("desc",), body)
        elif service == K.CONNECT_RESPONSE:
            self._resolve(("connect",), body)
        elif service == K.CONNECTIONSTATE_RESPONSE and len(body) >= 2:
            self._resolve(("state", body[0]), body[1])
        elif service == K.DISCONNECT_RESPONSE and len(body) >= 2:
            self._resolve(("disconnect", body[0]), body[1])
        elif service == K.TUNNELLING_ACK:
            try:
                c = K.parse_tunnelling(body)
            except K.KnxIpError:
                return
            if c.channel == self.channel:
                self._resolve(("ack", c.seq), c.status)
        elif service == K.TUNNELLING_REQUEST:
            self._on_tunnel_request(body)
        elif service == K.DISCONNECT_REQUEST and len(body) >= 1 and body[0] == self.channel and self.up:
            try:
                self._send("DISCONNECT", K.disconnect_response(self.channel), self.server)
            except ConnectorError:
                pass
            self._lost("the KNX IP interface closed the tunnel")
        elif service == K.SECURE_WRAPPER:
            self.stats["secure_frames"] += 1

    def _on_tunnel_request(self, body: bytes) -> None:
        try:
            c = K.parse_tunnelling(body)
        except K.KnxIpError:
            self.stats["bad_frames"] += 1
            return
        if c.channel != self.channel or not self.up:
            return
        if c.seq == self.seq_in:
            self._ack(c.seq)
            self.seq_in = (self.seq_in + 1) & 0xFF
            self._deliver(c.cemi)
        elif c.seq == (self.seq_in - 1) & 0xFF:          # repeated frame: acknowledge again, do not process twice
            self.stats["duplicates"] += 1
            self._ack(c.seq)
        else:
            self.stats["bad_frames"] += 1                 # out of sequence: the server repeats, then reconnects

    def _ack(self, seq: int) -> None:
        try:
            self._send("TUNNEL_ACK", K.tunnelling_ack(self.channel, seq), self.server)
            self.stats["acks_sent"] += 1
        except ConnectorError:
            pass

    # ---------------------------------------------------------------- services
    async def describe(self) -> dict:
        if self.transport is None:
            await self._open_socket()
        fut = self._expect(("desc",))
        self._send("DESCRIPTION", K.description_request(self._local()))
        body = await self._wait(("desc",), fut, "DESCRIPTION_RESPONSE (is this a KNX IP interface or router?)")
        self.description = K.parse_dibs(body)
        return self.description

    async def open(self) -> None:
        if self.transport is None:
            await self._open_socket()
        fut = self._expect(("connect",))
        self._send("CONNECT", K.connect_request(self._local(), self._local()))
        r = K.parse_connect_response(await self._wait(("connect",), fut, "CONNECT_RESPONSE"))
        if r.status != 0:
            name = K.STATUS.get(r.status, f"0x{r.status:02x}")
            hint = " (every tunnel of the interface is in use: free one, or add a tunnel in ETS)" if r.status == 0x24 else ""
            raise ConnectorError("CONN_REFUSED", f"{self.host}:{self.port} refused the tunnel: {name}{hint}")
        self.channel, self.seq_out, self.seq_in = r.channel, 0, 0
        self.individual_address = r.individual_address
        if r.data_endpoint and r.data_endpoint[0] != "0.0.0.0" and r.data_endpoint[1] and not self.nat:
            self.server = r.data_endpoint                  # the interface may answer from another data endpoint
        self.up = True
        self._hb = asyncio.create_task(self._heartbeat())

    async def _heartbeat(self) -> None:
        while self.up:
            await asyncio.sleep(self.heartbeat_s)
            for attempt in range(3):                       # 03_08_02 5.4: three tries, 10 s each
                fut = self._expect(("state", self.channel))
                try:
                    self._send("CONNECTIONSTATE", K.connectionstate_request(self.channel, self._local()), self.server)
                    status = await self._wait(("state", self.channel), fut, "CONNECTIONSTATE_RESPONSE", 10.0)
                except ConnectorError:
                    continue
                if status == 0:
                    break
                self._lost(f"the KNX IP interface no longer knows the tunnel ({K.STATUS.get(status, status)})")
                return
            else:
                self._lost("the KNX IP interface stopped answering")
                return

    async def group_read(self, ga: int) -> None:
        async with self._read_lock:
            await self._pace()
            if not self.up:
                raise ConnectorError("CONN_CLOSED", "the tunnel is not connected")
            seq = self.seq_out
            for attempt in (1, 2):                         # 03_08_04 2.6: repeat once, then the tunnel is broken
                fut = self._expect(("ack", seq))
                self._send("GROUP_READ", K.tunnelling_request(self.channel, seq, K.group_read_req(ga)), self.server)
                try:
                    status = await self._wait(("ack", seq), fut, "TUNNELLING_ACK", 1.0)
                    break
                except ConnectorError:
                    if attempt == 2:
                        self._lost("the KNX IP interface did not acknowledge a telegram")
                        raise
            self.seq_out = (seq + 1) & 0xFF
            self.stats["reads_sent"] += 1
            if status != 0:
                raise ConnectorError("PROTOCOL_ERROR", f"tunnelling ack status {K.STATUS.get(status, status)}")

    async def close(self) -> None:
        if self._hb:
            self._hb.cancel()
        if self.up and self.transport:
            fut = self._expect(("disconnect", self.channel))
            try:
                self._send("DISCONNECT", K.disconnect_request(self.channel, self._local()), self.server)
                await self._wait(("disconnect", self.channel), fut, "DISCONNECT_RESPONSE", 1.0)
            except ConnectorError:
                pass
        self.up = False
        if self.transport:
            self.transport.close()
            self.transport = None


class RoutingLink(Link):
    """KNXnet/IP routing (03_08_05): telegrams on the multicast group, usually 224.0.23.12:3671."""
    kind = "routing"

    def __init__(self, guard, on_telegram, group: str = K.MULTICAST, port: int = K.PORT, interface: str = "0.0.0.0",
                 source: int = K.parse_individual("15.15.250"), on_lost=None, reads_per_s: float = 5.0):
        super().__init__(guard, on_telegram, on_lost, reads_per_s)
        self.group, self.port, self.interface, self.individual_address = group, port, interface, source
        self.busy_until = 0.0

    async def open(self) -> None:
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM, socket.IPPROTO_UDP)
        try:
            s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            if hasattr(socket, "SO_REUSEPORT"):
                try:
                    s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEPORT, 1)
                except OSError:
                    pass
            try:
                s.bind(("", self.port))
            except OSError:
                s.bind((self.group, self.port))
            mreq = struct.pack("4s4s", ipaddress.IPv4Address(self.group).packed, ipaddress.IPv4Address(self.interface).packed)
            s.setsockopt(socket.IPPROTO_IP, socket.IP_ADD_MEMBERSHIP, mreq)
            s.setsockopt(socket.IPPROTO_IP, socket.IP_MULTICAST_TTL, 16)
            s.setsockopt(socket.IPPROTO_IP, socket.IP_MULTICAST_LOOP, 1)
            if self.interface != "0.0.0.0":
                s.setsockopt(socket.IPPROTO_IP, socket.IP_MULTICAST_IF, ipaddress.IPv4Address(self.interface).packed)
            s.setblocking(False)
        except OSError as exc:
            s.close()
            raise ConnectorError("CONN_REFUSED", f"cannot join KNX multicast {self.group}:{self.port} on {self.interface}: {exc}") from None
        loop = asyncio.get_running_loop()
        self.transport, _ = await loop.create_datagram_endpoint(lambda: _Proto(self), sock=s)
        self.up = True

    def _datagram(self, data: bytes, addr) -> None:
        try:
            service, body = K.parse_frame(data)
        except K.KnxIpError:
            self.stats["bad_frames"] += 1
            return
        if service == K.ROUTING_INDICATION:
            try:
                t = K.parse_cemi(body)
            except K.KnxIpError:
                self.stats["bad_frames"] += 1
                return
            if t.code == K.L_DATA_IND and t.source == self.individual_address and t.apci == K.GROUP_READ:
                return                                       # our own read, looped back by the multicast socket
            self._deliver(body)
        elif service == K.ROUTING_BUSY and len(body) >= 4:
            wait_ms = struct.unpack_from(">H", body, 2)[0]
            self.busy_until = time.monotonic() + wait_ms / 1000
        elif service == K.SECURE_WRAPPER:
            self.stats["secure_frames"] += 1

    async def group_read(self, ga: int) -> None:
        async with self._read_lock:
            await self._pace()
            if time.monotonic() < self.busy_until:           # ROUTING_BUSY flow control (03_08_05 2.3.5)
                await asyncio.sleep(self.busy_until - time.monotonic())
            cemi = bytearray(K.group_read_req(ga, self.individual_address))
            cemi[0] = K.L_DATA_IND                           # routing carries L_Data.ind (03_08_05 2.3.2)
            self.guard.check("GROUP_READ")
            self.transport.sendto(K.routing_indication(bytes(cemi)), (self.group, self.port))
            self.stats["reads_sent"] += 1

    async def close(self) -> None:
        self.up = False
        if self.transport:
            self.transport.close()
            self.transport = None
