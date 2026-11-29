"""Simulated KNX installation behind a KNX IP interface / router, for tests and the demo.

KNXnet/IP tunnelling server (UDP, 03_08_04): description, connect (up to `tunnels` connections), connection state,
disconnect, tunnelling requests with sequence counters and acks, L_Data.con for frames sent by clients. Group
telegrams of a small office floor (room temperature and set point, lights, dimmer, blinds, HVAC mode, CO2,
energy meter, weather station, window contact) are sent to every tunnel as the values change; A_GroupValue_Read
gets an A_GroupValue_Response from the group's device (the wind speed group has no read flag, so it never
answers). With `routing=True` the same telegrams also go to the KNX IP multicast group, and reads arriving
there are answered there.

Everything the clients send is recorded in `received` (service, APCI) so tests can check that nothing but reads
reached the bus.
"""
from __future__ import annotations

import asyncio
import ipaddress
import math
import socket
import struct
import time

GA = lambda m, mi, s: (m << 11) | (mi << 8) | s  # noqa: E731


def ga_str(ga: int) -> str:
    return f"{ga >> 11}/{(ga >> 8) & 7}/{ga & 0xFF}"


def enc_float16(v: float) -> bytes:
    m, e = round(v * 100), 0
    while not -2048 <= m <= 2047:
        m, e = round(m / 2), e + 1
    raw = ((e & 0xF) << 11) | (m & 0x7FF) | (0x8000 if m < 0 else 0)
    return struct.pack(">H", raw)


def encode(dpt: str, v) -> tuple[bytes, bool]:
    """value -> (payload, small) as a KNX device would send it."""
    main = int(dpt.split(".")[0])
    if main == 1:
        return bytes([1 if v else 0]), True
    if main == 3:
        return bytes([(8 if v > 0 else 0) | min(7, abs(int(v)))]), True
    if main == 5:
        return bytes([round(v * 255 / 100) if dpt == "5.001" else int(v)]), False
    if main == 9:
        return enc_float16(v), False
    if main == 13:
        return struct.pack(">i", int(v)), False
    if main == 14:
        return struct.pack(">f", v), False
    if main == 16:
        return str(v).encode("latin-1")[:14].ljust(14, b"\x00"), False
    if main == 20:
        return bytes([int(v)]), False
    raise ValueError(dpt)


