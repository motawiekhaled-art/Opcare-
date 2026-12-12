"""SRT (Secure Reliable Transport, draft-sharabayko-srt) receiving side: packets, the HSv5 caller-listener handshake
(induction, conclusion, HSREQ / HSRSP, KMREQ / KMRSP, stream id), key material (PBKDF2 + AES key wrap), AES-CTR
payload decryption, ACK / ACKACK (RTT), NAK, keepalive and shutdown — and statistics for monitoring.

Opcare's own implementation; `cryptography` (Apache-2.0 / BSD) provides AES. This side only receives: it never
sends media, it acknowledges and reports loss as the protocol requires.
"""
from __future__ import annotations

import asyncio
import hashlib
import ipaddress
import os
import socket
import struct
import time
from dataclasses import dataclass, field


def no_connreset(s: socket.socket) -> None:
    """Windows only: WSAIoctl(SIO_UDP_CONNRESET, FALSE) — Python's socket.ioctl does not offer that control."""
    import sys
    if sys.platform != "win32":
        return
    try:
        import ctypes
        flag, returned = ctypes.c_uint32(0), ctypes.c_uint32(0)
        ctypes.windll.ws2_32.WSAIoctl(ctypes.c_size_t(s.fileno()), ctypes.c_uint32(0x9800000C), ctypes.byref(flag), 4, None, 0,
                                      ctypes.byref(returned), None, None)
    except Exception:                                              # noqa: BLE001 - best effort
        pass


def udp_socket(host: str, port: int, family: int = socket.AF_INET) -> socket.socket:
    """A bound UDP socket. On Windows an ICMP 'port unreachable' would otherwise make the socket's next receive fail
    (WSAECONNRESET) and stop asyncio's reading: that report is switched off (SIO_UDP_CONNRESET)."""
    s = socket.socket(family, socket.SOCK_DGRAM)
    no_connreset(s)
    s.bind((host, port))
    s.setblocking(False)
    return s

HS, KEEPALIVE, ACK, NAK, SHUTDOWN, ACKACK = 0, 1, 2, 3, 5, 6
HS_INDUCTION, HS_CONCLUSION, HS_WAVEAHAND = 1, 0xFFFFFFFF, 0
SRT_MAGIC = 0x4A17
EXT_HSREQ, EXT_HSRSP, EXT_KMREQ, EXT_KMRSP, EXT_SID = 1, 2, 3, 4, 5
FLAG_HSREQ, FLAG_KMREQ, FLAG_CONFIG = 1, 2, 4
SRT_VERSION = 0x00010503                                  # we speak like SRT 1.5.3
SRT_FLAGS = 0x01 | 0x02 | 0x04 | 0x08 | 0x10 | 0x20       # TSBPD snd / rcv, crypt, TL packet drop, periodic NAK, rexmit flag
KEYLEN_CODE = {16: 2, 24: 3, 32: 4}
REJECT = {0: "unknown", 1: "system", 2: "peer", 3: "resource", 4: "rogue", 5: "backlog", 6: "internal", 7: "closed", 8: "version",
          9: "rendezvous cookie", 10: "bad passphrase", 11: "encryption required (no passphrase given)", 12: "message API", 13: "congestion",
          14: "packet filter", 15: "group", 16: "timeout"}
KM_STATE = {0: "unsecured", 1: "securing", 2: "secured", 3: "no secret (the peer has no passphrase)", 4: "bad secret (passphrases differ)"}


class SrtError(Exception):
    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code = code


def now_us(t0: float) -> int:
    return int((time.monotonic() - t0) * 1e6) & 0xFFFFFFFF


# ------------------------------------------------------------------ packets
def control(ctype: int, info: int, ts: int, dst: int, cif: bytes = b"", subtype: int = 0) -> bytes:
    return struct.pack(">IIII", 0x80000000 | (ctype << 16) | subtype, info, ts, dst) + cif


def parse(pkt: bytes) -> dict:
    if len(pkt) < 16:
        raise SrtError("PROTOCOL_ERROR", "short SRT packet")
    w0, w1, ts, dst = struct.unpack(">IIII", pkt[:16])
    if w0 & 0x80000000:
        return {"control": True, "type": (w0 >> 16) & 0x7FFF, "subtype": w0 & 0xFFFF, "info": w1, "ts": ts, "dst": dst, "cif": pkt[16:]}
    return {"control": False, "seq": w0 & 0x7FFFFFFF, "pp": w1 >> 30, "order": (w1 >> 29) & 1, "kk": (w1 >> 27) & 3,
            "rexmit": (w1 >> 26) & 1, "msgno": w1 & 0x03FFFFFF, "ts": ts, "dst": dst, "payload": pkt[16:]}


