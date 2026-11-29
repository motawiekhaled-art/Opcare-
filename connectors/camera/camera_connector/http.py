"""Minimal asyncio HTTP/1.1 client for ONVIF (RFC 9112): one request per connection, Content-Length and chunked
answers, TLS, and HTTP Digest (RFC 7616: MD5, SHA-256, qop auth) or Basic authentication when the camera asks for
it. Also the Digest calculation used by the RTSP client.
"""
from __future__ import annotations

import asyncio
import base64
import hashlib
import os
import re
import ssl
from dataclasses import dataclass, field
from urllib.parse import urlsplit

from opcare_connector_sdk import ConnectorError

MAX_BODY = 4 * 1024 * 1024


@dataclass
class Response:
    status: int
    reason: str
    headers: dict = field(default_factory=dict)       # lower-case names
    body: bytes = b""


def parse_challenge(header: str) -> tuple[str, dict]:
    scheme, _, rest = header.strip().partition(" ")
    params = {k.lower(): (v1 if v1 else v2) for k, v1, v2 in
              re.findall(r'([A-Za-z0-9_-]+)\s*=\s*(?:"((?:[^"\\]|\\.)*)"|([^\s,]+))', rest)}
    return scheme.lower(), params


class DigestAuth:
    """Digest credentials for one challenge; nonce count grows per request."""

    def __init__(self, username: str, password: str, challenge: dict):
        self.username, self.password, self.c = username, password, challenge
        self.nc = 0
        algo = challenge.get("algorithm", "MD5").upper()
        self.hash = hashlib.sha256 if algo.startswith("SHA-256") else hashlib.md5
        self.algorithm = challenge.get("algorithm")

    def _h(self, s: str) -> str:
        return self.hash(s.encode()).hexdigest()

    def header(self, method: str, uri: str) -> str:
        self.nc += 1
        realm, nonce = self.c.get("realm", ""), self.c.get("nonce", "")
        ha1 = self._h(f"{self.username}:{realm}:{self.password}")
        ha2 = self._h(f"{method}:{uri}")
        parts = [f'username="{self.username}"', f'realm="{realm}"', f'nonce="{nonce}"', f'uri="{uri}"']
        qops = [q.strip() for q in self.c.get("qop", "").split(",") if q.strip()]
        if "auth" in qops:
            cnonce, nc = os.urandom(8).hex(), f"{self.nc:08x}"
            resp = self._h(f"{ha1}:{nonce}:{nc}:{cnonce}:auth:{ha2}")
            parts += ["qop=auth", f"nc={nc}", f'cnonce="{cnonce}"']
        else:
            resp = self._h(f"{ha1}:{nonce}:{ha2}")
        parts.append(f'response="{resp}"')
        if self.algorithm:
            parts.append(f"algorithm={self.algorithm}")
        if self.c.get("opaque"):
            parts.append(f'opaque="{self.c["opaque"]}"')
        return "Digest " + ", ".join(parts)


def basic(username: str, password: str) -> str:
    return "Basic " + base64.b64encode(f"{username}:{password}".encode()).decode()


def tls_context(ca_pem: str | None) -> ssl.SSLContext:
    ctx = ssl.create_default_context(ssl.Purpose.SERVER_AUTH)
    if ca_pem:
        ctx.load_verify_locations(cadata=ca_pem)
    return ctx


async def read_headers(reader: asyncio.StreamReader) -> tuple[str, dict]:
    """-> (start line, {lower-case name: value}); used by the HTTP and RTSP clients."""
    start = (await reader.readuntil(b"\r\n")).decode("latin-1").strip()
    headers: dict[str, str] = {}
    while True:
        line = (await reader.readuntil(b"\r\n")).decode("latin-1")
        if line in ("\r\n", "\n"):
            return start, headers
        name, _, value = line.partition(":")
        key = name.strip().lower()
        headers[key] = f"{headers[key]}, {value.strip()}" if key in headers and key == "www-authenticate" else value.strip()


