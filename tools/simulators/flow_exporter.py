"""Simulated flow exporters for the flow connector's tests and the demo: a router exporting NetFlow v5, NetFlow v9 or
IPFIX (templates every `template_every` datagrams, an options template announcing the sampling interval) and a switch
sending sFlow v5 (sampled packet headers plus generic interface counters), all describing the same plant network:

    10.10.1.20  historian  <-> 10.10.2.5  SCADA server      tcp/1433    ~8 Mbit/s
    10.10.3.40  engineering <-> 10.10.4.10 PLC              tcp/44818   ~1.2 Mbit/s
    10.10.2.5   SCADA server <-> 172.16.0.8 cloud gateway   tcp/8883    ~3 Mbit/s
    10.10.9.99  camera NVR  -> 10.10.2.5                    udp/554     ~12 Mbit/s
    10.10.1.1   DNS                                         udp/53      small

Every datagram is also kept in `sent` (bytes), so tests can hand them to independent decoders (python `netflow`, tshark).
The traffic is deterministic: `expected()` gives each conversation's bytes per second.

    exp = FlowExporter("ipfix", ("127.0.0.1", 2055), domain=7, period_s=1).start()
"""
from __future__ import annotations

import asyncio
import ipaddress
import itertools
import math
import socket
import struct
import time

CONVERSATIONS = [  # src, dst, protocol, src port, dst port, bytes/s, packet size, in_if, out_if
    ("10.10.1.20", "10.10.2.5", 6, 51544, 1433, 1_000_000, 1200, 3, 5),
    ("10.10.3.40", "10.10.4.10", 6, 50211, 44818, 150_000, 600, 7, 9),
    ("10.10.2.5", "172.16.0.8", 6, 40112, 8883, 375_000, 900, 5, 1),
    ("10.10.9.99", "10.10.2.5", 17, 6970, 554, 1_500_000, 1400, 11, 5),
    ("10.10.4.10", "10.10.1.1", 17, 53112, 53, 2_000, 80, 9, 3)]


def ip4(a: str) -> bytes:
    return ipaddress.ip_address(a).packed


def expected(conv=CONVERSATIONS) -> dict:
    return {(c[0], c[1], c[2], c[4]): c[5] for c in conv}


# ------------------------------------------------------------------ encoders
def netflow5(flows: list, seq: int, sampling: int = 1, engine: tuple = (0, 1)) -> bytes:
    now = time.time()
    head = struct.pack(">HHIIIIBBH", 5, len(flows), 3_600_000, int(now), int((now % 1) * 1e9), seq, engine[0], engine[1], sampling & 0x3FFF)
    body = b""
    for f in flows:
        body += struct.pack(">4s4s4sHHIIIIHHBBBBHHBBH", ip4(f["src"]), ip4(f["dst"]), ip4("10.10.0.1"), f["in_if"], f["out_if"],
                            f["packets"], f["bytes"], 3_590_000, 3_599_000, f["sport"], f["dport"], 0, 0x18 if f["proto"] == 6 else 0,
                            f["proto"], 0, 65001, 65002, 24, 24, 0)
    return head + body


TEMPLATE_FIELDS = [(8, 4), (12, 4), (7, 2), (11, 2), (4, 1), (1, 8), (2, 8), (10, 4), (14, 4), (152, 8), (153, 8)]


def _data_record(f: dict) -> bytes:
    now = int(time.time() * 1000)
    return struct.pack(">4s4sHHBQQIIQQ", ip4(f["src"]), ip4(f["dst"]), f["sport"], f["dport"], f["proto"], f["bytes"], f["packets"],
                       f["in_if"], f["out_if"], now - 9000, now)


def _pad(b: bytes) -> bytes:
    return b + b"\x00" * (-len(b) % 4)


