"""FHIR R4 REST client (Opcare code on the standard library; JWT signing uses cryptography): searches and reads
only — GET, plus the token request of OAuth 2.0 client credentials or SMART Backend Services (a client assertion
signed with the client's RS384 / ES384 key, SMART App Launch 2.x "Backend Services"). Paging follows the
Bundle's next links only on the server's own origin, so credentials never go to another host.
"""
from __future__ import annotations

import base64
import json
import ssl
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid

from opcare_connector_sdk import ConnectorError, ReadOnlyGuard

MAX_BODY = 32 * 1024 * 1024
UA = "Opcare-DAQ-FHIR/1.0"


def b64url(b: bytes) -> str:
    return base64.urlsafe_b64encode(b).rstrip(b"=").decode()


def sign_jwt(claims: dict, key_pem: str, kid: str | None) -> str:
    """RS384 for an RSA key, ES384 for an EC P-384 key (the algorithms SMART Backend Services requires)."""
    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.asymmetric import ec, padding, rsa
    from cryptography.hazmat.primitives.asymmetric.utils import decode_dss_signature
    key = serialization.load_pem_private_key(key_pem.encode(), password=None)
    if isinstance(key, rsa.RSAPrivateKey):
        alg = "RS384"
    elif isinstance(key, ec.EllipticCurvePrivateKey):
        alg = "ES384"
    else:
        raise ConnectorError("CFG_INVALID", "the SMART private key must be RSA or EC P-384")
    header = {"alg": alg, "typ": "JWT", **({"kid": kid} if kid else {})}
    signing_input = f"{b64url(json.dumps(header, separators=(',', ':')).encode())}.{b64url(json.dumps(claims, separators=(',', ':')).encode())}"
    if alg == "RS384":
        sig = key.sign(signing_input.encode(), padding.PKCS1v15(), hashes.SHA384())
    else:
        r, s = decode_dss_signature(key.sign(signing_input.encode(), ec.ECDSA(hashes.SHA384())))
        sig = r.to_bytes(48, "big") + s.to_bytes(48, "big")
    return f"{signing_input}.{b64url(sig)}"


