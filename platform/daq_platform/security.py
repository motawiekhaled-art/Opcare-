"""HTTP hardening of the platform (roadmap step 5.3, docs/security/hardening.md).

- SecurityMiddleware (pure ASGI, wraps the whole app):
    * security headers on every response: Content-Security-Policy, X-Content-Type-Options, X-Frame-Options,
      Referrer-Policy, Permissions-Policy, Cross-Origin-Opener-Policy / Resource-Policy, and on HTTPS
      Strict-Transport-Security; API answers are never cached (Cache-Control: no-store).
    * request bodies above OPCARE_MAX_BODY_MB (default 32 MB) are refused with 413 before the app reads them, whether
      Content-Length says so or a chunked body grows past it.
- LoginThrottle: more than OPCARE_LOGIN_IP_FAILURES (default 20) wrong sign-ins from one client address within
  5 minutes block that address for 5 minutes (password spraying across user names; the per-user lock is in
  accounts.py).
- StreamTickets: the browser's EventSource cannot send an Authorization header, so the screen asks for a ticket
  (POST /api/live/ticket, 30 s, one use) and opens /api/live?ticket=... The session token never appears in a URL.
"""
from __future__ import annotations

import json
import os
import secrets
import time

CSP = ("default-src 'self'; script-src 'self'; style-src 'self' 'unsafe-inline'; img-src 'self' data: blob:; "
       "media-src 'self' blob:; font-src 'self' data:; connect-src 'self'; worker-src 'self'; manifest-src 'self'; "
       "object-src 'none'; base-uri 'self'; form-action 'self'; frame-ancestors 'none'")
HEADERS = [
    (b"content-security-policy", CSP.encode()),
    (b"x-content-type-options", b"nosniff"),
    (b"x-frame-options", b"DENY"),
    (b"referrer-policy", b"no-referrer"),
    (b"permissions-policy", b"camera=(self), microphone=(), geolocation=(self), payment=(), usb=(), serial=()"),
    (b"cross-origin-opener-policy", b"same-origin"),
    (b"cross-origin-resource-policy", b"same-origin"),
]
HSTS = (b"strict-transport-security", b"max-age=31536000")
MANAGED = {k for k, _ in HEADERS} | {HSTS[0], b"server"}


def max_body_bytes() -> int:
    try:
        return int(float(os.environ.get("OPCARE_MAX_BODY_MB", "32")) * 1024 * 1024)
    except ValueError:
        return 32 * 1024 * 1024


class RateLimiter:
    """Requests per client to the API (IEC 62443-3-3 SR 7.1 RE 1): a token bucket per client, the client being the
    session or access token when the request has one, else the network address. OPCARE_RATE_PER_MIN (default 3000,
    0: off) refills each bucket per minute; OPCARE_RATE_BURST (default 600) is its size. Over the limit: 429 with
    Retry-After. The live stream (one long request) and health are not counted."""
    EXEMPT = ("/api/live", "/api/health")

    def __init__(self, per_min: float | None = None, burst: float | None = None):
        self.per_min = float(os.environ.get("OPCARE_RATE_PER_MIN", "3000")) if per_min is None else per_min
        self.burst = float(os.environ.get("OPCARE_RATE_BURST", "600")) if burst is None else burst
        self._b: dict[str, list[float]] = {}
        self.refused = 0

    @staticmethod
    def key(scope) -> str:
        auth = dict(scope.get("headers", [])).get(b"authorization", b"")
        if auth[:7].lower() == b"bearer " and len(auth) > 12:
            import hashlib
            return "t:" + hashlib.sha256(auth[7:]).hexdigest()[:24]
        client = scope.get("client") or ("?", 0)
        return "a:" + str(client[0])

    def allow(self, scope) -> float:
        """0 when the request may go on, else the seconds to wait."""
        if self.per_min <= 0 or not scope.get("path", "").startswith("/api/") or scope.get("path", "").startswith(self.EXEMPT):
            return 0.0
        now = time.monotonic()
        k = self.key(scope)
        tokens, last = self._b.get(k, (self.burst, now))
        tokens = min(self.burst, tokens + (now - last) * self.per_min / 60)
        if tokens < 1:
            self._b[k] = [tokens, now]
            self.refused += 1
            return (1 - tokens) * 60 / self.per_min
        self._b[k] = [tokens - 1, now]
        if len(self._b) > 20000:                       # bounded memory: forget the idlest clients
            for old in sorted(self._b, key=lambda x: self._b[x][1])[:10000]:
                self._b.pop(old, None)
        return 0.0


# The residents' store apps (Capacitor) load the app from the phone (capacitor://localhost on iOS, https://localhost on
# Android) and call the compound's server: only the residents' routes and the health check answer them. Sign-in is by
# a bearer token the app keeps, never a cookie, so this opens nothing a web page could use.
NATIVE_APP_ORIGINS = {b"capacitor://localhost", b"https://localhost", b"http://localhost"}


def native_cors_path(path: str) -> bool:
    return path.startswith("/api/resident/") or path == "/api/health"


