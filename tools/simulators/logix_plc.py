"""Simulated EtherNet/IP controllers, for tests and the demo.

personality "logix": a ControlLogix in backplane slot `slot` (Unconnected Send routing) or a CompactLogix (slot None)
with controller tags, a program, a UDT (with the hidden SINT that holds its BOOL members, as Logix stores them),
arrays and a STRING; tag list (Get Instance Attribute List on class 0x6B), templates (class 0x6C attributes and Read
Template), Read Tag / Read Tag Fragmented, Multiple Service Packet, Identity (Get Attribute Single on class 1).

personality "slc": a MicroLogix 1400 answering PCCC protected typed logical reads (Execute PCCC on class 0x67) for
N7, F8, B3, T4, C5, S2, L9 and ST10 data files.

Both answer List Identity over TCP and UDP. Every CIP service code received is recorded in `services`, so tests
can check that nothing but reads arrived.
"""
from __future__ import annotations

import asyncio
import math
import random
import struct
import time

BOOL, SINT, INT, DINT, REAL, UDINT = 0xC1, 0xC2, 0xC3, 0xC4, 0xCA, 0xC8
SIZE = {BOOL: 1, SINT: 1, INT: 2, DINT: 4, REAL: 4, UDINT: 4, 0xC5: 8}
FMT = {BOOL: "<B", SINT: "<b", INT: "<h", DINT: "<i", REAL: "<f", UDINT: "<I", 0xC5: "<q"}
PUMP_T, STRING_T = 0x0123, 0x0FCE


def string_template() -> tuple[bytes, int, int]:
    """STRING (predefined, instance 0x0FCE): LEN DINT @0, DATA SINT[82] @4; 88 bytes."""
    members = [(0, DINT, 0), (82, 0x2000 | SINT, 4)]
    data = b"".join(struct.pack("<HHI", info, t, off) for info, t, off in members) + b"STRING;n\x00LEN\x00DATA\x00"
    while (len(data) + 23) % 4:
        data += b"\x00"
    return data, len(members), 88


def pump_template() -> tuple[bytes, int, int]:
    """PUMP_UDT: Speed REAL @0, Hours DINT @4, hidden SINT host @8 holding Running (bit 0) and Fault (bit 1).
    -> (template data, member count, structure size)."""
    members = [(0, REAL, 0), (0, DINT, 4), (0, SINT, 8), (0, BOOL, 8), (1, BOOL, 8)]
    names = [b"PUMP_UDT;n\x00", b"Speed\x00", b"Hours\x00", b"ZZZZZZZZZZPUMP_UDT2\x00", b"Running\x00", b"Fault\x00"]
    data = b"".join(struct.pack("<HHI", info, t, off) for info, t, off in members) + b"".join(names)
    while (len(data) + 23) % 4:
        data += b"\x00"
    return data, len(members), 12


