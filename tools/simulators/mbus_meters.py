"""A wired M-Bus segment behind a TCP gateway (transparent M-Bus master), for tests and the demo:

    primary 1    11111111  OPC electricity meter (energy, power, voltage, current)
    primary 2    22222222  OPC heat meter, two telegrams (multi-telegram readout)
    primary 0    33333333  OPC water meter, no primary address: reachable by secondary address only
    primary 5    44444444  ELS gas meter (volume, BCD)

Link layer EN 13757-2: SND_NKE, REQ_UD2 with FCB toggling, RSP_UD, secondary selection (SND_UD CI 0x52 to
address 253, wildcards), single-character acknowledgement E5, a collision (garbled answer) when several meters match
a wildcard. Anything else (application reset, data write, baud rate change) is refused and recorded.

    seg = MbusSegment(); await seg.start()       # seg.port
"""
from __future__ import annotations

import asyncio
import math
import os
import struct
import sys
import time

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "..", "connectors", "sdk-python"))

from opcare_connector_sdk import mbus as M  # noqa: E402


def i32(v):
    return struct.pack("<i", int(v))


def i16(v):
    return struct.pack("<h", int(v))


def bcd(v: int, n: int) -> bytes:
    s = f"{int(v):0{2 * n}d}"[-2 * n:]
    return bytes(int(s[k:k + 2], 16) for k in range(0, 2 * n, 2))[::-1]


class WiredMeter:
    def __init__(self, primary: int, meter_id: str, manufacturer: str, medium: int, kind: str):
        self.primary, self.id, self.manufacturer, self.medium, self.kind = primary, meter_id, manufacturer, medium, kind
        self.t0 = time.time()
        self.acc = 0
        self.part = 0
        self.fcb = None
        self.selected = False

    def telegrams(self) -> list[bytes]:
        t = time.time() - self.t0
        h = time.time() / 3600
        if self.kind == "elec":
            return [b"\x04\x03" + i32(1830000 + h * 2.4 % 1e6) + b"\x04\x2B" + i32(2400 + 300 * math.sin(t / 40))
                    + b"\x02\xFD\x48" + i16(2300 + 20 * math.sin(t / 20)) + b"\x02\xFD\x59" + i16(10450 + 900 * math.sin(t / 30))
                    + b"\x84\x10\x03" + i32(1200000) + b"\x84\x20\x03" + i32(630000)]
        if self.kind == "heat":
            first = (b"\x04\x06" + i32(48211 + h * 0.9 % 1e5) + b"\x04\x13" + i32(987654 + t * 10) + b"\x02\x2B" + i16(9000 + 800 * math.sin(t / 40))
                     + b"\x02\x59" + i16(7020 + 50 * math.sin(t / 60)) + b"\x02\x5D" + i16(5110 + 40 * math.sin(t / 60)))
            second = b"\x02\x61" + i16(1910) + b"\x44\x06" + i32(47000) + b"\x0C\x78" + bcd(87654321, 4) + b"\x02\xFD\x17" + i16(0)
            return [first, second]
        if self.kind == "water":
            return [b"\x04\x13" + i32(123456 + t * 3) + b"\x02\x3B" + i16(420 + 60 * math.sin(t / 30)) + b"\x02\x5A" + i16(152)]
        return [b"\x0C\x13" + bcd(int(4567890 + t * 2), 4) + b"\x02\xFD\x74" + i16(1460)]

    def rsp_ud(self, address: int) -> bytes:
        parts = self.telegrams()
        k = self.part % len(parts)
        more = k < len(parts) - 1
        self.acc = (self.acc + 1) & 0xFF
        header = M.id_bcd(self.id) + struct.pack("<H", M.manufacturer_code(self.manufacturer)) + bytes([0x01, self.medium, self.acc, 0x00, 0, 0])
        data = bytes([0x08, address, 0x72]) + header + parts[k] + (b"\x1F" if more else b"")
        return bytes([0x68, len(data), len(data), 0x68]) + data + bytes([sum(data) & 0xFF, 0x16])

    def matches(self, sel: bytes) -> bool:
        id_pat = "".join(f"{x:02X}" for x in reversed(sel[0:4]))
        for p, c in zip(id_pat, self.id):
            if p != "F" and p != c:
                return False
        man = struct.unpack("<H", sel[4:6])[0]
        if man != 0xFFFF and man != M.manufacturer_code(self.manufacturer):
            return False
        if sel[6] != 0xFF and sel[6] != 0x01:
            return False
        return sel[7] == 0xFF or sel[7] == self.medium


