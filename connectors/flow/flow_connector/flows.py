"""Flow export decoding (Opcare's own code): NetFlow v5, NetFlow v9 (RFC 3954) and IPFIX (RFC 7011) with templates and
options templates, and sFlow v5 (sflow.org) flow samples (raw packet headers, IPv4 / IPv6 data) and generic interface
counters. Everything is turned into Flow records — addresses, ports, protocol, interfaces, AS numbers, bytes and
packets already multiplied by the sampling rate — and InterfaceCounters.

Templates are kept per exporter and observation domain; a data set whose template has not arrived yet is counted
(`no_template`) and dropped, as RFC 7011 section 8 expects of a collector.
"""
from __future__ import annotations

import ipaddress
import struct
import time
from dataclasses import dataclass, field

PROTOCOLS = {1: "icmp", 6: "tcp", 17: "udp", 47: "gre", 50: "esp", 58: "ipv6-icmp", 89: "ospf", 132: "sctp"}
PROTOCOL_NUMBERS = {v: k for k, v in PROTOCOLS.items()}

# IPFIX / NetFlow v9 information elements this collector uses (IANA IPFIX registry; v9 field types share the numbers)
IE = {1: "octets", 2: "packets", 4: "protocol", 5: "tos", 6: "tcp_flags", 7: "src_port", 8: "src", 9: "src_mask", 10: "in_if",
      11: "dst_port", 12: "dst", 13: "dst_mask", 14: "out_if", 15: "next_hop", 16: "src_as", 17: "dst_as", 21: "end_uptime",
      22: "start_uptime", 27: "src", 28: "dst", 29: "src_mask", 30: "dst_mask", 34: "sampling_interval", 58: "vlan", 61: "direction",
      62: "next_hop", 85: "octets_total", 86: "packets_total", 136: "end_reason", 150: "start_s", 151: "end_s", 152: "start_ms",
      153: "end_ms", 160: "system_init_ms", 305: "sampling_interval", 302: "selector_id", 41: "exported_messages", 42: "exported_flows"}
IE_NAMES = {1: "octetDeltaCount", 2: "packetDeltaCount", 4: "protocolIdentifier", 5: "ipClassOfService", 6: "tcpControlBits",
            7: "sourceTransportPort", 8: "sourceIPv4Address", 10: "ingressInterface", 11: "destinationTransportPort",
            12: "destinationIPv4Address", 14: "egressInterface", 15: "ipNextHopIPv4Address", 16: "bgpSourceAsNumber",
            17: "bgpDestinationAsNumber", 21: "flowEndSysUpTime", 22: "flowStartSysUpTime", 27: "sourceIPv6Address",
            28: "destinationIPv6Address", 34: "samplingInterval", 58: "vlanId", 61: "flowDirection", 85: "octetTotalCount",
            86: "packetTotalCount", 136: "flowEndReason", 150: "flowStartSeconds", 151: "flowEndSeconds", 152: "flowStartMilliseconds",
            153: "flowEndMilliseconds", 305: "samplingPacketInterval"}
ADDRESS_FIELDS = {8, 12, 15, 27, 28, 62}


class FlowError(ValueError):
    pass


@dataclass
class Flow:
    src: str = ""
    dst: str = ""
    src_port: int = 0
    dst_port: int = 0
    protocol: int = 0
    bytes: float = 0
    packets: float = 0
    in_if: int = 0
    out_if: int = 0
    tos: int = 0
    src_as: int = 0
    dst_as: int = 0
    vlan: int = 0


@dataclass
class Counters:
    if_index: int
    if_type: int = 0
    speed: int = 0
    direction: int = 0
    status: int = 0
    in_octets: int = 0
    in_packets: int = 0
    in_errors: int = 0
    in_discards: int = 0
    out_octets: int = 0
    out_packets: int = 0
    out_errors: int = 0
    out_discards: int = 0


@dataclass
class Datagram:
    kind: str                       # netflow5 | netflow9 | ipfix | sflow5
    source_id: object               # v5 engine (type << 8 | id), v9 source id, IPFIX observation domain, sFlow agent address
    export_time: float
    sequence: int
    flows: list = field(default_factory=list)
    counters: list = field(default_factory=list)
    templates: int = 0
    no_template: int = 0
    sampling: int = 1


