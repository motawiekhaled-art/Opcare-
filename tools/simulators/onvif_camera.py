"""Simulated ONVIF / RTSP IP camera for tests and the demo.

- ONVIF device, media and event services (SOAP 1.2 over HTTP) with WS-UsernameToken PasswordDigest checking, and
  optional HTTP Digest: GetSystemDateAndTime, GetCapabilities, GetServices, GetDeviceInformation, GetProfiles,
  GetStreamUri, GetEventProperties, CreatePullPointSubscription, PullMessages, Renew, Unsubscribe. Every other
  operation is answered with a fault (ActionNotSupported) and recorded.
- RTSP server: OPTIONS, DESCRIBE (Digest), SETUP (RTP interleaved on TCP), PLAY, GET_PARAMETER, TEARDOWN; it sends a
  synthetic H.264 elementary stream (real SPS/PPS headers, filler slices) at the configured frame rate and bitrate.
- WS-Discovery: answers Probe with a ProbeMatch.

Every ONVIF operation, RTSP method ("RTSP_<METHOD>") and Probe is recorded in `requests`.

    cam = OnvifCamera(name="Gate 1", username="admin", password="secret")
    await cam.start()                     # cam.http_port, cam.rtsp_port, cam.discovery_port
    cam.event("tns1:VideoSource/MotionAlarm", True)
"""
from __future__ import annotations

import asyncio
import base64
import hashlib
import os
import random
import re
import time
import xml.etree.ElementTree as ET
from dataclasses import dataclass, field
from datetime import datetime, timezone

NS_S = "http://www.w3.org/2003/05/soap-envelope"
NAMESPACES = ('xmlns:s="http://www.w3.org/2003/05/soap-envelope" xmlns:tds="http://www.onvif.org/ver10/device/wsdl" '
              'xmlns:trt="http://www.onvif.org/ver10/media/wsdl" xmlns:tt="http://www.onvif.org/ver10/schema" '
              'xmlns:tev="http://www.onvif.org/ver10/events/wsdl" xmlns:wsnt="http://docs.oasis-open.org/wsn/b-2" '
              'xmlns:wsa="http://www.w3.org/2005/08/addressing" xmlns:wstop="http://docs.oasis-open.org/wsn/t-1" '
              'xmlns:tns1="http://www.onvif.org/ver10/topics" xmlns:ter="http://www.onvif.org/ver10/error"')
WSSE = "http://docs.oasis-open.org/wss/2004/01/oasis-200401-wss-wssecurity-secext-1.0.xsd"
WSU = "http://docs.oasis-open.org/wss/2004/01/oasis-200401-wss-wssecurity-utility-1.0.xsd"
TOPICS = {"tns1:VideoSource/MotionAlarm": ("Source", "VideoSourceToken", "State"),
          "tns1:RuleEngine/CellMotionDetector/Motion": ("Source", "VideoSourceConfigurationToken", "IsMotion"),
          "tns1:VideoSource/ImageTooBlurry/ImagingService": ("Source", "VideoSourceToken", "State"),
          "tns1:Device/Trigger/DigitalInput": ("Source", "InputToken", "LogicalState")}


# ------------------------------------------------------------------ H.264 headers
class _BitWriter:
    def __init__(self):
        self.bits: list[int] = []

    def u(self, n: int, v: int) -> None:
        self.bits += [(v >> (n - 1 - i)) & 1 for i in range(n)]

    def ue(self, v: int) -> None:
        v += 1
        n = v.bit_length()
        self.u(n - 1, 0)
        self.u(n, v)

    def rbsp(self) -> bytes:
        self.bits.append(1)
        while len(self.bits) % 8:
            self.bits.append(0)
        raw = bytes(int("".join(map(str, self.bits[i:i + 8])), 2) for i in range(0, len(self.bits), 8))
        out, zeros = bytearray(), 0                      # emulation prevention
        for b in raw:
            if zeros >= 2 and b <= 3:
                out.append(3)
                zeros = 0
            out.append(b)
            zeros = zeros + 1 if b == 0 else 0
        return bytes(out)


