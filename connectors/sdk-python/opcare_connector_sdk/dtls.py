"""DTLS 1.2 with pre-shared keys (RFC 6347, RFC 4279), client and server, Opcare code on top of the 'cryptography'
library's primitives (AES-CCM, AES-CBC, HMAC, SHA-256).

Cipher suites: TLS_PSK_WITH_AES_128_CCM_8 (0xC0A8, mandatory for CoAP, RFC 7252, and LwM2M) and
TLS_PSK_WITH_AES_128_CBC_SHA256 (0x00AE, LwM2M 1.0). Handshake with a stateless cookie (HelloVerifyRequest) on the
server side, handshake fragmentation and reassembly, flight retransmission with exponential back-off, a 64-record
replay window, close_notify. Not supported: certificates and raw public keys, session resumption, renegotiation,
Connection ID (RFC 9146).

Transport-independent: a DtlsConnection is fed datagrams and given a function to send datagrams, so it runs on any
asyncio datagram endpoint. DtlsClient and DtlsServer wrap UDP sockets.
"""
from __future__ import annotations

import asyncio
import hashlib
import hmac
import os
import struct
import time
from dataclasses import dataclass, field
from typing import Callable

from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes
from cryptography.hazmat.primitives.ciphers.aead import AESCCM

VERSION = b"\xfe\xfd"                                    # DTLS 1.2
CT_CCS, CT_ALERT, CT_HANDSHAKE, CT_APP = 20, 21, 22, 23
HS_CLIENT_HELLO, HS_SERVER_HELLO, HS_HELLO_VERIFY, HS_SERVER_KEY_EXCHANGE, HS_SERVER_HELLO_DONE = 1, 2, 3, 12, 14
HS_CLIENT_KEY_EXCHANGE, HS_FINISHED = 16, 20
PSK_AES_128_CCM_8, PSK_AES_128_CBC_SHA256 = 0xC0A8, 0x00AE
SUITES = (PSK_AES_128_CCM_8, PSK_AES_128_CBC_SHA256)
SUITE_NAMES = {PSK_AES_128_CCM_8: "TLS_PSK_WITH_AES_128_CCM_8", PSK_AES_128_CBC_SHA256: "TLS_PSK_WITH_AES_128_CBC_SHA256"}
EXT_RENEGOTIATION_INFO = 0xFF01
SCSV_RENEGOTIATION = 0x00FF
ALERTS = {0: "close_notify", 10: "unexpected_message", 20: "bad_record_mac", 40: "handshake_failure", 47: "illegal_parameter",
          50: "decode_error", 51: "decrypt_error", 70: "protocol_version", 80: "internal_error", 115: "unknown_psk_identity"}


class DtlsError(Exception):
    pass


# ---------------------------------------------------------------- PRF and keys
def p_sha256(secret: bytes, seed: bytes, n: int) -> bytes:
    out, a = b"", seed
    while len(out) < n:
        a = hmac.new(secret, a, hashlib.sha256).digest()
        out += hmac.new(secret, a + seed, hashlib.sha256).digest()
    return out[:n]


def prf(secret: bytes, label: bytes, seed: bytes, n: int) -> bytes:
    return p_sha256(secret, label + seed, n)


def psk_premaster(psk: bytes) -> bytes:
    n = len(psk)
    return struct.pack(">H", n) + bytes(n) + struct.pack(">H", n) + psk


@dataclass
class Keys:
    suite: int
    write_key: bytes
    read_key: bytes
    write_iv: bytes = b""
    read_iv: bytes = b""
    write_mac: bytes = b""
    read_mac: bytes = b""