@dataclass
class Template:
    fields: list                    # [(element id, length, enterprise)]
    scope: int = 0                  # options templates: number of scope fields
    length: int | None = None       # fixed length, or None with variable-length fields


class TemplateCache:
    """Templates and the sampling interval announced by options records, per (exporter address, kind, domain)."""

    def __init__(self):
        self.templates: dict[tuple, Template] = {}
        self.sampling: dict[tuple, int] = {}
        self.updated: dict[tuple, float] = {}

    def __len__(self) -> int:
        return len(self.templates)


def _ip(b: bytes) -> str:
    return str(ipaddress.ip_address(b))


def _uint(b: bytes) -> int:
    return int.from_bytes(b, "big")


def parse(data: bytes, exporter: str, cache: TemplateCache) -> Datagram:
    if len(data) < 4:
        raise FlowError("datagram too short")
    version = struct.unpack_from(">H", data)[0]
    if version == 5:
        return _v5(data)
    if version == 9:
        return _v9(data, exporter, cache)
    if version == 10:
        return _ipfix(data, exporter, cache)
    if struct.unpack_from(">I", data)[0] == 5:
        return _sflow(data)
    raise FlowError(f"unknown flow export version {version}")


# ------------------------------------------------------------------ NetFlow v5
def _v5(d: bytes) -> Datagram:
    if len(d) < 24:
        raise FlowError("NetFlow v5 header too short")
    _, count, uptime, secs, nsecs, seq, etype, eid, sampling = struct.unpack_from(">HHIIIIBBH", d)
    if len(d) < 24 + 48 * count:
        raise FlowError("NetFlow v5 datagram shorter than its record count")
    rate = (sampling & 0x3FFF) or 1
    out = Datagram("netflow5", etype << 8 | eid, secs + nsecs / 1e9, seq, sampling=rate)
    for i in range(count):
        (src, dst, nh, inp, outp, pk, octs, first, last, sp, dp, _, flags, proto, tos, sas, das, smask, dmask, _) = \
            struct.unpack_from(">4s4s4sHHIIIIHHBBBBHHBBH", d, 24 + 48 * i)
        out.flows.append(Flow(_ip(src), _ip(dst), sp, dp, proto, octs * rate, pk * rate, inp, outp, tos, sas, das))
    return out


# ------------------------------------------------------------------ NetFlow v9 and IPFIX
def _template_records(body: bytes, ipfix: bool, options: bool) -> list[tuple[int, Template]]:
    out, p = [], 0
    while p + 4 <= len(body):
        scope = 0
        if options and not ipfix:                                        # v9: template id, scope length, option length (bytes)
            if p + 6 > len(body):
                break
            tid, slen, olen = struct.unpack_from(">HHH", body, p)
            p += 6
            scope, count = slen // 4, (slen + olen) // 4
        else:
            tid, count = struct.unpack_from(">HH", body, p)
            p += 4
            if options:
                scope = struct.unpack_from(">H", body, p)[0]
                p += 2
        if tid == 0 and count == 0:
            break                                                        # padding
        fields = []
        for _ in range(count):
            if p + 4 > len(body):
                raise FlowError("template record cut short")
            fid, flen = struct.unpack_from(">HH", body, p)
            p += 4
            ent = 0
            if ipfix and fid & 0x8000:
                ent = struct.unpack_from(">I", body, p)[0]
                p += 4
                fid &= 0x7FFF
            fields.append((fid, flen, ent))
        fixed = None if any(f[1] == 0xFFFF for f in fields) else sum(f[1] for f in fields)
        if count:
            out.append((tid, Template(fields, scope, fixed)))
    return out


def _records(body: bytes, t: Template):
    p = 0
    minimum = t.length if t.length is not None else len(t.fields)
    while len(body) - p >= max(minimum, 1):
        rec = []
        for fid, flen, ent in t.fields:
            if flen == 0xFFFF:
                flen = body[p]
                p += 1
                if flen == 255:
                    flen = struct.unpack_from(">H", body, p)[0]
                    p += 2
            if p + flen > len(body):
                return
            rec.append((fid, ent, body[p:p + flen]))
            p += flen
        yield rec


