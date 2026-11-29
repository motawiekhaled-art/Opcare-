"""Simulated IEEE 11073 SDC patient monitor (standard library only) for tests and the demo.

It answers WS-Discovery Probe / Resolve on a UDP port, WS-Transfer Get (device metadata with a hosted
GetService), and the BICEPS Get service (GetMdib, GetMdState) over HTTP, with the MDIB from
sdc_monitor_mdib.xml and live values: heart rate, rhythm, SpO2, pulse, NIBP, and the alert conditions "heart rate
high" and "SpO2 low". The patient context (name, MRN) is served as a real device would. Every SOAP action
received is recorded in `actions`; anything but Get operations is answered with a fault.

    mon = SdcMonitor(); await mon.start()       # mon.xaddr, mon.epr, mon.discovery_port
    mon.override["hr"] = 135                    # raises the "heart rate high" alert
"""
from __future__ import annotations

import asyncio
import copy
import math
import pathlib
import threading
import time
import uuid
import xml.etree.ElementTree as ET
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

S12 = "http://www.w3.org/2003/05/soap-envelope"
WSA = "http://www.w3.org/2005/08/addressing"
WSD = "http://docs.oasis-open.org/ws-dd/ns/discovery/2009/01"
DPWS = "http://docs.oasis-open.org/ws-dd/ns/dpws/2009/01"
MEX = "http://schemas.xmlsoap.org/ws/2004/09/mex"
PM = "http://standards.ieee.org/downloads/11073/11073-10207-2017/participant"
MSG = "http://standards.ieee.org/downloads/11073/11073-10207-2017/message"
XSI = "http://www.w3.org/2001/XMLSchema-instance"
SDC = "http://standards.ieee.org/downloads/11073/11073-20701-2018"
for k, v in (("s12", S12), ("wsa", WSA), ("wsd", WSD), ("dpws", DPWS), ("mex", MEX), ("pm", PM), ("msg", MSG), ("xsi", XSI)):
    ET.register_namespace(k, v)
MDIB_FILE = pathlib.Path(__file__).with_name("sdc_monitor_mdib.xml")


def soap(action: str, relates: str, body: str) -> bytes:
    return (f'<?xml version="1.0" encoding="UTF-8"?><s12:Envelope xmlns:s12="{S12}" xmlns:wsa="{WSA}" xmlns:wsd="{WSD}" '
            f'xmlns:dpws="{DPWS}" xmlns:mex="{MEX}" xmlns:pm="{PM}" xmlns:msg="{MSG}" xmlns:xsi="{XSI}"><s12:Header>'
            f'<wsa:Action>{action}</wsa:Action><wsa:MessageID>urn:uuid:{uuid.uuid4()}</wsa:MessageID>'
            f'<wsa:RelatesTo>{relates}</wsa:RelatesTo></s12:Header><s12:Body>{body}</s12:Body></s12:Envelope>').encode()


