"""IEEE 11073 SDC consumer side (Opcare code): SOAP 1.2 with WS-Addressing 1.0 over HTTP(S) (MDPWS / DPWS,
IEEE 11073-20702), WS-Discovery 1.1 Probe and Resolve, WS-Transfer Get for the device's hosted services, and the
BICEPS (IEEE 11073-10207) Get service: GetMdib and GetMdState. Nothing here can call SetService, ContextService
or any other operation that changes the device.
"""
from __future__ import annotations

import asyncio
import socket
import ssl
import time
import urllib.error
import urllib.request
import uuid
import xml.etree.ElementTree as ET
from dataclasses import dataclass, field
from urllib.parse import urlsplit

from opcare_connector_sdk import ConnectorError, ReadOnlyGuard

S12 = "http://www.w3.org/2003/05/soap-envelope"
WSA = "http://www.w3.org/2005/08/addressing"
WSD = "http://docs.oasis-open.org/ws-dd/ns/discovery/2009/01"
DPWS = "http://docs.oasis-open.org/ws-dd/ns/dpws/2009/01"
MEX = "http://schemas.xmlsoap.org/ws/2004/09/mex"
WXF = "http://schemas.xmlsoap.org/ws/2004/09/transfer"
MDPWS = "http://standards.ieee.org/downloads/11073/11073-20702-2016"
PM = "http://standards.ieee.org/downloads/11073/11073-10207-2017/participant"
MSG = "http://standards.ieee.org/downloads/11073/11073-10207-2017/message"
XSI = "http://www.w3.org/2001/XMLSchema-instance"
SDC = "http://standards.ieee.org/downloads/11073/11073-20701-2018"
GET_ACTION = f"{SDC}/GetService"
DISCOVERY = ("239.255.255.250", 3702)
MAX_BODY = 32 * 1024 * 1024


class SdcError(ConnectorError):
    pass


def parse_xml(data: bytes) -> ET.Element:
    """SOAP forbids DTDs: anything with a DOCTYPE is refused (no entity tricks)."""
    if b"<!DOCTYPE" in data[:4096].upper() or b"<!ENTITY" in data.upper():
        raise SdcError("PROTOCOL_ERROR", "XML with a DOCTYPE or ENTITY is not accepted")
    try:
        return ET.fromstring(data)
    except ET.ParseError as exc:
        raise SdcError("PROTOCOL_ERROR", f"answer is not XML ({exc})") from None


def envelope(action: str, to: str, body: str) -> bytes:
    return (f'<?xml version="1.0" encoding="UTF-8"?><s12:Envelope xmlns:s12="{S12}" xmlns:wsa="{WSA}" '
            f'xmlns:msg="{MSG}" xmlns:pm="{PM}" xmlns:wsd="{WSD}" xmlns:dpws="{DPWS}" xmlns:mdpws="{MDPWS}">'
            f'<s12:Header><wsa:Action>{action}</wsa:Action><wsa:MessageID>urn:uuid:{uuid.uuid4()}</wsa:MessageID>'
            f'<wsa:To>{to}</wsa:To><wsa:ReplyTo><wsa:Address>{WSA}/anonymous</wsa:Address></wsa:ReplyTo></s12:Header>'
            f'<s12:Body>{body}</s12:Body></s12:Envelope>').encode()


def body_of(root: ET.Element) -> ET.Element:
    b = root.find(f"{{{S12}}}Body")
    if b is None:
        raise SdcError("PROTOCOL_ERROR", "SOAP answer without a Body")
    fault = b.find(f"{{{S12}}}Fault")
    if fault is not None:
        reason = " ".join(t.text or "" for t in fault.iter(f"{{{S12}}}Text")).strip() or "SOAP fault"
        raise SdcError("PROTOCOL_ERROR", f"device answered a fault: {reason[:200]}")
    return b


# ===================================================================== WS-Discovery 1.1
def probe_message(types: str = "dpws:Device mdpws:MedicalDevice") -> bytes:
    return envelope(f"{WSD}/Probe", "urn:docs-oasis-open-org:ws-dd:ns:discovery:2009:01",
                    f"<wsd:Probe><wsd:Types>{types}</wsd:Types></wsd:Probe>")