def _flow_of(rec, rate: int) -> Flow:
    f = Flow()
    for fid, ent, v in rec:
        if ent:
            continue
        name = IE.get(fid)
        if name is None:
            continue
        if fid in ADDRESS_FIELDS:
            if len(v) in (4, 16) and name in ("src", "dst"):
                setattr(f, name, _ip(v))
            continue
        n = _uint(v)
        if name in ("octets", "octets_total"):
            f.bytes = n * rate
        elif name in ("packets", "packets_total"):
            f.packets = n * rate
        elif hasattr(f, name):
            setattr(f, name, n)
    return f


def _sets(d: bytes, start: int, end: int, ipfix: bool, exporter: str, domain: int, cache: TemplateCache, out: Datagram) -> None:
    kind = "ipfix" if ipfix else "v9"
    p = start
    data_sets = []
    while p + 4 <= end:
        sid, slen = struct.unpack_from(">HH", d, p)
        if slen < 4 or p + slen > end:
            raise FlowError(f"{kind}: set length {slen} out of range")
        body = d[p + 4:p + slen]
        p += slen
        tmpl_id, opt_id = (2, 3) if ipfix else (0, 1)
        if sid in (tmpl_id, opt_id):
            for tid, t in _template_records(body, ipfix, sid == opt_id):
                cache.templates[(exporter, kind, domain, tid)] = t
                cache.updated[(exporter, kind, domain, tid)] = time.monotonic()
                out.templates += 1
        elif sid >= 256:
            data_sets.append((sid, body))
    for sid, body in data_sets:                                          # after this datagram's templates
        t = cache.templates.get((exporter, kind, domain, sid))
        if t is None:
            out.no_template += 1
            continue
        for rec in _records(body, t):
            if t.scope:                                                  # options data: the sampling interval
                for fid, ent, v in rec:
                    if not ent and fid in (34, 305) and _uint(v):
                        cache.sampling[(exporter, kind, domain)] = _uint(v)
                continue
            out.flows.append(_flow_of(rec, cache.sampling.get((exporter, kind, domain), 1)))
    out.sampling = cache.sampling.get((exporter, kind, domain), 1)


def _v9(d: bytes, exporter: str, cache: TemplateCache) -> Datagram:
    if len(d) < 20:
        raise FlowError("NetFlow v9 header too short")
    _, count, uptime, secs, seq, source = struct.unpack_from(">HHIIII", d)
    out = Datagram("netflow9", source, secs, seq)
    _sets(d, 20, len(d), False, exporter, source, cache, out)
    return out


def _ipfix(d: bytes, exporter: str, cache: TemplateCache) -> Datagram:
    if len(d) < 16:
        raise FlowError("IPFIX header too short")
    _, length, secs, seq, domain = struct.unpack_from(">HHIII", d)
    if length > len(d) or length < 16:
        raise FlowError("IPFIX message length does not match the datagram")
    out = Datagram("ipfix", domain, secs, seq)
    _sets(d, 16, length, True, exporter, domain, cache, out)
    return out


# ------------------------------------------------------------------ sFlow v5
class _R:
    def __init__(self, b: bytes, p: int = 0, end: int | None = None):
        self.b, self.p, self.end = b, p, len(b) if end is None else end

    def u32(self) -> int:
        if self.p + 4 > self.end:
            raise FlowError("sFlow structure cut short")
        v = struct.unpack_from(">I", self.b, self.p)[0]
        self.p += 4
        return v

    def u64(self) -> int:
        return self.u32() << 32 | self.u32()

    def raw(self, n: int) -> bytes:
        if self.p + n > self.end:
            raise FlowError("sFlow structure cut short")
        v = self.b[self.p:self.p + n]
        self.p += (n + 3) & ~3                                           # XDR: opaque data padded to 4 bytes
        return v

    def address(self) -> str:
        t = self.u32()
        return _ip(self.raw(4)) if t == 1 else _ip(self.raw(16)) if t == 2 else ""


