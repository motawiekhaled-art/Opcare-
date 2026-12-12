"""A small HTTP server for feed simulators (DATEX II traffic centre, GTFS-Realtime / SIRI transit operator): routes
answer GET with generated documents, gzip when asked (or for *.gz paths), ETag / Last-Modified with 304 answers,
optional Basic / bearer / API-key authorisation, and a log of every request so tests can prove the clients only
read. Anything but GET and HEAD is refused with 405 and recorded in `writes`.
"""
from __future__ import annotations

import asyncio
import base64
import email.utils
import gzip
import hashlib
import time
from typing import Callable


class HttpFeeds:
    def __init__(self, routes: dict[str, Callable[[dict], tuple[str, bytes]]] | None = None, *, basic: tuple[str, str] | None = None,
                 bearer: str | None = None, api_key: tuple[str, str] | None = None, query_key: tuple[str, str] | None = None):
        self.routes = dict(routes or {})
        self.post_routes: dict[str, Callable[[bytes], tuple[str, bytes]]] = {}   # read requests that need a body (SIRI ServiceRequest)
        self.basic, self.bearer, self.api_key, self.query_key = basic, bearer, api_key, query_key
        self.requests: list[tuple[str, str, dict]] = []
        self.writes: list[str] = []
        self.not_modified = 0
        self.down = False
        self.server = None
        self.port = 0
        self.url = ""
        self.headers: dict = {}

    def _authorised(self, h: dict, query: dict) -> bool:
        if self.basic and h.get("authorization") != "Basic " + base64.b64encode(f"{self.basic[0]}:{self.basic[1]}".encode()).decode():
            return False
        if self.bearer and h.get("authorization") != f"Bearer {self.bearer}":
            return False
        if self.api_key and h.get(self.api_key[0].lower()) != self.api_key[1]:
            return False
        if self.query_key and query.get(self.query_key[0]) != self.query_key[1]:
            return False
        return True

    async def _conn(self, r: asyncio.StreamReader, w: asyncio.StreamWriter) -> None:
        try:
            line = (await r.readline()).decode("latin-1")
            h = {}
            while True:
                x = await r.readline()
                if x in (b"\r\n", b"\n", b""):
                    break
                k, _, v = x.decode("latin-1").partition(":")
                h[k.strip().lower()] = v.strip()
            body = await r.readexactly(int(h["content-length"])) if "content-length" in h else b""
            method, target, _ = (line.split(" ", 2) + ["", ""])[:3]
            path, _, qs = target.partition("?")
            query = dict(p.partition("=")[::2] for p in qs.split("&") if p)
            self.requests.append((method, target, h))
            self.headers = h                                    # the current request's headers, for routes that negotiate
            if self.down:
                w.close()
                return
            if method == "POST" and path in self.post_routes:
                if not self._authorised(h, query):
                    return self._send(w, 401, "Unauthorized", b"")
                ctype, out = self.post_routes[path](body)
                return self._send(w, 200, "OK", out, {"Content-Type": ctype})
            if method not in ("GET", "HEAD"):
                self.writes.append(f"{method} {target}")
                return self._send(w, 405, "Method Not Allowed", b"read-only simulator", {"Allow": "GET, HEAD"})
            if not self._authorised(h, query):
                return self._send(w, 401, "Unauthorized", b"", {"WWW-Authenticate": 'Basic realm="feeds"'})
            route = self.routes.get(path)
            if route is None:
                return self._send(w, 404, "Not Found", b"no such feed")
            ctype, body = route(query)
            etag = '"' + hashlib.sha1(body).hexdigest()[:16] + '"'
            hdr = {"Content-Type": ctype, "ETag": etag, "Last-Modified": email.utils.formatdate(time.time(), usegmt=True)}
            if h.get("if-none-match") == etag:
                self.not_modified += 1
                return self._send(w, 304, "Not Modified", b"", {"ETag": etag})
            if path.endswith(".gz"):
                body = gzip.compress(body)
            elif "gzip" in h.get("accept-encoding", ""):
                body, hdr["Content-Encoding"] = gzip.compress(body), "gzip"
            self._send(w, 200, "OK", b"" if method == "HEAD" else body, hdr)
        except (ConnectionError, asyncio.IncompleteReadError):
            pass
        finally:
            try:
                await w.drain()
            except ConnectionError:
                pass
            w.close()

    @staticmethod
    def _send(w, status: int, reason: str, body: bytes, headers: dict | None = None) -> None:
        head = f"HTTP/1.1 {status} {reason}\r\nContent-Length: {len(body)}\r\nConnection: close\r\n" + \
               "".join(f"{k}: {v}\r\n" for k, v in (headers or {}).items()) + "\r\n"
        w.write(head.encode("latin-1") + body)

    async def start(self, host: str = "127.0.0.1", port: int = 0) -> "HttpFeeds":
        self.server = await asyncio.start_server(self._conn, host, port)
        self.port = self.server.sockets[0].getsockname()[1]
        self.url = f"http://{host}:{self.port}"
        return self

    def stop(self) -> None:
        if self.server:
            self.server.close()
