"""HTTP client for the REST connector: GET (and HEAD) only, on the standard library (urllib, ssl), run in a worker
thread. Authentication: Basic, Bearer token, API key (header or query) and OAuth 2.0 client credentials
(RFC 6749 section 4.4) — the token request is the one POST it ever makes, to the token URL only, and it carries
no plant data.
"""
from __future__ import annotations

import base64
import csv
import io
import json
import pathlib
import ssl
import time
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass, field

from opcare_connector_sdk import ConnectorError, ReadOnlyGuard

MAX_BODY = 16 * 1024 * 1024
USER_AGENT = "Opcare-DAQ-REST/1.0"


@dataclass
class Reply:
    status: int
    headers: dict = field(default_factory=dict)
    body: bytes = b""
    ms: float = 0.0


class NoRedirect(urllib.request.HTTPRedirectHandler):
    """Follows redirects only for GET and HEAD, and never to another host with our credentials."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        if req.get_method() not in ("GET", "HEAD"):
            return None
        old, new = urllib.parse.urlsplit(req.full_url), urllib.parse.urlsplit(newurl)
        r = super().redirect_request(req, fp, code, msg, headers, newurl)
        if r is not None and (old.scheme, old.hostname, old.port) != (new.scheme, new.hostname, new.port):
            for h in ("Authorization", "X-api-key"):
                r.headers.pop(h, None)
                r.unredirected_hdrs.pop(h, None)
        return r


class RestClient:
    def __init__(self, conn: dict, secret, secret_path, guard: ReadOnlyGuard):
        self.conn, self.secret, self.secret_path, self.guard = conn, secret, secret_path, guard
        self.base = conn["base_url"].rstrip("/")
        self.timeout = conn.get("timeout_ms", 10000) / 1000
        self.auth = conn.get("auth", "none")
        self._token: tuple[str, float] | None = None          # (access token, expiry monotonic)
        self.opener = urllib.request.build_opener(urllib.request.HTTPSHandler(context=self._ssl()), NoRedirect())

    # ---------------------------------------------------------------- TLS
    def _ssl(self) -> ssl.SSLContext:
        tls = self.conn.get("tls") or {}
        ctx = ssl.create_default_context()
        if tls.get("ca_cert_ref"):
            ctx.load_verify_locations(cadata=self.secret(tls["ca_cert_ref"]))
        if tls.get("client_cert_ref"):
            ctx.load_cert_chain(str(self.secret_path(tls["client_cert_ref"])),
                                str(self.secret_path(tls["client_key_ref"])) if tls.get("client_key_ref") else None)
        if tls.get("insecure_skip_verify"):
            ctx.check_hostname = False
            ctx.verify_mode = ssl.CERT_NONE
        return ctx

    # ---------------------------------------------------------------- requests
    def url(self, path: str, query: dict | None = None) -> str:
        u = self.base + (path or "")
        q = dict(query or {})
        if self.auth == "api_key" and self.conn.get("api_key_in") == "query":
            q[self.conn["api_key_name"]] = self.secret(self.conn["api_key_ref"])
        if q:
            u += ("&" if "?" in u else "?") + urllib.parse.urlencode(q)
        return u

    def _headers(self) -> dict:
        h = {"User-Agent": USER_AGENT, "Accept": "application/json, text/csv;q=0.9, */*;q=0.5"}
        h.update(self.conn.get("headers") or {})
        if self.auth == "basic":
            raw = f"{self.conn.get('username', '')}:{self.secret(self.conn['password_ref'])}".encode()
            h["Authorization"] = "Basic " + base64.b64encode(raw).decode()
        elif self.auth == "bearer":
            h["Authorization"] = "Bearer " + self.secret(self.conn["token_ref"])
        elif self.auth == "api_key" and self.conn.get("api_key_in", "header") == "header":
            h[self.conn["api_key_name"]] = self.secret(self.conn["api_key_ref"])
        elif self.auth == "oauth2":
            h["Authorization"] = "Bearer " + self._oauth_token()
        return h

    def _send(self, req: urllib.request.Request) -> Reply:
        t0 = time.monotonic()
        host = urllib.parse.urlsplit(req.full_url).netloc
        try:
            with self.opener.open(req, timeout=self.timeout) as r:
                body = r.read(MAX_BODY + 1)
                status, headers = r.status, {k.lower(): v for k, v in r.headers.items()}
        except urllib.error.HTTPError as e:
            body = e.read(64 * 1024) if e.fp else b""
            status, headers = e.code, {k.lower(): v for k, v in (e.headers or {}).items()}
        except urllib.error.URLError as e:
            raise self._net_error(e.reason, host) from None
        except (TimeoutError, OSError) as e:
            raise self._net_error(e, host) from None
        if len(body) > MAX_BODY:
            raise ConnectorError("PROTOCOL_ERROR", f"answer larger than {MAX_BODY // (1024 * 1024)} MB")
        return Reply(status, headers, body, round((time.monotonic() - t0) * 1000, 1))

    @staticmethod
    def _net_error(reason, host: str) -> ConnectorError:
        text = str(reason)
        if isinstance(reason, ssl.SSLError) or "CERTIFICATE" in text.upper() or "SSL" in text.upper():
            return ConnectorError("TLS_FAILED", f"{host}: {text[:200]}")
        if isinstance(reason, (TimeoutError,)) or "timed out" in text:
            return ConnectorError("CONN_TIMEOUT", f"{host}: no answer in time")
        if isinstance(reason, ConnectionRefusedError) or "refused" in text.lower():
            return ConnectorError("CONN_REFUSED", f"{host}: connection refused")
        return ConnectorError("CONN_CLOSED", f"{host}: {text[:200]}")

    def get(self, path: str, query: dict | None = None, method: str = "GET") -> Reply:
        self.guard.check(method)
        req = urllib.request.Request(self.url(path, query), headers=self._headers(), method=method)
        rep = self._send(req)
        if rep.status == 401 and self.auth == "oauth2" and self._token:
            self._token = None                                    # token revoked early: one fresh try
            req = urllib.request.Request(self.url(path, query), headers=self._headers(), method=method)
            rep = self._send(req)
        if rep.status in (401, 403):
            raise ConnectorError("AUTH_FAILED", f"HTTP {rep.status} from {self.base}: check the credentials")
        return rep

    # ---------------------------------------------------------------- OAuth 2.0 client credentials
    def _oauth_token(self) -> str:
        if self._token and time.monotonic() < self._token[1]:
            return self._token[0]
        self.guard.check("OAUTH_TOKEN")
        form = {"grant_type": "client_credentials"}
        if self.conn.get("scope"):
            form["scope"] = self.conn["scope"]
        cred = f"{urllib.parse.quote(self.conn.get('client_id', ''), safe='')}:" \
               f"{urllib.parse.quote(self.secret(self.conn['client_secret_ref']), safe='')}"
        req = urllib.request.Request(self.conn["token_url"], data=urllib.parse.urlencode(form).encode(), method="POST",
                                     headers={"User-Agent": USER_AGENT, "Accept": "application/json",
                                              "Content-Type": "application/x-www-form-urlencoded",
                                              "Authorization": "Basic " + base64.b64encode(cred.encode()).decode()})
        rep = self._send(req)
        if rep.status != 200:
            raise ConnectorError("AUTH_FAILED", f"token request answered HTTP {rep.status}")
        try:
            doc = json.loads(rep.body)
            token = doc["access_token"]
        except (ValueError, KeyError, TypeError):
            raise ConnectorError("AUTH_FAILED", "token answer has no access_token") from None
        life = float(doc.get("expires_in") or 3600)
        self._token = (token, time.monotonic() + max(10.0, life - 30))
        return token


def parse_body(rep: Reply, fmt: str, time_zone=None):
    """JSON document, or for CSV a list of rows (dicts by header)."""
    charset = "utf-8"
    ctype = rep.headers.get("content-type", "")
    if "charset=" in ctype:
        charset = ctype.split("charset=", 1)[1].split(";")[0].strip() or "utf-8"
    text = rep.body.decode(charset, errors="replace")
    if fmt == "csv":
        text = text.lstrip("﻿")
        sample = text[:4096]
        try:
            dialect = csv.Sniffer().sniff(sample, delimiters=",;\t|")
        except csv.Error:
            dialect = csv.excel
        return [dict(r) for r in csv.DictReader(io.StringIO(text), dialect=dialect)]
    try:
        return json.loads(text)
    except ValueError as exc:
        raise ConnectorError("PROTOCOL_ERROR", f"the answer is not JSON ({exc})") from None


def secret_path_of(base: pathlib.Path, ref: str) -> pathlib.Path:
    p = pathlib.Path(base) / ref
    if not p.is_file():
        raise ConnectorError("SECRET_MISSING", f"secret '{ref}' is missing or unreadable")
    return p
