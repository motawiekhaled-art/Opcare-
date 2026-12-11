"""DTLS 1.2 (RFC 6347) for WebRTC media (DTLS-SRTP, RFC 5764), client and server roles: ECDHE with X25519 or P-256,
ECDSA (or RSA) certificates checked against the SDP fingerprint, AES-128-GCM records, the extended master secret
(RFC 7627), the use_srtp extension and the SRTP keying material exporter. Handshake messages are reassembled from
fragments and flights are retransmitted on loss.

Opcare's own code; `cryptography` (Apache-2.0 / BSD) provides the primitives (ECDH, ECDSA, AES-GCM, HMAC, X.509).
"""
from __future__ import annotations

import asyncio
import datetime
import hashlib
import hmac
import os
import struct

from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec, padding, rsa, x25519
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.x509.oid import NameOID

CHANGE_CIPHER_SPEC, ALERT, HANDSHAKE, APPLICATION_DATA = 20, 21, 22, 23
CLIENT_HELLO, SERVER_HELLO, HELLO_VERIFY_REQUEST, CERTIFICATE, SERVER_KEY_EXCHANGE = 1, 2, 3, 11, 12
CERTIFICATE_REQUEST, SERVER_HELLO_DONE, CERTIFICATE_VERIFY, CLIENT_KEY_EXCHANGE, FINISHED = 13, 14, 15, 16, 20
DTLS12 = 0xFEFD
ECDHE_ECDSA_AES128_GCM, ECDHE_RSA_AES128_GCM = 0xC02B, 0xC02F
X25519, SECP256R1 = 29, 23
SIG_ECDSA_SHA256, SIG_RSA_PSS_SHA256, SIG_RSA_PKCS1_SHA256 = 0x0403, 0x0804, 0x0401
EXT_SUPPORTED_GROUPS, EXT_POINT_FORMATS, EXT_SIG_ALGS, EXT_USE_SRTP, EXT_EMS, EXT_RENEGOTIATION = 10, 11, 13, 14, 23, 0xFF01
SRTP_AES128_CM_SHA1_80, SRTP_AES128_CM_SHA1_32, SRTP_AEAD_AES_128_GCM = 0x0001, 0x0002, 0x0007
SRTP_PROFILES = {SRTP_AES128_CM_SHA1_80: "SRTP_AES128_CM_HMAC_SHA1_80", SRTP_AES128_CM_SHA1_32: "SRTP_AES128_CM_HMAC_SHA1_32",
                 SRTP_AEAD_AES_128_GCM: "SRTP_AEAD_AES_128_GCM"}
ALERTS = {0: "close_notify", 10: "unexpected_message", 20: "bad_record_mac", 40: "handshake_failure", 42: "bad_certificate",
          43: "unsupported_certificate", 46: "certificate_unknown", 47: "illegal_parameter", 48: "unknown_ca", 50: "decode_error",
          51: "decrypt_error", 70: "protocol_version", 71: "insufficient_security", 80: "internal_error", 110: "unsupported_extension"}


class DtlsError(Exception):
    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code = code


# ------------------------------------------------------------------ certificates
def make_certificate(name: str = "opcare-daq") -> tuple[ec.EllipticCurvePrivateKey, bytes]:
    """A self-signed ECDSA P-256 certificate, as WebRTC endpoints use: (key, DER)."""
    key = ec.generate_private_key(ec.SECP256R1())
    subject = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, name)])
    now = datetime.datetime.now(datetime.timezone.utc)
    cert = (x509.CertificateBuilder().subject_name(subject).issuer_name(subject).public_key(key.public_key())
            .serial_number(int.from_bytes(os.urandom(8), "big")).not_valid_before(now - datetime.timedelta(days=1))
            .not_valid_after(now + datetime.timedelta(days=30)).sign(key, hashes.SHA256()))
    return key, cert.public_bytes(serialization.Encoding.DER)


def fingerprint(der: bytes) -> str:
    return ":".join(f"{b:02X}" for b in hashlib.sha256(der).digest())