class SdcMonitor:
    def __init__(self, host: str = "127.0.0.1", port: int = 0, discovery_port: int = 0, name: str = "Opcare SDC monitor"):
        self.host, self.port, self.discovery_port, self.name = host, port, discovery_port, name
        self.epr = f"urn:uuid:{uuid.uuid4()}"
        self.actions: list[str] = []
        self.override: dict[str, float] = {}
        self.t0 = time.time()
        self.mdib_version = 0
        self.tree = ET.parse(MDIB_FILE)
        self.server = None
        self.udp = None
        self.lock = threading.Lock()

    @property
    def xaddr(self) -> str:
        return f"http://{self.host}:{self.port}/{self.epr[9:]}"

    # ---------------------------------------------------------------- live MDIB
    def current(self) -> dict:
        k = time.time() - self.t0
        hr = self.override.get("hr", round(72 + 6 * math.sin(k / 15)))
        spo2 = self.override.get("spo2", round(97 + 1.5 * math.sin(k / 23)))
        return {"hr": hr, "spo2": spo2, "pulse": hr, "nibp.sys": self.override.get("nibp.sys", round(121 + 5 * math.sin(k / 40))),
                "nibp.dia": round(79 + 3 * math.sin(k / 40)), "rhythm": "Sinus tachycardia" if hr > 100 else "Sinus rhythm",
                "ac.hr.hi": hr > 120, "ac.spo2.lo": spo2 < 90}

    def mdib(self) -> ET.Element:
        with self.lock:
            self.mdib_version += 1
            mdib = copy.deepcopy(self.tree.getroot().find(f"{{{MSG}}}Mdib"))
        now_ms = str(int(time.time() * 1000))
        cur = self.current()
        mdib.set("MdibVersion", str(self.mdib_version))
        for st in mdib.iter(f"{{{PM}}}State"):
            h = st.get("DescriptorHandle")
            if h in cur:
                if h.startswith("ac."):
                    st.set("Presence", "true" if cur[h] else "false")
                    st.set("DeterminationTime", now_ms)
                else:
                    mv = st.find(f"{{{PM}}}MetricValue")
                    mv.set("Value", str(cur[h]))
                    mv.set("DeterminationTime", now_ms)
        return mdib

    # ---------------------------------------------------------------- SOAP answers
    def answer(self, data: bytes) -> tuple[int, bytes]:
        root = ET.fromstring(data)
        action = (root.findtext(f"{{{S12}}}Header/{{{WSA}}}Action") or "").strip()
        mid = (root.findtext(f"{{{S12}}}Header/{{{WSA}}}MessageID") or "").strip()
        self.actions.append(action)
        if action == "http://schemas.xmlsoap.org/ws/2004/09/transfer/Get":
            body = (f'<mex:Metadata><mex:MetadataSection Dialect="{DPWS}/ThisModel"><dpws:ThisModel>'
                    f'<dpws:Manufacturer>Opcare</dpws:Manufacturer><dpws:ModelName>SIM-MON-1</dpws:ModelName>'
                    f'<dpws:ModelNumber>1</dpws:ModelNumber></dpws:ThisModel></mex:MetadataSection>'
                    f'<mex:MetadataSection Dialect="{DPWS}/ThisDevice"><dpws:ThisDevice><dpws:FriendlyName>{self.name}</dpws:FriendlyName>'
                    f'<dpws:SerialNumber>SN-0001</dpws:SerialNumber></dpws:ThisDevice></mex:MetadataSection>'
                    f'<mex:MetadataSection Dialect="{DPWS}/Relationship"><dpws:Relationship Type="{DPWS}/host">'
                    f'<dpws:Host><wsa:EndpointReference><wsa:Address>{self.epr}</wsa:Address></wsa:EndpointReference>'
                    f'<dpws:Types>dpws:Device mdpws:MedicalDevice</dpws:Types></dpws:Host>'
                    f'<dpws:Hosted><wsa:EndpointReference><wsa:Address>{self.xaddr}/Get</wsa:Address></wsa:EndpointReference>'
                    f'<dpws:Types>sdc:GetService</dpws:Types><dpws:ServiceId>GetService</dpws:ServiceId></dpws:Hosted>'
                    f'<dpws:Hosted><wsa:EndpointReference><wsa:Address>{self.xaddr}/Set</wsa:Address></wsa:EndpointReference>'
                    f'<dpws:Types>sdc:SetService</dpws:Types><dpws:ServiceId>SetService</dpws:ServiceId></dpws:Hosted>'
                    f'</dpws:Relationship></mex:MetadataSection></mex:Metadata>')
            return 200, soap("http://schemas.xmlsoap.org/ws/2004/09/transfer/GetResponse", mid, body)
        if action == f"{SDC}/GetService/GetMdib":
            mdib = ET.tostring(self.mdib(), encoding="unicode")
            return 200, soap(f"{SDC}/GetService/GetMdibResponse", mid,
                             f'<msg:GetMdibResponse MdibVersion="{self.mdib_version}" SequenceId="urn:uuid:5b1a3c8e-8f8d-4b3b-9a3e-2e4d8b6f0c11">'
                             f'{mdib}</msg:GetMdibResponse>')
        if action == f"{SDC}/GetService/GetMdState":
            wanted = {e.text.strip() for e in root.iter(f"{{{MSG}}}HandleRef") if e.text}
            st = self.mdib().find(f"{{{PM}}}MdState")
            st.tag = f"{{{MSG}}}MdState"                 # in a GetMdStateResponse MdState is a message element
            for s in list(st):
                if wanted and s.get("DescriptorHandle") not in wanted:
                    st.remove(s)
            return 200, soap(f"{SDC}/GetService/GetMdStateResponse", mid,
                             f'<msg:GetMdStateResponse MdibVersion="{self.mdib_version}" SequenceId="urn:uuid:5b1a3c8e-8f8d-4b3b-9a3e-2e4d8b6f0c11">'
                             f'{ET.tostring(st, encoding="unicode")}</msg:GetMdStateResponse>')
        return 500, soap(f"{WSA}/fault", mid, '<s12:Fault><s12:Code><s12:Value>s12:Receiver</s12:Value></s12:Code>'
                                              f'<s12:Reason><s12:Text xml:lang="en">not supported: {action}</s12:Text></s12:Reason></s12:Fault>')

    # ---------------------------------------------------------------- servers
    async def start(self) -> "SdcMonitor":
        mon = self

        class Handler(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def log_message(self, *a):
                pass

            def do_POST(self):
                n = int(self.headers.get("Content-Length") or 0)
                try:
                    status, out = mon.answer(self.rfile.read(n))
                except ET.ParseError:
                    status, out = 400, b"bad xml"
                self.send_response(status)
                self.send_header("Content-Type", "application/soap+xml; charset=utf-8")
                self.send_header("Content-Length", str(len(out)))
                self.end_headers()
                self.wfile.write(out)

        self.server = ThreadingHTTPServer((self.host, self.port), Handler)
        self.server.daemon_threads = True
        self.port = self.server.server_address[1]
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

        class Disc(asyncio.DatagramProtocol):
            def connection_made(self, transport):
                self.t = transport

            def datagram_received(self, data, addr):
                try:
                    root = ET.fromstring(data)
                except ET.ParseError:
                    return
                action = (root.findtext(f"{{{S12}}}Header/{{{WSA}}}Action") or "").strip()
                mid = (root.findtext(f"{{{S12}}}Header/{{{WSA}}}MessageID") or "").strip()
                mon.actions.append(action)
                match = (f"<wsa:EndpointReference><wsa:Address>{mon.epr}</wsa:Address></wsa:EndpointReference>"
                         f"<wsd:Types>dpws:Device mdpws:MedicalDevice</wsd:Types>"
                         f"<wsd:Scopes>sdc.mds.pkp:1.2.840.10004.20701.1.1 sdc.ctxt.loc:/sdc.ctxt.loc.detail/CAIRO%2F%2FICU%2F%2F%2FBed%201</wsd:Scopes>"
                         f"<wsd:XAddrs>{mon.xaddr}</wsd:XAddrs><wsd:MetadataVersion>1</wsd:MetadataVersion>")
                if action == f"{WSD}/Probe":
                    out = soap(f"{WSD}/ProbeMatches", mid, f"<wsd:ProbeMatches><wsd:ProbeMatch>{match}</wsd:ProbeMatch></wsd:ProbeMatches>")
                elif action == f"{WSD}/Resolve" and mon.epr.encode() in data:
                    out = soap(f"{WSD}/ResolveMatches", mid, f"<wsd:ResolveMatches><wsd:ResolveMatch>{match}</wsd:ResolveMatch></wsd:ResolveMatches>")
                else:
                    return
                self.t.sendto(out, addr)

        loop = asyncio.get_running_loop()
        self.udp, proto = await loop.create_datagram_endpoint(Disc, local_addr=(self.host, self.discovery_port))
        self.discovery_port = self.udp.get_extra_info("sockname")[1]
        return self

    def stop(self) -> None:
        if self.server:
            self.server.shutdown()
            self.server.server_close()
            self.server = None
        if self.udp:
            self.udp.close()
            self.udp = None


if __name__ == "__main__":
    async def main():
        mon = await SdcMonitor(host="0.0.0.0", port=6464, discovery_port=3702).start()
        print(f"SDC monitor {mon.epr} at {mon.xaddr} (discovery udp 3702)")
        await asyncio.Event().wait()
    asyncio.run(main())
