"""A small asynchronous HTTP/1.1 client on asyncio streams, Opcare's own code for connectors that poll or stream from
devices' HTTP interfaces (MTConnect agents, IO-Link masters): one request per connection, Content-Length, chunked and
read-until-close bodies, Basic / bearer headers from the caller, TLS with the caller's context, and a streaming mode
that yields body chunks as they arrive, with a parser for multipart/x-mixed-replace (MTConnect long-poll streams).
The method is checked by the caller's ReadOnlyGuard before anything is sent.
"""
from __future__ import annotations

import asyncio
import json
import re
import ssl
import urllib.parse
from dataclasses import dataclass, field

from .core import ConnectorError

MAX_BODY = 64 * 1024 * 1024


@dataclass
class Response:
    status: int
    reason: str
    headers: dict = field(default_factory=dict)
    body: bytes = b""

    def text(self) -> str:
        m = re.search(r"charset=([\w-]+)", self.headers.get("content-type", ""))
        return self.body.decode(m.group(1) if m else "utf-8", "replace")

    def json(self):
        try:
            return json.loads(self.body or b"null")
        except ValueError as exc:
            raise ConnectorError("PROTOCOL_ERROR", f"the answer is not JSON: {exc}") from None


def _target(url: str) -> tuple[str, str, int, str, bool]:
    u = urllib.parse.urlsplit(url)
    if u.scheme not in ("http", "https") or not u.hostname:
        raise ConnectorError("ADDR_INVALID", f"'{url}' is not an http(s) URL")
    tls = u.scheme == "https"
    port = u.port or (443 if tls else 80)
    path = (u.path or "/") + (f"?{u.query}" if u.query else "")
    host = u.hostname if ":" not in u.hostname else f"[{u.hostname}]"
    return host, u.hostname, port, path, tls


class Stream:
    """An open response whose body is read as it arrives."""

    def __init__(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter, resp: Response):
        self.r, self.w, self.response = reader, writer, resp
        h = resp.headers
        self.chunked = "chunked" in h.get("transfer-encoding", "").lower()
        self.left = int(h["content-length"]) if "content-length" in h and not self.chunked else None
        self.done = False

    async def chunk(self) -> bytes | None:
        """The next piece of the body, or None at its end."""
        if self.done:
            return None
        try:
            if self.chunked:
                line = await self.r.readline()
                if not line:
                    raise ConnectorError("CONN_CLOSED", "the connection closed inside a chunked body")
                size = int(line.split(b";")[0].strip() or b"0", 16)
                if size == 0:
                    while (await self.r.readline()).strip():        # trailers
                        pass
                    self.done = True
                    return None
                data = await self.r.readexactly(size)
                await self.r.readexactly(2)
                return data
            if self.left is not None:
                if self.left <= 0:
                    self.done = True
                    return None
                data = await self.r.read(min(self.left, 65536))
                if not data:
                    raise ConnectorError("CONN_CLOSED", "the connection closed before the body ended")
                self.left -= len(data)
                return data
            data = await self.r.read(65536)
            if not data:
                self.done = True
                return None
            return data
        except asyncio.IncompleteReadError:
            raise ConnectorError("CONN_CLOSED", "the connection closed inside the body") from None
        except (ConnectionError, OSError) as exc:
            raise ConnectorError("CONN_CLOSED", str(exc)) from None
        except ValueError:
            raise ConnectorError("PROTOCOL_ERROR", "a malformed chunk size") from None

    async def body(self, limit: int = MAX_BODY) -> bytes:
        out = bytearray()
        while (c := await self.chunk()) is not None:
            out += c
            if len(out) > limit:
                raise ConnectorError("PROTOCOL_ERROR", f"the answer is larger than {limit} bytes")
        return bytes(out)

    def close(self) -> None:
        self.w.close()


