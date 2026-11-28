"""ONVIF client (SOAP 1.2 over HTTP) for the read-only operations of spec 15.7: device information, capabilities,
media profiles and stream URIs, and events by pull-point subscription. WS-Security UsernameToken with
PasswordDigest (ONVIF Core 5.12) plus HTTP Digest when the camera asks for it.

XML from cameras is parsed with the standard library and documents with a DOCTYPE are refused (no entity
expansion). There is no builder for any Set*, Create* (other than the pull point), Delete*, PTZ, relay, reboot,
factory default or firmware operation; every call also passes the read-only guard.
"""
from __future__ import annotations

import base64
import hashlib
import os
import re
import time
import xml.etree.ElementTree as ET
from dataclasses import dataclass, field
from datetime import datetime, timezone
from xml.sax.saxutils import escape

from opcare_connector_sdk import ConnectorError, ReadOnlyGuard

from . import http

NS = {"s": "http://www.w3.org/2003/05/soap-envelope", "tds": "http://www.onvif.org/ver10/device/wsdl",
      "trt": "http://www.onvif.org/ver10/media/wsdl", "tt": "http://www.onvif.org/ver10/schema",
      "tev": "http://www.onvif.org/ver10/events/wsdl", "wsnt": "http://docs.oasis-open.org/wsn/b-2",
      "wsa": "http://www.w3.org/2005/08/addressing", "wstop": "http://docs.oasis-open.org/wsn/t-1",
      "wsse": "http://docs.oasis-open.org/wss/2004/01/oasis-200401-wss-wssecurity-secext-1.0.xsd",
      "wsu": "http://docs.oasis-open.org/wss/2004/01/oasis-200401-wss-wssecurity-utility-1.0.xsd",
      "ter": "http://www.onvif.org/ver10/error"}
DIGEST_TYPE = ("http://docs.oasis-open.org/wss/2004/01/oasis-200401-wss-username-token-profile-1.0"
               "#PasswordDigest")
NONCE_TYPE = ("http://docs.oasis-open.org/wss/2004/01/oasis-200401-wss-soap-message-security-1.0#Base64Binary")


class OnvifFault(Exception):
    def __init__(self, code: str, reason: str):
        self.code, self.reason = code, reason
        super().__init__(f"{code}: {reason}")

    @property
    def auth(self) -> bool:
        return "NotAuthorized" in self.code or "FailedAuthentication" in self.code or "Sender" == self.code and \
            "auth" in self.reason.lower()


def local(tag: str) -> str:
    return tag.rsplit("}", 1)[-1]


def text(el: ET.Element | None, path: str, default: str = "") -> str:
    found = el.find(path, NS) if el is not None else None
    return (found.text or "").strip() if found is not None and found.text else default


def parse_xml(body: bytes) -> ET.Element:
    if b"<!DOCTYPE" in body[:2048].upper() or b"<!ENTITY" in body.upper():
        raise ConnectorError("PROTOCOL_ERROR", "the camera's XML contains a DOCTYPE (refused)")
    try:
        return ET.fromstring(body)
    except ET.ParseError as exc:
        raise ConnectorError("PROTOCOL_ERROR", f"the camera answered XML that cannot be read: {exc}") from None