def netflow9(flows: list, seq: int, source: int, templates: bool, sampling: int = 0) -> bytes:
    sets, count = b"", 0
    if templates:
        t = struct.pack(">HH", 256, len(TEMPLATE_FIELDS)) + b"".join(struct.pack(">HH", i, n) for i, n in TEMPLATE_FIELDS)
        sets += struct.pack(">HH", 0, 4 + len(t)) + t
        count += 1
        if sampling:
            o = _pad(struct.pack(">HHHHHHH", 257, 4, 4, 1, 4, 34, 4))     # scope: system (1, 4 bytes); option: samplingInterval
            sets += struct.pack(">HH", 1, 4 + len(o)) + o
            count += 1
            od = _pad(struct.pack(">II", 0, sampling))
            sets += struct.pack(">HH", 257, 4 + len(od)) + od
            count += 1
    if flows:
        d = b"".join(_data_record(f) for f in flows)
        d = _pad(d)
        sets += struct.pack(">HH", 256, 4 + len(d)) + d
        count += len(flows)
    return struct.pack(">HHIIII", 9, count, 3_600_000, int(time.time()), seq, source) + sets


def ipfix(flows: list, seq: int, domain: int, templates: bool, sampling: int = 0) -> bytes:
    sets = b""
    if templates:
        t = struct.pack(">HH", 256, len(TEMPLATE_FIELDS)) + b"".join(struct.pack(">HH", i, n) for i, n in TEMPLATE_FIELDS)
        sets += struct.pack(">HH", 2, 4 + len(t)) + t
        if sampling:
            o = struct.pack(">HHH", 257, 2, 1) + struct.pack(">HHHH", 149, 4, 305, 4)    # scope observationDomainId; samplingPacketInterval
            sets += struct.pack(">HH", 3, 4 + len(o)) + o
            od = struct.pack(">II", domain, sampling)
            sets += struct.pack(">HH", 257, 4 + len(od)) + od
    if flows:
        d = b"".join(_data_record(f) for f in flows)
        sets += struct.pack(">HH", 256, 4 + len(d)) + d
    return struct.pack(">HHIII", 10, 16 + len(sets), int(time.time()), seq, domain) + sets


def _xdr_opaque(b: bytes) -> bytes:
    return struct.pack(">I", len(b)) + b + b"\x00" * (-len(b) % 4)


def _packet(f: dict) -> bytes:
    ip_len = f["size"] - 14
    l4 = struct.pack(">HHIIBBHHH", f["sport"], f["dport"], 1, 1, 0x50, 0x18, 65535, 0, 0) if f["proto"] == 6 else \
        struct.pack(">HHHH", f["sport"], f["dport"], ip_len - 20, 0)
    iph = struct.pack(">BBHHHBBH4s4s", 0x45, 0, ip_len, 1, 0, 64, f["proto"], 0, ip4(f["src"]), ip4(f["dst"]))
    eth = bytes.fromhex("00163e000001" "00163e000002") + struct.pack(">H", 0x8100) + struct.pack(">HH", f.get("vlan", 10), 0x0800)
    return (eth + iph + l4)[:128]


def sflow5(samples: list, counters: list, seq: int, agent: str, rate: int) -> bytes:
    out = []
    for i, f in enumerate(samples):
        hdr = _packet(f)
        rec = struct.pack(">IIII", 1, f["size"] + 4, 4, len(hdr)) + hdr + b"\x00" * (-len(hdr) % 4)
        body = struct.pack(">IIIIIIII", seq * 100 + i, f["in_if"], rate, rate * (seq + 1), 0, f["in_if"], f["out_if"], 1)
        body += struct.pack(">II", 1, len(rec)) + rec
        out.append(struct.pack(">II", 1, len(body)) + body)
    for c in counters:
        g = struct.pack(">IIQIIQIIIIIIQIIIIII", c["if"], 6, c["speed"], 1, 3, c["in_octets"], c["in_pkts"], 0, 0, 0, c["in_err"], 0,
                        c["out_octets"], c["out_pkts"], 0, 0, 0, c["out_err"], 0)
        body = struct.pack(">III", seq, c["if"], 1) + struct.pack(">II", 1, len(g)) + g
        out.append(struct.pack(">II", 2, len(body)) + body)
    return struct.pack(">II4sIIII", 5, 1, ip4(agent), 0, seq, 3_600_000, len(out)) + b"".join(out)