async def open_stream(method: str, url: str, headers: dict | None = None, body: bytes | None = None,
                      ssl_context: ssl.SSLContext | None = None, timeout: float = 10.0) -> Stream:
    host_hdr, host, port, path, tls = _target(url)
    ctx = ssl_context if tls else None
    if tls and ctx is None:
        ctx = ssl.create_default_context()
    try:
        r, w = await asyncio.wait_for(asyncio.open_connection(host, port, ssl=ctx, server_hostname=host if ctx else None, limit=2 ** 20), timeout)
    except asyncio.TimeoutError:
        raise ConnectorError("CONN_TIMEOUT", f"{host}:{port}: no answer") from None
    except ssl.SSLError as exc:
        raise ConnectorError("TLS_FAILED", f"{host}:{port}: {exc}") from None
    except OSError as exc:
        raise ConnectorError("CONN_REFUSED", f"{host}:{port}: {exc.strerror or exc}") from None
    hdrs = {"Host": host_hdr if port in (80, 443) else f"{host_hdr}:{port}", "User-Agent": "opcare-daq/1.0", "Accept": "*/*",
            "Connection": "close", **(headers or {})}
    if body is not None:
        hdrs["Content-Length"] = str(len(body))
    head = f"{method} {path} HTTP/1.1\r\n" + "".join(f"{k}: {v}\r\n" for k, v in hdrs.items()) + "\r\n"
    try:
        w.write(head.encode("latin-1") + (body or b""))
        await w.drain()
        status_line = await asyncio.wait_for(r.readline(), timeout)
        m = re.match(rb"HTTP/1\.[01] (\d{3}) ?(.*)", status_line)
        if not m:
            raise ConnectorError("PROTOCOL_ERROR", f"{host}:{port}: not an HTTP answer")
        resp = Response(int(m.group(1)), m.group(2).decode("latin-1").strip())
        while True:
            line = await asyncio.wait_for(r.readline(), timeout)
            if line in (b"\r\n", b"\n", b""):
                break
            k, _, v = line.decode("latin-1").partition(":")
            resp.headers[k.strip().lower()] = v.strip()
    except asyncio.TimeoutError:
        w.close()
        raise ConnectorError("TIMEOUT", f"{host}:{port}: no answer in {timeout:.0f} s") from None
    except (ConnectionError, OSError) as exc:
        w.close()
        raise ConnectorError("CONN_CLOSED", f"{host}:{port}: {exc}") from None
    return Stream(r, w, resp)


async def request(method: str, url: str, headers: dict | None = None, body: bytes | None = None,
                  ssl_context: ssl.SSLContext | None = None, timeout: float = 10.0, limit: int = MAX_BODY) -> Response:
    s = await open_stream(method, url, headers, body, ssl_context, timeout)
    try:
        s.response.body = await asyncio.wait_for(s.body(limit), timeout)
    except asyncio.TimeoutError:
        raise ConnectorError("TIMEOUT", f"{url}: the answer did not finish in {timeout:.0f} s") from None
    finally:
        s.close()
    return s.response


class Multipart:
    """Parts of a multipart/x-mixed-replace body (MTConnect streaming), fed with body chunks."""

    def __init__(self, content_type: str):
        m = re.search(r'boundary="?([^";]+)"?', content_type)
        if not m:
            raise ConnectorError("PROTOCOL_ERROR", "a multipart answer without a boundary")
        self.boundary = b"--" + m.group(1).encode()
        self.buf = bytearray()

    def feed(self, data: bytes) -> list[bytes]:
        self.buf += data
        out = []
        while True:
            i = self.buf.find(self.boundary)
            if i < 0:
                if len(self.buf) > MAX_BODY:
                    raise ConnectorError("PROTOCOL_ERROR", "a multipart part is too large")
                return out
            hdr_end = self.buf.find(b"\r\n\r\n", i)
            if hdr_end < 0:
                return out
            head = bytes(self.buf[i + len(self.boundary):hdr_end]).decode("latin-1")
            m = re.search(r"content-length:\s*(\d+)", head, re.I)
            start = hdr_end + 4
            if m:
                end = start + int(m.group(1))
                if len(self.buf) < end:
                    return out
            else:
                end = self.buf.find(self.boundary, start)
                if end < 0:
                    return out
            out.append(bytes(self.buf[start:end]).strip())
            del self.buf[:end]