class SecurityMiddleware:
    def __init__(self, app, max_body: int | None = None, rate: "RateLimiter | None" = None):
        self.app = app
        self.max_body = max_body if max_body is not None else max_body_bytes()
        self.rate = rate if rate is not None else RateLimiter()

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            return await self.app(scope, receive, send)
        https = scope.get("scheme") == "https"
        api = scope.get("path", "").startswith("/api/")
        origin = dict(scope.get("headers", [])).get(b"origin")
        cors = origin in NATIVE_APP_ORIGINS and native_cors_path(scope.get("path", ""))

        async def send_wrapped(message):
            if message["type"] == "http.response.start":
                headers = [(k, v) for k, v in message.get("headers", []) if k.lower() not in MANAGED]
                headers += HEADERS + ([HSTS] if https else [])
                if cors:
                    headers = [(k, b"cross-origin" if k == b"cross-origin-resource-policy" else v) for k, v in headers]
                    headers += [(b"access-control-allow-origin", origin), (b"vary", b"origin")]
                if api and not any(k.lower() == b"cache-control" for k, _ in headers):
                    headers.append((b"cache-control", b"no-store"))
                message = {**message, "headers": headers}
            await send(message)

        if cors and scope.get("method") == "OPTIONS":                 # the app's preflight
            await send_wrapped({"type": "http.response.start", "status": 204,
                                "headers": [(b"access-control-allow-methods", b"GET, POST, DELETE"),
                                            (b"access-control-allow-headers", b"authorization, content-type"), (b"access-control-max-age", b"600")]})
            await send_wrapped({"type": "http.response.body", "body": b""})
            return
        wait = self.rate.allow(scope)
        if wait:
            body = json.dumps({"error": {"code": "RATE_LIMITED", "message": "too many requests from this client; slow down"}}).encode()
            await send_wrapped({"type": "http.response.start", "status": 429,
                                "headers": [(b"content-type", b"application/json"), (b"content-length", str(len(body)).encode()),
                                            (b"retry-after", str(max(1, int(wait + 0.999))).encode())]})
            await send_wrapped({"type": "http.response.body", "body": body})
            return
        length = dict(scope.get("headers", [])).get(b"content-length")
        if length is not None:
            try:
                too_big = int(length) > self.max_body
            except ValueError:
                too_big = True
            if too_big:
                return await self._refuse(send_wrapped)
        seen, started = 0, False

        async def receive_limited():
            nonlocal seen
            message = await receive()
            if message["type"] == "http.request":
                seen += len(message.get("body", b""))
                if seen > self.max_body:
                    raise BodyTooLarge()
            return message

        async def send_tracking(message):
            nonlocal started
            if message["type"] == "http.response.start":
                started = True
            await send_wrapped(message)

        try:
            await self.app(scope, receive_limited, send_tracking)
        except BodyTooLarge:
            if not started:
                await self._refuse(send_wrapped)

    async def _refuse(self, send):
        body = json.dumps({"error": {"code": "TOO_LARGE",
                                     "message": f"request body over {self.max_body // (1024 * 1024)} MB"}}).encode()
        await send({"type": "http.response.start", "status": 413,
                    "headers": [(b"content-type", b"application/json"), (b"content-length", str(len(body)).encode()),
                                (b"connection", b"close")]})
        await send({"type": "http.response.body", "body": body})


class BodyTooLarge(Exception):
    pass


class LoginThrottle:
    WINDOW_S = 300

    def __init__(self, limit: int | None = None):
        self.limit = limit if limit is not None else int(os.environ.get("OPCARE_LOGIN_IP_FAILURES", "20"))
        self._fails: dict[str, list[float]] = {}

    def blocked(self, ip: str) -> bool:
        now = time.monotonic()
        recent = [t for t in self._fails.get(ip, []) if now - t < self.WINDOW_S]
        if recent:
            self._fails[ip] = recent
        else:
            self._fails.pop(ip, None)
        return len(recent) >= self.limit

    def failed(self, ip: str) -> None:
        self._fails.setdefault(ip, []).append(time.monotonic())
        if len(self._fails) > 10000:            # bounded memory under a distributed attack: forget the oldest addresses
            for k in sorted(self._fails, key=lambda k: self._fails[k][-1])[:5000]:
                self._fails.pop(k, None)


class StreamTickets:
    TTL_S = 30

    def __init__(self):
        self._t: dict[str, tuple[float, str]] = {}

    def issue(self, token: str) -> str:
        now = time.monotonic()
        self._t = {k: v for k, v in self._t.items() if v[0] > now}
        ticket = secrets.token_urlsafe(24)
        self._t[ticket] = (now + self.TTL_S, token)
        return ticket

    def redeem(self, ticket: str) -> str | None:
        """The session token behind a ticket, once; None if unknown, used or expired."""
        found = self._t.pop(ticket, None)
        return found[1] if found and found[0] > time.monotonic() else None


def web_url(url: str) -> str:
    """The URL, if it is http or https (outgoing requests never open file:, ftp: or other schemes)."""
    if not str(url).lower().startswith(("https://", "http://")):
        raise ValueError(f"only http and https addresses are allowed, not {str(url)[:40]!r}")
    return url