def security_header(username: str, password: str, offset: float = 0.0) -> str:
    nonce = os.urandom(16)
    created = datetime.fromtimestamp(time.time() + offset, timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.000Z")
    digest = base64.b64encode(hashlib.sha1(nonce + created.encode() + password.encode()).digest()).decode()
    return (f'<wsse:Security xmlns:wsse="{NS["wsse"]}" xmlns:wsu="{NS["wsu"]}" s:mustUnderstand="1">'
            f'<wsse:UsernameToken><wsse:Username>{escape(username)}</wsse:Username>'
            f'<wsse:Password Type="{DIGEST_TYPE}">{digest}</wsse:Password>'
            f'<wsse:Nonce EncodingType="{NONCE_TYPE}">{base64.b64encode(nonce).decode()}</wsse:Nonce>'
            f'<wsu:Created>{created}</wsu:Created></wsse:UsernameToken></wsse:Security>')


def envelope(body: str, header: str = "") -> bytes:
    return (f'<?xml version="1.0" encoding="UTF-8"?><s:Envelope xmlns:s="{NS["s"]}" xmlns:tds="{NS["tds"]}" '
            f'xmlns:trt="{NS["trt"]}" xmlns:tt="{NS["tt"]}" xmlns:tev="{NS["tev"]}" xmlns:wsnt="{NS["wsnt"]}" '
            f'xmlns:wsa="{NS["wsa"]}"><s:Header>{header}</s:Header><s:Body>{body}</s:Body></s:Envelope>').encode()


def parse_duration(v: str) -> float:
    m = re.fullmatch(r"P(?:T(?:(\d+)H)?(?:(\d+)M)?(?:([\d.]+)S)?)?", v.strip())
    if not m:
        return 0.0
    h, mi, s = m.groups()
    return int(h or 0) * 3600 + int(mi or 0) * 60 + float(s or 0)


def topic_path(expr: str) -> str:
    """Topic expression as cameras write it (any namespace prefix) -> 'tns1:A/B/C' form used in tags."""
    parts = [p.split(":", 1)[-1] for p in expr.strip().split("/") if p]
    return "tns1:" + "/".join(parts) if parts else ""


@dataclass
class Profile:
    token: str
    name: str
    encoding: str = ""
    width: int | None = None
    height: int | None = None
    fps_limit: float | None = None
    bitrate_limit: int | None = None
    stream_uri: str | None = None


@dataclass
class Event:
    topic: str
    time: str | None
    operation: str
    source: dict = field(default_factory=dict)
    data: dict = field(default_factory=dict)

    @property
    def value(self):
        """The event's state: the first data item that reads as true/false, else the first data item."""
        for v in self.data.values():
            if v.lower() in ("true", "false"):
                return v.lower() == "true"
        for v in self.data.values():
            if v.lower() in ("1", "0"):
                return v == "1"
        return next(iter(self.data.values()), None)


class OnvifClient:
    def __init__(self, host: str, port: int, guard: ReadOnlyGuard, *, username: str | None = None,
                 password: str | None = None, secure: bool = False, ssl_ctx=None, timeout: float = 10):
        scheme = "https" if secure else "http"
        self.device_url = f"{scheme}://{host}:{port}/onvif/device_service"
        self.guard, self.username, self.password = guard, username, password
        self.ssl_ctx, self.timeout = ssl_ctx, timeout
        self.offset = 0.0
        self.http_auth: list = [None]
        self.media_url = self.events_url = None
        self.info: dict = {}

    async def call(self, url: str, op: str, body: str, header_extra: str = "", timeout: float | None = None) -> ET.Element:
        self.guard.check(op)                                   # spec 12: before anything is sent
        header = header_extra + (security_header(self.username, self.password or "", self.offset)
                                 if self.username and op != "GetSystemDateAndTime" else "")
        resp = await http.request("POST", url, envelope(body, header),
                                  {"Content-Type": f'application/soap+xml; charset=utf-8; action="{op}"'},
                                  timeout=timeout or self.timeout, username=self.username, password=self.password,
                                  ssl_ctx=self.ssl_ctx, auth=self.http_auth)
        if resp.status == 401:
            raise ConnectorError("AUTH_FAILED", f"the camera refused the user name or password ({op})")
        root = parse_xml(resp.body) if resp.body else None
        body_el = root.find("s:Body", NS) if root is not None else None
        fault = body_el.find("s:Fault", NS) if body_el is not None else None
        if fault is not None:
            codes = [c.text or "" for c in fault.iter() if local(c.tag) == "Value"]
            reason = " ".join((t.text or "").strip() for t in fault.iter() if local(t.tag) == "Text")
            f = OnvifFault("/".join(codes), reason)
            if f.auth or any("NotAuthorized" in c for c in codes):
                raise ConnectorError("AUTH_FAILED", f"the camera refused the user name or password ({op}: {reason or f.code})")
            raise f
        if resp.status >= 400 or body_el is None or not len(body_el):
            raise ConnectorError("PROTOCOL_ERROR", f"{op}: HTTP {resp.status} {resp.reason} without an ONVIF answer")
        return body_el[0]

    # ------------------------------------------------------------ device
    async def connect(self) -> dict:
        """Clock offset (UsernameToken needs the camera's time), service addresses and device information."""
        try:
            r = await self.call(self.device_url, "GetSystemDateAndTime", "<tds:GetSystemDateAndTime/>")
            utc = r.find(".//tt:UTCDateTime", NS)
            if utc is not None:
                d, t = utc.find("tt:Date", NS), utc.find("tt:Time", NS)
                cam = datetime(int(text(d, "tt:Year")), int(text(d, "tt:Month")), int(text(d, "tt:Day")),
                               int(text(t, "tt:Hour")), int(text(t, "tt:Minute")), int(text(t, "tt:Second")),
                               tzinfo=timezone.utc)
                self.offset = cam.timestamp() - time.time()
        except (OnvifFault, ValueError):
            self.offset = 0.0
        try:
            caps = await self.call(self.device_url, "GetCapabilities",
                                   "<tds:GetCapabilities><tds:Category>All</tds:Category></tds:GetCapabilities>")
            self.media_url = text(caps, ".//tt:Media/tt:XAddr") or None
            self.events_url = text(caps, ".//tt:Events/tt:XAddr") or None
        except OnvifFault:
            svcs = await self.call(self.device_url, "GetServices",
                                   "<tds:GetServices><tds:IncludeCapability>false</tds:IncludeCapability></tds:GetServices>")
            for s in svcs.findall("tds:Service", NS):
                ns, addr = text(s, "tds:Namespace"), text(s, "tds:XAddr")
                if ns == NS["trt"]:
                    self.media_url = addr
                elif ns == NS["tev"]:
                    self.events_url = addr
        info = await self.call(self.device_url, "GetDeviceInformation", "<tds:GetDeviceInformation/>")
        self.info = {k: text(info, f"tds:{tag}") for k, tag in (("manufacturer", "Manufacturer"), ("model", "Model"),
                     ("firmware", "FirmwareVersion"), ("serial", "SerialNumber"), ("hardware", "HardwareId"))}
        self.media_url = self.media_url or self.device_url
        return self.info

    async def profiles(self) -> list[Profile]:
        r = await self.call(self.media_url, "GetProfiles", "<trt:GetProfiles/>")
        out = []
        for p in r.findall("trt:Profiles", NS):
            v = p.find("tt:VideoEncoderConfiguration", NS)
            prof = Profile(p.get("token", ""), text(p, "tt:Name"))
            if v is not None:
                prof.encoding = text(v, "tt:Encoding")
                w, h = text(v, "tt:Resolution/tt:Width"), text(v, "tt:Resolution/tt:Height")
                prof.width, prof.height = (int(w), int(h)) if w.isdigit() and h.isdigit() else (None, None)
                fr, br = text(v, "tt:RateControl/tt:FrameRateLimit"), text(v, "tt:RateControl/tt:BitrateLimit")
                prof.fps_limit = float(fr) if fr else None
                prof.bitrate_limit = int(br) if br.isdigit() else None
            out.append(prof)
        return out

    async def stream_uri(self, token: str) -> str:
        r = await self.call(self.media_url, "GetStreamUri",
                            "<trt:GetStreamUri><trt:StreamSetup><tt:Stream>RTP-Unicast</tt:Stream><tt:Transport>"
                            "<tt:Protocol>RTSP</tt:Protocol></tt:Transport></trt:StreamSetup>"
                            f"<trt:ProfileToken>{escape(token)}</trt:ProfileToken></trt:GetStreamUri>")
        uri = text(r, ".//tt:Uri")
        if not uri:
            raise ConnectorError("PROTOCOL_ERROR", f"the camera gave no stream URI for profile {token}")
        return uri

    # ------------------------------------------------------------ events
    async def event_topics(self) -> list[str]:
        if not self.events_url:
            return []
        r = await self.call(self.events_url, "GetEventProperties", "<tev:GetEventProperties/>")
        topics: list[str] = []
        topic_set = r.find("wstop:TopicSet", NS)

        def walk(el, path):
            for child in el:
                p = path + [local(child.tag)]
                if child.get(f"{{{NS['wstop']}}}topic") == "true":
                    topics.append("tns1:" + "/".join(p))
                walk(child, p)
        if topic_set is not None:
            walk(topic_set, [])
        return topics

    async def create_pull_point(self, lifetime_s: int = 60) -> str:
        if not self.events_url:
            raise ConnectorError("PROTOCOL_ERROR", "the camera has no ONVIF event service")
        r = await self.call(self.events_url, "CreatePullPointSubscription",
                            f"<tev:CreatePullPointSubscription><tev:InitialTerminationTime>PT{lifetime_s}S"
                            "</tev:InitialTerminationTime></tev:CreatePullPointSubscription>")
        addr = text(r, "tev:SubscriptionReference/wsa:Address")
        if not addr:
            raise ConnectorError("PROTOCOL_ERROR", "the camera gave no pull-point address")
        return addr

    @staticmethod
    def _to(addr: str) -> str:
        return f'<wsa:To s:mustUnderstand="1">{escape(addr)}</wsa:To>'

    async def pull(self, addr: str, wait_s: int = 5, limit: int = 100) -> list[Event]:
        r = await self.call(addr, "PullMessages",
                            f"<tev:PullMessages><tev:Timeout>PT{wait_s}S</tev:Timeout>"
                            f"<tev:MessageLimit>{limit}</tev:MessageLimit></tev:PullMessages>",
                            self._to(addr), timeout=self.timeout + wait_s)
        out = []
        for n in r.findall("wsnt:NotificationMessage", NS):
            t = n.find("wsnt:Topic", NS)
            msg = n.find(".//tt:Message", NS)
            if t is None or msg is None:
                continue
            items = lambda kind: {i.get("Name", ""): i.get("Value", "") for i in msg.findall(f"tt:{kind}/tt:SimpleItem", NS)}  # noqa: E731
            out.append(Event(topic_path(t.text or ""), msg.get("UtcTime"), msg.get("PropertyOperation", ""),
                             items("Source"), items("Data")))
        return out

    async def renew(self, addr: str, lifetime_s: int = 60) -> None:
        await self.call(addr, "Renew", f"<wsnt:Renew><wsnt:TerminationTime>PT{lifetime_s}S</wsnt:TerminationTime></wsnt:Renew>",
                        self._to(addr))

    async def unsubscribe(self, addr: str) -> None:
        await self.call(addr, "Unsubscribe", "<wsnt:Unsubscribe/>", self._to(addr))