def derive_keys(suite: int, master: bytes, client_random: bytes, server_random: bytes, is_client: bool) -> Keys:
    if suite == PSK_AES_128_CCM_8:
        kb = prf(master, b"key expansion", server_random + client_random, 2 * 16 + 2 * 4)
        ck, sk, civ, siv = kb[0:16], kb[16:32], kb[32:36], kb[36:40]
        return Keys(suite, ck, sk, civ, siv) if is_client else Keys(suite, sk, ck, siv, civ)
    kb = prf(master, b"key expansion", server_random + client_random, 2 * 32 + 2 * 16)
    cm, sm, ck, sk = kb[0:32], kb[32:64], kb[64:80], kb[80:96]
    return Keys(suite, ck, sk, write_mac=cm, read_mac=sm) if is_client else Keys(suite, sk, ck, write_mac=sm, read_mac=cm)


def seal(keys: Keys, ctype: int, epoch: int, seq: int, plaintext: bytes) -> bytes:
    seqnum = struct.pack(">H", epoch) + seq.to_bytes(6, "big")
    if keys.suite == PSK_AES_128_CCM_8:
        aad = seqnum + bytes([ctype]) + VERSION + struct.pack(">H", len(plaintext))
        return seqnum + AESCCM(keys.write_key, tag_length=8).encrypt(keys.write_iv + seqnum, plaintext, aad)
    mac = hmac.new(keys.write_mac, seqnum + bytes([ctype]) + VERSION + struct.pack(">H", len(plaintext)) + plaintext, hashlib.sha256).digest()
    data = plaintext + mac
    pad = 15 - len(data) % 16
    data += bytes([pad]) * (pad + 1)
    iv = os.urandom(16)
    enc = Cipher(algorithms.AES(keys.write_key), modes.CBC(iv)).encryptor()
    return iv + enc.update(data) + enc.finalize()


def open_record(keys: Keys, ctype: int, epoch: int, seq: int, fragment: bytes) -> bytes:
    seqnum = struct.pack(">H", epoch) + seq.to_bytes(6, "big")
    try:
        if keys.suite == PSK_AES_128_CCM_8:
            if len(fragment) < 16:
                raise DtlsError("short record")
            explicit, body = fragment[:8], fragment[8:]
            aad = seqnum + bytes([ctype]) + VERSION + struct.pack(">H", len(body) - 8)
            return AESCCM(keys.read_key, tag_length=8).decrypt(keys.read_iv + explicit, body, aad)
        if len(fragment) < 64 or len(fragment) % 16:
            raise DtlsError("bad record length")
        dec = Cipher(algorithms.AES(keys.read_key), modes.CBC(fragment[:16])).decryptor()
        data = dec.update(fragment[16:]) + dec.finalize()
        pad = data[-1]
        if pad + 1 + 32 > len(data) or data[-pad - 1:] != bytes([pad]) * (pad + 1):
            raise DtlsError("bad padding")
        plain, mac = data[:-pad - 1 - 32], data[-pad - 1 - 32:-pad - 1]
        want = hmac.new(keys.read_mac, seqnum + bytes([ctype]) + VERSION + struct.pack(">H", len(plain)) + plain, hashlib.sha256).digest()
        if not hmac.compare_digest(mac, want):
            raise DtlsError("bad record MAC")
        return plain
    except DtlsError:
        raise
    except Exception as exc:                                 # cryptography.exceptions.InvalidTag and friends
        raise DtlsError("record authentication failed") from exc


# ---------------------------------------------------------------- encoding
def record(ctype: int, epoch: int, seq: int, fragment: bytes) -> bytes:
    return bytes([ctype]) + VERSION + struct.pack(">H", epoch) + seq.to_bytes(6, "big") + struct.pack(">H", len(fragment)) + fragment


def hs_header(mtype: int, length: int, mseq: int, offset: int, flen: int) -> bytes:
    return bytes([mtype]) + length.to_bytes(3, "big") + struct.pack(">H", mseq) + offset.to_bytes(3, "big") + flen.to_bytes(3, "big")


