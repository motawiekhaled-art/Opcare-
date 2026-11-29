"""Simulated plant REST API for tests and the demo (standard library only).

    GET  /api/v1/plant          JSON: site, tanks[] (id, level_m, temp_c, updated), pumps{} (running, speed_rpm),
                                meter{} (energy_kwh, power_kw, ts as Unix milliseconds)
    GET  /api/v1/tags.csv       CSV: tag;value;quality;ts  (semicolon, decimal comma)
    GET  /api/v1/alarms         JSON list of alarm records
    GET  /api/v1/broken         HTTP 500          GET /api/v1/slow   answers after 3 s
    POST /oauth/token           OAuth 2.0 client credentials (form, Basic client authentication)

Authentication (`auth`): none, basic, bearer, api_key (header X-API-Key or query api_key) or oauth2 (Bearer
tokens issued by /oauth/token, lifetime `token_life_s`). Every request is recorded in `requests` as (method, path);
anything other than GET / HEAD on the API, or POST on the token URL, is answered 405.

    api = RestApi(auth="oauth2", client_id="daq", client_secret="s3cret")
    api.start()                     # api.port; api.state["tanks"][0]["level_m"] = 3.5
"""
from __future__ import annotations

import base64
import json
import secrets
import threading
import time
import urllib.parse
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer


def _now_iso() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%f")[:-3] + "Z"