# ------------------------------------------------------------------ PRF and keys
def prf(secret: bytes, label: bytes, seed: bytes, n: int) -> bytes:
    seed = label + seed
    out, a = b"", seed
    while len(out) < n:
        a = hmac.new(secret, a, hashlib.sha256).digest()
        out += hmac.new(secret, a + seed, hashlib.sha256).digest()
    return out[:n]


def _u24(n: int) -> bytes:
    return struct.pack(">I", n)[1:]


def _vec(b: bytes, n: int) -> bytes:
    return len(b).to_bytes(n, "big") + b


class Reader:
    def __init__(self, b: bytes):
        self.b, self.p = b, 0

    def take(self, n: int) -> bytes:
        if self.p + n > len(self.b):
            raise DtlsError("PROTOCOL_ERROR", "truncated DTLS message")
        v = self.b[self.p:self.p + n]
        self.p += n
        return v

    def u(self, n: int) -> int:
        return int.from_bytes(self.take(n), "big")

    def vec(self, n: int) -> bytes:
        return self.take(self.u(n))

    def left(self) -> int:
        return len(self.b) - self.p


def parse_extensions(r: Reader) -> dict[int, bytes]:
    out = {}
    if r.left() >= 2:
        ext = Reader(r.vec(2))
        while ext.left() >= 4:
            t = ext.u(2)
            out[t] = ext.vec(2)
    return out