def _packet_header(h: bytes, proto: int, frame_len: int) -> Flow | None:
    """A sampled packet's first bytes (header protocol 1 = Ethernet, 11 = IPv4, 12 = IPv6)."""
    f = Flow(bytes=frame_len, packets=1)
    p = 0
    if proto == 1:
        if len(h) < 14:
            return None
        et, p = struct.unpack_from(">H", h, 12)[0], 14
        while et in (0x8100, 0x88A8) and len(h) >= p + 4:
            f.vlan = struct.unpack_from(">H", h, p)[0] & 0x0FFF
            et, p = struct.unpack_from(">H", h, p + 2)[0], p + 4
        if et not in (0x0800, 0x86DD):
            return f
        proto = 11 if et == 0x0800 else 12
    if proto == 11 and len(h) >= p + 20:
        ihl = (h[p] & 0x0F) * 4
        f.tos, f.protocol = h[p + 1], h[p + 9]
        f.src, f.dst = _ip(h[p + 12:p + 16]), _ip(h[p + 16:p + 20])
        p += ihl
    elif proto == 12 and len(h) >= p + 40:
        f.protocol = h[p + 6]
        f.src, f.dst = _ip(h[p + 8:p + 24]), _ip(h[p + 24:p + 40])
        p += 40
    else:
        return f
    if f.protocol in (6, 17, 132) and len(h) >= p + 4:
        f.src_port, f.dst_port = struct.unpack_from(">HH", h, p)
    return f


def _sflow(d: bytes) -> Datagram:
    r = _R(d)
    r.u32()                                                              # version 5
    agent = r.address()
    sub, seq, uptime, n = r.u32(), r.u32(), r.u32(), r.u32()
    out = Datagram("sflow5", agent if not sub else f"{agent}/{sub}", time.time(), seq)
    for _ in range(n):
        fmt, slen = r.u32(), r.u32()
        s = _R(d, r.p, r.p + slen)
        r.p += slen
        ent, kind = fmt >> 12, fmt & 0xFFF
        if ent != 0:
            continue
        if kind in (1, 3):                                               # flow sample, expanded flow sample
            s.u32()                                                      # sequence
            if kind == 1:
                s.u32()
            else:
                s.u32(), s.u32()
            rate, pool, drops = s.u32(), s.u32(), s.u32()
            if kind == 1:
                inp, outp = s.u32() & 0x3FFFFFFF, s.u32() & 0x3FFFFFFF
            else:
                s.u32()
                inp = s.u32()
                s.u32()
                outp = s.u32()
            out.sampling = rate or 1
            flow = None
            for _ in range(s.u32()):
                rfmt, rlen = s.u32(), s.u32()
                rr = _R(d, s.p, s.p + rlen)
                s.p += rlen
                if rfmt == 1:                                            # raw packet header
                    hp, frame, _, hlen = rr.u32(), rr.u32(), rr.u32(), rr.u32()
                    flow = _packet_header(rr.raw(hlen), hp, frame) or flow
                elif rfmt == 3 and flow is None:                         # IPv4 data
                    length, proto = rr.u32(), rr.u32()
                    src, dst = _ip(rr.raw(4)), _ip(rr.raw(4))
                    sp, dp = rr.u32(), rr.u32()
                    flow = Flow(src, dst, sp, dp, proto, length, 1)
                elif rfmt == 4 and flow is None:                         # IPv6 data
                    length, proto = rr.u32(), rr.u32()
                    src, dst = _ip(rr.raw(16)), _ip(rr.raw(16))
                    sp, dp = rr.u32(), rr.u32()
                    flow = Flow(src, dst, sp, dp, proto, length, 1)
            if flow:
                flow.bytes *= out.sampling
                flow.packets *= out.sampling
                flow.in_if, flow.out_if = inp, outp
                out.flows.append(flow)
        elif kind in (2, 4):                                             # counters sample
            s.u32()
            s.u32() if kind == 2 else (s.u32(), s.u32())
            for _ in range(s.u32()):
                rfmt, rlen = s.u32(), s.u32()
                rr = _R(d, s.p, s.p + rlen)
                s.p += rlen
                if rfmt == 1:                                            # generic interface counters
                    c = Counters(rr.u32(), rr.u32(), rr.u64(), rr.u32(), rr.u32())
                    c.in_octets = rr.u64()
                    uc, mc, bc = rr.u32(), rr.u32(), rr.u32()
                    c.in_packets = uc + mc + bc
                    c.in_discards, c.in_errors = rr.u32(), rr.u32()
                    rr.u32()
                    c.out_octets = rr.u64()
                    uc, mc, bc = rr.u32(), rr.u32(), rr.u32()
                    c.out_packets = uc + mc + bc
                    c.out_discards, c.out_errors = rr.u32(), rr.u32()
                    out.counters.append(c)
    return out


def proto_name(n: int) -> str:
    return PROTOCOLS.get(n, str(n))