class RestApi:
    def __init__(self, host: str = "127.0.0.1", port: int = 0, auth: str = "none", username: str = "daq",
                 password: str = "secret", token: str = "tok-123", api_key: str = "key-123", client_id: str = "daq",
                 client_secret: str = "s3cret", token_life_s: int = 3600):
        self.host, self.port, self.auth = host, port, auth
        self.username, self.password, self.token, self.api_key = username, password, token, api_key
        self.client_id, self.client_secret, self.token_life_s = client_id, client_secret, token_life_s
        self.tokens: dict[str, float] = {}
        self.requests: list[tuple[str, str]] = []
        self.token_requests = 0
        self.lock = threading.Lock()
        now = _now_iso()
        self.state = {
            "site": "Cairo plant",
            "tanks": [{"id": "T1", "level_m": 3.25, "temp_c": 21.5, "updated": now},
                      {"id": "T2", "level_m": 1.75, "temp_c": 22.0, "updated": now}],
            "pumps": {"P101": {"running": True, "speed_rpm": 1480}, "P102": {"running": False, "speed_rpm": 0}},
            "meter": {"energy_kwh": 125034.5, "power_kw": 42.25, "ts": int(time.time() * 1000)},
            "note": None,
        }
        self.tags = [("FIC101.PV", "42,5", "good", now), ("TIC102.PV", "81,25", "good", now), ("PIC103.PV", "6,1", "bad", now)]
        self.alarms = [{"id": 1, "ts": now, "tag": "TIC102", "text": "High temperature", "priority": 2}]
        self.server: ThreadingHTTPServer | None = None

    # ---------------------------------------------------------------- server
    def start(self) -> "RestApi":
        api = self

        class Handler(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def log_message(self, *a):
                pass

            def _send(self, status: int, body: bytes = b"", ctype: str = "application/json", extra: dict | None = None):
                self.send_response(status)
                self.send_header("Content-Type", ctype)
                self.send_header("Content-Length", str(len(body)))
                self.send_header("Server", "PlantAPI-Sim/1.0")
                for k, v in (extra or {}).items():
                    self.send_header(k, v)
                self.end_headers()
                if self.command != "HEAD":
                    self.wfile.write(body)

            def _json(self, status: int, doc):
                self._send(status, json.dumps(doc).encode())

            def _authorized(self, query: dict) -> bool:
                h = self.headers.get("Authorization", "")
                if api.auth == "none":
                    return True
                if api.auth == "basic":
                    want = base64.b64encode(f"{api.username}:{api.password}".encode()).decode()
                    return h == f"Basic {want}"
                if api.auth == "bearer":
                    return h == f"Bearer {api.token}"
                if api.auth == "api_key":
                    return self.headers.get("X-API-Key") == api.api_key or query.get("api_key") == api.api_key
                if api.auth == "oauth2":
                    tok = h[7:] if h.startswith("Bearer ") else ""
                    with api.lock:
                        return api.tokens.get(tok, 0) > time.monotonic()
                return False

            def do_HEAD(self):
                self.do_GET()

            def do_GET(self):
                u = urllib.parse.urlsplit(self.path)
                query = dict(urllib.parse.parse_qsl(u.query))
                with api.lock:
                    api.requests.append((self.command, u.path))
                if not self._authorized(query):
                    return self._send(401, b'{"error":"unauthorized"}', extra={"WWW-Authenticate": 'Bearer realm="plant"'})
                with api.lock:
                    st = json.loads(json.dumps(api.state))
                    tags, alarms = list(api.tags), list(api.alarms)
                if u.path == "/api/v1/plant":
                    return self._json(200, st)
                if u.path == "/api/v1/tags.csv":
                    body = "﻿tag;value;quality;ts\r\n" + "".join(f"{a};{b};{c};{d}\r\n" for a, b, c, d in tags)
                    return self._send(200, body.encode("utf-8"), "text/csv; charset=utf-8")
                if u.path == "/api/v1/alarms":
                    limit = int(query.get("limit", "100"))
                    return self._json(200, alarms[-limit:])
                if u.path == "/api/v1/broken":
                    return self._json(500, {"error": "database unavailable"})
                if u.path == "/api/v1/slow":
                    time.sleep(3)
                    return self._json(200, {"ok": True})
                if u.path in ("", "/"):
                    return self._json(200, {"name": "Plant API", "version": "1.0"})
                return self._json(404, {"error": "not found"})

            def do_POST(self):
                u = urllib.parse.urlsplit(self.path)
                n = int(self.headers.get("Content-Length") or 0)
                body = self.rfile.read(n).decode()
                with api.lock:
                    api.requests.append(("POST", u.path))
                if u.path != "/oauth/token":
                    return self._json(405, {"error": "read-only API"})
                form = dict(urllib.parse.parse_qsl(body))
                cid, csec = form.get("client_id"), form.get("client_secret")
                h = self.headers.get("Authorization", "")
                if h.startswith("Basic "):
                    cid, _, csec = base64.b64decode(h[6:]).decode().partition(":")
                    cid, csec = urllib.parse.unquote(cid), urllib.parse.unquote(csec)
                if form.get("grant_type") != "client_credentials" or (cid, csec) != (api.client_id, api.client_secret):
                    return self._json(401, {"error": "invalid_client"})
                tok = secrets.token_urlsafe(16)
                with api.lock:
                    api.tokens[tok] = time.monotonic() + api.token_life_s
                    api.token_requests += 1
                return self._json(200, {"access_token": tok, "token_type": "Bearer", "expires_in": api.token_life_s})

            def _refuse(self):
                with api.lock:
                    api.requests.append((self.command, urllib.parse.urlsplit(self.path).path))
                self._json(405, {"error": "read-only API"})

            do_PUT = do_PATCH = do_DELETE = _refuse

        self.server = ThreadingHTTPServer((self.host, self.port), Handler)
        self.server.daemon_threads = True
        self.port = self.server.server_address[1]
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        return self

    def stop(self) -> None:
        if self.server:
            self.server.shutdown()
            self.server.server_close()
            self.server = None

    def revoke_tokens(self) -> None:
        with self.lock:
            self.tokens.clear()

    def set(self, fn) -> None:
        with self.lock:
            fn(self.state)


if __name__ == "__main__":
    import argparse
    ap = argparse.ArgumentParser(description="Simulated plant REST API")
    ap.add_argument("--port", type=int, default=8088)
    ap.add_argument("--auth", default="none", choices=["none", "basic", "bearer", "api_key", "oauth2"])
    a = ap.parse_args()
    api = RestApi(port=a.port, auth=a.auth, host="0.0.0.0").start()
    print(f"plant REST API on http://0.0.0.0:{api.port}/api/v1/plant (auth {a.auth})")
    try:
        while True:
            time.sleep(1)
            api.set(lambda s: s["meter"].update(energy_kwh=round(s["meter"]["energy_kwh"] + 0.01, 2),
                                                ts=int(time.time() * 1000)))
    except KeyboardInterrupt:
        api.stop()
