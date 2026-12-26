"""Push to the residents' store apps (Android and iOS) through Firebase Cloud Messaging, HTTP v1 API. iOS phones are
reached through FCM too, once the app's APNs key is uploaded to the Firebase project, so the platform talks to one
service. Standard library and the cryptography package only.

The Firebase project's service account (its JSON key file) is stored as a secret and named in the push channel's
fcm_key_ref; fcm_project is the project id. The access token (OAuth 2.0, JWT bearer grant, RS256) is kept for its
lifetime less five minutes.
"""
from __future__ import annotations

import base64
import json
import threading
import time
import urllib.error
import urllib.parse
import urllib.request

from .security import web_url

SCOPE = "https://www.googleapis.com/auth/firebase.messaging"
API = "https://fcm.googleapis.com"
_tokens: dict[str, tuple[str, float]] = {}
_lock = threading.Lock()


class FcmError(Exception):
    def __init__(self, msg: str, gone: bool = False):
        super().__init__(msg)
        self.gone = gone


def _b64(b: bytes) -> str:
    return base64.urlsafe_b64encode(b).rstrip(b"=").decode()


def _post(url: str, data: bytes, headers: dict) -> tuple[int, dict]:
    req = urllib.request.Request(web_url(url), data=data, method="POST", headers={"User-Agent": "Opcare-DAQ/fcm", **headers})
    try:
        with urllib.request.urlopen(req, timeout=15) as r:
            return r.status, json.loads(r.read() or b"{}")
    except urllib.error.HTTPError as e:
        try:
            body = json.loads(e.read() or b"{}")
        except ValueError:
            body = {}
        return e.code, body
    except (urllib.error.URLError, TimeoutError, OSError) as e:
        raise FcmError(f"cannot reach {urllib.parse.urlsplit(url).netloc}: {getattr(e, 'reason', e)}") from None


def access_token(sa: dict) -> str:
    """An OAuth 2.0 access token for the service account (JWT bearer grant)."""
    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.asymmetric import padding
    key_id = sa.get("client_email", "")
    with _lock:
        tok = _tokens.get(key_id)
        if tok and tok[1] > time.time():
            return tok[0]
    uri = sa.get("token_uri") or "https://oauth2.googleapis.com/token"
    now = int(time.time())
    head = _b64(json.dumps({"alg": "RS256", "typ": "JWT", **({"kid": sa["private_key_id"]} if sa.get("private_key_id") else {})}).encode())
    claims = _b64(json.dumps({"iss": key_id, "scope": SCOPE, "aud": uri, "iat": now, "exp": now + 3600}).encode())
    try:
        pk = serialization.load_pem_private_key(sa["private_key"].encode(), password=None)
    except (KeyError, ValueError, TypeError) as e:
        raise FcmError(f"the service account key cannot be read: {e}") from None
    sig = _b64(pk.sign(f"{head}.{claims}".encode(), padding.PKCS1v15(), hashes.SHA256()))
    st, body = _post(uri, urllib.parse.urlencode({"grant_type": "urn:ietf:params:oauth:grant-type:jwt-bearer", "assertion": f"{head}.{claims}.{sig}"}).encode(),
                     {"Content-Type": "application/x-www-form-urlencoded"})
    if st != 200 or not body.get("access_token"):
        raise FcmError(f"Google refused the service account: HTTP {st} {body.get('error_description') or body.get('error') or ''}".strip())
    with _lock:
        _tokens[key_id] = (body["access_token"], time.time() + int(body.get("expires_in", 3600)) - 300)
    return body["access_token"]


def send(sa: dict, project: str, token: str, title: str, body: str, data: dict | None = None, api: str | None = None) -> str:
    """One notification to one app install; returns FCM's message name. FcmError(gone=True) when the install is gone."""
    msg = {"message": {"token": token, "notification": {"title": title[:200], "body": body[:1000]},
                       "data": {k: str(v) for k, v in (data or {}).items()},
                       "android": {"priority": "high", "notification": {"sound": "default"}},
                       "apns": {"payload": {"aps": {"sound": "default"}}}}}
    st, out = _post(f"{(api or API).rstrip('/')}/v1/projects/{urllib.parse.quote(project, safe='')}/messages:send", json.dumps(msg).encode(),
                    {"Authorization": f"Bearer {access_token(sa)}", "Content-Type": "application/json"})
    if st == 200:
        return out.get("name", "")
    err = out.get("error") or {}
    codes = {d.get("errorCode") for d in err.get("details", []) if isinstance(d, dict)}
    raise FcmError(f"FCM HTTP {st}: {err.get('status') or ''} {err.get('message') or ''}".strip(), gone=st == 404 or "UNREGISTERED" in codes)
