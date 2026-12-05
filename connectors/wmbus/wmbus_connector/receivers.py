"""Wireless M-Bus receivers, Opcare code: IMST iM871A / iU891A (HCI protocol), Amber AMB8465 / Metering USB stick,
and "raw" (one hex telegram per line, from rtl-wmbus or a gateway). Each yields telegrams as bytes starting with the
L-field and without CRCs, with the RSSI when the receiver gives it.

Only the receiver itself is configured (its link mode); nothing is ever transmitted to a meter.
"""
from __future__ import annotations

import asyncio

from opcare_connector_sdk import ConnectorError

IMST_MODES = {"S1": 0, "T1": 3, "C1": 7, "C1+T1": 10}          # IMST link modes (C1b; CT_N1A for C and T)
AMBER_MODES = {"S1": 0x03, "T1": 0x08, "C1": 0x0E, "C1+T1": 0x09}


def amber_rssi(raw: int) -> int:
    return (raw - 256) // 2 - 74 if raw >= 128 else raw // 2 - 74


class Receiver:
    def __init__(self, stream, guard, kind: str, link_mode: str = "T1"):
        self.stream, self.guard, self.kind, self.link_mode = stream, guard, kind, link_mode
        self.buf = b""
        self.stats = {"frames": 0, "bad_frames": 0}

    async def setup(self, configure: bool = True) -> None:
        if not configure or self.kind == "raw":
            return
        self.guard.check("RECEIVER_SETUP")
        if self.kind == "imst":
            await self.stream.write(bytes([0xA5, 0x01, 0x03, 0x06, 0x00, 0x02, IMST_MODES[self.link_mode], 0x10, 0x01, 0x00]))
            want = bytes([0xA5, 0x01, 0x04])
        else:
            f = bytes([0xFF, 0x04, 0x01, AMBER_MODES[self.link_mode]])
            x = 0
            for b in f:
                x ^= b
            await self.stream.write(f + bytes([x]))
            want = bytes([0xFF, 0x84])
        loop = asyncio.get_running_loop()
        end = loop.time() + 3
        while want not in self.buf:
            left = end - loop.time()
            if left <= 0:
                raise ConnectorError("TIMEOUT", f"the {self.kind} receiver did not confirm the link mode: is it an "
                                     f"{'iM871A' if self.kind == 'imst' else 'Amber'} stick, at the right baud rate?")
            try:
                data = await asyncio.wait_for(self.stream.read(256), left)
            except asyncio.TimeoutError:
                continue
            if not data:
                raise ConnectorError("CONN_CLOSED", "the receiver line closed")
            self.buf += data
        k = self.buf.index(want)
        self.buf = self.buf[k + (5 if self.kind == "imst" else 5):]

    async def telegram(self) -> tuple[bytes, int | None]:
        """Wait for the next telegram -> (L C M A CI ..., RSSI dBm or None)."""
        while True:
            got = self._parse()
            if got is not None:
                self.stats["frames"] += 1
                return got
            self.guard.check("RECEIVE")
            data = await self.stream.read(4096)
            if not data:
                raise ConnectorError("CONN_CLOSED", "the receiver line closed")
            self.buf += data

    def _parse(self):
        b = self.buf
        if self.kind == "raw":
            if b"\n" not in b:
                if len(b) > 4096:
                    self.buf = b""
                return None
            line, self.buf = b.split(b"\n", 1)
            text = line.decode("ascii", "replace").strip()
            if text.lower().startswith("telegram="):
                text = text.split("=", 1)[1]
            text = text.strip("|").split("|")[0].replace("_", "").replace(" ", "")
            try:
                return bytes.fromhex(text), None
            except ValueError:
                self.stats["bad_frames"] += 1
                return None
        if self.kind == "imst":
            while b and b[0] != 0xA5:
                b = b[1:]
            self.buf = b
            if len(b) < 4:
                return None
            ctrl, endpoint, msgid, n = b[1] >> 4, b[1] & 0x0F, b[2], b[3]
            size = 4 + n + (4 if ctrl & 2 else 0) + (1 if ctrl & 4 else 0) + (2 if ctrl & 8 else 0)
            if len(b) < size:
                return None
            frame, self.buf = b[:size], b[size:]
            if endpoint != 0x02 or msgid != 0x03:
                return self._parse() if self.buf else None             # a confirmation or status: not a telegram
            body = frame[4:4 + n]
            rssi = None
            if ctrl & 4:
                raw = frame[4 + n + (4 if ctrl & 2 else 0)]
                rssi = amber_rssi(raw)                                     # same scale on the iM871A
            return bytes([len(body)]) + body, rssi
        while b and b[0] != 0xFF:
            b = b[1:]
        self.buf = b
        if len(b) < 3:
            return None
        n = b[2]
        if len(b) < n + 4:
            return None
        frame, self.buf = b[:n + 4], b[n + 4:]
        x = 0
        for c in frame[:-1]:
            x ^= c
        if x != frame[-1]:
            self.stats["bad_frames"] += 1
            return None
        if frame[1] != 0x03:
            return self._parse() if self.buf else None
        body, rssi = frame[3:3 + n - 1], frame[3 + n - 1]
        return bytes([len(body)]) + body, amber_rssi(rssi)