class FhirClient:
    def __init__(self, conn: dict, secret, secret_path, guard: ReadOnlyGuard):
        self.conn, self.secret, self.guard = conn, secret, guard
        self.base = conn["base_url"].rstrip("/")
        self.origin = urllib.parse.urlsplit(self.base)
        self.timeout = conn.get("timeout_ms", 15000) / 1000
        self.auth = conn.get("auth", "none")
        self._token: tuple[str, float] | None = None
        tls = conn.get("tls") or {}
        ctx = ssl.create_default_context()
        if tls.get("ca_cert_ref"):
            ctx.load_verify_locations(cadata=secret(tls["ca_cert_ref"]))
        if tls.get("client_cert_ref"):
            ctx.load_cert_chain(str(secret_path(tls["client_cert_ref"])),
                                str(secret_path(tls["client_key_ref"])) if tls.get("client_key_ref") else None)
        if tls.get("insecure_skip_verify"):
            ctx.check_hostname, ctx.verify_mode = False, ssl.CERT_NONE

        class NoRedirect(urllib.request.HTTPRedirectHandler):
            def redirect_request(self, *a, **k):
                return None                                  # FHIR servers do not redirect searches; never follow
        self.opener = urllib.request.build_opener(urllib.request.HTTPSHandler(context=ctx), NoRedirect)
        self.last_ms = 0.0

    # ---------------------------------------------------------------- requests
    def _headers(self) -> dict:
        h = {"Accept": "application/fhir+json", "User-Agent": UA}
        if self.auth == "basic":
            raw = f"{self.conn.get('username', '')}:{self.secret(self.conn['password_ref'])}".encode()
            h["Authorization"] = "Basic " + base64.b64encode(raw).decode()
        elif self.auth == "bearer":
            h["Authorization"] = "Bearer " + self.secret(self.conn["token_ref"])
        elif self.auth in ("oauth2", "smart_backend"):
            h["Authorization"] = "Bearer " + self._access_token()
        return h

    def same_origin(self, url: str) -> bool:
        u = urllib.parse.urlsplit(url)
        return (u.scheme, u.hostname, u.port) == (self.origin.scheme, self.origin.hostname, self.origin.port)

    def get(self, url: str) -> dict:
        """GET a FHIR URL (absolute, on the server's origin, or relative to base_url) -> parsed JSON resource."""
        if not url.startswith("http"):
            url = f"{self.base}/{url.lstrip('/')}"
        if not self.same_origin(url):
            raise ConnectorError("PROTOCOL_ERROR", f"the server pointed to another host ({urllib.parse.urlsplit(url).netloc}): not followed")
        self.guard.check("GET")
        for attempt in (1, 2):
            status, body = self._send(urllib.request.Request(url, headers=self._headers(), method="GET"))
            if status == 401 and attempt == 1 and self._token:
                self._token = None                           # token revoked early: one fresh try
                continue
            break
        if status in (401, 403):
            raise ConnectorError("AUTH_FAILED", f"HTTP {status} from the FHIR server: check the credentials and scopes")
        try:
            doc = json.loads(body) if body else {}
        except ValueError:
            raise ConnectorError("PROTOCOL_ERROR", f"HTTP {status}: the answer is not FHIR JSON") from None
        if status >= 400:
            issue = "; ".join(i.get("diagnostics") or i.get("details", {}).get("text", "") or i.get("code", "")
                              for i in doc.get("issue", [])) if doc.get("resourceType") == "OperationOutcome" else ""
            raise ConnectorError("ADDR_INVALID" if status < 500 else "PROTOCOL_ERROR",
                                 f"HTTP {status}{': ' + issue[:300] if issue else ''}")
        return doc

    def _send(self, req) -> tuple[int, bytes]:
        host = urllib.parse.urlsplit(req.full_url).netloc
        t0 = time.monotonic()
        try:
            with self.opener.open(req, timeout=self.timeout) as r:
                body, status = r.read(MAX_BODY + 1), r.status
        except urllib.error.HTTPError as e:
            body, status = (e.read(1024 * 1024) if e.fp else b""), e.code
        except urllib.error.URLError as e:
            t = str(e.reason)
            if isinstance(e.reason, ssl.SSLError) or "CERTIFICATE" in t.upper():
                raise ConnectorError("TLS_FAILED", f"{host}: {t[:200]}") from None
            if "timed out" in t:
                raise ConnectorError("CONN_TIMEOUT", f"{host}: no answer in time") from None
            if "refused" in t.lower():
                raise ConnectorError("CONN_REFUSED", f"{host}: connection refused") from None
            raise ConnectorError("CONN_CLOSED", f"{host}: {t[:200]}") from None
        except (TimeoutError, OSError) as e:
            raise ConnectorError("CONN_TIMEOUT" if isinstance(e, TimeoutError) else "CONN_CLOSED", f"{host}: {e}") from None
        self.last_ms = round((time.monotonic() - t0) * 1000, 1)
        if len(body) > MAX_BODY:
            raise ConnectorError("PROTOCOL_ERROR", "answer larger than 32 MB")
        return status, body

    # ---------------------------------------------------------------- tokens
    def _access_token(self) -> str:
        if self._token and time.monotonic() < self._token[1]:
            return self._token[0]
        self.guard.check("OAUTH_TOKEN")
        c = self.conn
        form = {"grant_type": "client_credentials"}
        if c.get("scope"):
            form["scope"] = c["scope"]
        headers = {"Content-Type": "application/x-www-form-urlencoded", "Accept": "application/json", "User-Agent": UA}
        if self.auth == "smart_backend":
            now = int(time.time())
            claims = {"iss": c["client_id"], "sub": c["client_id"], "aud": c["token_url"], "exp": now + 300, "jti": str(uuid.uuid4())}
            form.update(client_assertion_type="urn:ietf:params:oauth:client-assertion-type:jwt-bearer",
                        client_assertion=sign_jwt(claims, self.secret(c["private_key_ref"]), c.get("key_id")))
        else:
            cred = f"{urllib.parse.quote(c.get('client_id', ''), safe='')}:{urllib.parse.quote(self.secret(c['client_secret_ref']), safe='')}"
            headers["Authorization"] = "Basic " + base64.b64encode(cred.encode()).decode()
        status, body = self._send(urllib.request.Request(c["token_url"], data=urllib.parse.urlencode(form).encode(),
                                                         headers=headers, method="POST"))
        if status != 200:
            raise ConnectorError("AUTH_FAILED", f"token request answered HTTP {status}")
        try:
            doc = json.loads(body)
            token = doc["access_token"]
        except (ValueError, KeyError, TypeError):
            raise ConnectorError("AUTH_FAILED", "token answer has no access_token") from None
        self._token = (token, time.monotonic() + max(10.0, float(doc.get("expires_in") or 300) - 30))
        return token