class Dtls:
    """One DTLS association. Feed it every DTLS datagram; await handshake(); then srtp_keys()."""

    def __init__(self, role: str, send, key=None, cert_der: bytes | None = None, peer_fingerprint: str | None = None,
                 profiles: tuple = (SRTP_AES128_CM_SHA1_80,), guard=None, mtu: int = 1200):
        if key is None:
            key, cert_der = make_certificate()
        self.role, self.send_raw, self.key, self.cert_der = role, send, key, cert_der
        self.peer_fp = (peer_fingerprint or "").upper()
        self.profiles, self.guard, self.mtu = profiles, guard, mtu
        self.wseq: dict[int, int] = {}
        self.last_peer_seq = -1
        self.msg_seq = 0
        self.next_recv_seq = 0
        self.frags: dict[int, dict] = {}
        self.transcript = b""
        self.client_random = self.server_random = b""
        self.cookie = b""
        self.cipher = None
        self.group = None
        self.ems = False
        self.srtp_profile = None
        self.ecdh_priv = None
        self.peer_cert_der = None
        self.master = None
        self.write_key = self.write_iv = self.read_key = self.read_iv = None
        self.done = asyncio.get_event_loop().create_future()
        self.flight: list[bytes] = []
        self.retx_task: asyncio.Task | None = None
        self.queue: list[tuple[int, bytes]] = []
        self.state = "start"
        self.peer_cert_requested = False
        self.closed = False
        self.alert: str | None = None

    # ---------------------------------------------------------- records
    def _record(self, ctype: int, payload: bytes, epoch: int) -> bytes:
        seq = self.wseq.get(epoch, 0)
        self.wseq[epoch] = seq + 1
        seqb = struct.pack(">H", epoch) + seq.to_bytes(6, "big")
        if epoch > 0:
            aad = seqb + bytes([ctype]) + struct.pack(">HH", DTLS12, len(payload))
            payload = seqb + AESGCM(self.write_key).encrypt(self.write_iv + seqb, payload, aad)
        return struct.pack(">BH", ctype, DTLS12) + seqb + struct.pack(">H", len(payload)) + payload

    def _decrypt(self, ctype: int, epoch: int, seqb: bytes, payload: bytes) -> bytes:
        if epoch == 0:
            return payload
        if self.read_key is None or len(payload) < 24:
            raise DtlsError("PROTOCOL_ERROR", "encrypted record before keys")
        nonce_explicit, ct = payload[:8], payload[8:]
        aad = struct.pack(">H", epoch) + seqb + bytes([ctype]) + struct.pack(">HH", DTLS12, len(ct) - 16)
        try:
            return AESGCM(self.read_key).decrypt(self.read_iv + nonce_explicit, ct, aad)
        except Exception:                                                  # noqa: BLE001 - InvalidTag
            raise DtlsError("PROTOCOL_ERROR", "bad record MAC") from None

    def _hs(self, mtype: int, body: bytes, hash_it: bool = True) -> list[bytes]:
        seq = self.msg_seq
        self.msg_seq += 1
        full = struct.pack(">B", mtype) + _u24(len(body)) + struct.pack(">H", seq) + _u24(0) + _u24(len(body)) + body
        if hash_it:
            self.transcript += full
        out = []
        room = self.mtu - 13 - 12 - 24
        off = 0
        while True:
            frag = body[off:off + room]
            out.append(struct.pack(">B", mtype) + _u24(len(body)) + struct.pack(">H", seq) + _u24(off) + _u24(len(frag)) + frag)
            off += len(frag)
            if off >= len(body):
                break
        return out

    def _send_flight(self, parts: list[tuple[int, bytes, int]]) -> None:
        """parts: (content type, plaintext, epoch); kept for retransmission (with new record sequence numbers)."""
        self.flight = parts
        self._transmit()
        if self.retx_task:
            self.retx_task.cancel()
        self.retx_task = asyncio.ensure_future(self._retransmit())

    def _transmit(self) -> None:
        for ctype, data, epoch in self.flight:
            self.send_raw(self._record(ctype, data, epoch))

    async def _retransmit(self) -> None:
        delay = 0.5
        for _ in range(8):
            await asyncio.sleep(delay)
            if self.done.done():
                return
            self._transmit()
            delay = min(delay * 2, 4)
        if not self.done.done():
            self.done.set_exception(DtlsError("CONN_TIMEOUT", "DTLS handshake timed out"))

    def _check(self, name: str) -> None:
        if self.guard is not None:
            self.guard.check(name)

    # ---------------------------------------------------------- receiving
    def feed(self, data: bytes) -> list[bytes]:
        """A datagram of DTLS records; returns application data (none in WebRTC media sessions)."""
        out = []
        pos = 0
        while pos + 13 <= len(data):
            ctype, _ver, epoch = struct.unpack(">BHH", data[pos:pos + 5])
            seqb = data[pos + 5:pos + 11]
            ln = struct.unpack(">H", data[pos + 11:pos + 13])[0]
            payload = data[pos + 13:pos + 13 + ln]
            pos += 13 + ln
            try:
                plain = self._decrypt(ctype, epoch, seqb, payload)
            except DtlsError:
                continue                                                   # a record we cannot read: dropped
            try:
                if ctype == HANDSHAKE:
                    self._handshake_record(plain, epoch)
                elif ctype == ALERT and len(plain) >= 2:
                    self.alert = ALERTS.get(plain[1], str(plain[1]))
                    if plain[1] == 0 or plain[0] == 2:
                        self.closed = True
                        if not self.done.done():
                            self.done.set_exception(DtlsError("TLS_FAILED", f"DTLS alert: {self.alert}"))
                elif ctype == APPLICATION_DATA:
                    out.append(plain)
            except DtlsError as e:
                if not self.done.done():
                    self.done.set_exception(e)
        return out

    def _handshake_record(self, plain: bytes, epoch: int) -> None:
        pos = 0
        while pos + 12 <= len(plain):
            mtype = plain[pos]
            length = int.from_bytes(plain[pos + 1:pos + 4], "big")
            mseq = struct.unpack(">H", plain[pos + 4:pos + 6])[0]
            off = int.from_bytes(plain[pos + 6:pos + 9], "big")
            flen = int.from_bytes(plain[pos + 9:pos + 12], "big")
            frag = plain[pos + 12:pos + 12 + flen]
            pos += 12 + flen
            if mseq < self.next_recv_seq:
                if self.done.done() or (self.flight and mseq == self.last_peer_seq):
                    self._transmit()                         # the peer did not get our last flight
                continue
            m = self.frags.setdefault(mseq, {"type": mtype, "len": length, "buf": bytearray(length), "have": set()})
            m["buf"][off:off + flen] = frag
            m["have"].update(range(off, off + flen))
            while self.next_recv_seq in self.frags and len(self.frags[self.next_recv_seq]["have"]) >= self.frags[self.next_recv_seq]["len"]:
                msg = self.frags.pop(self.next_recv_seq)
                self.last_peer_seq = self.next_recv_seq
                self.next_recv_seq += 1
                body = bytes(msg["buf"])
                full = struct.pack(">B", msg["type"]) + _u24(len(body)) + struct.pack(">H", self.last_peer_seq) + _u24(0) + _u24(len(body)) + body
                self._message(msg["type"], body, full)

    # ---------------------------------------------------------- client
    def start(self) -> None:
        if self.role == "client":
            self.client_random = os.urandom(32)
            self._client_hello()

    def _client_hello(self) -> None:
        self._check("CLIENT_HELLO")
        exts = (struct.pack(">HH", EXT_SUPPORTED_GROUPS, 6) + _vec(struct.pack(">HH", X25519, SECP256R1), 2)
                + struct.pack(">HH", EXT_POINT_FORMATS, 2) + b"\x01\x00"
                + struct.pack(">H", EXT_SIG_ALGS) + _vec(_vec(struct.pack(">HHH", SIG_ECDSA_SHA256, SIG_RSA_PSS_SHA256, SIG_RSA_PKCS1_SHA256), 2), 2)
                + struct.pack(">H", EXT_USE_SRTP) + _vec(_vec(b"".join(struct.pack(">H", p) for p in self.profiles), 2) + b"\x00", 2)
                + struct.pack(">HH", EXT_EMS, 0) + struct.pack(">HH", EXT_RENEGOTIATION, 1) + b"\x00")
        body = (struct.pack(">H", DTLS12) + self.client_random + b"\x00" + _vec(self.cookie, 1)
                + _vec(struct.pack(">HH", ECDHE_ECDSA_AES128_GCM, ECDHE_RSA_AES128_GCM), 2) + b"\x01\x00" + _vec(exts, 2))
        recs = self._hs(CLIENT_HELLO, body)
        self._send_flight([(HANDSHAKE, r, 0) for r in recs])
        self.state = "wait_server_hello"

    def _message(self, mtype: int, body: bytes, full: bytes) -> None:
        if self.role == "client":
            self._client_message(mtype, body, full)
        else:
            self._server_message(mtype, body, full)

    def _client_message(self, mtype: int, body: bytes, full: bytes) -> None:
        r = Reader(body)
        if mtype == HELLO_VERIFY_REQUEST:
            r.u(2)
            self.cookie = r.vec(1)
            self.transcript = b""                                           # first ClientHello and the HVR are not hashed
            self.msg_seq = 1
            self._client_hello()
            return
        self.transcript += full
        if mtype == SERVER_HELLO:
            if r.u(2) != DTLS12:
                raise DtlsError("TLS_FAILED", "the peer does not speak DTLS 1.2")
            self.server_random = r.take(32)
            r.vec(1)
            self.cipher = r.u(2)
            r.u(1)
            ext = parse_extensions(r)
            if self.cipher not in (ECDHE_ECDSA_AES128_GCM, ECDHE_RSA_AES128_GCM):
                raise DtlsError("TLS_FAILED", f"the peer chose cipher 0x{self.cipher:04X}")
            self.ems = EXT_EMS in ext
            if EXT_USE_SRTP in ext:
                rr = Reader(ext[EXT_USE_SRTP])
                prof = Reader(rr.vec(2))
                self.srtp_profile = prof.u(2)
            if self.srtp_profile not in self.profiles:
                raise DtlsError("TLS_FAILED", "the peer did not agree an SRTP profile")
        elif mtype == CERTIFICATE:
            certs = Reader(r.vec(3))
            self.peer_cert_der = certs.vec(3)
            self._check_fingerprint()
        elif mtype == SERVER_KEY_EXCHANGE:
            start = r.p
            if r.u(1) != 3:
                raise DtlsError("TLS_FAILED", "unsupported key exchange")
            self.group = r.u(2)
            peer_pub = r.vec(1)
            params = body[start:r.p]
            alg = r.u(2)
            sig = r.vec(2)
            self._verify(alg, sig, self.client_random + self.server_random + params)
            self.peer_pub = peer_pub
        elif mtype == CERTIFICATE_REQUEST:
            self.peer_cert_requested = True
        elif mtype == SERVER_HELLO_DONE:
            self._client_finish_flight()
        elif mtype == FINISHED:
            expect = prf(self.master, b"server finished", hashlib.sha256(self.transcript[:-len(full)]).digest(), 12)
            if not hmac.compare_digest(body, expect):
                raise DtlsError("TLS_FAILED", "server Finished does not verify")
            self.state = "connected"
            if self.retx_task:
                self.retx_task.cancel()
            if not self.done.done():
                self.done.set_result(True)

    def _shared(self, peer_pub: bytes) -> tuple[bytes, bytes]:
        """(our public key, premaster secret) for the agreed group."""
        if self.group == X25519:
            priv = x25519.X25519PrivateKey.generate()
            pms = priv.exchange(x25519.X25519PublicKey.from_public_bytes(peer_pub))
            pub = priv.public_key().public_bytes(serialization.Encoding.Raw, serialization.PublicFormat.Raw)
        elif self.group == SECP256R1:
            priv = ec.generate_private_key(ec.SECP256R1())
            pms = priv.exchange(ec.ECDH(), ec.EllipticCurvePublicKey.from_encoded_point(ec.SECP256R1(), peer_pub))
            pub = priv.public_key().public_bytes(serialization.Encoding.X962, serialization.PublicFormat.UncompressedPoint)
        else:
            raise DtlsError("TLS_FAILED", f"unsupported group {self.group}")
        return pub, pms

    def _client_finish_flight(self) -> None:
        self._check("CLIENT_KEY_EXCHANGE")
        pub, pms = self._shared(self.peer_pub)
        parts = []
        if self.peer_cert_requested:
            parts += self._hs(CERTIFICATE, _vec(_vec(self.cert_der, 3), 3))
        parts += self._hs(CLIENT_KEY_EXCHANGE, _vec(pub, 1))
        self._keys(pms)
        if self.peer_cert_requested:
            sig = self.key.sign(self.transcript, ec.ECDSA(hashes.SHA256()))
            parts += self._hs(CERTIFICATE_VERIFY, struct.pack(">H", SIG_ECDSA_SHA256) + _vec(sig, 2))
        flight = [(HANDSHAKE, p, 0) for p in parts] + [(CHANGE_CIPHER_SPEC, b"\x01", 0)]
        verify = prf(self.master, b"client finished", hashlib.sha256(self.transcript).digest(), 12)
        flight += [(HANDSHAKE, f, 1) for f in self._hs(FINISHED, verify)]
        self._send_flight(flight)
        self.state = "wait_finished"

    def _keys(self, pms: bytes) -> None:
        if self.ems:
            self.master = prf(pms, b"extended master secret", hashlib.sha256(self.transcript).digest(), 48)
        else:
            self.master = prf(pms, b"master secret", self.client_random + self.server_random, 48)
        kb = prf(self.master, b"key expansion", self.server_random + self.client_random, 40)
        ck, sk, civ, siv = kb[:16], kb[16:32], kb[32:36], kb[36:40]
        if self.role == "client":
            self.write_key, self.read_key, self.write_iv, self.read_iv = ck, sk, civ, siv
        else:
            self.write_key, self.read_key, self.write_iv, self.read_iv = sk, ck, siv, civ

    def _check_fingerprint(self) -> None:
        if self.peer_fp and fingerprint(self.peer_cert_der) != self.peer_fp:
            raise DtlsError("TLS_FAILED", "the peer's DTLS certificate does not match the fingerprint in its SDP")

    def _verify(self, alg: int, sig: bytes, data: bytes) -> None:
        pub = x509.load_der_x509_certificate(self.peer_cert_der).public_key()
        try:
            if alg == SIG_ECDSA_SHA256 and isinstance(pub, ec.EllipticCurvePublicKey):
                pub.verify(sig, data, ec.ECDSA(hashes.SHA256()))
            elif alg == SIG_RSA_PSS_SHA256 and isinstance(pub, rsa.RSAPublicKey):
                pub.verify(sig, data, padding.PSS(padding.MGF1(hashes.SHA256()), 32), hashes.SHA256())
            elif alg == SIG_RSA_PKCS1_SHA256 and isinstance(pub, rsa.RSAPublicKey):
                pub.verify(sig, data, padding.PKCS1v15(), hashes.SHA256())
            else:
                raise DtlsError("TLS_FAILED", f"unsupported signature 0x{alg:04X}")
        except DtlsError:
            raise
        except Exception:                                                  # noqa: BLE001 - InvalidSignature
            raise DtlsError("TLS_FAILED", "the peer's key exchange signature does not verify") from None

    # ---------------------------------------------------------- server (the simulator's side)
    def _server_message(self, mtype: int, body: bytes, full: bytes) -> None:
        r = Reader(body)
        if mtype == CLIENT_HELLO:
            r.u(2)
            self.client_random = r.take(32)
            r.vec(1)
            r.vec(1)
            suites = Reader(r.vec(2))
            offered = {suites.u(2) for _ in range(suites.left() // 2)}
            r.vec(1)
            ext = parse_extensions(r)
            if ECDHE_ECDSA_AES128_GCM not in offered:
                raise DtlsError("TLS_FAILED", "no common cipher suite")
            self.cipher = ECDHE_ECDSA_AES128_GCM
            groups = Reader(ext.get(EXT_SUPPORTED_GROUPS, b"\x00\x00"))
            gl = Reader(groups.vec(2))
            gs = [gl.u(2) for _ in range(gl.left() // 2)]
            self.group = X25519 if X25519 in gs else SECP256R1
            self.ems = EXT_EMS in ext
            if EXT_USE_SRTP in ext:
                pl = Reader(Reader(ext[EXT_USE_SRTP]).vec(2))
                offered_p = [pl.u(2) for _ in range(pl.left() // 2)]
                self.srtp_profile = next((p for p in self.profiles if p in offered_p), None)
            if self.srtp_profile is None:
                raise DtlsError("TLS_FAILED", "no common SRTP profile")
            self.transcript = full
            self.msg_seq = 0
            self._check("SERVER_HELLO")
            self.server_random = os.urandom(32)
            exts = struct.pack(">H", EXT_USE_SRTP) + _vec(_vec(struct.pack(">H", self.srtp_profile), 2) + b"\x00", 2)
            if self.ems:
                exts += struct.pack(">HH", EXT_EMS, 0)
            exts += struct.pack(">HH", EXT_RENEGOTIATION, 1) + b"\x00"
            parts = self._hs(SERVER_HELLO, struct.pack(">H", DTLS12) + self.server_random + _vec(os.urandom(32), 1)
                             + struct.pack(">HB", self.cipher, 0) + _vec(exts, 2))
            parts += self._hs(CERTIFICATE, _vec(_vec(self.cert_der, 3), 3))
            if self.group == X25519:
                self.ecdh_priv = x25519.X25519PrivateKey.generate()
                pub = self.ecdh_priv.public_key().public_bytes(serialization.Encoding.Raw, serialization.PublicFormat.Raw)
            else:
                self.ecdh_priv = ec.generate_private_key(ec.SECP256R1())
                pub = self.ecdh_priv.public_key().public_bytes(serialization.Encoding.X962, serialization.PublicFormat.UncompressedPoint)
            params = struct.pack(">BH", 3, self.group) + _vec(pub, 1)
            sig = self.key.sign(self.client_random + self.server_random + params, ec.ECDSA(hashes.SHA256()))
            parts += self._hs(SERVER_KEY_EXCHANGE, params + struct.pack(">H", SIG_ECDSA_SHA256) + _vec(sig, 2))
            parts += self._hs(CERTIFICATE_REQUEST, _vec(b"\x40", 1) + _vec(struct.pack(">H", SIG_ECDSA_SHA256), 2) + _vec(b"", 2))
            parts += self._hs(SERVER_HELLO_DONE, b"")
            self._send_flight([(HANDSHAKE, p, 0) for p in parts])
            return
        if mtype == CERTIFICATE:
            self.transcript += full
            certs = Reader(r.vec(3))
            if certs.left():
                self.peer_cert_der = certs.vec(3)
                self._check_fingerprint()
        elif mtype == CLIENT_KEY_EXCHANGE:
            self.transcript += full
            peer = r.vec(1)
            if self.group == X25519:
                pms = self.ecdh_priv.exchange(x25519.X25519PublicKey.from_public_bytes(peer))
            else:
                pms = self.ecdh_priv.exchange(ec.ECDH(), ec.EllipticCurvePublicKey.from_encoded_point(ec.SECP256R1(), peer))
            self._keys(pms)
        elif mtype == CERTIFICATE_VERIFY:
            alg = r.u(2)
            sig = r.vec(2)
            pub = x509.load_der_x509_certificate(self.peer_cert_der).public_key()
            try:
                pub.verify(sig, self.transcript, ec.ECDSA(hashes.SHA256()))
            except Exception:                                              # noqa: BLE001
                raise DtlsError("TLS_FAILED", "client CertificateVerify does not verify") from None
            del alg
            self.transcript += full
        elif mtype == FINISHED:
            expect = prf(self.master, b"client finished", hashlib.sha256(self.transcript).digest(), 12)
            if not hmac.compare_digest(body, expect):
                raise DtlsError("TLS_FAILED", "client Finished does not verify")
            self.transcript += full
            verify = prf(self.master, b"server finished", hashlib.sha256(self.transcript).digest(), 12)
            fin = self._hs(FINISHED, verify)
            self._send_flight([(CHANGE_CIPHER_SPEC, b"\x01", 0)] + [(HANDSHAKE, f, 1) for f in fin])
            if self.retx_task:
                self.retx_task.cancel()
            self.state = "connected"
            if not self.done.done():
                self.done.set_result(True)

    # ---------------------------------------------------------- after the handshake
    async def handshake(self, timeout: float = 10.0) -> None:
        self.start()
        try:
            await asyncio.wait_for(asyncio.shield(self.done), timeout)
        except asyncio.TimeoutError:
            raise DtlsError("CONN_TIMEOUT", "DTLS handshake timed out") from None

    def srtp_keys(self) -> tuple[bytes, bytes, bytes, bytes]:
        """(local key, local salt, remote key, remote salt) for the agreed SRTP profile (RFC 5764 4.2)."""
        klen, slen = (16, 12) if self.srtp_profile == SRTP_AEAD_AES_128_GCM else (16, 14)
        m = prf(self.master, b"EXTRACTOR-dtls_srtp", self.client_random + self.server_random, 2 * (klen + slen))
        ck, sk, cs, ss = m[:klen], m[klen:2 * klen], m[2 * klen:2 * klen + slen], m[2 * klen + slen:]
        return (ck, cs, sk, ss) if self.role == "client" else (sk, ss, ck, cs)

    def close(self) -> None:
        if self.retx_task:
            self.retx_task.cancel()
        if self.state == "connected" and not self.closed:
            try:
                self._check("ALERT")
                self.send_raw(self._record(ALERT, b"\x01\x00", 1))         # close_notify
            except Exception:                                              # noqa: BLE001
                pass
        self.closed = True