def resolve_message(epr: str) -> bytes:
    return envelope(f"{WSD}/Resolve", "urn:docs-oasis-open-org:ws-dd:ns:discovery:2009:01",
                    f"<wsd:Resolve><wsa:EndpointReference><wsa:Address>{epr}</wsa:Address></wsa:EndpointReference></wsd:Resolve>")


def parse_matches(data: bytes) -> list[dict]:
    try:
        root = parse_xml(data)
    except SdcError:
        return []
    out = []
    for m in list(root.iter(f"{{{WSD}}}ProbeMatch")) + list(root.iter(f"{{{WSD}}}ResolveMatch")):
        epr = m.findtext(f"{{{WSA}}}EndpointReference/{{{WSA}}}Address") or ""
        out.append({"epr": epr.strip(), "types": (m.findtext(f"{{{WSD}}}Types") or "").split(),
                    "scopes": (m.findtext(f"{{{WSD}}}Scopes") or "").split(),
                    "xaddrs": (m.findtext(f"{{{WSD}}}XAddrs") or "").split()})
    return out


class _Collector(asyncio.DatagramProtocol):
    def __init__(self, want_epr: str | None):
        self.found: list[dict] = []
        self.want = want_epr
        self.done = asyncio.Event()

    def datagram_received(self, data, addr):
        for m in parse_matches(data):
            if self.want and m["epr"] != self.want:
                continue
            if m["epr"] and not any(x["epr"] == m["epr"] for x in self.found):
                m["from"] = addr[0]
                self.found.append(m)
                if self.want:
                    self.done.set()


async def discover(guard: ReadOnlyGuard, listen_s: float, epr: str | None = None, target: tuple | None = None) -> list[dict]:
    """Probe for medical devices (or Resolve one EPR) and collect the matches for listen_s seconds."""
    guard.check("RESOLVE" if epr else "PROBE")
    loop = asyncio.get_running_loop()
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    sock.setsockopt(socket.IPPROTO_IP, socket.IP_MULTICAST_TTL, 4)
    sock.bind(("0.0.0.0", 0))
    transport, proto = await loop.create_datagram_endpoint(lambda: _Collector(epr), sock=sock)
    try:
        transport.sendto(resolve_message(epr) if epr else probe_message(), target or DISCOVERY)
        try:
            await asyncio.wait_for(proto.done.wait(), listen_s)
        except asyncio.TimeoutError:
            pass
    finally:
        transport.close()
    return proto.found


# ===================================================================== HTTP(S) SOAP client
class Client:
    def __init__(self, guard: ReadOnlyGuard, ssl_ctx: ssl.SSLContext | None, timeout_s: float):
        self.guard, self.timeout = guard, timeout_s
        handlers = [urllib.request.ProxyHandler({})]
        if ssl_ctx:
            handlers.append(urllib.request.HTTPSHandler(context=ssl_ctx))
        self.opener = urllib.request.build_opener(*handlers)
        self.last_ms = 0.0

    def call(self, url: str, action: str, body: str, guard_name: str, to: str | None = None) -> ET.Element:
        self.guard.check(guard_name)
        req = urllib.request.Request(url, data=envelope(action, to or url, body), method="POST",
                                     headers={"Content-Type": f'application/soap+xml; charset=utf-8; action="{action}"',
                                              "User-Agent": "Opcare-DAQ-SDC/1.0"})
        host = urlsplit(url).netloc
        t0 = time.monotonic()
        try:
            with self.opener.open(req, timeout=self.timeout) as r:
                data = r.read(MAX_BODY + 1)
        except urllib.error.HTTPError as e:
            data = e.read(256 * 1024) if e.fp else b""
            if e.code in (401, 403):
                raise SdcError("AUTH_FAILED", f"{host} refused the client (HTTP {e.code}): check the certificates") from None
            if not data:
                raise SdcError("PROTOCOL_ERROR", f"{host} answered HTTP {e.code}") from None
        except urllib.error.URLError as e:
            reason = e.reason
            if isinstance(reason, ssl.SSLError) or "SSL" in str(reason).upper() or "CERTIFICATE" in str(reason).upper():
                raise SdcError("TLS_FAILED", f"{host}: {str(reason)[:200]}") from None
            if isinstance(reason, (TimeoutError, socket.timeout)) or "timed out" in str(reason):
                raise SdcError("CONN_TIMEOUT", f"{host}: no answer in time") from None
            if isinstance(reason, ConnectionRefusedError) or "refused" in str(reason).lower():
                raise SdcError("CONN_REFUSED", f"{host}: connection refused") from None
            raise SdcError("CONN_CLOSED", f"{host}: {str(reason)[:200]}") from None
        except (TimeoutError, socket.timeout):
            raise SdcError("CONN_TIMEOUT", f"{host}: no answer in time") from None
        except OSError as e:
            raise SdcError("CONN_CLOSED", f"{host}: {e}") from None
        self.last_ms = round((time.monotonic() - t0) * 1000, 1)
        if len(data) > MAX_BODY:
            raise SdcError("PROTOCOL_ERROR", "answer larger than 32 MB")
        return body_of(parse_xml(data))


