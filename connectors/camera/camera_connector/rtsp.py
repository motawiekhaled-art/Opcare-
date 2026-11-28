"""RTSP 1.0 client (RFC 2326) for stream health: OPTIONS, DESCRIBE (SDP, RFC 4566), SETUP with RTP interleaved on
the RTSP connection (TCP), PLAY, GET_PARAMETER keep-alive and TEARDOWN; Digest or Basic authentication. While
playing it counts frames (distinct RTP timestamps) and bytes to measure frames per second and bitrate, and picks up
the H.264 / H.265 parameter sets for picture size. Nothing is decoded or stored.

Only the methods of spec 15.7 are built (no ANNOUNCE, RECORD or SET_PARAMETER); each passes the read-only guard.
"""
from __future__ import annotations

import asyncio
import base64
import re
import ssl
import time
from dataclasses import dataclass, field
from urllib.parse import unquote, urljoin, urlsplit, urlunsplit

from opcare_connector_sdk import ConnectorError, ReadOnlyGuard

from . import h26x
from .http import DigestAuth, basic, parse_challenge


@dataclass
class Track:
    media: str
    control: str
    payload: int | None = None
    encoding: str = ""
    clock: int = 90000
    fmtp: dict = field(default_factory=dict)
    framerate: float | None = None
    size: tuple | None = None


@dataclass
class StreamStats:
    codec: str = ""
    width: int | None = None
    height: int | None = None
    fps: float | None = None
    bitrate_kbps: float | None = None
    frames: int = 0
    bytes: int = 0
    seconds: float = 0.0
    profile: str = ""

    @property
    def resolution(self) -> str | None:
        return f"{self.width}x{self.height}" if self.width and self.height else None


def strip_credentials(url: str) -> tuple[str, str | None, str | None]:
    u = urlsplit(url)
    user = unquote(u.username) if u.username else None
    pw = unquote(u.password) if u.password else None
    netloc = u.hostname + (f":{u.port}" if u.port else "") if u.hostname else u.netloc
    return urlunsplit((u.scheme, netloc, u.path, u.query, "")), user, pw


def parse_sdp(sdp: str, base: str) -> list[Track]:
    tracks: list[Track] = []
    session_control = None
    cur: Track | None = None
    for line in sdp.splitlines():
        line = line.strip()
        if line.startswith("m="):
            parts = line[2:].split()
            cur = Track(parts[0], "", int(parts[3]) if len(parts) > 3 and parts[3].isdigit() else None)
            tracks.append(cur)
        elif line.startswith("a=control:"):
            c = line[10:].strip()
            if cur is None:
                session_control = c
            else:
                cur.control = c
        elif cur is not None and line.startswith("a=rtpmap:"):
            m = re.match(r"a=rtpmap:(\d+)\s+([^/]+)/(\d+)", line)
            if m and int(m.group(1)) == cur.payload:
                cur.encoding, cur.clock = m.group(2).upper(), int(m.group(3))
        elif cur is not None and line.startswith("a=fmtp:"):
            body = line.split(" ", 1)[1] if " " in line else ""
            cur.fmtp.update({k.strip().lower(): v.strip() for k, _, v in (x.partition("=") for x in body.split(";")) if k.strip()})
        elif cur is not None and line.startswith("a=framerate:"):
            try:
                cur.framerate = float(line[12:])
            except ValueError:
                pass
        elif cur is not None and (line.startswith("a=framesize:") or line.startswith("a=x-dimensions:")):
            m = re.search(r"(\d+)[-x,](\d+)", line.split(":", 1)[1])
            if m:
                cur.size = (int(m.group(1)), int(m.group(2)))
    root = base if not session_control or session_control == "*" else urljoin(base.rstrip("/") + "/", session_control)
    for t in tracks:
        if t.control and not re.match(r"^rtsps?://", t.control):
            t.control = urljoin(root.rstrip("/") + "/", t.control) if t.control != "*" else root
        elif not t.control:
            t.control = root
    return tracks