class LogixPlc:
    def __init__(self, host: str = "127.0.0.1", port: int = 0, personality: str = "logix", slot: int | None = 0,
                 name: str | None = None, serial: int = 0x60A1B2C3):
        self.host, self.port, self.personality, self.slot, self.serial = host, port, personality, slot, serial
        self.name = name or ("1756-L83E/B LOGIX5583E" if personality == "logix" else "1766-L32BXB B/14.00")
        self.t0 = time.time()
        self.services: list[int] = []
        self.sessions: set[int] = set()
        self.connections: dict[int, int] = {}
        self.server = None
        self.udp = None
        self.override: dict[str, object] = {}
        self.templates = {PUMP_T: pump_template(), STRING_T: string_template()}
        self.max_reply = 480

    # ---------------------------------------------------------------- data
    def t(self) -> float:
        return time.time() - self.t0

    def tags(self) -> dict:
        """name -> (type code, dims, value or list); structures as (0x8000|handle, dims, dict)."""
        t = self.t()
        ov = self.override
        return {
            "Tank_Level": (REAL, (), ov.get("Tank_Level", round(62.5 + 7.5 * math.sin(t / 60), 3))),
            "Line_Pressure": (REAL, (), round(4.2 + 0.3 * math.sin(t / 25), 3)),
            "Batch_Count": (DINT, (), 1200 + int(t / 10)),
            "Status_Word": (DINT, (), 0b1010_0101),
            "Motor_Running": (BOOL, (), int(t // 30) % 2 == 0),
            "Temps": (REAL, (10,), [round(20 + k + math.sin(t / 40 + k), 2) for k in range(10)]),
            "Big_Array": (DINT, (200,), list(range(1000, 1200))),
            "Product_Name": (0x8000 | STRING_T, (), "Crude blend A"),
            "Pump1": (0x8000 | PUMP_T, (), {"Speed": round(1480 + 15 * math.sin(t / 20), 1), "Hours": 18234 + int(t / 3600),
                                            "Running": True, "Fault": False}),
            "Pumps": (0x8000 | PUMP_T, (3,), [{"Speed": 1450.0 + 10 * k, "Hours": 9000 + k, "Running": k != 2, "Fault": k == 2} for k in range(3)]),
            "__internal": (DINT, (), 7),
            "Program:MainProgram": (0x1068, (), None),
        }

    def program_tags(self, program: str) -> dict:
        if program != "Program:MainProgram":
            return {}
        t = self.t()
        return {"Step": (DINT, (), int(t // 15) % 8), "Flow_Rate": (REAL, (), round(118.0 + 6 * math.sin(t / 35), 2)),
                "Valve_Open": (BOOL, (), True)}

    def encode(self, type_code: int, value) -> bytes:
        if type_code & 0x8000:
            h = type_code & 0x0FFF
            if h == STRING_T:
                b = value.encode("latin-1")[:82]
                return struct.pack("<i", len(b)) + b.ljust(82, b"\x00") + b"\x00\x00"
            bits = (1 if value["Running"] else 0) | (2 if value["Fault"] else 0)
            return struct.pack("<fiBxxx", value["Speed"], value["Hours"], bits)
        return struct.pack(FMT[type_code], (1 if value else 0) if type_code == BOOL else value)

    def resolve(self, path: bytes):
        """Symbolic path -> (type code, value bytes, element count) or an error status."""
        segs, i = [], 0
        while i < len(path):
            s = path[i]
            if s == 0x91:
                n = path[i + 1]
                segs.append(path[i + 2:i + 2 + n].decode())
                i += 2 + n + (n % 2)
            elif s == 0x28:
                segs.append(path[i + 1]); i += 2
            elif s == 0x29:
                segs.append(struct.unpack_from("<H", path, i + 2)[0]); i += 4
            elif s == 0x2A:
                segs.append(struct.unpack_from("<I", path, i + 2)[0]); i += 6
            elif s == 0x20 and path[i + 1] == 0x6B:                # symbol instance addressing (Logix v21+)
                if path[i + 2] == 0x24:
                    inst, i = path[i + 3], i + 4
                else:
                    inst, i = struct.unpack_from("<H", path, i + 4)[0], i + 6
                names = list(self.tags())
                if not 1 <= inst <= len(names):
                    return 0x05
                segs.append(names[inst - 1])
            else:
                return 0x04
        scope = self.tags()
        if segs and isinstance(segs[0], str) and segs[0].startswith("Program:"):
            scope = self.program_tags(segs.pop(0))
        if not segs or segs[0] not in scope or segs[0].startswith("Program:"):
            return 0x04
        type_code, dims, value = scope[segs.pop(0)]
        if dims:
            if segs and isinstance(segs[0], int):
                idx = segs.pop(0)
                if idx >= dims[0]:
                    return 0x05
                value, dims = value[idx], ()
            else:
                return type_code, b"".join(self.encode(type_code, v) for v in value), dims[0]
        while segs:
            m = segs.pop(0)
            if not (type_code & 0x8000) or (type_code & 0x0FFF) != PUMP_T or m not in value:
                return 0x04
            type_code = {"Speed": REAL, "Hours": DINT, "Running": BOOL, "Fault": BOOL}[m]
            value = value[m]
        return type_code, self.encode(type_code, value), 1

    # ---------------------------------------------------------------- services
    def reply(self, service: int, status: int = 0, data: bytes = b"", ext: list[int] | None = None) -> bytes:
        ext = ext or []
        return bytes([service | 0x80, 0, status, len(ext)]) + b"".join(struct.pack("<H", e) for e in ext) + data

    def handle(self, mr: bytes) -> bytes:
        service, words = mr[0], mr[1]
        path, data = mr[2:2 + 2 * words], mr[2 + 2 * words:]
        self.services.append(service)
        cls = path[1] if len(path) >= 2 and path[0] == 0x20 else None
        if service == 0x52 and cls == 0x06:                       # Unconnected Send
            n = struct.unpack_from("<H", data, 2)[0]
            inner = data[4:4 + n]
            rest = data[4 + n + (n % 2):]
            route = rest[2:2 + 2 * rest[0]]
            if self.slot is None or len(route) < 2 or route[1] != self.slot:
                return self.reply(0x52, 0x01, ext=[0x0311])
            self.services.pop()
            return self.handle(inner)
        if service == 0x0A:                                       # Multiple Service Packet
            count = struct.unpack_from("<H", data)[0]
            offs = list(struct.unpack_from(f"<{count}H", data, 2)) + [len(data)]
            replies = [self.handle(data[a:b]) for a, b in zip(offs, offs[1:])]
            body, pos, table = b"", 2 + 2 * count, []
            for r in replies:
                table.append(pos)
                pos += len(r)
            status = 0x1E if any(r[2] not in (0, 6) for r in replies) else 0
            return self.reply(0x0A, status, struct.pack("<H", count) + b"".join(struct.pack("<H", o) for o in table) + b"".join(replies))
        if service in (0x54, 0x5B) and cls == 0x06:              # (Large) Forward Open: connected messaging, as Logix offers it
            o_t, t_o = 0x7000 + len(self.connections) + 1, struct.unpack_from("<I", data, 6)[0]
            serial, vendor, orig = struct.unpack_from("<HHI", data, 10)
            self.connections[o_t] = t_o
            return self.reply(service, 0, struct.pack("<IIHHIII", o_t, t_o, serial, vendor, orig, 2_000_000, 2_000_000) + b"\x00\x00")
        if service == 0x4E and cls == 0x06:                       # Forward Close
            serial, vendor, orig = struct.unpack_from("<HHI", data, 2)
            return self.reply(service, 0, struct.pack("<HHIBx", serial, vendor, orig, 0))
        if service == 0x01 and cls == 0x01:                       # Get Attributes All on Identity
            name = self.name.encode()
            return self.reply(0x01, 0, struct.pack("<HHHBBHI", 1, 0x0E, 166 if self.personality == "logix" else 90,
                                                    33 if self.personality == "logix" else 14, 11, 0x3160, self.serial) + bytes([len(name)]) + name)
        if service == 0x01 and cls == 0x64 and self.personality == "logix":   # controller (project) name
            return self.reply(0x01, 0, struct.pack("<H", len(b"OPCARE_TANK_FARM")) + b"OPCARE_TANK_FARM")
        if service == 0x0E and cls == 0x01:                       # Identity
            attr = path[-1]
            logix = self.personality == "logix"
            vals = {1: struct.pack("<H", 1), 2: struct.pack("<H", 0x0E), 3: struct.pack("<H", 166 if logix else 90),
                    4: bytes([33, 11] if logix else [14, 0]),
                    5: struct.pack("<H", 0x3160), 6: struct.pack("<I", self.serial), 7: bytes([len(self.name)]) + self.name.encode()}
            return self.reply(0x0E, 0, vals[attr]) if attr in vals else self.reply(0x0E, 0x14)
        if self.personality == "slc":
            return self._slc(service, cls, data)
        if service == 0x55 and 0x6B in path:                      # tag list
            program = None
            if path[0] == 0x91:
                n = path[1]
                program = path[2:2 + n].decode()
            k = path.index(0x6B)
            start = path[k + 2] if path[k + 1] == 0x24 else struct.unpack_from("<H", path, k + 3)[0]
            attrs = struct.unpack_from(f"<{struct.unpack_from('<H', data)[0]}H", data, 2)
            scope = self.program_tags(program) if program else self.tags()
            body, status = b"", 0
            for inst, (name, (tc, dims, _)) in enumerate(scope.items(), start=1):
                if inst < start:
                    continue
                entry = struct.pack("<I", inst)
                for a in attrs:
                    if a == 1:
                        entry += struct.pack("<H", len(name)) + name.encode()
                    elif a == 2:
                        entry += struct.pack("<H", tc | (0x2000 if dims else 0) | (0x1000 if name.startswith("__") else 0))
                    elif a == 8:
                        entry += struct.pack("<III", dims[0] if dims else 0, 0, 0)
                    elif a in (3, 5, 6):
                        entry += struct.pack("<I", 0)
                    elif a == 7:
                        entry += struct.pack("<H", 4)
                    elif a == 0x0A:
                        entry += b"\x00"
                if len(body) + len(entry) > self.max_reply:
                    status = 0x06
                    break
                body += entry
            return self.reply(0x55, status, body)
        if service == 0x03 and cls == 0x6C:                       # template attributes
            inst = path[3] if path[2] == 0x24 else struct.unpack_from("<H", path, 4)[0]
            if inst not in self.templates:
                return self.reply(0x03, 0x05)
            tdata, tcount, tsize = self.templates[inst]
            n = struct.unpack_from("<H", data)[0]
            out = struct.pack("<H", n)
            for a in struct.unpack_from(f"<{n}H", data, 2):
                v = {4: struct.pack("<I", (len(tdata) + 23) // 4), 5: struct.pack("<I", tsize),
                     2: struct.pack("<H", tcount), 1: struct.pack("<H", 0xBEEF if inst == PUMP_T else 0x0FCE)}.get(a)
                out += struct.pack("<HH", a, 0 if v else 0x14) + (v or b"")
            return self.reply(0x03, 0, out)
        if service == 0x4C and cls == 0x6C:                       # Read Template
            inst = path[3] if path[2] == 0x24 else struct.unpack_from("<H", path, 4)[0]
            if inst not in self.templates:
                return self.reply(0x4C, 0x05)
            tdata = self.templates[inst][0]
            off, size = struct.unpack_from("<IH", data)
            chunk = tdata[off:off + min(size, self.max_reply)]
            more = off + len(chunk) < min(len(tdata), off + size)
            return self.reply(0x4C, 0x06 if more else 0, chunk)
        if service in (0x4C, 0x52):                               # Read Tag (Fragmented)
            r = self.resolve(path)
            if isinstance(r, int):
                return self.reply(service, r, ext=[0] if r == 4 else None)
            tc, raw, _n = r
            count = struct.unpack_from("<H", data)[0]
            offset = struct.unpack_from("<I", data, 2)[0] if service == 0x52 else 0
            head = struct.pack("<HH", 0x02A0, tc & 0x0FFF) if tc & 0x8000 else struct.pack("<H", tc)
            if not tc & 0x8000 and count > 1:
                raw = raw[:count * SIZE[tc]]
            room = self.max_reply - len(head)
            chunk = raw[offset:offset + room]
            more = offset + len(chunk) < len(raw)
            return self.reply(service, 0x06 if more else 0, head + chunk)
        if service in (0x4D, 0x4E, 0x53, 0x10, 0x05, 0x54, 0x5B):  # writes, resets, connections: refused (and recorded)
            return self.reply(service, 0x08)
        return self.reply(service, 0x08)

    # ---------------------------------------------------------------- PCCC
    def files(self) -> dict:
        t = self.t()
        return {("N", 7): [int(100 * math.sin(t / 30 + k)) + 500 for k in range(20)],
                ("F", 8): [round(12.5 + k + math.sin(t / 45), 3) for k in range(10)],
                ("B", 3): [0b0000_0000_0010_0101, 0x8001, 0],
                ("T", 4): [(1, 10000, int(t * 1000) % 10000), (0, 5000, 0)],      # (flags, PRE, ACC)
                ("C", 5): [(0, 999, 412 + int(t // 20))],
                ("S", 2): [0x0010, 0x0004] + [0] * 10,
                ("L", 9): [1_234_567 + int(t)],
                ("ST", 10): ["WELL-07 GAS"]}

    def _slc(self, service: int, cls: int | None, data: bytes) -> bytes:
        if service != 0x4B or cls != 0x67:
            return self.reply(service, 0x08)
        rid = data[:data[0]]
        cmd, tns, fnc = data[len(rid)], struct.unpack_from("<H", data, len(rid) + 2)[0], data[len(rid) + 4]
        bad = lambda ext: self.reply(0x4B, 0, rid + bytes([cmd | 0x40, 0xF0]) + struct.pack("<H", tns) + bytes([ext]))  # noqa: E731
        if cmd != 0x0F or fnc != 0xA2:
            self.services.append(0x1000 | fnc)
            return self.reply(0x4B, 0, rid + bytes([cmd | 0x40, 0x10]) + struct.pack("<H", tns))
        nbytes, fnum, ftype, el, sub = data[len(rid) + 5:len(rid) + 10]
        kind = {0x89: "N", 0x8A: "F", 0x85: "B", 0x86: "T", 0x87: "C", 0x84: "S", 0x91: "L", 0x8D: "ST"}.get(ftype)
        f = self.files().get((kind, fnum))
        if f is None or el >= len(f):
            return bad(0x06)
        v = f[el]
        if kind == "N" or kind == "B" or kind == "S":
            out = struct.pack("<h" if kind == "N" else "<H", v)
        elif kind == "F":
            out = struct.pack("<f", v)
        elif kind == "L":
            out = struct.pack("<i", v)
        elif kind in ("T", "C"):
            out = struct.pack("<h", v[sub]) if sub else struct.pack("<H", v[0] << 13)
        else:
            b = bytearray(v.encode("latin-1").ljust(82, b"\x00"))
            b[0::2], b[1::2] = b[1::2], b[0::2]
            out = struct.pack("<H", len(v)) + bytes(b)
        return self.reply(0x4B, 0, rid + bytes([0x4F, 0x00]) + struct.pack("<H", tns) + out[:max(nbytes, len(out)) if kind == "ST" else nbytes])

    # ---------------------------------------------------------------- encapsulation
    def identity_item(self) -> bytes:
        name = self.name.encode()
        dtype = 0x0E
        body = struct.pack("<H", 1) + struct.pack(">HH4s8s", 2, 44818, bytes(int(x) for x in self.host.split(".")), b"\x00" * 8) \
            + struct.pack("<HHHBBHI", 1, dtype, 166 if self.personality == "logix" else 90, 33 if self.personality == "logix" else 14, 11,
                          0x3160, self.serial) + bytes([len(name)]) + name + b"\x03"
        return struct.pack("<H", 1) + struct.pack("<HH", 0x000C, len(body)) + body

    def encap(self, data: bytes) -> bytes | None:
        cmd, length, session, _st, ctx, _opt = struct.unpack_from("<HHII8sI", data)
        body = data[24:24 + length]
        head = lambda c, s, b, status=0: struct.pack("<HHII8sI", c, len(b), s, status, ctx, 0) + b  # noqa: E731
        if cmd == 0x0063:
            return head(cmd, 0, self.identity_item())
        if cmd == 0x0065:
            s = 0x1000 + len(self.sessions) + 1
            self.sessions.add(s)
            return head(cmd, s, body)
        if cmd == 0x0066:
            self.sessions.discard(session)
            return None
        if cmd == 0x006F:
            if session not in self.sessions:
                return head(cmd, session, b"", 0x64)
            i, items = 8, struct.unpack_from("<H", body, 6)[0]
            mr = b""
            for _ in range(items):
                typ, ln = struct.unpack_from("<HH", body, i)
                if typ == 0x00B2:
                    mr = body[i + 4:i + 4 + ln]
                i += 4 + ln
            rep = self.handle(mr)
            cpf = struct.pack("<IH", 0, 0) + struct.pack("<H", 2) + struct.pack("<HH", 0, 0) + struct.pack("<HH", 0x00B2, len(rep)) + rep
            return head(cmd, session, cpf)
        if cmd == 0x0070:                                         # SendUnitData: connected messages
            i, items = 6, struct.unpack_from("<H", body, 6)[0]
            i = 8
            conn = None
            for _ in range(items):
                typ, ln = struct.unpack_from("<HH", body, i)
                if typ == 0x00A1:
                    conn = struct.unpack_from("<I", body, i + 4)[0]
                elif typ == 0x00B1:
                    seq, mr = struct.unpack_from("<H", body, i + 4)[0], body[i + 6:i + 4 + ln]
                i += 4 + ln
            rep = struct.pack("<H", seq) + self.handle(mr)
            t_o = self.connections.get(conn, 0)
            cpf = struct.pack("<IH", 0, 0) + struct.pack("<H", 2) + struct.pack("<HHI", 0x00A1, 4, t_o) + struct.pack("<HH", 0x00B1, len(rep)) + rep
            return head(cmd, session, cpf)
        return head(cmd, session, b"", 0x01)

    async def start(self) -> "LogixPlc":
        async def serve(reader, writer):
            try:
                while True:
                    h = await reader.readexactly(24)
                    n = struct.unpack_from("<H", h, 2)[0]
                    out = self.encap(h + await reader.readexactly(n))
                    if out:
                        writer.write(out)
                        await writer.drain()
            except (asyncio.IncompleteReadError, ConnectionError):
                pass
            finally:
                writer.close()
        plc = self

        class U(asyncio.DatagramProtocol):
            def connection_made(self, tr):
                self.tr = tr

            def datagram_received(self, data, addr):
                if len(data) >= 24 and struct.unpack_from("<H", data)[0] == 0x0063:
                    self.tr.sendto(plc.encap(data), addr)
        wanted = self.port
        self.fixed_port = bool(wanted)
        for attempt in range(20):           # List Identity answers on the UDP port with the TCP port's number
            self.server = await asyncio.start_server(serve, self.host, wanted)
            self.port = self.server.sockets[0].getsockname()[1]
            try:
                self.udp, _ = await asyncio.get_running_loop().create_datagram_endpoint(U, local_addr=(self.host, self.port))
                return self
            except OSError:                 # that UDP port is taken or reserved (Windows WinError 10013): another one
                self.server.close()
                if self.fixed_port or attempt == 19:
                    raise
                wanted = random.randint(20000, 40000)   # outside the dynamic range, where Windows reserves whole blocks
        return self

    def stop(self) -> None:
        if self.server:
            self.server.close()
        if self.udp:
            self.udp.close()


if __name__ == "__main__":
    async def main():
        a = await LogixPlc(port=44818).start()
        print(f"Logix simulator on tcp/udp {a.port}")
        await asyncio.Event().wait()
    asyncio.run(main())
