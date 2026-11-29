"""LonTalk request/response client on an IP-852 channel: one UDP socket, the channel's routers as peers, one
transaction at a time (LonTalk allows one outstanding non-priority transaction per node), repeats with the same
transaction number, then a timeout.
"""
from __future__ import annotations

import asyncio
import random
import time

from opcare_connector_sdk import ConnectorError, ReadOnlyGuard

from . import lontalk as L


class _Proto(asyncio.DatagramProtocol):
    def __init__(self, owner):
        self.owner = owner

    def datagram_received(self, data, addr):
        self.owner._datagram(data, addr)


class LonClient:
    def __init__(self, guard: ReadOnlyGuard, me: L.Domain, routers: list[tuple[str, int]], bind_port: int = L.PORT,
                 timeout_s: float = 2.0, retries: int = 2):
        self.guard, self.me, self.routers = guard, me, routers
        self.bind_port, self.timeout_s, self.retries = bind_port, timeout_s, retries
        self.transport = None
        self.session = random.getrandbits(32)
        self.seq = 0
        self.trans = random.randint(1, 15)
        self.lock = asyncio.Lock()
        self.pending: tuple[int, L.Target, asyncio.Future] | None = None
        self.router_ips: set[str] = set()
        self.stats = {"requests": 0, "repeats": 0, "timeouts": 0, "responses": 0, "packets_in": 0, "other_packets": 0, "bad_packets": 0}

    async def open(self) -> None:
        loop = asyncio.get_running_loop()
        try:
            self.transport, _ = await loop.create_datagram_endpoint(lambda: _Proto(self), local_addr=("0.0.0.0", self.bind_port))
        except OSError as exc:
            raise ConnectorError("CONN_REFUSED", f"cannot open UDP port {self.bind_port} for the IP-852 channel: {exc}") from None
        infos = await asyncio.gather(*[loop.getaddrinfo(h, p, type=2) for h, p in self.routers], return_exceptions=True)
        for (h, p), info in zip(self.routers, infos):
            if isinstance(info, Exception):
                raise ConnectorError("CONN_REFUSED", f"router {h}: {info}")
            self.router_ips.add(info[0][4][0])

    @property
    def port(self) -> int:
        return self.transport.get_extra_info("sockname")[1] if self.transport else 0

    def close(self) -> None:
        if self.transport:
            self.transport.close()
            self.transport = None

    def _datagram(self, data: bytes, addr) -> None:
        if addr[0] not in self.router_ips:
            return                                         # only the configured channel members are listened to
        self.stats["packets_in"] += 1
        try:
            h = L.parse_cnip(data)
            if h.ptype != L.PKT_DATA:
                self.stats["other_packets"] += 1
                return
            f = L.parse_frame(h.payload)
        except L.LonError:
            self.stats["bad_packets"] += 1
            return
        p = self.pending
        if not p or f.pdu_format != L.PDU_SPDU or f.spdu_type != L.SPDU_RESPONSE or f.trans != p[0]:
            self.stats["other_packets"] += 1
            return
        if f.domain != self.me.id or (f.dst_subnet, f.dst_node) != (self.me.subnet, self.me.node):
            return                                         # a response, but not to us
        if not p[1].neuron_id and (f.src_subnet, f.src_node) != (p[1].subnet, p[1].node):
            return
        if not p[2].done():
            p[2].set_result(f)

    async def transact(self, to: L.Target, apdu: bytes, request_name: str) -> L.Frame:
        self.guard.check(request_name)
        async with self.lock:
            if self.transport is None:
                raise ConnectorError("CONN_CLOSED", "the IP-852 channel is closed")
            self.trans = self.trans % 15 + 1                # 1..15; 0 is for the first transaction after a reset
            pkt = L.request(self.me, to, self.trans, apdu)
            fut = asyncio.get_running_loop().create_future()
            self.pending = (self.trans, to, fut)
            try:
                for attempt in range(self.retries + 1):
                    if attempt:
                        self.stats["repeats"] += 1
                    self.seq += 1
                    data = L.cnip_packet(pkt, self.session, self.seq)
                    for r in self.routers:
                        self.transport.sendto(data, r)
                    self.stats["requests"] += 1
                    try:
                        f = await asyncio.wait_for(asyncio.shield(fut), self.timeout_s)
                        self.stats["responses"] += 1
                        return f
                    except asyncio.TimeoutError:
                        continue
                self.stats["timeouts"] += 1
                raise ConnectorError("CONN_TIMEOUT", f"{to.label()}: no response after {self.retries + 1} attempt(s)")
            finally:
                self.pending = None

    async def nv_fetch(self, to: L.Target, index: int) -> bytes:
        f = await self.transact(to, L.nv_fetch(index), "NV_FETCH")
        return L.parse_nv_fetch(f.apdu, index)

    async def query_status(self, to: L.Target) -> dict:
        t0 = time.monotonic()
        f = await self.transact(to, L.query_status(), "QUERY_STATUS")
        st = L.parse_query_status(f.apdu)
        st["responded_from"] = f"subnet {f.src_subnet} node {f.src_node}"
        st["latency_ms"] = round((time.monotonic() - t0) * 1000, 1)
        return st
