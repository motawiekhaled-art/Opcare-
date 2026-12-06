"""NMEA 2000 message links: whole messages (PGN, source, destination, priority, data) from any CAN adapter of
opcare_connector_sdk.canbus (fast packets reassembled here), or from an Actisense NGT-1 / NGX gateway, which sends
messages already reassembled in its binary BST format (DLE STX ... DLE ETX).

    link = await open_link(connection, listen_only=True)
    m = await link.recv()      # Message(pgn, source, dest, priority, data, ts)
"""
from __future__ import annotations

import asyncio
import dataclasses
import time

from opcare_connector_sdk import ConnectorError
from opcare_connector_sdk import canbus as CB

from .pgns import PGNS

DLE, STX, ETX = 0x10, 0x02, 0x03
N2K_RECEIVED, N2K_SEND, NGT_COMMAND = 0x93, 0x94, 0xA1
NGT_RECEIVE_ALL = bytes([0x11, 0x02, 0x00])          # operating mode: pass every PGN to the PC
FAST = {p.pgn for p in PGNS.values() if p.fast} | {126208, 126464, 126720, 126983, 126984, 126985, 126986, 126987, 126988, 126996, 126998,
                                                    127233, 127237, 127489, 127496, 127497, 127498, 127503, 127504, 127506, 127507, 127509,
                                                    127510, 127511, 127512, 127513, 127514, 128275, 128520, 129029, 129038, 129039, 129040,
                                                    129041, 129044, 129045, 129284, 129285, 129301, 129302, 129538, 129540, 129541, 129542,
                                                    129545, 129547, 129549, 129551, 129556, 129792, 129793, 129794, 129795, 129796, 129797,
                                                    129798, 129799, 129800, 129801, 129802, 129803, 129804, 129805, 129806, 129807, 129808,
                                                    129809, 129810, 130052, 130053, 130054, 130060, 130061, 130064, 130065, 130066, 130067,
                                                    130068, 130069, 130070, 130071, 130072, 130073, 130074, 130320, 130321, 130322, 130323,
                                                    130324, 130567, 130577, 130578, 130816, 130817, 130818, 130819, 130820, 130821, 130822,
                                                    130824, 130827, 130828, 130831, 130832, 130834, 130835, 130836, 130837, 130838, 130839,
                                                    130840, 130842, 130843, 130845, 130847, 130850, 130851, 130856, 130880, 130881, 130944}


@dataclasses.dataclass
class Message:
    pgn: int
    source: int
    dest: int
    priority: int
    data: bytes
    ts: float


def bst_frame(cmd: int, payload: bytes) -> bytes:
    """Actisense BST: DLE STX, command, length, payload, checksum (all bytes sum to 0), DLE ETX; DLE doubled inside."""
    body = bytes([cmd, len(payload)]) + payload
    body += bytes([(-sum(body)) & 0xFF])
    return bytes([DLE, STX]) + body.replace(bytes([DLE]), bytes([DLE, DLE])) + bytes([DLE, ETX])


def bst_n2k(m: Message) -> bytes:
    """An N2K message as an NGT-1 sends it to the PC (command 0x93), for the simulators."""
    p = bytes([m.priority]) + m.pgn.to_bytes(3, "little") + bytes([m.dest, m.source]) + int(m.ts * 1000 % 2**32).to_bytes(4, "little") + bytes([len(m.data)]) + m.data
    return bst_frame(N2K_RECEIVED, p)


class BstParser:
    def __init__(self):
        self.buf = bytearray()
        self.inside = False
        self.esc = False
        self.bad = 0

    def feed(self, data: bytes) -> list[tuple[int, bytes]]:
        out = []
        for b in data:
            if self.esc:
                self.esc = False
                if b == STX:
                    self.buf.clear()
                    self.inside = True
                elif b == ETX and self.inside:
                    self.inside = False
                    msg = bytes(self.buf)
                    if len(msg) >= 3 and sum(msg) & 0xFF == 0 and msg[1] == len(msg) - 3:
                        out.append((msg[0], msg[2:-1]))
                    else:
                        self.bad += 1
                elif b == DLE and self.inside:
                    self.buf.append(DLE)
                else:
                    self.inside = False
                continue
            if b == DLE:
                self.esc = True
            elif self.inside:
                self.buf.append(b)
        return out


