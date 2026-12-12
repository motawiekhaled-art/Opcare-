"""Simulated Mitsubishi MELSEC CPU answering the MC protocol (3E frame, binary) on TCP and UDP, for tests and the demo.

  D100–101  tank level REAL (m)          D102  pump speed INT (rpm)        D104–105  batch counter DINT
  D110–117  product name STRING "LINE 3 PRESS"                            D120  shift counter BCD (1234)
  M0 pump running, M1 high-level alarm (toggles every 45 s), M10–M15 pattern; X0–X1F inputs (X1A on), Y0–Y7 outputs
  W1A0 link register = 0x1234; R0 file register = 777; TN5 timer current value 42; CN3 counter current value 17
  SD203 operating status (0 RUN, 2 STOP), SM400 always ON

Devices are 12288 points (D, R), 8192 (M, X, Y, W, B); reads beyond answer end code 0xC056, unknown device codes
0xC05B. Every command received is recorded in `commands` as (command, subcommand) so tests can check that only
reads arrived. Its frame code is written separately from the connector's.
"""
from __future__ import annotations

import asyncio
import math
import struct
import time

CODES = {0xA8: "D", 0x90: "M", 0x9C: "X", 0x9D: "Y", 0xB4: "W", 0xA0: "B", 0xAF: "R", 0xC2: "TN", 0xC5: "CN", 0xA9: "SD", 0x91: "SM", 0xB0: "ZR"}
SIZES = {"D": 12288, "R": 12288, "ZR": 65536, "M": 8192, "X": 8192, "Y": 8192, "W": 8192, "B": 8192, "TN": 1024, "CN": 1024, "SD": 2048, "SM": 2048}
BITS = {"M", "X", "Y", "B", "SM"}


class MelsecPlc:
    def __init__(self, host: str = "127.0.0.1", port: int = 0, model: str = "Q03UDVCPU", code: int = 0x0366):
        self.clients: set = set()                                 # open client connections (drop())
        self.host, self.port, self.model, self.code = host, port, model, code
        self.commands: list[tuple[int, int]] = []
        self.t0 = time.time()
        self.running = True
        self.server = self.udp = None
        self.udp_port = 0

    def words(self, dev: str) -> dict[int, int]:
        """Non-zero words (word devices) or points (bit devices) at this moment."""
        t = time.time() - self.t0
        if dev == "D":
            level = struct.unpack("<HH", struct.pack("<f", round(62.5 + 7.5 * math.sin(t / 60), 3)))
            batch = struct.unpack("<HH", struct.pack("<i", 1200 + int(t / 10)))
            name = b"LINE 3 PRESS".ljust(16, b"\x00")
            out = {100: level[0], 101: level[1], 102: int(1480 + 15 * math.sin(t / 20)) & 0xFFFF, 104: batch[0], 105: batch[1], 120: 0x1234}
            out.update({110 + k: name[2 * k] | name[2 * k + 1] << 8 for k in range(8)})
            return out
        if dev == "M":
            return {0: 1, 1: int((t % 90) > 45), **{10 + k: k % 2 for k in range(6)}}
        if dev == "X":
            return {0x1A: 1, 0: int(t / 30) % 2}
        if dev == "Y":
            return {0: 1, 3: 1}
        if dev == "W":
            return {0x1A0: 0x1234}
        if dev == "R":
            return {0: 777}
        if dev == "TN":
            return {5: 42}
        if dev == "CN":
            return {3: 17}
        if dev == "SD":
            return {203: 0 if self.running else 2, 200: 0 if self.running else 1}
        if dev == "SM":
            return {400: 1}
        return {}

    async def start(self) -> "MelsecPlc":
        self.server = await asyncio.start_server(self._serve, self.host, self.port)
        self.port = self.server.sockets[0].getsockname()[1]
        sim = self

        class U(asyncio.DatagramProtocol):
            def connection_made(self, tr):
                self.tr = tr

            def datagram_received(self, data, addr):
                self.tr.sendto(sim.answer(data), addr)
        try:
            self.udp, _ = await asyncio.get_running_loop().create_datagram_endpoint(U, local_addr=(self.host, self.port))
        except OSError:                                 # Windows may reserve that UDP port (WinError 10013): any port then
            self.udp, _ = await asyncio.get_running_loop().create_datagram_endpoint(U, local_addr=(self.host, 0))
        self.udp_port = self.udp.get_extra_info("sockname")[1]
        return self

    def drop(self) -> None:
        """Close every client connection, as a PLC does when it restarts (the listener stays open)."""
        for w in list(self.clients):
            w.transport.abort()
        self.clients.clear()

    def stop(self) -> None:
        if self.server:
            self.server.close()
        if self.udp:
            self.udp.close()

    async def _serve(self, reader, writer) -> None:
        self.clients.add(writer)
        try:
            while True:
                head = await reader.readexactly(9)
                body = await reader.readexactly(struct.unpack_from("<H", head, 7)[0])
                writer.write(self.answer(head + body))
                await writer.drain()
        except (asyncio.IncompleteReadError, ConnectionError):
            pass
        finally:
            writer.close()

    def answer(self, req: bytes) -> bytes:
        route = req[2:7]
        cmd, sub = struct.unpack_from("<HH", req, 11)
        self.commands.append((cmd, sub))
        data = req[15:]

        def reply(end: int, payload: bytes = b"") -> bytes:
            if end:
                payload = route + struct.pack("<HH", cmd, sub)
            return b"\xd0\x00" + route + struct.pack("<HH", 2 + len(payload), end) + payload
        if cmd == 0x0101 and sub == 0:
            return reply(0, self.model.encode().ljust(16) + struct.pack("<H", self.code))
        if cmd != 0x0401:
            return reply(0xC059)                                         # writes, remote control …: not served
        if sub not in (0x0000, 0x0001):
            return reply(0xC059)
        head, code, n = int.from_bytes(data[:3], "little"), data[3], struct.unpack_from("<H", data, 4)[0]
        dev = CODES.get(code)
        if dev is None:
            return reply(0xC05B)
        if sub == 0x0001:                                                # bit units: two points per byte, first point in the high nibble
            if dev not in BITS:
                return reply(0xC05B)
            if n < 1 or n > 7168 or head + n > SIZES[dev]:
                return reply(0xC056 if n >= 1 else 0xC051)
            vals = self.words(dev)
            pts = [vals.get(head + k, 0) for k in range(n)] + [0]
            return reply(0, bytes(pts[k] << 4 | pts[k + 1] for k in range(0, n, 2)))
        if n < 1 or n > 960:
            return reply(0xC051)
        vals = self.words(dev)
        if dev in BITS:
            if head + n * 16 > SIZES[dev]:
                return reply(0xC056)
            out = b"".join(struct.pack("<H", sum(vals.get(head + 16 * w + b, 0) << b for b in range(16))) for w in range(n))
        else:
            if head + n > SIZES[dev]:
                return reply(0xC056)
            out = b"".join(struct.pack("<H", vals.get(head + w, 0)) for w in range(n))
        return reply(0, out)


if __name__ == "__main__":
    async def main():
        plc = await MelsecPlc(port=15007).start()
        print(f"MELSEC CPU (MC protocol 3E binary) on 127.0.0.1:{plc.port} TCP and UDP")
        await asyncio.Event().wait()
    asyncio.run(main())