@dataclass
class Device:
    epr: str
    xaddr: str
    model: dict = field(default_factory=dict)
    friendly: str = ""
    services: dict = field(default_factory=dict)        # port type local name -> address

    @property
    def get_service(self) -> str | None:
        return self.services.get("GetService")


def get_metadata(client: Client, xaddr: str, epr: str | None = None) -> Device:
    """WS-Transfer Get on the device: model, friendly name and the hosted services' addresses."""
    body = client.call(xaddr, f"{WXF}/Get", "", "GET_METADATA", to=epr or xaddr)
    dev = Device(epr="", xaddr=xaddr)                   # the device's own EPR (from its metadata) wins
    for sec in body.iter(f"{{{MEX}}}MetadataSection"):
        dialect = sec.get("Dialect", "")
        if dialect.endswith("/ThisModel"):
            m = sec.find(f"{{{DPWS}}}ThisModel")
            if m is not None:
                dev.model = {"manufacturer": m.findtext(f"{{{DPWS}}}Manufacturer") or "",
                             "model": m.findtext(f"{{{DPWS}}}ModelName") or "", "number": m.findtext(f"{{{DPWS}}}ModelNumber") or ""}
        elif dialect.endswith("/ThisDevice"):
            dev.friendly = sec.findtext(f"{{{DPWS}}}ThisDevice/{{{DPWS}}}FriendlyName") or ""
        elif dialect.endswith("/Relationship"):
            host = sec.find(f".//{{{DPWS}}}Host")
            if host is not None and not dev.epr:
                dev.epr = (host.findtext(f"{{{WSA}}}EndpointReference/{{{WSA}}}Address") or "").strip()
            for hs in sec.iter(f"{{{DPWS}}}Hosted"):
                addrs = [a.text.strip() for a in hs.iter(f"{{{WSA}}}Address") if a.text]
                types = (hs.findtext(f"{{{DPWS}}}Types") or "").split()
                for t in types:
                    name = t.split(":")[-1]
                    if addrs:
                        dev.services.setdefault(name, _same_scheme(addrs, xaddr))
    if not dev.get_service:
        raise SdcError("PROTOCOL_ERROR", "the device lists no GetService (is it an SDC provider?)")
    dev.epr = dev.epr or epr or ""
    return dev


def _same_scheme(addrs: list[str], xaddr: str) -> str:
    scheme = urlsplit(xaddr).scheme
    return next((a for a in addrs if urlsplit(a).scheme == scheme), addrs[0])


def get_mdib(client: Client, dev: Device) -> ET.Element:
    body = client.call(dev.get_service, f"{GET_ACTION}/GetMdib", "<msg:GetMdib/>", "GET_MDIB")
    mdib = body.find(f".//{{{MSG}}}Mdib")
    if mdib is None:
        raise SdcError("PROTOCOL_ERROR", "GetMdibResponse without an Mdib")
    return mdib