@dataclass
class Handshake:
    version: int = 5
    encryption: int = 0
    extension: int = 0
    isn: int = 0
    mtu: int = 1500
    window: int = 8192
    hstype: int = HS_INDUCTION
    socket_id: int = 0
    cookie: int = 0
    peer_ip: bytes = b"\x00" * 16
    ext: list = field(default_factory=list)          # [(type, bytes)]

    def encode(self) -> bytes:
        cif = struct.pack(">IHHIIIIII", self.version, self.encryption, self.extension, self.isn, self.mtu, self.window,
                          self.hstype, self.socket_id, self.cookie) + self.peer_ip
        for t, body in self.ext:
            body += b"\x00" * (-len(body) % 4)
            cif += struct.pack(">HH", t, len(body) // 4) + body
        return cif

    @classmethod
    def decode(cls, cif: bytes) -> "Handshake":
        if len(cif) < 48:
            raise SrtError("PROTOCOL_ERROR", "short handshake")
        v, enc, ext, isn, mtu, win, hst, sid, ck = struct.unpack(">IHHIIIIII", cif[:32])
        h = cls(v, enc, ext, isn, mtu, win, hst, sid, ck, cif[32:48])
        i = 48
        while i + 4 <= len(cif):
            t, n = struct.unpack(">HH", cif[i:i + 4])
            h.ext.append((t, cif[i + 4:i + 4 + 4 * n]))
            i += 4 + 4 * n
        return h


def ip_field(addr: str) -> bytes:
    ip = ipaddress.ip_address(addr)
    if ip.version == 4:
        return struct.pack("<I", int(ip)) + b"\x00" * 12           # IPv4 in the first word, as libsrt writes it
    return b"".join(struct.pack("<I", int.from_bytes(ip.packed[k:k + 4], "big")) for k in range(0, 16, 4))


def sid_encode(s: str) -> bytes:
    b = s.encode()
    b += b"\x00" * (-len(b) % 4)
    return b"".join(b[k:k + 4][::-1] for k in range(0, len(b), 4))     # each 32-bit word byte-swapped


def sid_decode(b: bytes) -> str:
    return b"".join(b[k:k + 4][::-1] for k in range(0, len(b), 4)).rstrip(b"\x00").decode("utf-8", "replace")


# ------------------------------------------------------------------ key material and AES-CTR
def kek(passphrase: str, salt: bytes, keylen: int) -> bytes:
    return hashlib.pbkdf2_hmac("sha1", passphrase.encode(), salt[-8:], 2048, keylen)


def km_message(sek: bytes, salt: bytes, passphrase: str, kk: int = 1) -> bytes:
    from cryptography.hazmat.primitives.keywrap import aes_key_wrap
    wrapped = aes_key_wrap(kek(passphrase, salt, len(sek)), sek)
    return bytes([0x12, 0x20, 0x29, kk, 0, 0, 0, 0, 2, 0, 2, 0, 0, 0, 4, len(sek) // 4]) + salt + wrapped


def km_parse(km: bytes, passphrase: str) -> tuple[int, bytes, bytes]:
    """-> (kk, salt, SEK of the first key) — raises SrtError for a wrong passphrase."""
    from cryptography.hazmat.primitives.keywrap import InvalidUnwrap, aes_key_unwrap
    if len(km) < 16 or km[0] != 0x12 or km[1:3] != b"\x20\x29":
        raise SrtError("PROTOCOL_ERROR", "not an SRT key material message")
    kk, slen, klen = km[3] & 3, km[14] * 4, km[15] * 4
    salt = km[16:16 + slen]
    wrapped = km[16 + slen:]
    try:
        keys = aes_key_unwrap(kek(passphrase, salt, klen), wrapped)
    except InvalidUnwrap:
        raise SrtError("AUTH_FAILED", "passphrases differ (key material cannot be unwrapped)") from None
    return kk, salt, keys[:klen]


def ctr(sek: bytes, salt: bytes, seq: int, data: bytes) -> bytes:
    from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes
    iv = bytearray(16)
    iv[10:14] = struct.pack(">I", seq)
    for k in range(14):
        iv[k] ^= salt[k]
    c = Cipher(algorithms.AES(sek), modes.CTR(bytes(iv))).encryptor()
    return c.update(data) + c.finalize()


# ------------------------------------------------------------------ the receiving connection
@dataclass
class Stats:
    started: float = field(default_factory=time.monotonic)
    packets: int = 0
    bytes: int = 0
    lost: int = 0                 # sequence gaps seen
    retransmitted: int = 0        # packets with the R flag
    recovered: int = 0            # gaps later filled
    dropped: int = 0              # never recovered (past the latency window)
    nak_sent: int = 0
    rtt_us: float = 100000.0
    rtt_var_us: float = 50000.0
    decrypt_errors: int = 0
    window: list = field(default_factory=list)   # (time, packets, lost, bytes) samples

    def snapshot(self) -> None:
        self.window.append((time.monotonic(), self.packets, self.lost, self.bytes))
        if len(self.window) > 120:
            del self.window[:20]


class Receiver(asyncio.DatagramProtocol):
    """One SRT connection, receiving. on_payload(bytes) gets the (decrypted) payload in arrival order."""

    def __init__(self, on_payload, passphrase: str | None = None, keylen: int = 16, latency_ms: int = 120, stream_id: str | None = None,
                 guard=None, allowed_senders: list | None = None):
        self.on_payload = on_payload
        self.guard = guard
        self.allowed = [ipaddress.ip_network(n, strict=False) for n in (allowed_senders or [])]
        self.refused_senders: dict[str, int] = {}
        self.passphrase, self.keylen, self.latency_ms, self.stream_id = passphrase, keylen, latency_ms, stream_id
        self.t0 = time.monotonic()
        self.my_id = int.from_bytes(os.urandom(4), "big") & 0x3FFFFFFF | 1
        self.peer_id = 0
        self.transport = None
        self.addr = None
        self.state = "init"
        self.hs_wait: asyncio.Future | None = None
        self.sek: bytes | None = None
        self.salt: bytes | None = None
        self.peer_version = None
        self.peer_flags = 0
        self.peer_latency_ms = None
        self.next_seq: int | None = None
        self.missing: dict[int, float] = {}
        self.pending: dict[int, bytes] = {}
        self.deliver_seq: int | None = None
        self.ack_no = 0
        self.acks: dict[int, float] = {}
        self.stats = Stats()
        self.last_rx = time.monotonic()
        self.closed_reason: str | None = None
        self.listener = False
        self.cookie_secret = os.urandom(16)
        self.encrypted = False
        self.tasks: list[asyncio.Task] = []
        self.km_state: int | None = None

    # ---------------------------------------------------------- asyncio
    def connection_made(self, transport):
        self.transport = transport

    def error_received(self, exc):
        if self.hs_wait and not self.hs_wait.done():
            self.hs_wait.set_exception(SrtError("CONN_REFUSED", f"{exc}"))

    def _send(self, data: bytes) -> None:
        if self.guard is not None:                                 # control packets only: this side never sends media
            name = {HS: "HANDSHAKE", KEEPALIVE: "KEEPALIVE", ACK: "ACK", NAK: "NAK", SHUTDOWN: "SHUTDOWN", ACKACK: "ACKACK"}.get(
                (struct.unpack(">I", data[:4])[0] >> 16) & 0x7FFF, "DATA") if data[0] & 0x80 else "DATA"
            self.guard.check(name)
        if self.transport is not None and self.addr is not None:
            self.transport.sendto(data, self.addr)

    def datagram_received(self, data: bytes, addr) -> None:
        try:
            p = parse(data)
        except SrtError:
            return
        if self.listener and self.state in ("init", "induced") and p["control"] and p["type"] == HS:
            if self.allowed and not any(ipaddress.ip_address(addr[0].split("%")[0]) in n for n in self.allowed):
                self.refused_senders[addr[0]] = self.refused_senders.get(addr[0], 0) + 1     # 2 rule 4: dropped, not answered
                return
            self.addr = addr
            self._listener_hs(p)
            return
        if addr != self.addr and not (self.addr and addr[0] == self.addr[0] and self.state == "caller-hs"):
            return
        self.last_rx = time.monotonic()
        if p["control"]:
            self._control(p)
        elif self.state == "connected":
            self._data(p)

    # ---------------------------------------------------------- handshake (caller)
    async def call(self, host: str, port: int, timeout: float) -> None:
        loop = asyncio.get_running_loop()
        infos = await loop.getaddrinfo(host, port, type=socket.SOCK_DGRAM)
        if not infos:
            raise SrtError("ADDR_INVALID", f"cannot resolve {host}")
        fam, _, _, _, sa = infos[0]
        self.transport, _ = await loop.create_datagram_endpoint(lambda: self, sock=udp_socket("::" if fam == socket.AF_INET6 else "0.0.0.0", 0, fam))
        self.addr = sa[:2]
        self.state = "caller-hs"
        isn = int.from_bytes(os.urandom(4), "big") & 0x7FFFFFFF
        ind = Handshake(4, 0, 2, isn, 1500, 8192, HS_INDUCTION, self.my_id, 0, ip_field(sa[0]))
        r = await self._hs_exchange(control(HS, 0, now_us(self.t0), 0, ind.encode()), timeout)
        if r.version != 5 or r.extension != SRT_MAGIC:
            raise SrtError("PROTOCOL_ERROR", f"the peer does not speak SRT HSv5 (version {r.version})")
        ext = [(EXT_HSREQ, struct.pack(">IIHH", SRT_VERSION, SRT_FLAGS, self.latency_ms, self.latency_ms))]
        flags = FLAG_HSREQ
        if self.passphrase:
            self.sek, self.salt = os.urandom(self.keylen), os.urandom(16)
            ext.append((EXT_KMREQ, km_message(self.sek, self.salt, self.passphrase)))
            flags |= FLAG_KMREQ
            self.encrypted = True
        if self.stream_id:
            ext.append((EXT_SID, sid_encode(self.stream_id)))
            flags |= FLAG_CONFIG
        con = Handshake(5, KEYLEN_CODE[self.keylen] if self.passphrase else 0, flags, isn, 1500, 8192, HS_CONCLUSION, self.my_id, r.cookie,
                        ip_field(sa[0]), ext)
        r = await self._hs_exchange(control(HS, 0, now_us(self.t0), 0, con.encode()), timeout)
        if 1000 <= r.hstype < 2000:
            reason = REJECT.get(r.hstype - 1000, str(r.hstype - 1000))
            raise SrtError("AUTH_FAILED" if r.hstype - 1000 in (10, 11) else "CONN_REFUSED", f"the peer rejected the connection: {reason}")
        if r.hstype != HS_CONCLUSION:
            raise SrtError("PROTOCOL_ERROR", f"unexpected handshake type {r.hstype}")
        self.peer_id = r.socket_id
        self._peer_ext(r)
        if self.passphrase and self.km_state not in (None, 2):
            raise SrtError("AUTH_FAILED", f"key material: {KM_STATE.get(self.km_state, self.km_state)}")
        if not self.passphrase and r.encryption:
            raise SrtError("AUTH_FAILED", "the stream is encrypted: a passphrase is needed")
        self.next_seq = r.isn
        self._connected()

    async def _hs_exchange(self, pkt: bytes, timeout: float) -> Handshake:
        self.hs_wait = asyncio.get_running_loop().create_future()
        end = time.monotonic() + timeout
        while True:
            self._send(pkt)
            try:
                return await asyncio.wait_for(asyncio.shield(self.hs_wait), min(0.25, max(0.01, end - time.monotonic())))
            except asyncio.TimeoutError:
                if time.monotonic() >= end:
                    raise SrtError("CONN_TIMEOUT", f"no SRT handshake answer from {self.addr[0]}:{self.addr[1]}") from None

    def _peer_ext(self, h: Handshake) -> None:
        for t, body in h.ext:
            if t in (EXT_HSRSP, EXT_HSREQ) and len(body) >= 12:
                self.peer_version, self.peer_flags, rcv, snd = struct.unpack(">IIHH", body[:12])
                self.peer_latency_ms = max(rcv, snd, self.latency_ms)
            elif t == EXT_KMRSP:
                if len(body) == 4:
                    self.km_state = struct.unpack(">I", body)[0]
                else:
                    self.km_state = 2
            elif t == EXT_SID and self.listener:
                self.stream_id = sid_decode(body)

    # ---------------------------------------------------------- handshake (listener)
    def _cookie(self) -> int:
        return int.from_bytes(hashlib.sha256(self.cookie_secret + repr(self.addr).encode()).digest()[:4], "big")

    def _listener_hs(self, p: dict) -> None:
        h = Handshake.decode(p["cif"])
        if h.hstype == HS_INDUCTION:
            r = Handshake(5, 0, SRT_MAGIC, h.isn, 1500, 8192, HS_INDUCTION, self.my_id, self._cookie(), ip_field(self.addr[0]))
            self._send(control(HS, 0, now_us(self.t0), h.socket_id, r.encode()))
            self.state = "induced"
            return
        if h.hstype != HS_CONCLUSION or h.cookie != self._cookie():
            return
        self.peer_id = h.socket_id
        self._peer_ext(h)
        ext = [(EXT_HSRSP, struct.pack(">IIHH", SRT_VERSION, SRT_FLAGS, max(self.latency_ms, self.peer_latency_ms or 0), 0))]
        km = next((b for t, b in h.ext if t == EXT_KMREQ), None)
        reject = None
        if km is not None:
            if not self.passphrase:
                ext.append((EXT_KMRSP, struct.pack(">I", 3)))
                reject = 11
            else:
                try:
                    _, self.salt, self.sek = km_parse(km, self.passphrase)
                    self.encrypted = True
                    ext.append((EXT_KMRSP, km))
                except SrtError:
                    ext.append((EXT_KMRSP, struct.pack(">I", 4)))
                    reject = 10
        elif self.passphrase:
            reject = 11
        r = Handshake(5, h.encryption, FLAG_HSREQ | (FLAG_KMREQ if km is not None else 0), h.isn, 1500, 8192,
                      1000 + reject if reject is not None else HS_CONCLUSION, self.my_id, 0, ip_field(self.addr[0]), ext)
        self._send(control(HS, 0, now_us(self.t0), self.peer_id, r.encode()))
        if reject is not None:
            self.closed_reason = f"rejected the caller: {REJECT[reject]}"
            self.state = "init"
            return
        self.next_seq = h.isn
        self._connected()

    async def listen(self, host: str, port: int) -> None:
        loop = asyncio.get_running_loop()
        if self.guard is not None:
            self.guard.check("LISTEN")
        self.listener = True
        self.transport, _ = await loop.create_datagram_endpoint(lambda: self, sock=udp_socket(host, port, socket.AF_INET6 if ":" in host else socket.AF_INET))

    # ---------------------------------------------------------- connected
    def _connected(self) -> None:
        self.state = "connected"
        self.stats = Stats()
        self.last_rx = time.monotonic()
        if self.hs_wait and not self.hs_wait.done():
            self.hs_wait.cancel()
        self.connected_at = time.monotonic()
        self.connections = getattr(self, "connections", 0) + 1
        self.tasks.append(asyncio.ensure_future(self._timers()))

    async def _timers(self) -> None:
        tick = 0
        while self.state == "connected":
            await asyncio.sleep(0.01)
            tick += 1
            self._ack()
            if tick % 2 == 0:
                self._nak()
            if tick % 100 == 0:
                self.stats.snapshot()
                self._send(control(KEEPALIVE, 0, now_us(self.t0), self.peer_id))
            if time.monotonic() - self.last_rx > 5:
                self.state, self.closed_reason = "broken", "no packets for 5 s"
                self.peer_gone()

    def _ack(self) -> None:
        if self.next_seq is None:
            return
        upto = min(self.missing) if self.missing else self.next_seq
        self.ack_no = (self.ack_no + 1) & 0x7FFFFFFF
        self.acks[self.ack_no] = time.monotonic()
        if len(self.acks) > 200:
            for k in sorted(self.acks)[:100]:
                del self.acks[k]
        rate = self._rate()
        cif = struct.pack(">IIIIIII", upto & 0x7FFFFFFF, int(self.stats.rtt_us), int(self.stats.rtt_var_us), 8192, int(rate[0]), int(rate[0]), int(rate[1]))
        self._send(control(ACK, self.ack_no, now_us(self.t0), self.peer_id, cif))

    def _rate(self) -> tuple[float, float]:
        w = self.stats.window
        if len(w) >= 2:
            (t1, p1, _, b1), (t2, p2, _, b2) = w[-min(len(w), 5)], w[-1]
            if t2 > t1:
                return (p2 - p1) / (t2 - t1), (b2 - b1) / (t2 - t1)
        return 0.0, 0.0

    def _nak(self) -> None:
        if not self.missing:
            return
        now = time.monotonic()
        lat = (self.peer_latency_ms or self.latency_ms) / 1000
        for s in [s for s, t in self.missing.items() if now - t > lat + 0.1]:
            del self.missing[s]                                         # too late: dropped
            self.stats.dropped += 1
        self._deliver()
        if not self.missing:
            return
        seqs = sorted(self.missing)[:200]
        out, i = b"", 0
        while i < len(seqs):
            j = i
            while j + 1 < len(seqs) and seqs[j + 1] == seqs[j] + 1:
                j += 1
            out += struct.pack(">I", seqs[i]) if i == j else struct.pack(">II", 0x80000000 | seqs[i], seqs[j])
            i = j + 1
        self.stats.nak_sent += 1
        self._send(control(NAK, 0, now_us(self.t0), self.peer_id, out))

    def _control(self, p: dict) -> None:
        t = p["type"]
        if t == HS:
            if self.hs_wait and not self.hs_wait.done():
                try:
                    self.hs_wait.set_result(Handshake.decode(p["cif"]))
                except SrtError as e:
                    self.hs_wait.set_exception(e)
            return
        if t == ACKACK:
            sent = self.acks.pop(p["info"], None)
            if sent is not None:
                rtt = (time.monotonic() - sent) * 1e6
                self.stats.rtt_var_us = 0.75 * self.stats.rtt_var_us + 0.25 * abs(self.stats.rtt_us - rtt)
                self.stats.rtt_us = 0.875 * self.stats.rtt_us + 0.125 * rtt
        elif t == SHUTDOWN:
            self.state, self.closed_reason = "closed", "the peer closed the connection"
            self.peer_gone()
        elif t == KEEPALIVE:
            self._send(control(KEEPALIVE, 0, now_us(self.t0), self.peer_id))

    def _data(self, p: dict) -> None:
        s = self.stats
        seq = p["seq"]
        s.packets += 1
        s.bytes += len(p["payload"]) + 16
        if p["rexmit"]:
            s.retransmitted += 1
        if seq in self.missing:
            del self.missing[seq]
            s.recovered += 1
        elif self.next_seq is not None:
            gap = (seq - self.next_seq) & 0x7FFFFFFF
            if gap >= 0x40000000:                                # older than expected and not missing: a duplicate
                return
            if gap:
                now = time.monotonic()
                for k in range(min(gap, 100000)):
                    self.missing[(self.next_seq + k) & 0x7FFFFFFF] = now
                s.lost += gap
            self.next_seq = (seq + 1) & 0x7FFFFFFF
        payload = p["payload"]
        if p["kk"]:
            if not self.sek:
                s.decrypt_errors += 1
                return
            payload = ctr(self.sek, self.salt, seq, payload)
        if self.deliver_seq is None:
            self.deliver_seq = seq
        self.pending[seq] = payload
        self._deliver()

    def _deliver(self) -> None:
        """Hand payloads on in sequence order, as a receiver's buffer does: a missing packet holds the ones after it
        until it is retransmitted or its latency window has passed (then it is skipped: dropped)."""
        while self.deliver_seq is not None:
            d = self.deliver_seq
            if d in self.pending:
                self.on_payload(self.pending.pop(d))
            elif d in self.missing or d == self.next_seq:
                return                                           # waiting for a retransmission, or for new packets
            self.deliver_seq = (d + 1) & 0x7FFFFFFF               # (otherwise it was dropped: skip it)

    def peer_gone(self) -> None:
        """A listener goes back to waiting for the next caller; a caller is finished."""
        if self.listener:
            self.state, self.addr, self.next_seq, self.sek, self.encrypted = "init", None, None, None, False
            self.missing.clear()
            self.pending.clear()
            self.deliver_seq = None

    def close(self) -> None:
        if self.state == "connected":
            self._send(control(SHUTDOWN, 0, now_us(self.t0), self.peer_id, b"\x00\x00\x00\x00"))
        self.state = "closed"
        for t in self.tasks:
            t.cancel()
        if self.transport is not None:
            self.transport.close()
            self.transport = None