def h264_sps(width: int, height: int) -> bytes:
    """Main-profile SPS (level 4.0) for a progressive picture of width x height."""
    w = _BitWriter()
    w.ue(0), w.ue(0), w.ue(2), w.ue(1), w.u(1, 0)        # sps id, log2_max_frame_num-4, poc type 2, refs, gaps
    mbw, mbh = (width + 15) // 16, (height + 15) // 16
    w.ue(mbw - 1), w.ue(mbh - 1)
    w.u(1, 1), w.u(1, 1)                                  # frame_mbs_only, direct_8x8
    crop_r, crop_b = (mbw * 16 - width) // 2, (mbh * 16 - height) // 2
    if crop_r or crop_b:
        w.u(1, 1)
        w.ue(0), w.ue(crop_r), w.ue(0), w.ue(crop_b)
    else:
        w.u(1, 0)
    w.u(1, 0)                                             # no VUI
    return bytes([0x67, 77, 0x40, 40]) + w.rbsp()


H264_PPS = bytes([0x68, 0xCE, 0x3C, 0x80])


@dataclass
class _Sub:
    id: int
    queue: list = field(default_factory=list)
    expires: float = 0.0
    wake: asyncio.Event = field(default_factory=asyncio.Event)


class OnvifCamera:
    def __init__(self, host: str = "127.0.0.1", http_port: int = 0, rtsp_port: int = 0, discovery_port: int = 0, *,
                 name: str = "Opcare test camera", manufacturer: str = "Opcare", model: str = "SIM-CAM 4K",
                 username: str | None = "admin", password: str | None = "admin", http_digest: bool = False,
                 width: int = 1920, height: int = 1080, fps: float = 25.0, bitrate_kbps: float = 2048,
                 sprop: bool = True, events: bool = True, path: str = "/stream1"):
        self.host, self.http_port, self.rtsp_port, self.discovery_port = host, http_port, rtsp_port, discovery_port
        self.name, self.manufacturer, self.model = name, manufacturer, model
        self.username, self.password, self.http_digest = username, password, http_digest
        self.width, self.height, self.fps, self.bitrate_kbps = width, height, fps, bitrate_kbps
        self.sprop, self.events_enabled, self.path = sprop, events, path
        self.requests: list[str] = []
        self.state = {t: False for t in TOPICS}
        self.subs: dict[int, _Sub] = {}
        self.stream_up = True                             # tests: False = RTSP answers 503 (no video)
        self.respond = True                               # tests: False = connections are closed at once
        self.servers = []
        self.discovery = None
        self.nonce = os.urandom(8).hex()
        self.playing = 0

    # ------------------------------------------------------------ lifecycle
    async def start(self) -> "OnvifCamera":
        http = await asyncio.start_server(self._http, self.host, self.http_port)
        rtsp = await asyncio.start_server(self._rtsp, self.host, self.rtsp_port)
        self.servers = [http, rtsp]
        self.http_port = http.sockets[0].getsockname()[1]
        self.rtsp_port = rtsp.sockets[0].getsockname()[1]
        loop = asyncio.get_running_loop()
        cam = self

        class _Disc(asyncio.DatagramProtocol):
            def connection_made(self, transport):
                self.t = transport

            def datagram_received(self, data, addr):
                if b"Probe" in data and b"ProbeMatches" not in data:
                    cam.requests.append("Probe")
                    m = re.search(rb"<[^>]*MessageID>([^<]+)<", data)
                    self.t.sendto(cam._probe_match(m.group(1).decode() if m else ""), addr)
        self.discovery, _ = await loop.create_datagram_endpoint(_Disc, local_addr=(self.host, self.discovery_port))
        self.discovery_port = self.discovery.get_extra_info("sockname")[1]
        return self

    async def stop(self) -> None:
        for s in self.servers:
            s.close()
        for s in self.servers:
            try:
                await asyncio.wait_for(s.wait_closed(), 2)
            except asyncio.TimeoutError:
                pass
        if self.discovery:
            self.discovery.close()

    @property
    def rtsp_url(self) -> str:
        return f"rtsp://{self.host}:{self.rtsp_port}{self.path}"

    # ------------------------------------------------------------ events
    def event(self, topic: str, value: bool) -> None:
        self.state[topic] = value
        for s in self.subs.values():
            s.queue.append(self._message(topic, value, "Changed"))
            s.wake.set()

    def _message(self, topic: str, value, op: str) -> str:
        kind, src, data = TOPICS.get(topic, ("Source", "Token", "State"))
        now = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%f")[:-3] + "Z"
        return (f'<wsnt:NotificationMessage><wsnt:Topic Dialect="http://www.onvif.org/ver10/tev/topicExpression/ConcreteSet">'
                f'{topic}</wsnt:Topic><wsnt:Message><tt:Message UtcTime="{now}" PropertyOperation="{op}">'
                f'<tt:Source><tt:SimpleItem Name="{src}" Value="VS_1"/></tt:Source>'
                f'<tt:Data><tt:SimpleItem Name="{data}" Value="{str(bool(value)).lower()}"/></tt:Data>'
                f'</tt:Message></wsnt:Message></wsnt:NotificationMessage>')

    # ------------------------------------------------------------ ONVIF over HTTP
    async def _http(self, reader, writer) -> None:
        try:
            if not self.respond:
                return
            start = (await reader.readuntil(b"\r\n")).decode().split()
            headers = {}
            while (line := (await reader.readuntil(b"\r\n")).decode()) not in ("\r\n", "\n"):
                k, _, v = line.partition(":")
                headers[k.strip().lower()] = v.strip()
            body = await reader.readexactly(int(headers.get("content-length", "0")))
            if b"PullMessages" in body:                   # long poll: hold the answer until an event or the timeout
                m, t = re.search(r"/sub/(\d+)", start[1]), re.search(rb"Timeout>PT(\d+)S<", body)
                if m:
                    await self._wait_events(int(m.group(1)), min(float(t.group(1)) if t else 5.0, 10.0))
            status, out, extra = self._soap(start[0], start[1], headers, body)
            writer.write(f"HTTP/1.1 {status}\r\nContent-Type: application/soap+xml; charset=utf-8\r\n"
                         f"Content-Length: {len(out)}\r\nConnection: close\r\n{extra}\r\n".encode() + out)
            await writer.drain()
        except (asyncio.IncompleteReadError, ConnectionError, IndexError, ValueError):
            pass
        finally:
            writer.close()

    def _digest_ok(self, method: str, uri: str, header: str | None) -> bool:
        if not header or not header.startswith("Digest "):
            return False
        p = dict(re.findall(r'(\w+)="?([^",]+)"?', header))
        ha1 = hashlib.md5(f"{self.username}:camera:{self.password}".encode()).hexdigest()
        ha2 = hashlib.md5(f"{method}:{uri}".encode()).hexdigest()
        expect = hashlib.md5((f"{ha1}:{p.get('nonce')}:{p.get('nc')}:{p.get('cnonce')}:auth:{ha2}" if p.get("qop")
                              else f"{ha1}:{p.get('nonce')}:{ha2}").encode()).hexdigest()
        return p.get("username") == self.username and p.get("response") == expect and p.get("nonce") == self.nonce

    def _token_ok(self, root) -> bool:
        tok = root.find(f".//{{{WSSE}}}UsernameToken")
        if tok is None:
            return False
        user = tok.findtext(f"{{{WSSE}}}Username")
        pw = tok.findtext(f"{{{WSSE}}}Password") or ""
        nonce = base64.b64decode(tok.findtext(f"{{{WSSE}}}Nonce") or "")
        created = tok.findtext(f"{{{WSU}}}Created") or ""
        expect = base64.b64encode(hashlib.sha1(nonce + created.encode() + (self.password or "").encode()).digest()).decode()
        return user == self.username and pw == expect

    def _env(self, body: str) -> bytes:
        return f'<?xml version="1.0" encoding="UTF-8"?><s:Envelope {NAMESPACES}><s:Body>{body}</s:Body></s:Envelope>'.encode()

    def _fault(self, code: str, sub: str, reason: str) -> bytes:
        return self._env(f'<s:Fault><s:Code><s:Value>s:{code}</s:Value><s:Subcode><s:Value>{sub}</s:Value></s:Subcode>'
                         f'</s:Code><s:Reason><s:Text xml:lang="en">{reason}</s:Text></s:Reason></s:Fault>')

    def _soap(self, method: str, uri: str, headers: dict, body: bytes) -> tuple[str, bytes, str]:
        try:
            root = ET.fromstring(body)
            op_el = root.find(f"{{{NS_S}}}Body")[0]
        except (ET.ParseError, IndexError, TypeError):
            return "400 Bad Request", self._fault("Sender", "ter:WellFormed", "not SOAP"), ""
        op = op_el.tag.rsplit("}", 1)[-1]
        self.requests.append(op)
        if self.http_digest and self.username and not self._digest_ok(method, uri, headers.get("authorization")):
            return "401 Unauthorized", b"", f'WWW-Authenticate: Digest realm="camera", nonce="{self.nonce}", qop="auth", algorithm=MD5\r\n'
        if op != "GetSystemDateAndTime" and self.username and not self.http_digest and not self._token_ok(root):
            return "400 Bad Request", self._fault("Sender", "ter:NotAuthorized", "Sender not Authorized"), ""
        base = f"http://{self.host}:{self.http_port}/onvif"
        if op == "GetSystemDateAndTime":
            n = datetime.now(timezone.utc)
            return "200 OK", self._env(
                f'<tds:GetSystemDateAndTimeResponse><tds:SystemDateAndTime><tt:DateTimeType>NTP</tt:DateTimeType>'
                f'<tt:DaylightSavings>false</tt:DaylightSavings><tt:TimeZone><tt:TZ>UTC0</tt:TZ></tt:TimeZone><tt:UTCDateTime>'
                f'<tt:Time><tt:Hour>{n.hour}</tt:Hour><tt:Minute>{n.minute}</tt:Minute><tt:Second>{n.second}</tt:Second></tt:Time>'
                f'<tt:Date><tt:Year>{n.year}</tt:Year><tt:Month>{n.month}</tt:Month><tt:Day>{n.day}</tt:Day></tt:Date>'
                f'</tt:UTCDateTime></tds:SystemDateAndTime></tds:GetSystemDateAndTimeResponse>'), ""
        if op == "GetCapabilities":
            ev = (f'<tt:Events><tt:XAddr>{base}/events</tt:XAddr><tt:WSSubscriptionPolicySupport>false</tt:WSSubscriptionPolicySupport>'
                  f'<tt:WSPullPointSupport>true</tt:WSPullPointSupport><tt:WSPausableSubscriptionManagerInterfaceSupport>false'
                  f'</tt:WSPausableSubscriptionManagerInterfaceSupport></tt:Events>') if self.events_enabled else ""
            return "200 OK", self._env(
                f'<tds:GetCapabilitiesResponse><tds:Capabilities><tt:Device><tt:XAddr>{base}/device_service</tt:XAddr></tt:Device>'
                f'{ev}<tt:Media><tt:XAddr>{base}/media</tt:XAddr><tt:StreamingCapabilities><tt:RTPMulticast>false</tt:RTPMulticast>'
                f'<tt:RTP_TCP>true</tt:RTP_TCP><tt:RTP_RTSP_TCP>true</tt:RTP_RTSP_TCP></tt:StreamingCapabilities></tt:Media>'
                f'</tds:Capabilities></tds:GetCapabilitiesResponse>'), ""
        if op == "GetServices":
            svc = lambda ns, addr: f'<tds:Service><tds:Namespace>{ns}</tds:Namespace><tds:XAddr>{addr}</tds:XAddr><tds:Version><tt:Major>2</tt:Major><tt:Minor>60</tt:Minor></tds:Version></tds:Service>'  # noqa: E731
            return "200 OK", self._env('<tds:GetServicesResponse>' + svc("http://www.onvif.org/ver10/device/wsdl", f"{base}/device_service")
                                       + svc("http://www.onvif.org/ver10/media/wsdl", f"{base}/media")
                                       + (svc("http://www.onvif.org/ver10/events/wsdl", f"{base}/events") if self.events_enabled else "")
                                       + '</tds:GetServicesResponse>'), ""
        if op == "GetDeviceInformation":
            return "200 OK", self._env(
                f'<tds:GetDeviceInformationResponse><tds:Manufacturer>{self.manufacturer}</tds:Manufacturer><tds:Model>{self.model}'
                f'</tds:Model><tds:FirmwareVersion>2.4.1</tds:FirmwareVersion><tds:SerialNumber>SIM{self.http_port:05d}</tds:SerialNumber>'
                f'<tds:HardwareId>SIM-HW-1</tds:HardwareId></tds:GetDeviceInformationResponse>'), ""
        if op == "GetProfiles":
            prof = lambda tok, name, w, h, fps, br: (  # noqa: E731
                f'<trt:Profiles token="{tok}" fixed="true"><tt:Name>{name}</tt:Name>'
                f'<tt:VideoSourceConfiguration token="VSC_1"><tt:Name>VSC</tt:Name><tt:UseCount>2</tt:UseCount>'
                f'<tt:SourceToken>VS_1</tt:SourceToken><tt:Bounds x="0" y="0" width="{self.width}" height="{self.height}"/></tt:VideoSourceConfiguration>'
                f'<tt:VideoEncoderConfiguration token="VEC_{tok}"><tt:Name>VEC</tt:Name><tt:UseCount>1</tt:UseCount>'
                f'<tt:Encoding>H264</tt:Encoding><tt:Resolution><tt:Width>{w}</tt:Width><tt:Height>{h}</tt:Height></tt:Resolution>'
                f'<tt:Quality>5</tt:Quality><tt:RateControl><tt:FrameRateLimit>{int(fps)}</tt:FrameRateLimit>'
                f'<tt:EncodingInterval>1</tt:EncodingInterval><tt:BitrateLimit>{int(br)}</tt:BitrateLimit></tt:RateControl>'
                f'<tt:H264><tt:GovLength>{int(fps)}</tt:GovLength><tt:H264Profile>Main</tt:H264Profile></tt:H264>'
                f'<tt:Multicast><tt:Address><tt:Type>IPv4</tt:Type><tt:IPv4Address>0.0.0.0</tt:IPv4Address></tt:Address>'
                f'<tt:Port>0</tt:Port><tt:TTL>1</tt:TTL><tt:AutoStart>false</tt:AutoStart></tt:Multicast>'
                f'<tt:SessionTimeout>PT60S</tt:SessionTimeout></tt:VideoEncoderConfiguration></trt:Profiles>')
            return "200 OK", self._env('<trt:GetProfilesResponse>' + prof("main", "MainStream", self.width, self.height, self.fps, self.bitrate_kbps)
                                       + prof("sub", "SubStream", 640, 360, 15, 512) + '</trt:GetProfilesResponse>'), ""
        if op == "GetStreamUri":
            tok = op_el.findtext("{http://www.onvif.org/ver10/media/wsdl}ProfileToken")
            if tok not in ("main", "sub"):
                return "400 Bad Request", self._fault("Sender", "ter:InvalidArgVal", "No such profile"), ""
            uri = self.rtsp_url if tok == "main" else f"rtsp://{self.host}:{self.rtsp_port}/stream2"
            return "200 OK", self._env(f'<trt:GetStreamUriResponse><trt:MediaUri><tt:Uri>{uri}</tt:Uri><tt:InvalidAfterConnect>false'
                                       f'</tt:InvalidAfterConnect><tt:InvalidAfterReboot>false</tt:InvalidAfterReboot>'
                                       f'<tt:Timeout>PT0S</tt:Timeout></trt:MediaUri></trt:GetStreamUriResponse>'), ""
        if op == "GetEventProperties" and self.events_enabled:
            def tree(paths):
                node: dict = {}
                for p in paths:
                    cur = node
                    for part in p.split(":", 1)[1].split("/"):
                        cur = cur.setdefault(part, {})
                def xml(d, top=True):
                    return "".join(f'<{"tns1:" if top else ""}{k}{"" if v else " wstop:topic=\"true\""}>{xml(v, False)}</{"tns1:" if top else ""}{k}>'
                                   for k, v in d.items())
                return xml(node)
            return "200 OK", self._env(
                '<tev:GetEventPropertiesResponse><tev:TopicNamespaceLocation>http://www.onvif.org/onvif/ver10/topics/topicns.xml'
                '</tev:TopicNamespaceLocation><wsnt:FixedTopicSet>true</wsnt:FixedTopicSet>'
                f'<wstop:TopicSet>{tree(TOPICS)}</wstop:TopicSet>'
                '<wsnt:TopicExpressionDialect>http://www.onvif.org/ver10/tev/topicExpression/ConcreteSet</wsnt:TopicExpressionDialect>'
                '<tev:MessageContentFilterDialect>http://www.onvif.org/ver10/tev/messageContentFilter/ItemFilter</tev:MessageContentFilterDialect>'
                '<tev:MessageContentSchemaLocation>http://www.onvif.org/onvif/ver10/schema/onvif.xsd</tev:MessageContentSchemaLocation>'
                '</tev:GetEventPropertiesResponse>'), ""
        if op == "CreatePullPointSubscription" and self.events_enabled:
            sid = len(self.subs) + 1
            sub = _Sub(sid, [self._message(t, v, "Initialized") for t, v in self.state.items()], time.time() + 60)
            self.subs[sid] = sub
            return "200 OK", self._env(self._sub_response(sid, base)), ""
        if op in ("PullMessages", "Renew", "Unsubscribe") and self.events_enabled:
            m = re.search(r"/sub/(\d+)", uri)
            sub = self.subs.get(int(m.group(1))) if m else None
            if sub is None:
                return "400 Bad Request", self._fault("Sender", "ter:InvalidArgVal", "Unknown subscription"), ""
            if op == "Unsubscribe":
                del self.subs[sub.id]
                return "200 OK", self._env("<wsnt:UnsubscribeResponse/>"), ""
            if op == "Renew":
                sub.expires = time.time() + 60
                return "200 OK", self._env(f"<wsnt:RenewResponse><wsnt:TerminationTime>{self._iso(sub.expires)}</wsnt:TerminationTime>"
                                           f"<wsnt:CurrentTime>{self._iso(time.time())}</wsnt:CurrentTime></wsnt:RenewResponse>"), ""
            msgs, sub.queue = sub.queue, []
            sub.wake.clear()
            return "200 OK", self._env(f"<tev:PullMessagesResponse><tev:CurrentTime>{self._iso(time.time())}</tev:CurrentTime>"
                                       f"<tev:TerminationTime>{self._iso(sub.expires)}</tev:TerminationTime>{''.join(msgs)}"
                                       f"</tev:PullMessagesResponse>"), ""
        return "400 Bad Request", self._fault("Sender", "ter:ActionNotSupported", f"{op} is not supported"), ""

    async def _wait_events(self, sid: int, seconds: float) -> None:
        sub = self.subs.get(sid)
        if sub and not sub.queue:
            try:
                await asyncio.wait_for(sub.wake.wait(), seconds)
            except asyncio.TimeoutError:
                pass

    @staticmethod
    def _iso(t: float) -> str:
        return datetime.fromtimestamp(t, timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")

    def _sub_response(self, sid: int, base: str) -> str:
        now = time.time()
        return (f'<tev:CreatePullPointSubscriptionResponse><tev:SubscriptionReference><wsa:Address>{base}/events/sub/{sid}'
                f'</wsa:Address></tev:SubscriptionReference><wsnt:CurrentTime>{self._iso(now)}</wsnt:CurrentTime>'
                f'<wsnt:TerminationTime>{self._iso(now + 60)}</wsnt:TerminationTime></tev:CreatePullPointSubscriptionResponse>')

    def _probe_match(self, relates: str) -> bytes:
        scopes = " ".join([f"onvif://www.onvif.org/name/{self.name.replace(' ', '_')}",
                           f"onvif://www.onvif.org/hardware/{self.model.replace(' ', '_')}",
                           f"onvif://www.onvif.org/mfr/{self.manufacturer}", "onvif://www.onvif.org/type/video_encoder",
                           "onvif://www.onvif.org/Profile/Streaming"])
        return (f'<?xml version="1.0" encoding="UTF-8"?><s:Envelope xmlns:s="{NS_S}" xmlns:a="http://schemas.xmlsoap.org/ws/2004/08/addressing" '
                f'xmlns:d="http://schemas.xmlsoap.org/ws/2005/04/discovery" xmlns:dn="http://www.onvif.org/ver10/network/wsdl">'
                f'<s:Header><a:Action>http://schemas.xmlsoap.org/ws/2005/04/discovery/ProbeMatches</a:Action>'
                f'<a:MessageID>uuid:{os.urandom(8).hex()}</a:MessageID><a:RelatesTo>{relates}</a:RelatesTo></s:Header><s:Body>'
                f'<d:ProbeMatches><d:ProbeMatch><a:EndpointReference><a:Address>urn:uuid:{self.http_port:08d}-sim</a:Address>'
                f'</a:EndpointReference><d:Types>dn:NetworkVideoTransmitter</d:Types><d:Scopes>{scopes}</d:Scopes>'
                f'<d:XAddrs>http://{self.host}:{self.http_port}/onvif/device_service</d:XAddrs><d:MetadataVersion>1</d:MetadataVersion>'
                f'</d:ProbeMatch></d:ProbeMatches></s:Body></s:Envelope>').encode()

    # ------------------------------------------------------------ RTSP
    async def _rtsp(self, reader, writer) -> None:
        sender = None
        session = os.urandom(4).hex().upper()
        try:
            while self.respond:
                line = await reader.readuntil(b"\r\n")
                if not line.strip():
                    continue
                method, uri, _ = line.decode().split(" ", 2)
                headers = {}
                while (h := (await reader.readuntil(b"\r\n")).decode()) not in ("\r\n", "\n"):
                    k, _, v = h.partition(":")
                    headers[k.strip().lower()] = v.strip()
                self.requests.append(f"RTSP_{method}")
                cseq = headers.get("cseq", "0")
                reply = lambda status, extra="", body=b"": writer.write(  # noqa: E731
                    f"RTSP/1.0 {status}\r\nCSeq: {cseq}\r\n{extra}Content-Length: {len(body)}\r\n\r\n".encode() + body)
                if method == "OPTIONS":
                    reply("200 OK", "Public: OPTIONS, DESCRIBE, SETUP, PLAY, TEARDOWN, GET_PARAMETER\r\n")
                    continue
                if self.username and method in ("DESCRIBE", "SETUP", "PLAY") and not self._digest_ok(method, uri, headers.get("authorization")):
                    reply("401 Unauthorized", f'WWW-Authenticate: Digest realm="camera", nonce="{self.nonce}"\r\n')
                    continue
                if method == "DESCRIBE":
                    if not self.stream_up:
                        reply("503 Service Unavailable")
                        continue
                    sps = h264_sps(self.width, self.height)
                    fmtp = (f";sprop-parameter-sets={base64.b64encode(sps).decode()},{base64.b64encode(H264_PPS).decode()}"
                            if self.sprop else "")
                    sdp = (f"v=0\r\no=- 0 0 IN IP4 {self.host}\r\ns={self.name}\r\nc=IN IP4 0.0.0.0\r\nt=0 0\r\na=control:*\r\n"
                           f"m=video 0 RTP/AVP 96\r\na=rtpmap:96 H264/90000\r\na=fmtp:96 packetization-mode=1;profile-level-id=4d4028{fmtp}\r\n"
                           f"a=control:trackID=1\r\n").encode()
                    reply("200 OK", f"Content-Type: application/sdp\r\nContent-Base: {self.rtsp_url}/\r\n", sdp)
                elif method == "SETUP":
                    if "interleaved" not in headers.get("transport", ""):
                        reply("461 Unsupported Transport")
                        continue
                    reply("200 OK", f"Transport: RTP/AVP/TCP;unicast;interleaved=0-1\r\nSession: {session};timeout=60\r\n")
                elif method == "PLAY":
                    reply("200 OK", f"Session: {session}\r\nRange: npt=0.000-\r\n")
                    sender = asyncio.create_task(self._send_video(writer))
                elif method == "GET_PARAMETER":
                    reply("200 OK", f"Session: {session}\r\n")
                elif method == "TEARDOWN":
                    if sender:
                        sender.cancel()
                    reply("200 OK", f"Session: {session}\r\n")
                else:
                    reply("405 Method Not Allowed", "Allow: OPTIONS, DESCRIBE, SETUP, PLAY, TEARDOWN, GET_PARAMETER\r\n")
                await writer.drain()
        except (asyncio.IncompleteReadError, ConnectionError, ValueError, asyncio.LimitOverrunError):
            pass
        finally:
            if sender:
                sender.cancel()
            writer.close()

    async def _send_video(self, writer) -> None:
        self.playing += 1
        seq, ts, ssrc = random.randint(0, 65535), random.randint(0, 1 << 30), random.randint(0, 1 << 31)
        frame_bytes = max(200, int(self.bitrate_kbps * 1000 / 8 / self.fps))
        step = int(90000 / self.fps)
        start = time.monotonic()
        n = 0
        try:
            while True:
                nals = ([h264_sps(self.width, self.height), H264_PPS] if n % int(self.fps) == 0 else [])
                body = bytes([0x65 if n % int(self.fps) == 0 else 0x41]) + os.urandom(frame_bytes - 1)
                payloads = []
                if nals:
                    payloads.append(bytes([24]) + b"".join(len(x).to_bytes(2, "big") + x for x in nals))   # STAP-A
                for i in range(0, len(body) - 1, 1400):                                                  # FU-A
                    chunk = body[1 + i:1 + i + 1400]
                    s, e = i == 0, 1 + i + 1400 >= len(body)
                    payloads.append(bytes([(body[0] & 0xE0) | 28, (0x80 if s else 0) | (0x40 if e else 0) | (body[0] & 0x1F)]) + chunk)
                for k, p in enumerate(payloads):
                    marker = 0x80 if k == len(payloads) - 1 else 0
                    rtp = bytes([0x80, marker | 96]) + seq.to_bytes(2, "big") + ts.to_bytes(4, "big") + ssrc.to_bytes(4, "big") + p
                    writer.write(b"$\x00" + len(rtp).to_bytes(2, "big") + rtp)
                    seq = (seq + 1) % 65536
                await writer.drain()
                n += 1
                ts = (ts + step) % (1 << 32)
                await asyncio.sleep(max(0.0, start + n / self.fps - time.monotonic()))
        except (ConnectionError, asyncio.CancelledError):
            pass
        finally:
            self.playing -= 1


async def _main() -> None:                       # python tools/simulators/onvif_camera.py
    cam = OnvifCamera(host="0.0.0.0", http_port=8080, rtsp_port=8554)
    await cam.start()
    print(f"ONVIF camera on http://127.0.0.1:{cam.http_port}/onvif/device_service, RTSP {cam.rtsp_url} (admin/admin)", flush=True)
    await asyncio.Event().wait()


if __name__ == "__main__":
    asyncio.run(_main())