class MbusSegment:
    def __init__(self, meters: list[WiredMeter] | None = None, host: str = "127.0.0.1"):
        self.meters = meters or [WiredMeter(1, "11111111", "OPC", 0x02, "elec"), WiredMeter(2, "22222222", "OPC", 0x04, "heat"),
                                 WiredMeter(0, "33333333", "OPC", 0x07, "water"), WiredMeter(5, "44444444", "ELS", 0x03, "gas")]
        self.host, self.port, self.server = host, 0, None
        self.requests: list[str] = []
        self.refused: list[str] = []
        self.online = True

    async def start(self, port: int = 0) -> "MbusSegment":
        self.server = await asyncio.start_server(self._conn, self.host, port)
        self.port = self.server.sockets[0].getsockname()[1]
        return self

    def stop(self) -> None:
        if self.server:
            self.server.close()

    def _target(self, a: int) -> list[WiredMeter]:
        if a == 0xFD:
            return [m for m in self.meters if m.selected]
        if a == 0xFE:
            return self.meters[:1]
        return [m for m in self.meters if m.primary == a and a != 0]

    def handle(self, frame: bytes) -> bytes | None:
        if not self.online:
            return None
        if frame[0] == 0x10:
            c, a = frame[1], frame[2]
            if c == 0x40:
                self.requests.append(f"SND_NKE {a}")
                ms = self._target(a)
                for m in ms:
                    m.part, m.fcb = 0, None
                return b"\xE5" if len(ms) == 1 else (b"\xE5\x13\xA8" if len(ms) > 1 else None)
            if c in (0x5B, 0x7B):
                self.requests.append(f"REQ_UD2 {a}")
                ms = self._target(a)
                if len(ms) != 1:
                    return None if not ms else b"\x68\x0F\x0F\x68\x08"
                m = ms[0]
                fcb = bool(c & 0x20)
                if m.fcb is not None and fcb != m.fcb:
                    m.part += 1                              # FCB toggled: the previous telegram arrived, send the next
                m.fcb = fcb
                return m.rsp_ud(a if a != 0xFD else m.primary)
            self.requests.append(f"SHORT C=0x{c:02x} {a}")
            self.refused.append(f"C=0x{c:02x}")
            return None
        c, a, ci = frame[4], frame[5], frame[6]
        if c in (0x53, 0x73) and a == 0xFD and ci == 0x52:
            sel = frame[7:15]
            self.requests.append(f"SELECT {sel.hex()}")
            hits = [m for m in self.meters if m.matches(sel)]
            for m in self.meters:
                m.selected = m in hits
            return b"\xE5" if len(hits) == 1 else (b"\xE5\x13\xA8\x55" if len(hits) > 1 else None)
        if c in (0x53, 0x73) and ci == 0x56:
            self.requests.append("DESELECT")
            for m in self.meters:
                m.selected = False
            return None
        self.requests.append(f"SND_UD CI=0x{ci:02x} {a}")
        self.refused.append(f"CI=0x{ci:02x}")
        return None

    async def _conn(self, reader, writer) -> None:
        buf = b""
        try:
            while True:
                data = await reader.read(1024)
                if not data:
                    return
                buf += data
                while buf:
                    if buf[0] == 0x10 and len(buf) >= 5:
                        frame, buf = buf[:5], buf[5:]
                    elif buf[0] == 0x68 and len(buf) >= 4 and len(buf) >= buf[1] + 6:
                        frame, buf = buf[:buf[1] + 6], buf[buf[1] + 6:]
                    elif buf[0] not in (0x10, 0x68):
                        buf = buf[1:]
                        continue
                    else:
                        break
                    res = self.handle(frame)
                    await asyncio.sleep(0.01)
                    if res:
                        writer.write(res)
                        await writer.drain()
        except (ConnectionError, OSError):
            pass
        finally:
            writer.close()


async def _main() -> None:
    seg = await MbusSegment().start(int(os.environ.get("PORT", 10002)))
    print(f"M-Bus gateway on {seg.port}: primary 1, 2, 5; secondary 33333333", flush=True)
    await asyncio.Event().wait()


if __name__ == "__main__":
    asyncio.run(_main())