def parse_records(data: bytes):
    i = 0
    while i + 13 <= len(data):
        ctype, ver, epoch, seq, ln = data[i], data[i + 1:i + 3], *struct.unpack_from(">H", data, i + 3), int.from_bytes(data[i + 5:i + 11], "big"), \
            struct.unpack_from(">H", data, i + 11)[0]
        if i + 13 + ln > len(data):
            return
        yield ctype, ver, epoch, seq, data[i + 13:i + 13 + ln]
        i += 13 + ln


def client_hello_body(random: bytes, cookie: bytes, suites=SUITES) -> bytes:
    ext = struct.pack(">HH", EXT_RENEGOTIATION_INFO, 1) + b"\x00"
    return VERSION + random + b"\x00" + bytes([len(cookie)]) + cookie + struct.pack(">H", 2 * len(suites)) \
        + b"".join(struct.pack(">H", s) for s in suites) + b"\x01\x00" + struct.pack(">H", len(ext)) + ext


@dataclass
class ClientHello:
    random: bytes
    session_id: bytes
    cookie: bytes
    suites: list[int]
    renegotiation_info: bool


def parse_client_hello(b: bytes) -> ClientHello:
    try:
        i = 2
        rnd = b[i:i + 32]
        i += 32
        sid = b[i + 1:i + 1 + b[i]]
        i += 1 + b[i]
        cookie = b[i + 1:i + 1 + b[i]]
        i += 1 + b[i]
        n = struct.unpack_from(">H", b, i)[0]
        suites = [struct.unpack_from(">H", b, i + 2 + k)[0] for k in range(0, n, 2)]
        i += 2 + n
        i += 1 + b[i]                                        # compression methods
        ri = SCSV_RENEGOTIATION in suites
        if i + 2 <= len(b):
            end = i + 2 + struct.unpack_from(">H", b, i)[0]
            i += 2
            while i + 4 <= end:
                et, el = struct.unpack_from(">HH", b, i)
                ri = ri or et == EXT_RENEGOTIATION_INFO
                i += 4 + el
        return ClientHello(rnd, sid, cookie, suites, ri)
    except (IndexError, struct.error) as exc:
        raise DtlsError("malformed ClientHello") from exc


# ---------------------------------------------------------------- connection
@dataclass
class _Flight:
    records: list[tuple[int, int, bytes]] = field(default_factory=list)   # (content type, epoch, plaintext)


