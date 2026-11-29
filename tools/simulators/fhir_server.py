"""Simulated FHIR R4 server (standard library; cryptography only to check SMART client assertions) for tests and
the demo. It holds vital-sign Observations from two bedside monitors (Device/monitor-1, Device/monitor-2) for two
patients — heart rate, SpO2, respiration rate, temperature and a blood-pressure panel with systolic and diastolic
components (LOINC, with MDC codes too) — and adds a new set every `period_s` seconds.

    GET  /metadata                   CapabilityStatement
    GET  /Observation?...            search: code (token, system|code), category, device, subject, _lastUpdated
                                     (gt / ge / lt), _sort (-date, date, _lastUpdated), _count; paging by next links
    GET  /Observation/{id}           read
    POST /token                      OAuth 2.0 client credentials (secret) or SMART Backend Services (JWT assertion)

auth: "none", "bearer" (token "tok-fhir"), "oauth2" (client_id / client_secret) or "smart" (public_key_pem).
Every request is recorded in `requests` as (method, path); writes are answered 405.
"""
from __future__ import annotations

import base64
import json
import math
import secrets
import threading
import time
import urllib.parse
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

LOINC, MDC = "http://loinc.org", "urn:iso:std:iso:11073:10101"
VITALS = [("8867-4", "Heart rate", "147842", "/min", 74, 6), ("59408-5", "Oxygen saturation in Arterial blood by Pulse oximetry", "150456", "%", 97, 1.2),
          ("9279-1", "Respiratory rate", "151562", "/min", 16, 2), ("8310-5", "Body temperature", "150344", "Cel", 36.9, 0.25)]


