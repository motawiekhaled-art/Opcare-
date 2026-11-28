"""WS-Discovery Probe (SOAP-over-UDP, ONVIF Core 7.3) for ONVIF cameras: one Probe for NetworkVideoTransmitter
to 239.255.255.250:3702 from a free port, then the ProbeMatches that come back for `listen_s` seconds.
"""
from __future__ import annotations

import asyncio
import re
import socket
import uuid
from urllib.parse import unquote, urlsplit

from opcare_connector_sdk import ReadOnlyGuard

from .onvif import parse_xml

TARGET = ("239.255.255.250", 3702)
D = "http://schemas.xmlsoap.org/ws/2005/04/discovery"


def probe_message(message_id: str) -> bytes:
    return (f'<?xml version="1.0" encoding="UTF-8"?><s:Envelope xmlns:s="http://www.w3.org/2003/05/soap-envelope" '
            f'xmlns:a="http://schemas.xmlsoap.org/ws/2004/08/addressing" xmlns:d="{D}" '
            f'xmlns:dn="http://www.onvif.org/ver10/network/wsdl"><s:Header>'
            f'<a:Action s:mustUnderstand="1">{D}/Probe</a:Action><a:MessageID>uuid:{message_id}</a:MessageID>'
            f'<a:To s:mustUnderstand="1">urn:schemas-xmlsoap-org:ws:2005:04:discovery</a:To></s:Header>'
            f'<s:Body><d:Probe><d:Types>dn:NetworkVideoTransmitter</d:Types></d:Probe></s:Body></s:Envelope>').encode()


def parse_matches(data: bytes) -> list[dict]:
    try:
        root = parse_xml(data)
    except Exception:                                        # noqa: BLE001 - anything unreadable is ignored
        return []
    out = []
    for m in root.iter(f"{{{D}}}ProbeMatch"):
        xaddrs = (m.findtext(f"{{{D}}}XAddrs") or "").split()
        scopes = (m.findtext(f"{{{D}}}Scopes") or "").split()
        sc = {}
        for s in scopes:
            mm = re.match(r"onvif://www\.onvif\.org/(name|hardware|location|mfr|manufacturer)/(.+)", s)
            if mm:
                sc.setdefault(mm.group(1), unquote(mm.group(2)).replace("_", " "))
        host = urlsplit(xaddrs[0]).hostname if xaddrs else None
        port = urlsplit(xaddrs[0]).port if xaddrs else None
        out.append({"host": host, "port": port or 80, "xaddrs": xaddrs, "name": sc.get("name"),
                    "hardware": sc.get("hardware"), "manufacturer": sc.get("mfr") or sc.get("manufacturer"),
                    "location": sc.get("location")})
    return out


class _Collector(asyncio.DatagramProtocol):
    def __init__(self):
        self.found: list[dict] = []

    def datagram_received(self, data, addr):
        for m in parse_matches(data):
            m["host"] = m["host"] or addr[0]
            if not any(x["xaddrs"] == m["xaddrs"] for x in self.found):
                self.found.append(m)


async def probe(guard: ReadOnlyGuard, listen_s: float = 5, target: tuple = TARGET) -> list[dict]:
    guard.check("Probe")
    loop = asyncio.get_running_loop()
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    sock.setsockopt(socket.IPPROTO_IP, socket.IP_MULTICAST_TTL, 2)
    sock.bind(("0.0.0.0", 0))
    transport, proto = await loop.create_datagram_endpoint(_Collector, sock=sock)
    try:
        transport.sendto(probe_message(str(uuid.uuid4())), target)
        await asyncio.sleep(listen_s)
    finally:
        transport.close()
    return proto.found