class DtlsConnection:
    """One DTLS association. feed() takes a datagram; on_data receives application data; send_app() encrypts."""

    def __init__(self, is_client: bool, send_datagram: Callable[[bytes], None], *, identity: bytes = b"", psk: bytes = b"",
                 psk_lookup: Callable[[bytes], bytes | None] | None = None, suites=SUITES, mtu: int = 1200):
        self.is_client, self.send_datagram, self.identity, self.psk, self.psk_lookup = is_client, send_datagram, identity, psk, psk_lookup
        self.suites, self.mtu = list(suites), mtu
        self.on_data: Callable[[bytes], None] = lambda b: None
        self.on_closed: Callable[[str], None] = lambda why: None
        self.state = "new"
        self.epoch_w = self.epoch_r = 0
        self.seq_w = {0: 0, 1: 0}
        self.window: dict[int, tuple[int, int]] = {}             # epoch -> (highest seq, bitmap)
        self.keys: Keys | None = None
        self.pending_keys: Keys | None = None
        self.transcript = b""
        self.mseq_send = 0
        self.mseq_recv = 0
        self.frags: dict[int, dict] = {}
        self.cookie = b""
        self.random = os.urandom(32)
        self.peer_random = b""
        self.master = b""
        self.suite = 0
        self.flight = _Flight()
        self.flight_sent_at = 0.0
        self.retransmit_task: asyncio.Task | None = None
        self.done = asyncio.get_event_loop().create_future() if is_client else None
        if self.done is not None:
            self.done.add_done_callback(lambda f: f.cancelled() or f.exception())   # a failure nobody awaits is not an error
        self.error: str | None = None
        self.peer_identity: bytes = b""
        self.last_rx = time.monotonic()

    # ------------------------------------------------------------ sending
    def _send_flight(self, flight: _Flight) -> None:
        self.flight_sent_at = time.monotonic()
        out = b""
        for ctype, epoch, plain in flight.records:
            seq = self.seq_w[epoch]
            self.seq_w[epoch] += 1
            frag = seal(self.keys_for_write(epoch), ctype, epoch, seq, plain) if epoch else plain
            rec = record(ctype, epoch, seq, frag)
            if out and len(out) + len(rec) > self.mtu:
                self.send_datagram(out)
                out = b""
            out += rec
        if out:
            self.send_datagram(out)

    def keys_for_write(self, epoch: int) -> Keys:
        return self.keys if self.keys and epoch == 1 and self.state == "connected" else self.pending_keys

    def _hs(self, mtype: int, body: bytes, transcript: bool = True) -> list[tuple[int, int, bytes]]:
        mseq = self.mseq_send
        self.mseq_send += 1
        if transcript:
            self.transcript += hs_header(mtype, len(body), mseq, 0, len(body)) + body
        recs, room = [], self.mtu - 13 - 12 - 32
        for off in range(0, max(1, len(body)), room):
            chunk = body[off:off + room]
            recs.append((CT_HANDSHAKE, self.epoch_w, hs_header(mtype, len(body), mseq, off, len(chunk)) + chunk))
        return recs

    def _start_flight(self, records: list, expect_reply: bool = True) -> None:
        self.flight = _Flight(records)
        self._send_flight(self.flight)
        if self.retransmit_task:
            self.retransmit_task.cancel()
        self.retransmit_task = asyncio.get_event_loop().create_task(self._retransmit()) if expect_reply else None

    async def _retransmit(self) -> None:
        delay = 1.0
        try:
            while True:
                await asyncio.sleep(delay)
                self._send_flight(self.flight)
                delay = min(delay * 2, 60.0)
        except asyncio.CancelledError:
            pass

    def _stop_retransmit(self) -> None:
        if self.retransmit_task:
            self.retransmit_task.cancel()
            self.retransmit_task = None

    def send_app(self, data: bytes) -> None:
        if self.state != "connected":
            raise DtlsError("not connected")
        seq = self.seq_w[1]
        self.seq_w[1] += 1
        self.send_datagram(record(CT_APP, 1, seq, seal(self.keys, CT_APP, 1, seq, data)))

    def alert(self, code: int, fatal: bool = True) -> None:
        body = bytes([2 if fatal else 1, code])
        try:
            if self.state == "connected":
                seq = self.seq_w[1]
                self.seq_w[1] += 1
                self.send_datagram(record(CT_ALERT, 1, seq, seal(self.keys, CT_ALERT, 1, seq, body)))
            else:
                seq = self.seq_w[0]
                self.seq_w[0] += 1
                self.send_datagram(record(CT_ALERT, 0, seq, body))
        except OSError:
            pass

    def close(self) -> None:
        if self.state == "connected":
            self.alert(0, fatal=False)
        self._fail("closed", send=False)

    def _fail(self, why: str, alert: int | None = None, send: bool = True) -> None:
        if alert is not None and send:
            self.alert(alert)
        self._stop_retransmit()
        if self.state != "closed":
            self.state = "closed"
            self.error = why
            if self.done and not self.done.done():
                self.done.set_exception(DtlsError(why))
            self.on_closed(why)

    # ------------------------------------------------------------ client
    def start(self) -> None:
        """Client: send the first ClientHello (without cookie: not in the transcript)."""
        self.state = "hello"
        self._start_flight(self._hs(HS_CLIENT_HELLO, client_hello_body(self.random, b"", self.suites), transcript=False))

    # ------------------------------------------------------------ receiving
    def _replayed(self, epoch: int, seq: int) -> bool:
        top, bits = self.window.get(epoch, (-1, 0))
        if seq > top:
            shift = seq - top
            self.window[epoch] = (seq, ((bits << shift) | 1) & ((1 << 64) - 1) if top >= 0 else 1)
            return False
        off = top - seq
        if off >= 64 or bits >> off & 1:
            return True
        self.window[epoch] = (top, bits | 1 << off)
        return False

    def feed(self, datagram: bytes) -> None:
        self.last_rx = time.monotonic()
        for ctype, ver, epoch, seq, frag in parse_records(datagram):
            if self.state == "closed":
                return
            if epoch == 1:
                keys = self.keys if self.state == "connected" else self.pending_keys
                if keys is None or self.epoch_r != 1:
                    continue                                    # encrypted record before ChangeCipherSpec: drop
                try:
                    plain = open_record(keys, ctype, epoch, seq, frag)
                except DtlsError:
                    continue                                    # invalid records are silently discarded (RFC 6347 4.1.2.7)
            elif epoch == 0:
                if self.epoch_r != 0 and ctype not in (CT_HANDSHAKE, CT_ALERT):
                    continue
                plain = frag
            else:
                continue
            if self._replayed(epoch, seq):
                continue
            try:
                self._record(ctype, epoch, plain)
            except DtlsError as exc:
                self._fail(str(exc), 40)
                return
            except (IndexError, struct.error):
                self._fail("malformed handshake message", 50)
                return

    def _record(self, ctype: int, epoch: int, plain: bytes) -> None:
        if ctype == CT_APP:
            if self.state == "connected" and epoch == 1:
                if not self.is_client:
                    self._stop_retransmit()                     # the client got our Finished
                self.on_data(plain)
        elif ctype == CT_ALERT:
            if len(plain) >= 2:
                self._fail(f"peer alert: {ALERTS.get(plain[1], plain[1])}", send=False)
        elif ctype == CT_CCS:
            if self.pending_keys is not None:
                self.epoch_r = 1
        elif ctype == CT_HANDSHAKE:
            i = 0
            while i + 12 <= len(plain):
                mtype, length, mseq, off, flen = plain[i], int.from_bytes(plain[i + 1:i + 4], "big"), struct.unpack_from(">H", plain, i + 4)[0], \
                    int.from_bytes(plain[i + 6:i + 9], "big"), int.from_bytes(plain[i + 9:i + 12], "big")
                body = plain[i + 12:i + 12 + flen]
                i += 12 + flen
                self._fragment(mtype, length, mseq, off, body, epoch)

    def _fragment(self, mtype, length, mseq, off, body, epoch) -> None:
        if mseq < self.mseq_recv:
            # the peer retransmitted, so it lost our flight: send it again, at most every 0.5 s so that two
            # endpoints never answer each other's retransmissions in a loop
            if self.flight.records and (not self.is_client or self.state != "connected") and time.monotonic() - self.flight_sent_at > 0.5:
                self._send_flight(self.flight)
            return
        f = self.frags.setdefault(mseq, {"type": mtype, "len": length, "buf": bytearray(length), "have": set(), "epoch": epoch})
        f["buf"][off:off + len(body)] = body
        f["have"].update(range(off, off + len(body)))
        while self.mseq_recv in self.frags and len(self.frags[self.mseq_recv]["have"]) >= self.frags[self.mseq_recv]["len"]:
            m = self.frags.pop(self.mseq_recv)
            self.mseq_recv += 1
            self._message(m["type"], bytes(m["buf"]), m["epoch"])

    def _message(self, mtype: int, body: bytes, epoch: int) -> None:
        full = hs_header(mtype, len(body), self.mseq_recv - 1, 0, len(body)) + body
        if self.is_client:
            self._client_message(mtype, body, full)
        else:
            self._server_message(mtype, body, full, epoch)

    def _client_message(self, mtype: int, body: bytes, full: bytes) -> None:
        if mtype == HS_HELLO_VERIFY and self.state == "hello":
            self.cookie = body[3:3 + body[2]]
            hello = client_hello_body(self.random, self.cookie, self.suites)
            self.transcript = b""
            self._start_flight(self._hs(HS_CLIENT_HELLO, hello))
            self.state = "hello2"
        elif mtype == HS_SERVER_HELLO and self.state in ("hello", "hello2"):
            if self.state == "hello":                           # no HelloVerifyRequest: our first ClientHello counts
                self.transcript = hs_header(HS_CLIENT_HELLO, len(client_hello_body(self.random, b"", self.suites)), 0, 0,
                                            len(client_hello_body(self.random, b"", self.suites))) + client_hello_body(self.random, b"", self.suites)
            self._stop_retransmit()
            self.transcript += full
            if body[:2] != VERSION:
                raise DtlsError("the server does not speak DTLS 1.2")
            self.peer_random = body[2:34]
            sl = body[34]
            self.suite = struct.unpack_from(">H", body, 35 + sl)[0]
            if self.suite not in self.suites:
                raise DtlsError(f"the server chose cipher suite 0x{self.suite:04x}")
            self.state = "server_hello"
        elif mtype == HS_SERVER_KEY_EXCHANGE and self.state == "server_hello":
            self.transcript += full                             # PSK identity hint: not used
        elif mtype == HS_SERVER_HELLO_DONE and self.state == "server_hello":
            self.transcript += full
            self.master = prf(psk_premaster(self.psk), b"master secret", self.random + self.peer_random, 48)
            self.pending_keys = derive_keys(self.suite, self.master, self.random, self.peer_random, True)
            recs = self._hs(HS_CLIENT_KEY_EXCHANGE, struct.pack(">H", len(self.identity)) + self.identity)
            recs.append((CT_CCS, 0, b"\x01"))
            self.epoch_w = 1
            verify = prf(self.master, b"client finished", hashlib.sha256(self.transcript).digest(), 12)
            recs += self._hs(HS_FINISHED, verify)
            self.state = "finished_sent"
            self._start_flight(recs)
        elif mtype == HS_FINISHED and self.state == "finished_sent":
            want = prf(self.master, b"server finished", hashlib.sha256(self.transcript).digest(), 12)
            if not hmac.compare_digest(body, want):
                raise DtlsError("server Finished does not verify (wrong pre-shared key?)")
            self.keys, self.state = self.pending_keys, "connected"
            self._stop_retransmit()
            if self.done and not self.done.done():
                self.done.set_result(True)

    def _server_message(self, mtype: int, body: bytes, full: bytes, epoch: int) -> None:
        if mtype == HS_CLIENT_HELLO and self.state in ("new", "hello_done"):
            ch = parse_client_hello(body)
            self.peer_random = ch.random
            common = [s for s in self.suites if s in ch.suites]
            if not common:
                self._fail("no common cipher suite", 40)
                return
            self.suite = common[0]
            self.transcript = full
            ext = struct.pack(">HH", EXT_RENEGOTIATION_INFO, 1) + b"\x00" if ch.renegotiation_info else b""
            sh = VERSION + self.random + b"\x00" + struct.pack(">H", self.suite) + b"\x00" + (struct.pack(">H", len(ext)) + ext if ext else b"")
            recs = self._hs(HS_SERVER_HELLO, sh) + self._hs(HS_SERVER_HELLO_DONE, b"")
            self.state = "hello_done"
            self._start_flight(recs)
        elif mtype == HS_CLIENT_KEY_EXCHANGE and self.state == "hello_done":
            self.transcript += full
            n = struct.unpack_from(">H", body)[0]
            self.peer_identity = body[2:2 + n]
            psk = self.psk_lookup(self.peer_identity) if self.psk_lookup else self.psk
            if not psk:
                self._fail(f"unknown PSK identity {self.peer_identity!r}", 115)
                return
            self.master = prf(psk_premaster(psk), b"master secret", self.peer_random + self.random, 48)
            self.pending_keys = derive_keys(self.suite, self.master, self.peer_random, self.random, False)
            self.state = "key_exchanged"
        elif mtype == HS_FINISHED and self.state == "key_exchanged" and epoch == 1:
            want = prf(self.master, b"client finished", hashlib.sha256(self.transcript).digest(), 12)
            if not hmac.compare_digest(body, want):
                self._fail("client Finished does not verify (wrong pre-shared key?)", 51)
                return
            self.transcript += full
            recs = [(CT_CCS, 0, b"\x01")]
            self.epoch_w = 1
            recs += self._hs(HS_FINISHED, prf(self.master, b"server finished", hashlib.sha256(self.transcript).digest(), 12))
            self.state = "connected"
            self.keys = self.pending_keys
            self.flight = _Flight(recs)
            self._send_flight(self.flight)                      # resent if the client retransmits its last flight