def iso(t: float) -> str:
    return datetime.fromtimestamp(t, timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%f")[:-3] + "Z"


class FhirServer:
    def __init__(self, host: str = "127.0.0.1", port: int = 0, auth: str = "none", period_s: float = 5.0, client_id: str = "opcare-daq",
                 client_secret: str = "fhir-secret", public_key_pem: str | None = None, history_minutes: int = 30):
        self.host, self.port, self.auth, self.period_s = host, port, auth, period_s
        self.client_id, self.client_secret, self.public_key_pem = client_id, client_secret, public_key_pem
        self.tokens: dict[str, float] = {}
        self.requests: list[tuple[str, str]] = []
        self.store: list[dict] = []
        self.lock = threading.Lock()
        self.n = 0
        self.server = None
        self.sort_supported = True
        self.override: dict[tuple, float] = {}
        now = time.time()
        for k in range(history_minutes, 0, -5):                      # some history already on the server
            self.add_set(now - k * 60)
        self.add_set(now)
        self._stop = threading.Event()

    # ---------------------------------------------------------------- data
    def _obs(self, t: float, dev: int, pat: str, coding: list, value: dict, components=None, status="final") -> dict:
        self.n += 1
        o = {"resourceType": "Observation", "id": f"obs-{self.n}", "meta": {"lastUpdated": iso(t + 0.5)}, "status": status,
             "category": [{"coding": [{"system": "http://terminology.hl7.org/CodeSystem/observation-category", "code": "vital-signs"}]}],
             "code": {"coding": coding, "text": coding[0]["display"]}, "subject": {"reference": f"Patient/{pat}"},
             "device": {"reference": f"Device/monitor-{dev}", "display": f"ICU monitor {dev}"},
             "effectiveDateTime": iso(t), "issued": iso(t + 0.4)}
        o.update(value)
        if components:
            o["component"] = components
        return o

    def add_set(self, t: float | None = None) -> None:
        t = t or time.time()
        with self.lock:
            for dev, pat in ((1, "pat-1001"), (2, "pat-1002")):
                k = t / 60
                for code, name, mdc, unit, base, amp in VITALS:
                    v = self.override.get((dev, code), round(base + amp * math.sin(k / (3 + dev) + dev), 1))
                    self.store.append(self._obs(t, dev, pat, [{"system": LOINC, "code": code, "display": name},
                                                              {"system": MDC, "code": mdc, "display": name}],
                                                {"valueQuantity": {"value": v, "unit": unit, "system": "http://unitsofmeasure.org", "code": unit}}))
                sys_, dia = round(120 + 6 * math.sin(k / 7 + dev)), round(78 + 4 * math.sin(k / 7 + dev))
                self.store.append(self._obs(t, dev, pat, [{"system": LOINC, "code": "85354-9", "display": "Blood pressure panel"}], {}, [
                    {"code": {"coding": [{"system": LOINC, "code": "8480-6", "display": "Systolic blood pressure"}]},
                     "valueQuantity": {"value": sys_, "unit": "mm[Hg]"},
                     "interpretation": [{"coding": [{"code": "H" if sys_ > 125 else "N"}]}]},
                    {"code": {"coding": [{"system": LOINC, "code": "8462-4", "display": "Diastolic blood pressure"}]},
                     "valueQuantity": {"value": dia, "unit": "mm[Hg]"}}]))

    def tick_forever(self) -> None:
        while not self._stop.wait(self.period_s):
            self.add_set()

    # ---------------------------------------------------------------- search
    def search(self, q: dict) -> list[dict]:
        with self.lock:
            items = list(self.store)

        def token_match(concepts, value):
            for v in value.split(","):
                system, _, code = v.rpartition("|")
                for c in concepts:
                    for cd in c.get("coding", []):
                        if cd.get("code") == code and (not system or cd.get("system") == system):
                            return True
            return False
        if "code" in q:
            items = [o for o in items if token_match([o["code"]] + [c["code"] for c in o.get("component", [])], q["code"])]
        if "category" in q:
            items = [o for o in items if token_match(o["category"], q["category"])]
        if "device" in q:
            items = [o for o in items if o["device"]["reference"] in (q["device"], f"Device/{q['device']}")]
        if "subject" in q or "patient" in q:
            want = q.get("subject") or q.get("patient")
            items = [o for o in items if o["subject"]["reference"] in (want, f"Patient/{want}")]
        for v in q.get("_lastUpdated_all", []):
            op, val = (v[:2], v[2:]) if v[:2] in ("gt", "ge", "lt", "le", "eq") else ("eq", v)
            f = {"gt": lambda a: a > val, "ge": lambda a: a >= val, "lt": lambda a: a < val, "le": lambda a: a <= val, "eq": lambda a: a.startswith(val)}[op]
            items = [o for o in items if f(o["meta"]["lastUpdated"])]
        sort = q.get("_sort", "")
        if sort:
            key = "lastUpdated" if "_lastUpdated" in sort else "date"
            items.sort(key=lambda o: o["meta"]["lastUpdated"] if key == "lastUpdated" else o["effectiveDateTime"], reverse=sort.startswith("-"))
        return items

    # ---------------------------------------------------------------- HTTP
    def start(self) -> "FhirServer":
        srv = self

        class H(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def log_message(self, *a):
                pass

            def send(self, status, doc, ctype="application/fhir+json"):
                body = json.dumps(doc).encode()
                self.send_response(status)
                self.send_header("Content-Type", ctype)
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def outcome(self, status, text):
                self.send(status, {"resourceType": "OperationOutcome", "issue": [{"severity": "error", "code": "processing", "diagnostics": text}]})

            def authorized(self) -> bool:
                if srv.auth == "none":
                    return True
                h = self.headers.get("Authorization", "")
                if srv.auth == "bearer":
                    return h == "Bearer tok-fhir"
                tok = h[7:] if h.startswith("Bearer ") else ""
                with srv.lock:
                    return srv.tokens.get(tok, 0) > time.monotonic()

            def do_GET(self):
                u = urllib.parse.urlsplit(self.path)
                srv.requests.append(("GET", u.path))
                if u.path.rstrip("/") == "/metadata":
                    return self.send(200, {"resourceType": "CapabilityStatement", "status": "active", "kind": "instance", "fhirVersion": "4.0.1",
                                           "software": {"name": "Opcare FHIR simulator", "version": "1.0"}, "format": ["json"]})
                if not self.authorized():
                    return self.outcome(401, "unauthorized")
                if u.path.startswith("/Observation/"):
                    oid = u.path.split("/")[2]
                    o = next((x for x in srv.store if x["id"] == oid), None)
                    return self.send(200, o) if o else self.outcome(404, "not found")
                if u.path.rstrip("/") == "/Observation":
                    pairs = urllib.parse.parse_qsl(u.query)
                    q = dict(pairs)
                    q["_lastUpdated_all"] = [v for k, v in pairs if k == "_lastUpdated"]
                    if "_sort" in q and not srv.sort_supported:
                        return self.outcome(400, "_sort is not supported")
                    unknown = [k for k in q if k not in ("code", "category", "device", "subject", "patient", "_lastUpdated", "_lastUpdated_all",
                                                         "_sort", "_count", "_offset")]
                    if unknown:
                        return self.outcome(400, f"unknown search parameter {unknown[0]}")
                    items = srv.search(q)
                    count, offset = min(int(q.get("_count", 50)), 200), int(q.get("_offset", 0))
                    page = items[offset:offset + count]
                    base = f"http://{self.headers.get('Host')}/Observation"
                    links = [{"relation": "self", "url": f"{base}?{u.query}"}]
                    if offset + count < len(items):
                        nq = [(k, v) for k, v in pairs if k != "_offset"] + [("_offset", str(offset + count))]
                        links.append({"relation": "next", "url": f"{base}?{urllib.parse.urlencode(nq)}"})
                    return self.send(200, {"resourceType": "Bundle", "type": "searchset", "total": len(items), "link": links,
                                           "entry": [{"fullUrl": f"{base}/{o['id']}", "resource": o, "search": {"mode": "match"}} for o in page]})
                if u.path.startswith("/Patient"):
                    return self.send(200, {"resourceType": "Patient", "id": "pat-1001", "name": [{"family": "Doe", "given": ["Jane"]}]})
                return self.outcome(404, "unknown resource")

            def do_POST(self):
                u = urllib.parse.urlsplit(self.path)
                srv.requests.append(("POST", u.path))
                n = int(self.headers.get("Content-Length") or 0)
                form = dict(urllib.parse.parse_qsl(self.rfile.read(n).decode()))
                if u.path != "/token":
                    return self.outcome(405, "this server is read-only for the connector")
                ok = False
                if form.get("client_assertion") and srv.public_key_pem:
                    ok = srv.check_assertion(form["client_assertion"], f"http://{self.headers.get('Host')}/token")
                elif self.headers.get("Authorization", "").startswith("Basic "):
                    cid, _, sec = base64.b64decode(self.headers["Authorization"][6:]).decode().partition(":")
                    ok = (urllib.parse.unquote(cid), urllib.parse.unquote(sec)) == (srv.client_id, srv.client_secret)
                if form.get("grant_type") != "client_credentials" or not ok:
                    return self.send(401, {"error": "invalid_client"}, "application/json")
                tok = secrets.token_urlsafe(16)
                with srv.lock:
                    srv.tokens[tok] = time.monotonic() + 300
                return self.send(200, {"access_token": tok, "token_type": "bearer", "expires_in": 300, "scope": form.get("scope", "")},
                                 "application/json")

            def _refuse(self):
                srv.requests.append((self.command, urllib.parse.urlsplit(self.path).path))
                self.outcome(405, "read-only")
            do_PUT = do_PATCH = do_DELETE = _refuse

        self.server = ThreadingHTTPServer((self.host, self.port), H)
        self.server.daemon_threads = True
        self.port = self.server.server_address[1]
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        if self.period_s:
            threading.Thread(target=self.tick_forever, daemon=True).start()
        return self

    def check_assertion(self, jwt: str, aud: str) -> bool:
        from cryptography.exceptions import InvalidSignature
        from cryptography.hazmat.primitives import hashes, serialization
        from cryptography.hazmat.primitives.asymmetric import ec, padding
        from cryptography.hazmat.primitives.asymmetric.utils import encode_dss_signature
        try:
            h64, c64, s64 = jwt.split(".")
            pad = lambda x: x + "=" * (-len(x) % 4)  # noqa: E731
            header = json.loads(base64.urlsafe_b64decode(pad(h64)))
            claims = json.loads(base64.urlsafe_b64decode(pad(c64)))
            sig = base64.urlsafe_b64decode(pad(s64))
            key = serialization.load_pem_public_key(self.public_key_pem.encode())
            data = f"{h64}.{c64}".encode()
            if header["alg"] == "RS384":
                key.verify(sig, data, padding.PKCS1v15(), hashes.SHA384())
            elif header["alg"] == "ES384":
                key.verify(encode_dss_signature(int.from_bytes(sig[:48], "big"), int.from_bytes(sig[48:], "big")), data, ec.ECDSA(hashes.SHA384()))
            else:
                return False
        except (ValueError, KeyError, InvalidSignature):
            return False
        return claims.get("iss") == claims.get("sub") == self.client_id and claims.get("aud") == aud and claims.get("exp", 0) > time.time()

    def stop(self) -> None:
        self._stop.set()
        if self.server:
            self.server.shutdown()
            self.server.server_close()
            self.server = None

    @property
    def base_url(self) -> str:
        return f"http://{self.host}:{self.port}"


if __name__ == "__main__":
    s = FhirServer(host="0.0.0.0", port=8090, period_s=10).start()
    print(f"FHIR simulator on {s.base_url}/metadata")
    threading.Event().wait()
