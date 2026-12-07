"""Simulated Omron CPU answering FINS on UDP and TCP (same port), for tests and the demo.

  D100–101  tank level REAL (lowest word first)    D102  filler speed INT    D104–105  bottle counter DINT
  D110–117  product STRING "FILLER 2"               D120  shift counter BCD 4321
  CIO0 bits: 0.00 conveyor running, 0.05 toggles every 30 s; CIO100 = 0x00FF; W10 = 55; H20 = 0x8001; A262 = 35
  (cycle time); E0_0 = 2468 (EM bank 0); EM banks 1–F do not exist (end code 1101)

Areas: D 32768 words, CIO 6144, W 512, H 1536, A 960, E0 32768; reads beyond answer end code 1103. FINS/TCP gives
client node 0x22 (or the one asked for) and server node 10. Every command received is recorded in `commands` as
(MRC, SRC) so tests can check only reads arrived. Its frame code is written separately from the connector's.
"""
from __future__ import annotations

import asyncio
import math
import random
import struct
import time

AREAS = {0x82: "D", 0xB0: "CIO", 0xB1: "W", 0xB2: "H", 0xB3: "A", 0xA0: "E0"}
SIZES = {"D": 32768, "CIO": 6144, "W": 512, "H": 1536, "A": 960, "E0": 32768}


class FinsPlc:
    def __init__(self, host: str = "127.0.0.1", port: int = 0, model: str = "CJ2M-CPU33", version: str = "02.10", node: int = 10):
        self.clients: set = set()                                 # open client connections (drop())
        self.host, self.port, self.model, self.version, self.node = host, port, model, version, node
        self.commands: list[tuple[int, int]] = []
        self.t0 = time.time()
        self.mode = 4                                   # 0 PROGRAM, 2 MONITOR, 4 RUN
        self.server = self.udp = None

    def words(self, area: str) -> dict[int, int]:
        t = time.time() - self.t0
        if area == "D":
            hi, lo = struct.unpack(">HH", struct.pack(">f", round(62.5 + 7.5 * math.sin(t / 60), 3)))
            chi, clo = struct.unpack(">HH", struct.pack(">i", 48000 + int(t * 2)))
            name = b"FILLER 2".ljust(16, b"\x00")
            out = {100: lo, 101: hi, 102: int(420 + 10 * math.sin(t / 20)) & 0xFFFF, 104: clo, 105: chi, 120: 0x4321}   # lowest word first
            out.update({110 + k: name[2 * k] << 8 | name[2 * k + 1] for k in range(8)})
            return out
        if area == "CIO":
            return {0: 0x0001 | (0x0020 if int(t / 30) % 2 else 0), 100: 0x00FF}
        return {"W": {10: 55}, "H": {20: 0x8001}, "A": {262: 35, 264: 12}, "E0": {0: 2468}}.get(area, {})

    async def start(self) -> "FinsPlc":
        wanted = self.port
        self.port_fixed = bool(wanted)
        for _ in range(20):                       # TCP and UDP on the same port; with port 0 the TCP port the system picks may
            self.server = await asyncio.start_server(self._serve_tcp, self.host, wanted)   # be one Windows reserves for UDP: try another
            self.port = self.server.sockets[0].getsockname()[1]
            try:
                await self._start_udp()
                return self
            except OSError:
                self.server.close()
                if self.port_fixed:
                    raise
                wanted = random.randint(20000, 40000)     # outside the dynamic range, where Windows reserves whole blocks
        raise OSError("no port free for both TCP and UDP")

    async def _start_udp(self) -> None:
        sim = self

        class U(asyncio.DatagramProtocol):
            def connection_made(self, tr):
                self.tr = tr

            def datagram_received(self, data, addr):
                out = sim.answer(data)
                if out:
                    self.tr.sendto(out, addr)
        self.udp, _ = await asyncio.get_running_loop().create_datagram_endpoint(U, local_addr=(self.host, self.port))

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

    async def _serve_tcp(self, reader, writer) -> None:
        self.clients.add(writer)
        try:
            while True:
                head = await reader.readexactly(16)
                ln, cmd, _err = struct.unpack_from(">III", head, 4)
                body = await reader.readexactly(ln - 8)
                if cmd == 0:                                         # node address request
                    client = struct.unpack(">I", body[:4])[0] or 0x22
                    writer.write(b"FINS" + struct.pack(">IIIII", 16, 1, 0, client, self.node))
                elif cmd == 2:
                    out = self.answer(body)
                    if out:
                        writer.write(b"FINS" + struct.pack(">III", 8 + len(out), 2, 0) + out)
                await writer.drain()
        except (asyncio.IncompleteReadError, ConnectionError):
            pass
        finally:
            writer.close()

    def answer(self, req: bytes) -> bytes | None:
        if len(req) < 12 or req[0] & 0x40:
            return None
        mrc, src = req[10], req[11]
        self.commands.append((mrc, src))
        head = bytes([0xC0, 0, 2, req[6], req[7], req[8], req[3], req[4], req[5], req[9], mrc, src])
        params = req[12:]

        def end(code: int, data: bytes = b"") -> bytes:
            return head + struct.pack(">H", code) + data
        if (mrc, src) == (0x05, 0x01):
            return end(0, self.model.encode().ljust(20, b"\x00") + self.version.encode().ljust(20, b"\x00") + bytes(40))
        if (mrc, src) == (0x06, 0x01):
            return end(0, bytes([0x01 if self.mode else 0x00, self.mode]) + bytes(22))
        if (mrc, src) != (0x01, 0x01):
            return end(0x0401)                                    # writes, run / stop, clock …: not served
        code, (word, count) = params[0], struct.unpack_from(">HxH", params, 1)          # bit number (byte 3) is 0 for words
        area = AREAS.get(code)
        if area is None:
            return end(0x1101)
        if count < 1 or count > 999:
            return end(0x1003)
        if word + count > SIZES[area]:
            return end(0x1103)
        vals = self.words(area)
        return end(0, b"".join(struct.pack(">H", vals.get(word + k, 0)) for k in range(count)))


if __name__ == "__main__":
    async def main():
        plc = await FinsPlc(port=19600).start()
        print(f"Omron CPU (FINS) on 127.0.0.1:{plc.port} UDP and TCP")
        await asyncio.Event().wait()
    asyncio.run(main())