# group address -> (name, dpt, function of t, answers reads, send period s)
def floor_objects(t0: float) -> dict:
    return {
        GA(1, 1, 1): ("Room 101 temperature", "9.001", lambda t: round(21.5 + 1.5 * math.sin((t - t0) / 120), 2), True, 5),
        GA(1, 1, 2): ("Room 101 set point", "9.001", lambda t: 22.0, True, 60),
        GA(1, 1, 3): ("Room 101 HVAC mode", "20.102", lambda t: 1 if int((t - t0) // 240) % 2 == 0 else 3, True, 30),
        GA(1, 1, 4): ("Room 101 CO2", "9.008", lambda t: round(650 + 150 * math.sin((t - t0) / 200), 0), True, 10),
        GA(0, 0, 1): ("Office lights", "1.001", lambda t: int((t - t0) // 20) % 2 == 0, True, 20),
        GA(0, 0, 2): ("Office dimmer", "5.001", lambda t: 40.0 + 20 * (int((t - t0) // 30) % 3), True, 30),
        GA(2, 1, 1): ("Blinds position", "5.001", lambda t: 0.0 if int((t - t0) // 60) % 2 == 0 else 75.0, True, 60),
        GA(2, 2, 1): ("Window contact", "1.019", lambda t: int((t - t0) // 45) % 4 == 3, True, 15),
        GA(3, 0, 1): ("Floor energy", "13.013", lambda t: 128400 + int((t - t0) / 6), True, 15),
        GA(3, 0, 2): ("Floor power", "14.056", lambda t: round(4200 + 600 * math.sin((t - t0) / 90), 1), True, 5),
        GA(4, 0, 1): ("Outdoor brightness", "9.004", lambda t: round(18000 + 4000 * math.sin((t - t0) / 300), 0), True, 30),
        GA(4, 0, 2): ("Wind speed", "9.005", lambda t: round(3.2 + 1.5 * abs(math.sin((t - t0) / 50)), 1), False, 10),
        GA(5, 0, 1): ("Floor name", "16.001", lambda t: "Floor 3 East", True, 300),
    }


DEVICE_OF = {1: "1.1.11", 0: "1.1.21", 2: "1.1.31", 3: "1.1.41", 4: "1.1.51", 5: "1.1.1"}


def ia(text: str) -> int:
    a, b, c = (int(x) for x in text.split("."))
    return (a << 12) | (b << 8) | c


def header(service: int, body: bytes) -> bytes:
    return struct.pack(">BBHH", 6, 0x10, service, 6 + len(body)) + body


def cemi_ind(src: int, ga: int, apci: int, payload: bytes, small: bool, code: int = 0x29) -> bytes:
    if small:
        tpdu = bytes([(apci >> 8) & 3, (apci & 0xC0) | (payload[0] & 0x3F)])
    else:
        tpdu = bytes([(apci >> 8) & 3, apci & 0xC0]) + payload
    return bytes([code, 0, 0xBC, 0xE0]) + struct.pack(">HH", src, ga) + bytes([len(tpdu) - 1]) + tpdu


class KnxGateway:
    def __init__(self, host: str = "127.0.0.1", port: int = 0, tunnels: int = 4, routing: bool = False,
                 multicast: tuple[str, int] = ("224.0.23.12", 3671), name: str = "Opcare KNX IP Router"):
        self.host, self.port, self.max_tunnels, self.routing, self.multicast, self.name = host, port, tunnels, routing, multicast, name
        self.t0 = time.time()
        self.objects = floor_objects(self.t0)
        self.override: dict[int, object] = {}
        self.tunnels: dict[int, dict] = {}                 # channel -> {addr, seq_out, seq_in, ia, last}
        self.received: list[tuple[str, int | None]] = []   # (service, apci) from clients
        self.acks_received = 0
        self.transport = None
        self.mtransport = None
        self.task = None
        self.drop_acks = 0                                 # tests: ignore this many client acks
        self.last_sent: dict[int, float] = {}

    def value(self, ga: int):
        if ga in self.override:
            return self.override[ga]
        return self.objects[ga][2](time.time())

    # ---------------------------------------------------------------- server
    async def start(self) -> "KnxGateway":
        loop = asyncio.get_running_loop()
        gw = self

        class P(asyncio.DatagramProtocol):
            def connection_made(self, tr):
                self.tr = tr

            def datagram_received(self, data, addr):
                gw._on_unicast(data, addr)
        self.transport, _ = await loop.create_datagram_endpoint(P, local_addr=(self.host, self.port))
        self.port = self.transport.get_extra_info("sockname")[1]
        if self.routing:
            s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM, socket.IPPROTO_UDP)
            s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            if hasattr(socket, "SO_REUSEPORT"):
                s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEPORT, 1)
            s.bind(("", self.multicast[1]))
            s.setsockopt(socket.IPPROTO_IP, socket.IP_ADD_MEMBERSHIP,
                         struct.pack("4s4s", ipaddress.IPv4Address(self.multicast[0]).packed, ipaddress.IPv4Address("127.0.0.1").packed))
            s.setsockopt(socket.IPPROTO_IP, socket.IP_MULTICAST_IF, ipaddress.IPv4Address("127.0.0.1").packed)
            s.setsockopt(socket.IPPROTO_IP, socket.IP_MULTICAST_LOOP, 1)
            s.setblocking(False)

            class M(asyncio.DatagramProtocol):
                def datagram_received(self, data, addr):
                    gw._on_multicast(data, addr)
            self.mtransport, _ = await loop.create_datagram_endpoint(M, sock=s)
        self.task = asyncio.create_task(self._drive())
        return self

    def stop(self) -> None:
        if self.task:
            self.task.cancel()
        for tr in (self.transport, self.mtransport):
            if tr:
                tr.close()

    def _dib(self) -> bytes:
        dev = bytes([0x20, 0]) + struct.pack(">HH", ia("1.1.0"), 0) + bytes.fromhex("00fa12345678") \
            + ipaddress.IPv4Address(self.multicast[0]).packed + bytes.fromhex("0200c0a80105") + self.name.encode()[:30].ljust(30, b"\x00")
        fam = bytes([0x02, 0x02, 0x03, 0x02, 0x04, 0x02, 0x05, 0x02])
        return bytes([len(dev) + 2, 0x01]) + dev + bytes([len(fam) + 2, 0x02]) + fam

    def _reply_addr(self, hp: bytes, addr) -> tuple[str, int]:
        host = str(ipaddress.IPv4Address(hp[2:6]))
        port = struct.unpack_from(">H", hp, 6)[0]
        return addr if host == "0.0.0.0" or port == 0 else (host, port)

    def _on_unicast(self, data: bytes, addr) -> None:
        if len(data) < 6:
            return
        service = struct.unpack_from(">H", data, 2)[0]
        body = data[6:]
        if service == 0x0203:
            self.received.append(("DESCRIPTION", None))
            self.transport.sendto(header(0x0204, self._dib()), self._reply_addr(body[:8], addr))
        elif service == 0x0205:
            self.received.append(("CONNECT", None))
            ctrl, data_ep = self._reply_addr(body[:8], addr), self._reply_addr(body[8:16], addr)
            cri = body[16:20]
            if cri[1] != 0x04:
                self.transport.sendto(header(0x0206, bytes([0, 0x22])), ctrl)
                return
            if len(self.tunnels) >= self.max_tunnels:
                self.transport.sendto(header(0x0206, bytes([0, 0x24])), ctrl)
                return
            ch = next(c for c in range(1, 256) if c not in self.tunnels)
            addr_ia = ia(f"1.1.{249 + ch}")
            self.tunnels[ch] = {"addr": data_ep, "seq_out": 0, "seq_in": 0, "ia": addr_ia, "pending": None}
            hp = struct.pack(">BB4sH", 8, 1, ipaddress.IPv4Address(self.host).packed, self.port)
            self.transport.sendto(header(0x0206, bytes([ch, 0]) + hp + bytes([4, 4]) + struct.pack(">H", addr_ia)), ctrl)
        elif service == 0x0207:
            self.received.append(("CONNECTIONSTATE", None))
            ch = body[0]
            self.transport.sendto(header(0x0208, bytes([ch, 0 if ch in self.tunnels else 0x21])), self._reply_addr(body[2:10], addr))
        elif service == 0x0209:
            self.received.append(("DISCONNECT", None))
            ch = body[0]
            self.tunnels.pop(ch, None)
            self.transport.sendto(header(0x020A, bytes([ch, 0])), self._reply_addr(body[2:10], addr))
        elif service == 0x020A:
            self.received.append(("DISCONNECT_RESPONSE", None))
        elif service == 0x0421:
            self.received.append(("TUNNEL_ACK", None))
            if self.drop_acks:
                self.drop_acks -= 1
                return
            ch, seq = body[1], body[2]
            tu = self.tunnels.get(ch)
            if tu and tu["pending"] and tu["pending"][0] == seq:
                tu["pending"][1].set()
            self.acks_received += 1
        elif service == 0x0420:
            ch, seq = body[1], body[2]
            cemi = body[4:]
            tu = self.tunnels.get(ch)
            apci = self._apci(cemi)
            self.received.append(("TUNNELLING_REQUEST", apci))
            if not tu:
                return
            self.transport.sendto(header(0x0421, bytes([4, ch, seq, 0])), tu["addr"])
            if seq != tu["seq_in"]:
                return
            tu["seq_in"] = (seq + 1) & 0xFF
            con = bytearray(cemi)
            con[0] = 0x2E
            src_off = 2 + cemi[1] + 2
            con[src_off:src_off + 2] = struct.pack(">H", tu["ia"])
            asyncio.get_running_loop().create_task(self._send_tunnel(ch, bytes(con)))
            if apci == 0:
                self._answer_read(struct.unpack_from(">H", cemi, src_off + 2)[0])

    def _apci(self, cemi: bytes) -> int | None:
        try:
            i = 2 + cemi[1]
            tpdu = cemi[i + 7:]
            return (((tpdu[0] & 3) << 8) | tpdu[1]) & 0x3C0
        except IndexError:
            return None

    def _on_multicast(self, data: bytes, addr) -> None:
        if len(data) < 6 or struct.unpack_from(">H", data, 2)[0] != 0x0530:
            return
        cemi = data[6:]
        src = struct.unpack_from(">H", cemi, 2 + cemi[1] + 2)[0]
        if src in {ia(x) for x in DEVICE_OF.values()}:
            return                                          # our own telegrams, looped back
        apci = self._apci(cemi)
        self.received.append(("ROUTING_INDICATION", apci))
        if apci == 0:
            self._answer_read(struct.unpack_from(">H", cemi, 2 + cemi[1] + 4)[0])

    def _answer_read(self, ga: int) -> None:
        obj = self.objects.get(ga)
        if obj and obj[3]:
            asyncio.get_running_loop().create_task(self.send_group(ga, 0x040))

    # ---------------------------------------------------------------- telegrams to the clients
    async def send_group(self, ga: int, apci: int = 0x080) -> None:
        name, dpt, fn, _, _ = self.objects[ga]
        payload, small = encode(dpt, self.value(ga))
        src = ia(DEVICE_OF[ga >> 11])
        self.last_sent[ga] = time.time()
        for ch in list(self.tunnels):
            await self._send_tunnel(ch, cemi_ind(src, ga, apci, payload, small))
        if self.routing and self.mtransport:
            self.mtransport.sendto(header(0x0530, cemi_ind(src, ga, apci, payload, small)), self.multicast)

    async def _send_tunnel(self, ch: int, cemi: bytes) -> None:
        tu = self.tunnels.get(ch)
        if not tu:
            return
        while tu.get("busy"):
            await asyncio.sleep(0.005)
        tu["busy"] = True
        try:
            seq = tu["seq_out"]
            for attempt in (1, 2):
                ev = asyncio.Event()
                tu["pending"] = (seq, ev)
                self.transport.sendto(header(0x0420, bytes([4, ch, seq, 0]) + cemi), tu["addr"])
                try:
                    await asyncio.wait_for(ev.wait(), 1.0)
                    break
                except asyncio.TimeoutError:
                    if attempt == 2:                       # 03_08_04 2.6: no ack twice -> disconnect the tunnel
                        self.tunnels.pop(ch, None)
                        self.transport.sendto(header(0x0209, bytes([ch, 0]) + struct.pack(">BB4sH", 8, 1, ipaddress.IPv4Address(self.host).packed, self.port)), tu["addr"])
                        return
            tu["seq_out"] = (seq + 1) & 0xFF
        finally:
            tu["busy"] = False
            tu["pending"] = None

    async def _drive(self) -> None:
        while True:
            now = time.time()
            for ga, (_, _, _, _, period) in self.objects.items():
                if now - self.last_sent.get(ga, 0) >= period:
                    await self.send_group(ga)
            await asyncio.sleep(0.5)


if __name__ == "__main__":
    async def main():
        gw = await KnxGateway(port=3671).start()
        print(f"KNX IP interface simulator on udp/{gw.port}")
        await asyncio.Event().wait()
    asyncio.run(main())