# ---------------------------------------------------------------- server cookie (stateless, RFC 6347 4.2.1)
class CookieJar:
    def __init__(self):
        self.secret = os.urandom(32)

    def make(self, peer, ch_random: bytes) -> bytes:
        return hmac.new(self.secret, repr(peer).encode() + ch_random, hashlib.sha256).digest()[:16]

    def check(self, peer, ch_random: bytes, cookie: bytes) -> bool:
        return hmac.compare_digest(self.make(peer, ch_random), cookie)


def hello_verify_request(record_seq: int, client_hello_mseq: int, cookie: bytes) -> bytes:
    body = VERSION + bytes([len(cookie)]) + cookie
    return record(CT_HANDSHAKE, 0, record_seq, hs_header(HS_HELLO_VERIFY, len(body), client_hello_mseq, 0, len(body)) + body)


# ---------------------------------------------------------------- UDP endpoints
class DtlsClient:
    """A DTLS client on its own UDP socket: await connect(), then send(bytes); received data goes to on_data."""

    def __init__(self, host: str, port: int, identity: bytes, psk: bytes, timeout_s: float = 10.0, suites=SUITES):
        self.host, self.port, self.identity, self.psk, self.timeout_s, self.suites = host, port, identity, psk, timeout_s, suites
        self.transport = None
        self.conn: DtlsConnection | None = None
        self.on_data: Callable[[bytes], None] = lambda b: None
        self.on_closed: Callable[[str], None] = lambda why: None

    async def connect(self) -> None:
        loop = asyncio.get_running_loop()
        client = self

        class P(asyncio.DatagramProtocol):
            def datagram_received(self, data, addr):
                if client.conn:
                    client.conn.feed(data)

            def error_received(self, exc):
                if client.conn:
                    client.conn._fail(f"network error: {exc}", send=False)
        self.transport, _ = await loop.create_datagram_endpoint(P, remote_addr=(self.host, self.port))
        self.conn = DtlsConnection(True, self.transport.sendto, identity=self.identity, psk=self.psk, suites=self.suites)
        self.conn.on_data = lambda b: self.on_data(b)
        self.conn.on_closed = lambda why: self.on_closed(why)
        self.conn.start()
        try:
            await asyncio.wait_for(asyncio.shield(self.conn.done), self.timeout_s)
        except asyncio.TimeoutError:
            why = {"finished_sent": "the server did not accept our Finished: wrong pre-shared key or identity",
                   "hello": "no answer to ClientHello: is a DTLS server listening on this port?"}.get(self.conn.state if self.conn else "", "handshake incomplete")
            self.close()
            raise DtlsError(f"{self.host}:{self.port}: no DTLS handshake within {self.timeout_s:g} s ({why})") from None
        except DtlsError:
            self.close()
            raise

    @property
    def suite_name(self) -> str:
        return SUITE_NAMES.get(self.conn.suite, "?") if self.conn else ""

    def send(self, data: bytes) -> None:
        self.conn.send_app(data)

    def close(self) -> None:
        if self.conn:
            self.conn.close()
        if self.transport:
            self.transport.close()
            self.transport = None


