"""Simulated Siemens S7 CPU (S7comm over ISO-on-TCP), for tests and the demo.

  DB1  process data, 40 bytes: tank level REAL @0, pressure REAL @4, flow REAL @8, batch counter DINT @12,
       pump speed INT @16, status bits @18 (bit 0 pump running, bit 1 valve open, bit 3 high alarm), STRING[16] @20
  DB2  12 bytes: LREAL energy @0, UDINT run seconds @8
  DB3  "optimized" block: every read refused with return code 0x03 (access denied), as S7-1200 / S7-1500 do
  M    MW10 = 4321, M20.0 heartbeat, MD30 REAL ambient temperature; I and Q: a few changing bits; T5 S5TIME 25 s
       (BCD time base 1 s), C3 = 17 (BCD)

Identity in the real SZL formats (0x0011 module identification, 0x001C component identification, 0x0424 operating
mode). Every function code received is recorded in `functions` (and user-data subfunctions in `userdata`) so tests
can check that nothing but reads arrived. `put_get=False` refuses Read Var with error class 0x81 code 0x04, as an
S7-1500 without PUT/GET access does. Its frame code is written separately from the connector's.
"""
from __future__ import annotations

import asyncio
import math
import struct
import time


def bcd(n: int) -> int:
    return int(str(n), 16)