def sps_from_fmtp(t: Track) -> dict | None:
    try:
        if t.encoding == "H264" and "sprop-parameter-sets" in t.fmtp:
            for part in t.fmtp["sprop-parameter-sets"].split(","):
                nal = base64.b64decode(part + "=" * (-len(part) % 4))
                if nal and nal[0] & 0x1F == 7:
                    return h26x.h264_sps(nal)
        if t.encoding in ("H265", "HEVC") and "sprop-sps" in t.fmtp:
            part = t.fmtp["sprop-sps"]
            return h26x.h265_sps(base64.b64decode(part + "=" * (-len(part) % 4)))
    except (ValueError, h26x.SpsError):
        return None
    return None


class RtspClient:
    def __init__(self, url: str, guard: ReadOnlyGuard, *, username: str | None = None, password: str | None = None,
                 timeout: float = 10, ssl_ctx: ssl.SSLContext | None = None):
        self.url, u_user, u_pw = strip_credentials(url)
        self.username = username if username is not None else u_user
        self.password = password if password is not None else u_pw
        self.guard, self.timeout, self.ssl_ctx = guard, timeout, ssl_ctx
        u = urlsplit(self.url)
        self.host, self.port, self.secure = u.hostname, u.port or (322 if u.scheme == "rtsps" else 554), u.scheme == "rtsps"
        self.reader = self.writer = None
        self.cseq = 0
        self.session: str | None = None
        self.session_timeout = 60
        self.auth = None
        self.public: set[str] = set()
        self.tracks: list[Track] = []
        self.base = self.url                                  # aggregate control URL (Content-Base)

    async def open(self) -> None:
        try:
            self.reader, self.writer = await asyncio.wait_for(asyncio.open_connection(
                self.host, self.port, ssl=(self.ssl_ctx or ssl.create_default_context()) if self.secure else None,
                server_hostname=self.host if self.secure else None), self.timeout)
        except asyncio.TimeoutError:
            raise ConnectorError("CONN_TIMEOUT", f"no RTSP answer from {self.host}:{self.port} within {self.timeout:g} s") from None
        except ssl.SSLError as exc:
            raise ConnectorError("TLS_FAILED", f"TLS with {self.host}:{self.port} failed: {exc.reason or exc}") from None
        except OSError as exc:
            raise ConnectorError("CONN_REFUSED", f"cannot connect to RTSP {self.host}:{self.port}: {exc.strerror or exc}") from None

    async def close(self) -> None:
        if self.writer:
            self.writer.close()
            try:
                await asyncio.wait_for(self.writer.wait_closed(), 2)
            except (OSError, asyncio.TimeoutError, ssl.SSLError):
                pass
            self.writer = None

    async def _read_response(self) -> tuple[int, dict, bytes]:
        while True:
            first = await self.reader.readexactly(1)
            if first == b"$":                                # interleaved data between responses: skip it
                head = await self.reader.readexactly(3)
                await self.reader.readexactly(int.from_bytes(head[1:3], "big"))
                continue
            start, headers = await read_headers_after(first, self.reader)
            body = await self.reader.readexactly(int(headers.get("content-length", "0")))
            m = re.match(r"RTSP/\d\.\d (\d{3})", start)
            if not m:
                raise ConnectorError("PROTOCOL_ERROR", f"{self.host}:{self.port} did not answer RTSP")
            return int(m.group(1)), headers, body

    async def request(self, method: str, uri: str, headers: dict | None = None) -> tuple[int, dict, bytes]:
        self.guard.check(f"RTSP_{method}")                    # spec 12: before anything is sent
        for attempt in range(2):
            self.cseq += 1
            h = {"CSeq": str(self.cseq), "User-Agent": "Opcare-DAQ camera connector", **(headers or {})}
            if self.session:
                h["Session"] = self.session
            if self.auth is not None:
                h["Authorization"] = self.auth.header(method, uri) if isinstance(self.auth, DigestAuth) else self.auth
            self.writer.write(f"{method} {uri} RTSP/1.0\r\n".encode() + "".join(f"{k}: {v}\r\n" for k, v in h.items()).encode() + b"\r\n")
            try:
                await self.writer.drain()
                status, rh, body = await asyncio.wait_for(self._read_response(), self.timeout)
            except asyncio.TimeoutError:
                raise ConnectorError("CONN_TIMEOUT", f"no answer to RTSP {method} within {self.timeout:g} s") from None
            except (asyncio.IncompleteReadError, ConnectionError, OSError, ValueError):
                raise ConnectorError("CONN_CLOSED", f"RTSP connection to {self.host}:{self.port} closed during {method}") from None
            if status == 401 and attempt == 0 and "www-authenticate" in rh and self.username is not None:
                challenges = [parse_challenge(c) for c in re.split(r",\s*(?=(?:Digest|Basic)\b)", rh["www-authenticate"])]
                digest = next((p for s, p in challenges if s == "digest"), None)
                self.auth = DigestAuth(self.username, self.password or "", digest) if digest else basic(self.username, self.password or "")
                continue
            if status == 401:
                raise ConnectorError("AUTH_FAILED", f"the camera refused the RTSP user name or password ({method})")
            return status, rh, body
        return status, rh, body

    async def describe(self) -> list[Track]:
        status, h, _ = await self.request("OPTIONS", self.url)
        self.public = {x.strip().upper() for x in h.get("public", "").split(",")} if status == 200 else set()
        status, h, body = await self.request("DESCRIBE", self.url, {"Accept": "application/sdp"})
        if status == 404:
            raise ConnectorError("ADDR_INVALID", f"the camera has no stream at {self.url}")
        if status != 200:
            raise ConnectorError("PROTOCOL_ERROR", f"RTSP DESCRIBE answered {status}")
        self.base = h.get("content-base") or h.get("content-location") or self.url
        self.tracks = parse_sdp(body.decode("utf-8", "replace"), self.base)
        return self.tracks

    def video(self) -> Track | None:
        return next((t for t in self.tracks if t.media == "video"), None)

    async def sample(self, seconds: float) -> StreamStats:
        """SETUP (interleaved), PLAY for `seconds`, measure, TEARDOWN."""
        t = self.video()
        if t is None:
            raise ConnectorError("ADDR_INVALID", "the camera's stream has no video track")
        stats = StreamStats(codec=t.encoding.replace("H264", "H.264").replace("H265", "H.265").replace("HEVC", "H.265"))
        info = sps_from_fmtp(t)
        if info:
            stats.width, stats.height, stats.profile = info["width"], info["height"], info["profile"]
        elif t.size:
            stats.width, stats.height = t.size
        status, h, _ = await self.request("SETUP", t.control, {"Transport": "RTP/AVP/TCP;unicast;interleaved=0-1"})
        if status != 200:
            raise ConnectorError("PROTOCOL_ERROR", f"RTSP SETUP answered {status} (the camera may not stream over TCP)")
        sess = h.get("session", "")
        self.session = sess.split(";")[0].strip()
        m = re.search(r"timeout=(\d+)", sess)
        self.session_timeout = int(m.group(1)) if m else 60
        status, _, _ = await self.request("PLAY", self.base, {"Range": "npt=0.000-"})
        if status != 200:
            raise ConnectorError("PROTOCOL_ERROR", f"RTSP PLAY answered {status}")
        stamps: list[int] = []
        t0 = time.monotonic()
        last_keepalive = t0
        try:
            while time.monotonic() - t0 < seconds:
                remaining = seconds - (time.monotonic() - t0)
                try:
                    first = await asyncio.wait_for(self.reader.readexactly(1), max(0.05, min(remaining, self.timeout)))
                except asyncio.TimeoutError:
                    if time.monotonic() - t0 >= seconds:
                        break
                    raise ConnectorError("CONN_TIMEOUT", "the camera sent no video") from None
                if first != b"$":                             # an RTSP message (e.g. a keep-alive answer)
                    _, headers = await read_headers_after(first, self.reader)
                    await self.reader.readexactly(int(headers.get("content-length", "0")))
                    continue
                head = await self.reader.readexactly(3)
                data = await self.reader.readexactly(int.from_bytes(head[1:3], "big"))
                if head[0] != 0 or len(data) < 12:
                    continue                                  # RTCP or other channels
                stats.bytes += len(data)
                ts = int.from_bytes(data[4:8], "big")
                if not stamps or stamps[-1] != ts:
                    stamps.append(ts)
                if not stats.width:
                    self._look_for_sps(data, t, stats)
                if time.monotonic() - last_keepalive > self.session_timeout / 2 and "GET_PARAMETER" in self.public:
                    self.guard.check("RTSP_GET_PARAMETER")
                    self.cseq += 1
                    self.writer.write(f"GET_PARAMETER {self.url} RTSP/1.0\r\nCSeq: {self.cseq}\r\nSession: {self.session}\r\n\r\n".encode())
                    last_keepalive = time.monotonic()
        except (asyncio.IncompleteReadError, ConnectionError, OSError):
            raise ConnectorError("CONN_CLOSED", "the camera closed the stream") from None
        stats.seconds = time.monotonic() - t0
        stats.frames = len(stamps)
        if len(stamps) >= 2:
            span = (stamps[-1] - stamps[0]) % (1 << 32)
            stats.fps = round((len(stamps) - 1) * t.clock / span, 2) if span else None
        stats.bitrate_kbps = round(stats.bytes * 8 / stats.seconds / 1000, 1) if stats.seconds else None
        try:
            await self.request("TEARDOWN", self.base)
        except ConnectorError:
            pass
        self.session = None
        return stats

    @staticmethod
    def _look_for_sps(rtp: bytes, t: Track, stats: StreamStats) -> None:
        cc, ext = rtp[0] & 0x0F, rtp[0] & 0x10
        pos = 12 + 4 * cc
        if ext and len(rtp) >= pos + 4:
            pos += 4 + 4 * int.from_bytes(rtp[pos + 2:pos + 4], "big")
        payload = rtp[pos:]
        if not payload:
            return
        try:
            if t.encoding == "H264":
                kind = payload[0] & 0x1F
                nals = []
                if kind == 7:
                    nals = [payload]
                elif kind == 24:                              # STAP-A
                    i = 1
                    while i + 2 <= len(payload):
                        n = int.from_bytes(payload[i:i + 2], "big")
                        nals.append(payload[i + 2:i + 2 + n])
                        i += 2 + n
                for nal in nals:
                    if nal and nal[0] & 0x1F == 7:
                        info = h26x.h264_sps(nal)
                        stats.width, stats.height, stats.profile = info["width"], info["height"], info["profile"]
            elif t.encoding in ("H265", "HEVC") and (payload[0] >> 1) & 0x3F == 33:
                info = h26x.h265_sps(payload)
                stats.width, stats.height, stats.profile = info["width"], info["height"], info["profile"]
        except h26x.SpsError:
            pass


async def read_headers_after(first: bytes, reader: asyncio.StreamReader) -> tuple[str, dict]:
    rest = await reader.readuntil(b"\r\n")
    start = (first + rest).decode("latin-1").strip()
    _, headers = await read_headers_prefixed(start, reader)
    return start, headers


async def read_headers_prefixed(start: str, reader: asyncio.StreamReader) -> tuple[str, dict]:
    headers: dict[str, str] = {}
    while True:
        line = (await reader.readuntil(b"\r\n")).decode("latin-1")
        if line in ("\r\n", "\n"):
            return start, headers
        name, _, value = line.partition(":")
        key = name.strip().lower()
        headers[key] = f"{headers[key]}, {value.strip()}" if key in headers and key == "www-authenticate" else value.strip()