class DtlsServer:
    """A DTLS server on one UDP socket, many peers. psk_lookup(identity) -> key or None. on_data(peer, bytes);
    send(peer, bytes). A peer that sends a new ClientHello (it restarted) gets a new association."""

    def __init__(self, psk_lookup: Callable[[bytes], bytes | None], suites=SUITES, idle_s: float = 3600.0):
        self.psk_lookup, self.suites, self.idle_s = psk_lookup, suites, idle_s
        self.peers: dict[tuple, DtlsConnection] = {}
        self.jar = CookieJar()
        self.transport = None
        self.on_data: Callable[[tuple, bytes], None] = lambda peer, b: None
        self.on_connected: Callable[[tuple, bytes], None] = lambda peer, identity: None
        self.on_closed: Callable[[tuple, str], None] = lambda peer, why: None
        self.hvr_seq = 0
        self.stats = {"handshakes": 0, "failed": 0, "cookies": 0}

    async def start(self, host: str, port: int) -> int:
        loop = asyncio.get_running_loop()
        server = self

        class P(asyncio.DatagramProtocol):
            def datagram_received(self, data, addr):
                server._datagram(addr, data)
        self.transport, _ = await loop.create_datagram_endpoint(P, local_addr=(host, port))
        return self.transport.get_extra_info("sockname")[1]

    def _datagram(self, peer, data: bytes) -> None:
        conn = self.peers.get(peer)
        if len(data) >= 25 and data[0] == CT_HANDSHAKE and data[3:5] == b"\x00\x00" and data[13] == HS_CLIENT_HELLO \
                and (conn is None or conn.state in ("connected", "closed")):
            try:
                ch = parse_client_hello(data[25:13 + struct.unpack_from(">H", data, 11)[0]])
            except DtlsError:
                return
            if not ch.cookie or not self.jar.check(peer, ch.random, ch.cookie):
                self.stats["cookies"] += 1
                self.hvr_seq += 1
                self.transport.sendto(hello_verify_request(int.from_bytes(data[5:11], "big"), struct.unpack_from(">H", data, 17)[0],
                                                           self.jar.make(peer, ch.random)), peer)
                return
            if conn:
                conn._stop_retransmit()
            conn = self.peers[peer] = DtlsConnection(False, lambda b, p=peer: self.transport.sendto(b, p), psk_lookup=self.psk_lookup, suites=self.suites)
            conn.mseq_recv = conn.mseq_send = struct.unpack_from(">H", data, 17)[0]   # continue the client's message numbering
            rseq = int.from_bytes(data[5:11], "big")
            conn.window[0] = (rseq - 1, 0)
            conn.seq_w[0] = rseq                                   # above the HelloVerifyRequest's record number

            def closed(why, p=peer, c=conn):
                if self.peers.get(p) is c:
                    self.peers.pop(p, None)
                if c.state != "connected":
                    self.stats["failed"] += 1
                self.on_closed(p, why)
            conn.on_closed = closed
            conn.on_data = lambda b, p=peer: self.on_data(p, b)
            conn.feed(data)
            return
        if conn is None:
            return
        before = conn.state
        conn.feed(data)
        if before != "connected" and conn.state == "connected":
            self.stats["handshakes"] += 1
            self.on_connected(peer, conn.peer_identity)

    def send(self, peer, data: bytes) -> None:
        conn = self.peers.get(peer)
        if conn is None or conn.state != "connected":
            raise DtlsError(f"no DTLS association with {peer}")
        conn.send_app(data)

    def identity_of(self, peer) -> bytes | None:
        conn = self.peers.get(peer)
        return conn.peer_identity if conn and conn.state == "connected" else None

    def close(self) -> None:
        for conn in list(self.peers.values()):
            conn.close()
        self.peers.clear()
        if self.transport:
            self.transport.close()