class S7Plc:
    def __init__(self, host: str = "127.0.0.1", port: int = 0, rack: int = 0, slot: int = 2, model: str = "CPU 315-2 PN/DP",
                 order: str = "6ES7 315-2EH14-0AB0", serial: str = "S C-X4U421302009", put_get: bool = True, pdu: int = 480):
        self.clients: set = set()                                 # open client connections (drop())
        self.host, self.port, self.rack, self.slot, self.model, self.order, self.serial = host, port, rack, slot, model, order, serial
        self.put_get, self.max_pdu = put_get, pdu
        self.functions: list[int] = []
        self.userdata: list[tuple[int, int]] = []
        self.t0 = time.time()
        self.running = True
        self.server = None
        self.connections = 0

    # ---------------------------------------------------------------- memory
    def memory(self) -> dict:
        t = time.time() - self.t0
        db1 = bytearray(40)
        struct.pack_into(">fff", db1, 0, round(62.5 + 7.5 * math.sin(t / 60), 3), round(4.2 + 0.3 * math.sin(t / 25), 3), round(118 + 6 * math.sin(t / 35), 2))
        struct.pack_into(">ih", db1, 12, 1200 + int(t / 10), int(1480 + 15 * math.sin(t / 20)))
        db1[18] = 0b0011 | (0b1000 if (t % 120) > 90 else 0)
        name = b"Crude blend A"
        db1[20], db1[21] = 16, len(name)
        db1[22:22 + len(name)] = name
        db2 = bytearray(struct.pack(">dI", 182340.5 + t / 36, 86400 + int(t))) + bytes(0)
        m = bytearray(40)
        struct.pack_into(">H", m, 10, 4321)
        m[20] = int(t) % 2
        struct.pack_into(">f", m, 30, round(31.5 + 2 * math.sin(t / 300), 2))
        i = bytearray([0b0101 if int(t / 30) % 2 else 0b0001, 0x00, 0x12, 0x34])
        q = bytearray([0b0011, 0x80])
        return {(0x84, 1): db1, (0x84, 2): db2, (0x84, 3): bytearray(16), (0x83, 0): m, (0x81, 0): i, (0x82, 0): q,
                (0x1D, 0): bytearray(10) + bytearray(struct.pack(">H", 0x2000 | bcd(25))) + bytearray(4),       # T5
                (0x1C, 0): bytearray(6) + bytearray(struct.pack(">H", bcd(17))) + bytearray(2)}                 # C3

    # ---------------------------------------------------------------- server
    async def start(self) -> "S7Plc":
        self.server = await asyncio.start_server(self._serve, self.host, self.port)
        self.port = self.server.sockets[0].getsockname()[1]
        return self

    def drop(self) -> None:
        """Close every client connection, as a PLC does when it restarts (the listener stays open)."""
        for w in list(self.clients):
            w.transport.abort()
        self.clients.clear()

    def stop(self) -> None:
        if self.server:
            self.server.close()

    async def _read_tpkt(self, reader) -> bytes:
        head = await reader.readexactly(4)
        return await reader.readexactly(struct.unpack(">H", head[2:])[0] - 4)

    @staticmethod
    def _tpkt(payload: bytes) -> bytes:
        return bytes([3, 0]) + struct.pack(">H", len(payload) + 4) + payload

    async def _serve(self, reader, writer) -> None:
        self.clients.add(writer)
        self.connections += 1
        pdu = self.max_pdu
        try:
            cr = await self._read_tpkt(reader)
            if cr[1] != 0xE0:
                return
            params, i = cr[7:], 0
            remote = None
            while i + 2 <= len(params):
                code, ln = params[i], params[i + 1]
                if code == 0xC2:
                    remote = int.from_bytes(params[i + 2:i + 2 + ln], "big")
                i += 2 + ln
            if remote is not None and (remote & 0xFF) != self.rack * 0x20 + self.slot:
                writer.write(self._tpkt(bytes([6, 0x80, 0, 1, 0, 0, 0])))       # disconnect request: no CPU in that slot
                await writer.drain()
                return
            writer.write(self._tpkt(bytes([cr[0], 0xD0, 0, 1, 0, 1, 0]) + cr[7:]))
            while True:
                tp = await self._read_tpkt(reader)
                if tp[1] != 0xF0:
                    continue
                req = tp[3:]
                rosctr, ref, plen, dlen = req[1], struct.unpack_from(">H", req, 4)[0], *struct.unpack_from(">HH", req, 6)
                par, data = req[10:10 + plen], req[10 + plen:10 + plen + dlen]
                if rosctr == 7:
                    out = self._userdata(ref, par, data)
                else:
                    self.functions.append(par[0])
                    out = self._job(ref, par, pdu)
                    if par[0] == 0xF0:
                        pdu = min(struct.unpack_from(">H", par, 6)[0], self.max_pdu)
                writer.write(self._tpkt(bytes([2, 0xF0, 0x80]) + out))
                await writer.drain()
        except (asyncio.IncompleteReadError, ConnectionError, IndexError, struct.error):
            pass
        finally:
            writer.close()

    @staticmethod
    def _ack(ref: int, params: bytes, data: bytes = b"", err: tuple = (0, 0)) -> bytes:
        return struct.pack(">BBHHHHBB", 0x32, 3, 0, ref, len(params), len(data), *err) + params + data

    def _job(self, ref: int, par: bytes, pdu: int) -> bytes:
        func = par[0]
        if func == 0xF0:
            want = struct.unpack_from(">H", par, 6)[0]
            return self._ack(ref, struct.pack(">BBHHH", 0xF0, 0, 1, 1, min(want, self.max_pdu)))
        if func != 0x04:
            return self._ack(ref, par[:2], err=(0x81, 0x04) if func != 0x05 else (0xD6, 0x02))   # writes, control …: refused
        if not self.put_get:
            return self._ack(ref, par[:2], err=(0x81, 0x04))
        n, mem, data = par[1], self.memory(), b""
        for k in range(n):
            spec = par[2 + 12 * k:14 + 12 * k]
            tsize, count, db, area = spec[3], *struct.unpack_from(">HHB", spec, 4)
            addr = int.from_bytes(spec[9:12], "big")
            if area in (0x1C, 0x1D):
                start, nbytes = addr * 2, count * 2
                block = mem.get((area, 0))
            else:
                start, nbytes = addr // 8, count * (1 if tsize in (2, 1) else {4: 2, 6: 4, 8: 4}.get(tsize, 1))
                block = mem.get((area, db if area == 0x84 else 0))
            if area == 0x84 and db == 3:
                item = bytes([0x03, 0, 0, 0])
            elif block is None:
                item = bytes([0x0A, 0, 0, 0])
            elif start + nbytes > len(block):
                item = bytes([0x05, 0, 0, 0])
            else:
                chunk = bytes(block[start:start + nbytes])
                ts = 0x09 if area in (0x1C, 0x1D) else 0x04
                item = bytes([0xFF, ts]) + struct.pack(">H", nbytes * 8 if ts == 0x04 else nbytes) + chunk
                if len(chunk) % 2 and k < n - 1:
                    item += b"\x00"
            data += item
        return self._ack(ref, bytes([0x04, n]), data)

    def _userdata(self, ref: int, par: bytes, data: bytes) -> bytes:
        group, sub, seq = par[5] & 0x0F, par[6], par[7]
        self.userdata.append((group, sub))
        body, err = b"", 0
        if group == 4 and sub == 1:
            sid, idx = struct.unpack_from(">HH", data, 4)
            body = self._szl(sid, idx)
            if body is None:
                body, err = b"", 0xD401
        elif group == 3 and sub == 2:
            body = b"".join(struct.pack(">HBB", n, 0x22, 0x05) for n in (1, 2, 3))
        else:
            err = 0x8104
        rpar = bytes([0, 1, 0x12, 8, 0x12, 0x80 | group, sub, seq, 0, 0]) + struct.pack(">H", err)
        rdata = (bytes([0xFF, 0x09]) + struct.pack(">H", len(body)) + body) if not err else bytes([0x0A, 0, 0, 0])
        return struct.pack(">BBHHHH", 0x32, 7, 0, ref, len(rpar), len(rdata)) + rpar + rdata

    def _szl(self, sid: int, idx: int) -> bytes | None:
        def recs(rlen, rows):
            return struct.pack(">HHHH", sid, idx, rlen, len(rows)) + b"".join(rows)
        if sid == 0x0011:
            return recs(28, [struct.pack(">H", 1) + self.order.encode().ljust(20) + struct.pack(">HHH", 0, 0, 0x2020),
                             struct.pack(">H", 6) + self.order.encode().ljust(20) + struct.pack(">H", 0) + b"V" + bytes([5, 0, 0]),
                             struct.pack(">H", 7) + b" ".ljust(20) + struct.pack(">H", 0) + b"V" + bytes([3, 3, 14])])
        if sid == 0x001C:
            names = {1: "S7-300 station", 2: self.model, 3: "TANK FARM WEST", 4: "Original Siemens Equipment", 5: self.serial, 7: self.model}
            return recs(34, [struct.pack(">H", k) + v.encode().ljust(32, b"\x00")[:32] for k, v in names.items()])
        if sid == 0x0424:
            return recs(20, [struct.pack(">HBB", 0x4302, 0xFF, 0x08 if self.running else 0x03) + bytes(16)])
        return None


if __name__ == "__main__":
    async def main():
        plc = await S7Plc(port=10102).start()
        print(f"S7 CPU on 127.0.0.1:{plc.port} (rack 0 slot 2)")
        await asyncio.Event().wait()
    asyncio.run(main())
