"""Wired M-Bus link layer (EN 13757-2) for a master on a serial level converter or a transparent TCP gateway.
Opcare code.

SND_NKE (link reset), REQ_UD2 with FCB toggling (several telegrams per meter), RSP_UD, the E5 acknowledgement,
secondary address selection (SND_UD CI 0x52 to address 253) with wildcards for a bus search.
"""
from __future__ import annotations

import asyncio

from opcare_connector_sdk import ConnectorError
from opcare_connector_sdk import mbus as M

ACK = 0xE5
SELECTED = 0xFD


def short_frame(c: int, a: int) -> bytes:
    return bytes([0x10, c, a, (c + a) & 0xFF, 0x16])


def long_frame(c: int, a: int, ci: int, data: bytes) -> bytes:
    body = bytes([c, a, ci]) + data
    return bytes([0x68, len(body), len(body), 0x68]) + body + bytes([sum(body) & 0xFF, 0x16])


def selection(meter_id: str, manufacturer: str | None = None, version: int | None = None, medium: int | None = None) -> bytes:
    """8 bytes: id (BCD, 'F' digits as wildcards), manufacturer (FFFF = any), version, medium (FF = any)."""
    digits = meter_id.upper().rjust(8, "F")
    ident = bytes(int(digits[k:k + 2], 16) for k in range(0, 8, 2))[::-1]
    man = (M.manufacturer_code(manufacturer) if manufacturer else 0xFFFF).to_bytes(2, "little")
    return ident + man + bytes([0xFF if version is None else version, 0xFF if medium is None else medium])


class Collision(ConnectorError):
    def __init__(self):
        super().__init__("PROTOCOL_ERROR", "garbled answer (several meters answered at once)")


class Master:
    def __init__(self, stream, guard, timeout_s: float = 1.0, retries: int = 2):
        self.stream, self.guard, self.timeout_s, self.retries = stream, guard, timeout_s, retries
        self.buf = b""
        self.stats = {"requests": 0, "telegrams": 0, "timeouts": 0, "collisions": 0}

    async def _read(self, timeout: float) -> bytes:
        try:
            data = await asyncio.wait_for(self.stream.read(1024), timeout)
        except asyncio.TimeoutError:
            return b""
        if not data:
            raise ConnectorError("CONN_CLOSED", "the M-Bus line closed")
        return data

    async def _answer(self, expect_long: bool) -> bytes | None:
        """-> b"\\xE5", a long frame, or None (no answer). Raises Collision for a garbled answer."""
        loop = asyncio.get_running_loop()
        end = loop.time() + self.timeout_s
        while True:
            if self.buf:
                if self.buf[0] == ACK and not expect_long:
                    extra = await self._read(0.05) if len(self.buf) == 1 else b""
                    self.buf += extra
                    if len(self.buf) == 1:
                        self.buf = b""
                        return bytes([ACK])
                    self.buf = b""
                    raise Collision()
                if self.buf[0] == 0x68 and len(self.buf) >= 4:
                    n = self.buf[1]
                    if self.buf[2] != n or self.buf[3] != 0x68:
                        self.buf = b""
                        raise Collision()
                    if len(self.buf) >= n + 6:
                        frame, self.buf = self.buf[:n + 6], self.buf[n + 6:]
                        if frame[-1] != 0x16 or (sum(frame[4:-2]) & 0xFF) != frame[-2]:
                            raise Collision()
                        return frame
                elif self.buf[0] not in (0x68, ACK):
                    self.buf = b""
                    raise Collision()
            left = end - loop.time()
            if left <= 0:
                if self.buf:
                    self.buf = b""
                    raise Collision()
                return None
            self.buf += await self._read(left)

    async def _send(self, frame: bytes, expect_long: bool) -> bytes | None:
        last = None
        for _ in range(self.retries + 1):
            self.buf = b""
            await self.stream.drain_input()
            await self.stream.write(frame)
            self.stats["requests"] += 1
            try:
                res = await self._answer(expect_long)
            except Collision as exc:
                self.stats["collisions"] += 1
                last = exc
                continue
            if res is not None:
                return res
            self.stats["timeouts"] += 1
        if last:
            raise last
        return None

    async def nke(self, address: int) -> bool:
        self.guard.check("SND_NKE")
        return await self._send(short_frame(0x40, address), False) is not None

    async def select(self, sel: bytes) -> bool:
        """Secondary selection; True when exactly one meter acknowledged. Raises Collision when several did."""
        self.guard.check("SELECT")
        return await self._send(long_frame(0x53, SELECTED, 0x52, sel), False) is not None

    async def read(self, address: int, max_telegrams: int = 8) -> list[M.Telegram]:
        """REQ_UD2 until the meter has no more records (DIF 1F), toggling FCB."""
        out, fcb = [], True
        for _ in range(max_telegrams):
            self.guard.check("REQ_UD2")
            frame = await self._send(short_frame(0x7B if fcb else 0x5B, address), True)
            if frame is None:
                if out:
                    break
                raise ConnectorError("TIMEOUT", f"no answer from M-Bus address {address}")
            if frame[0] != 0x68 or frame[4] & 0x0F != 0x08:
                raise ConnectorError("PROTOCOL_ERROR", "unexpected answer to REQ_UD2")
            ci, data = frame[6], frame[7:-2]
            try:
                t = M.parse_application(ci, data)
            except M.MbusError as exc:
                raise ConnectorError("PROTOCOL_ERROR", f"cannot read the meter's telegram: {exc}") from None
            out.append(t)
            self.stats["telegrams"] += 1
            if not t.more:
                break
            fcb = not fcb
        return out

    async def scan_primary(self, first: int = 0, last: int = 250) -> list[int]:
        found = []
        for a in range(first, last + 1):
            try:
                if await self.nke(a):
                    found.append(a)
            except Collision:
                found.append(a)
        return found

    async def scan_secondary(self, limit: int = 2000) -> list[str]:
        """Wildcard search: fix the meter number digit by digit from the left wherever an answer comes back."""
        found, queries = [], 0
        todo = [""]
        while todo:
            prefix = todo.pop()
            for d in "0123456789":
                pattern = prefix + d
                queries += 1
                if queries > limit:
                    return found
                try:
                    hit = await self.select(selection(pattern.ljust(8, "F")))
                except Collision:
                    if len(pattern) < 8:
                        todo.append(pattern)
                    continue
                if hit:
                    if len(pattern) == 8:
                        found.append(pattern)
                    else:
                        tel = await self.read(SELECTED, 1)
                        found.append(tel[0].id if tel else pattern)
        return sorted(set(found))
