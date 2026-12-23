"""Web Push (roadmap 2.4): alarm messages to the technician app on a phone, through the phone's own push service
(Google's for Android Chrome, Apple's for an iPhone home-screen app, Mozilla's for Firefox).

Standards, implemented with the cryptography package already used by the platform: RFC 8291 (message encryption,
aes128gcm), RFC 8188 (encrypted content coding), RFC 8292 (VAPID: the server proves who it is with an ES256 token).
The push service sees only the encrypted bytes; only the phone that subscribed can read them.
"""
from __future__ import annotations

import base64
import hashlib
import hmac
import json
import os
import struct
import time
import urllib.error
import urllib.parse
import urllib.request
from .security import web_url

from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.hazmat.primitives.asymmetric.utils import decode_dss_signature
from cryptography.hazmat.primitives.ciphers.aead import AESGCM

TIMEOUT_S = 15


class PushError(Exception):
    def __init__(self, msg: str, gone: bool = False):
        super().__init__(msg)
        self.gone = gone                     # the subscription no longer exists (404/410): forget it


def b64u(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode()


def unb64u(text: str) -> bytes:
    return base64.urlsafe_b64decode(text + "=" * (-len(text) % 4))


def new_vapid() -> dict:
    """A server key pair: {"private_pem", "public"} (public: base64url of the uncompressed point, for the browser)."""
    key = ec.generate_private_key(ec.SECP256R1())
    pem = key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()).decode()
    return {"private_pem": pem, "public": b64u(_point(key.public_key()))}


def _point(pub) -> bytes:
    return pub.public_bytes(serialization.Encoding.X962, serialization.PublicFormat.UncompressedPoint)


def _hkdf(salt: bytes, ikm: bytes, info: bytes, length: int) -> bytes:
    prk = hmac.new(salt, ikm, hashlib.sha256).digest()
    return hmac.new(prk, info + b"\x01", hashlib.sha256).digest()[:length]


def encrypt(payload: bytes, p256dh: str, auth: str, salt: bytes | None = None, server_key=None) -> bytes:
    """RFC 8291: the request body for one subscription (keys as the browser gives them, base64url)."""
    ua_pub_bytes, auth_secret = unb64u(p256dh), unb64u(auth)
    ua_pub = ec.EllipticCurvePublicKey.from_encoded_point(ec.SECP256R1(), ua_pub_bytes)
    as_key = server_key or ec.generate_private_key(ec.SECP256R1())
    as_pub = _point(as_key.public_key())
    shared = as_key.exchange(ec.ECDH(), ua_pub)
    ikm = _hkdf(auth_secret, shared, b"WebPush: info\x00" + ua_pub_bytes + as_pub, 32)
    salt = salt or os.urandom(16)
    cek = _hkdf(salt, ikm, b"Content-Encoding: aes128gcm\x00", 16)
    nonce = _hkdf(salt, ikm, b"Content-Encoding: nonce\x00", 12)
    body = AESGCM(cek).encrypt(nonce, payload + b"\x02", None)           # one record; 0x02 marks the last
    return salt + struct.pack("!IB", 4096, len(as_pub)) + as_pub + body


def decrypt(body: bytes, ua_key, auth: str) -> bytes:
    """The phone's side (used by the tests to check encrypt())."""
    salt, rs, idlen = body[:16], struct.unpack("!I", body[16:20])[0], body[20]
    as_pub = body[21:21 + idlen]
    data = body[21 + idlen:]
    ua_pub = _point(ua_key.public_key())
    shared = ua_key.exchange(ec.ECDH(), ec.EllipticCurvePublicKey.from_encoded_point(ec.SECP256R1(), as_pub))
    ikm = _hkdf(unb64u(auth), shared, b"WebPush: info\x00" + ua_pub + as_pub, 32)
    cek = _hkdf(salt, ikm, b"Content-Encoding: aes128gcm\x00", 16)
    nonce = _hkdf(salt, ikm, b"Content-Encoding: nonce\x00", 12)
    plain = AESGCM(cek).decrypt(nonce, data, None)
    if not (rs >= 18 and plain.endswith(b"\x02")):
        raise ValueError("not a single-record aes128gcm message")
    return plain[:-1]


def vapid_header(endpoint: str, vapid: dict, subject: str, now: float | None = None) -> str:
    """RFC 8292: 'vapid t=<ES256 JWT>, k=<public key>' for the endpoint's push service."""
    parts = urllib.parse.urlsplit(endpoint)
    claims = {"aud": f"{parts.scheme}://{parts.netloc}", "exp": int((now or time.time()) + 12 * 3600), "sub": subject}
    head = b64u(json.dumps({"typ": "JWT", "alg": "ES256"}, separators=(",", ":")).encode())
    body = b64u(json.dumps(claims, separators=(",", ":")).encode())
    key = serialization.load_pem_private_key(vapid["private_pem"].encode(), None)
    der = key.sign(f"{head}.{body}".encode(), ec.ECDSA(hashes.SHA256()))
    r, s = decode_dss_signature(der)
    sig = b64u(r.to_bytes(32, "big") + s.to_bytes(32, "big"))
    return f"vapid t={head}.{body}.{sig}, k={vapid['public']}"


def send(sub: dict, message: dict, vapid: dict, subject: str, ttl: int = 3600, urgency: str = "high") -> int:
    """POST one encrypted message to a subscription {endpoint, keys: {p256dh, auth}}. Returns the HTTP status."""
    body = encrypt(json.dumps(message, ensure_ascii=False).encode(), sub["keys"]["p256dh"], sub["keys"]["auth"])
    req = urllib.request.Request(web_url(sub["endpoint"]), data=body, method="POST", headers={
        "Content-Encoding": "aes128gcm", "Content-Type": "application/octet-stream", "TTL": str(ttl), "Urgency": urgency,
        "Authorization": vapid_header(sub["endpoint"], vapid, subject)})
    try:
        with urllib.request.urlopen(req, timeout=TIMEOUT_S) as r:
            return r.status
    except urllib.error.HTTPError as e:
        raise PushError(f"push service answered {e.code}: {e.read()[:200].decode('utf-8', 'replace')}", gone=e.code in (404, 410)) from None
    except (urllib.error.URLError, TimeoutError, OSError) as e:
        raise PushError(f"cannot reach the push service: {getattr(e, 'reason', e)}") from None