# ------------------------------------------------------------------ the exporter
class FlowExporter:
    def __init__(self, kind: str, target: tuple, period_s: float = 1.0, domain: int = 7, agent: str = "10.10.0.2",
                 sampling: int = 1, template_every: int = 5, conversations=CONVERSATIONS, skip_first_template: bool = False):
        self.kind, self.target, self.period, self.domain, self.agent = kind, target, period_s, domain, agent
        self.sampling, self.template_every, self.conv = sampling, template_every, conversations
        self.skip_first_template = skip_first_template
        self.seq = itertools.count(1)
        self.sent: list[bytes] = []
        self.task: asyncio.Task | None = None
        self.sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        self.sock.bind(("127.0.0.1", 0))
        self.octets = {}                                      # sFlow interface counters

    def start(self) -> "FlowExporter":
        self.task = asyncio.create_task(self._run())
        return self

    def stop(self) -> None:
        if self.task:
            self.task.cancel()
        self.sock.close()

    def datagram(self, n: int) -> bytes:
        rate = max(1, self.sampling)
        flows = [{"src": c[0], "dst": c[1], "proto": c[2], "sport": c[3], "dport": c[4], "bytes": int(c[5] * self.period / rate),
                  "packets": max(1, int(c[5] * self.period / c[6] / rate)), "in_if": c[7], "out_if": c[8], "size": c[6]} for c in self.conv]
        if self.kind == "netflow5":
            return netflow5(flows, n * len(flows), rate if rate > 1 else 0)
        tmpl = n % self.template_every == 1 and not (self.skip_first_template and n == 1)
        if self.kind == "netflow9":
            return netflow9(flows, n, self.domain, tmpl, rate if rate > 1 else 0)
        if self.kind == "ipfix":
            return ipfix(flows, n, self.domain, tmpl, rate if rate > 1 else 0)
        # sFlow: one sampled packet per `rate` packets of each conversation in this period, plus interface counters
        samples = []
        for f in flows:
            pkts = f["bytes"] * rate / f["size"]
            k = max(1, round(pkts / rate))
            samples += [f] * k
        counters = []
        for ifx in sorted({c[7] for c in self.conv} | {c[8] for c in self.conv}):
            inb = sum(c[5] for c in self.conv if c[7] == ifx) * self.period
            outb = sum(c[5] for c in self.conv if c[8] == ifx) * self.period
            o = self.octets.setdefault(ifx, [10 ** 9, 10 ** 9, 0, 0])
            o[0] += int(inb)
            o[1] += int(outb)
            o[2] += int(inb / 1000)
            o[3] += int(outb / 1000)
            counters.append({"if": ifx, "speed": 1_000_000_000, "in_octets": o[0], "out_octets": o[1], "in_pkts": o[2], "out_pkts": o[3],
                             "in_err": 2 if ifx == 11 else 0, "out_err": 0})
        return sflow5(samples, counters, n, self.agent, rate)

    def send_one(self) -> bytes:
        d = self.datagram(next(self.seq))
        self.sent.append(d)
        self.sock.sendto(d, self.target)
        return d

    async def _run(self) -> None:
        while True:
            try:
                self.send_one()
            except OSError:
                pass
            await asyncio.sleep(self.period)


def pcap(datagrams: list[bytes], dst_port: int = 2055) -> bytes:
    """A pcap file of UDP datagrams (Ethernet/IPv4/UDP), for tshark."""
    out = struct.pack("<IHHiIII", 0xA1B2C3D4, 2, 4, 0, 0, 65535, 1)
    t = time.time()
    for i, d in enumerate(datagrams):
        udp = struct.pack(">HHHH", 40000, dst_port, 8 + len(d), 0) + d
        ip = struct.pack(">BBHHHBBH4s4s", 0x45, 0, 20 + len(udp), i, 0, 64, 17, 0, ip4("10.10.0.1"), ip4("10.10.0.250"))
        s = sum(struct.unpack(">10H", ip)) ; s = (s & 0xFFFF) + (s >> 16) ; s = (s & 0xFFFF) + (s >> 16)
        ip = ip[:10] + struct.pack(">H", ~s & 0xFFFF) + ip[12:]
        frame = bytes(6) + bytes.fromhex("00163e000009") + b"\x08\x00" + ip + udp
        out += struct.pack("<IIII", int(t), i, len(frame), len(frame)) + frame
    return out


if __name__ == "__main__":
    async def _main():
        for k, port in (("ipfix", 2055), ("sflow5", 6343)):
            FlowExporter(k, ("127.0.0.1", port)).start()
        print("exporting IPFIX to 127.0.0.1:2055 and sFlow to 127.0.0.1:6343")
        await asyncio.Event().wait()
    asyncio.run(_main())