async def _body(reader: asyncio.StreamReader, headers: dict) -> bytes:
    if "chunked" in headers.get("transfer-encoding", "").lower():
        out = b""
        while True:
            size = int((await reader.readuntil(b"\r\n")).split(b";")[0].strip() or b"0", 16)
            if size == 0:
                await reader.readuntil(b"\r\n")
                return out
            out += await reader.readexactly(size)
            await reader.readexactly(2)
            if len(out) > MAX_BODY:
                raise ConnectorError("PROTOCOL_ERROR", "HTTP answer too large")
    if "content-length" in headers:
        n = int(headers["content-length"])
        if n > MAX_BODY:
            raise ConnectorError("PROTOCOL_ERROR", "HTTP answer too large")
        return await reader.readexactly(n)
    return (await reader.read(MAX_BODY))


async def request(method: str, url: str, body: bytes = b"", headers: dict | None = None, *, timeout: float = 10,
                  username: str | None = None, password: str | None = None, ssl_ctx: ssl.SSLContext | None = None,
                  auth: list | None = None) -> Response:
    """One HTTP request; on 401 with credentials it answers the Digest or Basic challenge once. `auth` (a one-item
    list) keeps the Digest state between calls so later requests authenticate at once."""
    u = urlsplit(url)
    secure = u.scheme == "https"
    port = u.port or (443 if secure else 80)
    path = (u.path or "/") + (f"?{u.query}" if u.query else "")
    for attempt in range(2):
        hdrs = {"Host": u.netloc, "Connection": "close", "Content-Length": str(len(body)), **(headers or {})}
        if auth and auth[0] is not None:
            hdrs["Authorization"] = auth[0].header(method, path) if isinstance(auth[0], DigestAuth) else auth[0]
        try:
            reader, writer = await asyncio.wait_for(asyncio.open_connection(
                u.hostname, port, ssl=(ssl_ctx or tls_context(None)) if secure else None,
                server_hostname=u.hostname if secure else None), timeout)
        except asyncio.TimeoutError:
            raise ConnectorError("CONN_TIMEOUT", f"no answer from {u.hostname}:{port} within {timeout:g} s") from None
        except ssl.SSLError as exc:
            raise ConnectorError("TLS_FAILED", f"TLS with {u.hostname}:{port} failed: {exc.reason or exc}") from None
        except OSError as exc:
            raise ConnectorError("CONN_REFUSED", f"cannot connect to {u.hostname}:{port}: {exc.strerror or exc}") from None
        try:
            writer.write(f"{method} {path} HTTP/1.1\r\n".encode() + "".join(f"{k}: {v}\r\n" for k, v in hdrs.items()).encode()
                         + b"\r\n" + body)
            await writer.drain()
            start, rh = await asyncio.wait_for(read_headers(reader), timeout)
            m = re.match(r"HTTP/1\.[01] (\d{3}) ?(.*)", start)
            if not m:
                raise ConnectorError("PROTOCOL_ERROR", f"{u.hostname}:{port} did not answer HTTP")
            data = await asyncio.wait_for(_body(reader, rh), timeout)
        except asyncio.TimeoutError:
            raise ConnectorError("CONN_TIMEOUT", f"{u.hostname}:{port} did not finish its answer within {timeout:g} s") from None
        except (asyncio.IncompleteReadError, asyncio.LimitOverrunError, ConnectionError, ValueError):
            raise ConnectorError("PROTOCOL_ERROR", f"bad or cut HTTP answer from {u.hostname}:{port}") from None
        finally:
            writer.close()
        resp = Response(int(m.group(1)), m.group(2), rh, data)
        if resp.status == 401 and attempt == 0 and username is not None and "www-authenticate" in rh:
            challenges = [parse_challenge(c) for c in re.split(r",\s*(?=(?:Digest|Basic)\b)", rh["www-authenticate"])]
            digest = next((p for s, p in challenges if s == "digest"), None)
            state = DigestAuth(username, password or "", digest) if digest else basic(username, password or "")
            if auth is None:
                auth = [None]
            auth[0] = state
            continue
        return resp
    return resp
