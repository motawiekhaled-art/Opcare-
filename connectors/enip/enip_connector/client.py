"""EtherNet/IP client: one TCP session (Register Session), unconnected explicit messages (SendRRData), optional
routing through a ControlLogix backplane, request batching with Multiple Service Packet, fragmented reads.

Every request passes ReadOnlyGuard under the name of its CIP service; a Multiple Service Packet or Unconnected
Send is checked for each request it carries.
"""
from __future__ import annotations

import asyncio
import random
import socket
import struct
import time

from opcare_connector_sdk import ConnectorError, ReadOnlyGuard

from . import cip as C

REPLY_BUDGET = 480          # unconnected messages carry about 500 bytes; keep each batch's reply below that


class EnipClient:
    def __init__(self, guard: ReadOnlyGuard, host: str, port: int = C.PORT, slot: int | None = None,
                 timeout_s: float = 5.0, batch: bool = True):
        self.guard, self.host, self.port, self.slot, self.timeout_s, self.batch = guard, host, port, slot, timeout_s, batch
        self.reader = self.writer = None
        self.session = 0
        self.lock = asyncio.Lock()
        self.tns = random.randint(1, 0xFFFF)
        self.stats = {"requests": 0, "replies": 0, "batched": 0, "fragments": 0, "errors": 0}
        self.last_ms = 0.0

    # ---------------------------------------------------------------- session
    async def open(self) -> None:
        try:
            self.reader, self.writer = await asyncio.wait_for(asyncio.open_connection(self.host, self.port), self.timeout_s)
        except asyncio.TimeoutError:
            raise ConnectorError("CONN_TIMEOUT", f"{self.host}:{self.port}: no answer") from None
        except OSError as exc:
            code = "CONN_REFUSED" if "refused" in str(exc).lower() else "CONN_CLOSED"
            raise ConnectorError(code, f"{self.host}:{self.port}: {exc}") from None
        self.guard.check("REGISTER_SESSION")
        reply = await self._exchange(C.register_session())
        if reply.status:
            raise ConnectorError("PROTOCOL_ERROR", f"Register Session refused: {C.ENCAP_STATUS.get(reply.status, reply.status)}")
        self.session = reply.session

    async def close(self) -> None:
        if self.writer:
            try:
                if self.session:
                    self.guard.check("UNREGISTER_SESSION")
                    self.writer.write(C.encap(C.UNREGISTER_SESSION, self.session))
                    await asyncio.wait_for(self.writer.drain(), 1)
                self.writer.close()
            except (OSError, asyncio.TimeoutError, ConnectorError):
                pass
        self.reader = self.writer = None
        self.session = 0

    @property
    def is_open(self) -> bool:
        return self.writer is not None and not self.writer.is_closing()

    async def _exchange(self, packet: bytes) -> C.Encap:
        t0 = time.monotonic()
        try:
            self.writer.write(packet)
            await self.writer.drain()
            head = await asyncio.wait_for(self.reader.readexactly(24), self.timeout_s)
            length = struct.unpack_from("<H", head, 2)[0]
            if length > 65511:
                raise ConnectorError("PROTOCOL_ERROR", "encapsulation length too large")
            body = await asyncio.wait_for(self.reader.readexactly(length), self.timeout_s) if length else b""
        except asyncio.TimeoutError:
            await self.close()
            raise ConnectorError("CONN_TIMEOUT", f"{self.host}:{self.port}: no reply in {self.timeout_s:g} s") from None
        except (OSError, asyncio.IncompleteReadError) as exc:
            await self.close()
            raise ConnectorError("CONN_CLOSED", f"{self.host}:{self.port}: connection lost ({exc})") from None
        self.last_ms = round((time.monotonic() - t0) * 1000, 1)
        return C.parse_encap(head + body)

    # ---------------------------------------------------------------- requests
    _NAMES = {C.READ_TAG: "READ_TAG", C.READ_TAG_FRAGMENTED: "READ_TAG_FRAGMENTED", C.GET_ATTRIBUTE_SINGLE: "GET_ATTRIBUTE_SINGLE",
              C.GET_ATTRIBUTE_LIST: "GET_ATTRIBUTE_LIST", C.GET_INSTANCE_ATTRIBUTE_LIST: "GET_INSTANCE_ATTRIBUTE_LIST",
              C.EXECUTE_PCCC: "PCCC_READ", C.MULTIPLE_SERVICE: "MULTIPLE_SERVICE"}

    def _check(self, mr: bytes) -> None:
        """Guard by service code; PCCC only as typed logical read; Multiple Service only with allowed members."""
        svc = mr[0]
        name = self._NAMES.get(svc, f"SERVICE_0x{svc:02X}")
        if svc == C.EXECUTE_PCCC:
            pccc = mr[2 + 2 * mr[1] + mr[2 + 2 * mr[1]]:]
            if len(pccc) < 5 or pccc[0] != 0x0F or pccc[4] != 0xA2:
                name = "PCCC_WRITE_OR_OTHER"
        self.guard.check(name)
        if svc == C.MULTIPLE_SERVICE:
            body = mr[2 + 2 * mr[1]:]
            count = struct.unpack_from("<H", body)[0]
            offs = list(struct.unpack_from(f"<{count}H", body, 2)) + [len(body)]
            for a, b in zip(offs, offs[1:]):
                self._check(body[a:b])

    async def request(self, mr: bytes) -> C.Reply:
        self._check(mr)
        async with self.lock:
            if not self.is_open:
                await self.open()
            if self.slot is not None:
                self.guard.check("UNCONNECTED_SEND")
                mr = C.unconnected_send(mr, C.route(self.slot))
            self.stats["requests"] += 1
            reply = await self._exchange(C.send_rr_data(self.session, mr))
            if reply.status:
                self.stats["errors"] += 1
                if reply.status == 0x64:                  # session lost on the target: register again next time
                    await self.close()
                raise ConnectorError("PROTOCOL_ERROR", f"encapsulation status: {C.ENCAP_STATUS.get(reply.status, hex(reply.status))}")
            try:
                r = C.parse_reply(C.parse_rr_data(reply.data))
            except C.CipError as exc:
                raise ConnectorError("PROTOCOL_ERROR", str(exc)) from None
            self.stats["replies"] += 1
            if self.slot is not None and r.service == C.UNCONNECTED_SEND and r.status in (0x01, 0x05, 0x04):
                raise ConnectorError("CONN_REFUSED", f"no module in slot {self.slot} answers "
                                     f"({C.GENERAL_STATUS.get(r.status, hex(r.status))})")
            return r

    # ---------------------------------------------------------------- Logix tags
    async def read_tags(self, items: list[tuple[str, int]]) -> list:
        """[(tag, count)] -> per item (type, handle, raw) or a CipError. Batches into Multiple Service Packets."""
        out: list = [None] * len(items)
        pending = list(range(len(items)))
        while pending:
            group, budget = [], 0
            for k in pending:
                cost = 8 + 8 * items[k][1]
                if group and (not self.batch or budget + cost > REPLY_BUDGET or len(group) >= 40):
                    break
                group.append(k)
                budget += cost
            pending = pending[len(group):]
            if len(group) == 1:
                out[group[0]] = await self._read_one(*items[group[0]])
                continue
            self.stats["batched"] += 1
            r = await self.request(C.multiple([C.read_tag(items[k][0], items[k][1]) for k in group]))
            if r.status not in (0x00, 0x1E):
                r.check("Multiple Service Packet")
            for k, sub in zip(group, C.parse_multiple(r.data)):
                if sub.status == 0x06:                     # this one is too big for a batch: read it on its own
                    out[k] = await self._read_one(*items[k])
                elif sub.status:
                    out[k] = C.CipError(sub.status, f"{items[k][0]}: {C.GENERAL_STATUS.get(sub.status, hex(sub.status))}", sub.ext)
                else:
                    out[k] = C.parse_typed(sub.data)
        return out

    async def _read_one(self, tag: str, count: int):
        r = await self.request(C.read_tag(tag, count))
        if r.status not in (0x00, 0x06):
            return C.CipError(r.status, f"{tag}: {C.GENERAL_STATUS.get(r.status, hex(r.status))}", r.ext)
        t, handle, raw = C.parse_typed(r.data)
        while r.status == 0x06:                            # partial: continue with Read Tag Fragmented
            self.stats["fragments"] += 1
            r = await self.request(C.read_tag_fragmented(tag, count, len(raw)))
            if r.status not in (0x00, 0x06):
                return C.CipError(r.status, f"{tag}: {C.GENERAL_STATUS.get(r.status, hex(r.status))}", r.ext)
            raw += C.parse_typed(r.data)[2]
        return t, handle, raw

    async def symbols(self, program: str | None = None) -> list[C.Symbol]:
        out, start = [], 0
        for _ in range(200):
            r = await self.request(C.symbol_list(start, program))
            r.check(f"tag list{' of ' + program if program else ''}")
            syms = C.parse_symbols(r.data)
            out.extend(syms)
            if r.status != 0x06 or not syms:
                break
            start = syms[-1].instance + 1
        return out

    async def template(self, instance: int) -> tuple[str, int, list[C.Member]]:
        """Template (UDT) -> (name, structure size in bytes, members)."""
        r = (await self.request(C.get_attribute_list(0x6C, instance, [4, 5, 2, 1]))).check(f"template {instance}")
        d = r.data
        count = struct.unpack_from("<H", d)[0]
        vals, i = {}, 2
        for _ in range(count):
            attr, status = struct.unpack_from("<HH", d, i)
            i += 4
            size = 4 if attr in (4, 5) else 2
            vals[attr] = struct.unpack_from("<I" if size == 4 else "<H", d, i)[0]
            i += size
        to_read, raw = vals[4] * 4 - 23, b""                # object definition size in words, less the header (1756-PM020)
        while len(raw) < to_read:
            rr = await self.request(C.read_template(instance, len(raw), to_read - len(raw)))
            if rr.status not in (0x00, 0x06):
                rr.check(f"template {instance}")
            raw += rr.data
            if rr.status == 0x00:
                break
        name, members = C.parse_template(raw, vals[2])
        return name, vals[5], members

    # ---------------------------------------------------------------- generic CIP and PCCC
    async def get_attribute(self, cls: int, inst: int, attr: int) -> bytes:
        r = await self.request(C.get_attribute_single(cls, inst, attr))
        return r.check(f"class 0x{cls:02x} instance {inst} attribute {attr}").data

    async def identity(self) -> C.Identity:
        """Identity object attributes 1-7, one Get Attribute Single each (every CIP device answers these)."""
        vals = {}
        for attr in (1, 2, 3, 4, 5, 6, 7):
            try:
                vals[attr] = await self.get_attribute(0x01, 1, attr)
            except C.CipError:
                vals[attr] = b""
        u16 = lambda b: struct.unpack("<H", b[:2])[0] if len(b) >= 2 else 0  # noqa: E731
        rev = vals[4]
        return C.Identity(u16(vals[1]), u16(vals[2]), u16(vals[3]), f"{rev[0]}.{rev[1]:03d}" if len(rev) >= 2 else "?",
                          u16(vals[5]), f"{struct.unpack('<I', vals[6])[0]:08x}" if len(vals[6]) == 4 else "?",
                          vals[7][1:1 + vals[7][0]].decode("latin-1", "replace") if vals[7] else "", self.host)

    async def pccc(self, addr: C.PcccAddress):
        self.tns = self.tns % 0xFFFF + 1
        r = await self.request(C.pccc_read(addr, self.tns))
        r.check(f"PCCC {addr.text}")
        return C.parse_pccc_reply(r.data, addr, self.tns)