def get_md_state(client: Client, dev: Device, handles: list[str]) -> ET.Element:
    refs = "".join(f"<msg:HandleRef>{h}</msg:HandleRef>" for h in handles)
    body = client.call(dev.get_service, f"{GET_ACTION}/GetMdState", f"<msg:GetMdState>{refs}</msg:GetMdState>", "GET_MD_STATE")
    st = body.find(f".//{{{MSG}}}MdState")
    if st is None:
        raise SdcError("PROTOCOL_ERROR", "GetMdStateResponse without an MdState")
    return st


# ===================================================================== MDIB reading
def local(tag: str) -> str:
    return tag.rsplit("}", 1)[-1]


def xsi_type(el: ET.Element) -> str:
    return (el.get(f"{{{XSI}}}type") or local(el.tag)).split(":")[-1]


def coded(el: ET.Element | None) -> dict:
    if el is None:
        return {}
    text = next((c.text for c in el.iter(f"{{{PM}}}ConceptDescription") if c.text), "")
    return {"code": el.get("Code", ""), "system": el.get("CodingSystem", "urn:oid:1.2.840.10004.1.1.1.0.0.1"), "text": text.strip()}


CONTAINERS = {"Mds", "Vmd", "Channel", "AlertSystem", "SystemContext", "Sco", "Clock", "Battery"}
CONTEXTS = {"PatientContext", "LocationContext", "EnsembleContext", "WorkflowContext", "OperatorContext", "MeansContext"}


def descriptors(mdib: ET.Element) -> list[dict]:
    """Flat list of descriptors with their parent path: containers, metrics, alert conditions. Context
    descriptors are left out: patient context holds identity and is never read (section 14a)."""
    out = []

    def walk(el, path):
        for c in el:
            name = local(c.tag)
            h = c.get("Handle")
            if not h or name in CONTEXTS:
                continue
            kind = xsi_type(c)
            entry = {"handle": h, "element": name, "kind": kind, "parent": path[-1] if path else "", "path": path + [h],
                     "type": coded(c.find(f"{{{PM}}}Type")), "unit": coded(c.find(f"{{{PM}}}Unit"))}
            if name == "Metric":
                entry["category"] = c.get("MetricCategory", "")
            if name in ("AlertCondition", "LimitAlertCondition") or kind.endswith("AlertConditionDescriptor"):
                entry["priority"] = c.get("Priority", "")
                entry["alert_kind"] = c.get("Kind", "")
            out.append(entry)
            if name in CONTAINERS:
                walk(c, path + [h])
    md = mdib.find(f"{{{PM}}}MdDescription")
    if md is not None:
        walk(md, [])
    return out


def states(md_state: ET.Element) -> dict[str, dict]:
    """DescriptorHandle -> value, validity, determination time (ms since epoch) and presence for the states
    in an MdState (context states are skipped)."""
    out = {}
    for st in md_state.iter(f"{{{PM}}}State"):
        h = st.get("DescriptorHandle")
        kind = xsi_type(st)
        if not h or "Context" in kind:
            continue
        e = {"kind": kind, "activation": st.get("ActivationState", "")}
        mv = st.find(f"{{{PM}}}MetricValue")
        if mv is not None:
            q = mv.find(f"{{{PM}}}MetricQuality")
            e.update(validity=q.get("Validity", "") if q is not None else "", time=mv.get("DeterminationTime"))
            if "Numeric" in kind:
                e["value"] = mv.get("Value")
            elif "String" in kind or "Enum" in kind:
                e["value"] = mv.get("Value")
            elif "RealTimeSampleArray" in kind or "Distribution" in kind:
                samples = (mv.get("Samples") or "").split()
                e["value"] = samples[-1] if samples else None
        if "AlertCondition" in kind:
            e["presence"] = st.get("Presence", "false").lower() == "true"
            e["time"] = st.get("DeterminationTime")
        out[h] = e
    return out