class CanLink:
    """Messages over a raw CAN adapter: 29-bit identifiers, fast packets reassembled."""

    def __init__(self, bus: CB.Bus):
        self.bus = bus
        self.fp = CB.FastPacketAssembler()
        self.adapter, self.key = bus.adapter, bus.key
        self.stats = bus.stats

    async def recv(self) -> Message:
        while True:
            f = await self.bus.recv()
            if not f.extended:
                continue
            prio, pgn, sa, da = CB.j1939_split(f.can_id)
            if pgn in FAST:
                data = self.fp.feed(pgn, sa, f.data, f.ts)
                if data is None:
                    continue
            else:
                data = f.data
            return Message(pgn, sa, da, prio, data, f.ts)

    async def send(self, m: Message) -> None:
        frames = CB.fast_packet_frames(m.data) if len(m.data) > 8 else [m.data.ljust(8, b"\xff")]
        for fr in frames:
            await self.bus.send(CB.CanFrame(CB.j1939_id(m.pgn, m.source, m.priority, m.dest), fr))

    async def close(self) -> None:
        await self.bus.close()

    @property
    def listen_only(self) -> bool:
        return self.bus.listen_only


class ActisenseLink:
    def __init__(self, stream, key: str, listen_only: bool):
        self.stream, self.key, self.listen_only = stream, key, listen_only
        self.adapter = "actisense"
        self.parser = BstParser()
        self.queue: list[Message] = []
        self.stats = {"frames": 0, "bad": 0, "sent": 0}

    async def setup(self, guard) -> None:
        guard.check("RECEIVER_SETUP")
        await self.stream.write(bst_frame(NGT_COMMAND, NGT_RECEIVE_ALL))

    async def recv(self) -> Message:
        while not self.queue:
            data = await self.stream.read(4096)
            if not data:
                raise ConnectorError("CONN_CLOSED", f"{self.key}: connection closed")
            now = time.time()
            for cmd, p in self.parser.feed(data):
                if cmd == N2K_RECEIVED and len(p) >= 11 and len(p) >= 11 + p[10]:
                    self.queue.append(Message(p[1] | p[2] << 8 | p[3] << 16, p[5], p[4], p[0] & 7, bytes(p[11:11 + p[10]]), now))
            self.stats["bad"] = self.parser.bad
        self.stats["frames"] += 1
        return self.queue.pop(0)

    async def send(self, m: Message) -> None:
        if self.listen_only:
            raise ConnectorError("OP_FORBIDDEN", "the gateway was opened listen-only")
        p = bytes([m.priority]) + m.pgn.to_bytes(3, "little") + bytes([m.dest, len(m.data)]) + m.data
        await self.stream.write(bst_frame(N2K_SEND, p))
        self.stats["sent"] += 1

    async def close(self) -> None:
        await self.stream.close()


async def open_link(conn: dict, guard, listen_only: bool = True):
    if conn.get("adapter") == "actisense":
        from opcare_connector_sdk.lines import open_stream
        serial = conn.get("transport", "serial") == "serial"
        stream = await open_stream({"transport": "serial", "serial": {"baud": 115200, **(conn.get("serial") or {})}} if serial
                                   else {"transport": "tcp", "host": conn["host"], "port": conn["port"]}, 10)
        link = ActisenseLink(stream, conn["serial"]["device"] if serial else f"{conn['host']}:{conn['port']}", listen_only)
        if conn.get("configure_gateway", True):
            await link.setup(guard)
        return link
    return CanLink(await CB.open_bus({"bitrate": 250000, **conn}, listen_only=listen_only))