async def list_identity_udp(target: str, port: int = C.PORT, timeout_s: float = 2.0, guard: ReadOnlyGuard | None = None) -> list[C.Identity]:
    """List Identity over UDP to a host or a broadcast address (discovery)."""
    if guard:
        guard.check("LIST_IDENTITY")
    loop = asyncio.get_running_loop()
    found: list[C.Identity] = []

    class P(asyncio.DatagramProtocol):
        def datagram_received(self, data, addr):
            try:
                e = C.parse_encap(data)
                if e.command == C.LIST_IDENTITY:
                    for ident in C.parse_list_identity(e.data):
                        ident.address = addr[0]
                        found.append(ident)
            except (C.CipError, struct.error, IndexError):
                pass
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    sock.setsockopt(socket.SOL_SOCKET, socket.SO_BROADCAST, 1)
    sock.bind(("0.0.0.0", 0))
    tr, _ = await loop.create_datagram_endpoint(P, sock=sock)
    try:
        tr.sendto(C.encap(C.LIST_IDENTITY, 0), ("255.255.255.255" if target in ("broadcast", "<broadcast>") else target, port))
        await asyncio.sleep(timeout_s)
    finally:
        tr.close()
    seen, out = set(), []
    for i in found:
        if (i.address, i.serial) not in seen:
            seen.add((i.address, i.serial))
            out.append(i)
    return out
