"""IPMI 2.0 over LAN (RMCP+): packet framing, the RAKP session handshake, integrity (HMAC-SHA1-96 / HMAC-SHA256-128)
and confidentiality (AES-CBC-128), IPMI message framing, SDR record and sensor-reading decoding.

Opcare's own implementation from the IPMI v2.0 rev. 1.1 specification (sections 13 and 22, 33-36, 43). The only
library used is `cryptography` (Apache-2.0 / BSD) for AES. Cipher suites 3 (SHA-1) and 17 (SHA-256).
"""
from __future__ import annotations

import asyncio
import hashlib
import hmac
import os
import struct
from dataclasses import dataclass, field

RMCP = b"\x06\x00\xff\x07"
PT_IPMI, PT_OPEN_REQ, PT_OPEN_RSP, PT_RAKP1, PT_RAKP2, PT_RAKP3, PT_RAKP4 = 0x00, 0x10, 0x11, 0x12, 0x13, 0x14, 0x15
NETFN_CHASSIS, NETFN_SE, NETFN_APP, NETFN_STORAGE, NETFN_DCMI = 0x00, 0x04, 0x06, 0x0A, 0x2C
BMC_ADDR, CONSOLE_ADDR = 0x20, 0x81
PRIV = {"callback": 1, "user": 2, "operator": 3, "administrator": 4}
# cipher suite -> (auth alg, integrity alg, confidentiality alg, hash, auth code length, integrity code length)
SUITES = {3: (1, 1, 1, hashlib.sha1, 12, 12), 17: (3, 4, 1, hashlib.sha256, 16, 16)}
COMPLETION = {0x00: "OK", 0xC0: "node busy", 0xC1: "invalid command", 0xC2: "invalid for this LUN", 0xC3: "timeout", 0xC5: "reservation cancelled",
              0xC9: "parameter out of range", 0xCA: "cannot return that many bytes", 0xCB: "not present", 0xCC: "invalid data field",
              0xCD: "illegal for this sensor / record", 0xCE: "response could not be provided", 0xD3: "destination unavailable",
              0xD4: "insufficient privilege", 0xD5: "not supported in present state", 0xFF: "unspecified error"}


class IpmiError(Exception):
    def __init__(self, code: str, message: str, cc: int | None = None):
        super().__init__(message)
        self.code, self.cc = code, cc


def checksum(data: bytes) -> int:
    return (-sum(data)) & 0xFF


def ipmi_request(netfn: int, cmd: int, data: bytes, seq: int, rs_addr: int = BMC_ADDR, rq_addr: int = CONSOLE_ADDR) -> bytes:
    h = bytes([rs_addr, netfn << 2])
    body = bytes([rq_addr, (seq & 0x3F) << 2, cmd]) + data
    return h + bytes([checksum(h)]) + body + bytes([checksum(body)])


def ipmi_response_parse(msg: bytes) -> tuple[int, int, int, int, bytes]:
    """-> (netfn, seq, cmd, completion code, data). Raises IpmiError on bad checksums."""
    if len(msg) < 8 or checksum(msg[:2]) != msg[2] or checksum(msg[3:-1]) != msg[-1]:
        raise IpmiError("PROTOCOL_ERROR", "IPMI message checksum or length error")
    return msg[1] >> 2, msg[4] >> 2, msg[5], msg[6], msg[7:-1]


def ipmi_request_parse(msg: bytes) -> tuple[int, int, int, bytes, int]:
    """(server side) -> (netfn, seq, cmd, data, rq_addr)."""
    if len(msg) < 7 or checksum(msg[:2]) != msg[2] or checksum(msg[3:-1]) != msg[-1]:
        raise IpmiError("PROTOCOL_ERROR", "IPMI message checksum or length error")
    return msg[1] >> 2, msg[4] >> 2, msg[5], msg[6:-1], msg[3]


def ipmi_response(netfn: int, seq: int, cmd: int, cc: int, data: bytes, rq_addr: int = CONSOLE_ADDR, rs_addr: int = BMC_ADDR) -> bytes:
    h = bytes([rq_addr, ((netfn | 1) << 2)])
    body = bytes([rs_addr, (seq & 0x3F) << 2, cmd, cc]) + data
    return h + bytes([checksum(h)]) + body + bytes([checksum(body)])


def v15_packet(msg: bytes) -> bytes:
    """A session-less IPMI v1.5 packet (Get Channel Authentication Capabilities before any session)."""
    return RMCP + b"\x00" + b"\x00" * 8 + bytes([len(msg)]) + msg


# ------------------------------------------------------------------ RMCP+ session crypto
@dataclass
class Keys:
    suite: int
    sik: bytes
    k1: bytes
    k2: bytes

    @property
    def hash(self):
        return SUITES[self.suite][3]

    @property
    def icv_len(self) -> int:
        return SUITES[self.suite][5]


def derive(suite: int, kg: bytes, rm: bytes, rc: bytes, role: int, user: bytes) -> Keys:
    hf = SUITES[suite][3]
    sik = hmac.new(kg, rm + rc + bytes([role, len(user)]) + user, hf).digest()
    return Keys(suite, sik, hmac.new(sik, b"\x01" * 20, hf).digest(), hmac.new(sik, b"\x02" * 20, hf).digest())   # Const 1 / 2: 20 bytes (13.32)


def pad_key(secret: bytes) -> bytes:
    return (secret + b"\x00" * 20)[:max(20, len(secret))] if len(secret) <= 20 else secret


def encrypt(keys: Keys, payload: bytes) -> bytes:
    from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes
    n = (16 - (len(payload) + 1) % 16) % 16
    plain = payload + bytes(range(1, n + 1)) + bytes([n])
    iv = os.urandom(16)
    enc = Cipher(algorithms.AES(keys.k2[:16]), modes.CBC(iv)).encryptor()
    return iv + enc.update(plain) + enc.finalize()


def decrypt(keys: Keys, data: bytes) -> bytes:
    from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes
    if len(data) < 32 or len(data) % 16:
        raise IpmiError("PROTOCOL_ERROR", "encrypted payload length")
    dec = Cipher(algorithms.AES(keys.k2[:16]), modes.CBC(data[:16])).decryptor()
    plain = dec.update(data[16:]) + dec.finalize()
    n = plain[-1]
    if n > 15:
        raise IpmiError("PROTOCOL_ERROR", "confidentiality pad")
    return plain[:-1 - n]


def v20_packet(ptype: int, session_id: int, seq: int, payload: bytes, keys: Keys | None = None) -> bytes:
    """An RMCP+ packet; with keys: encrypted (AES-CBC-128) and authenticated (HMAC-..-96/128)."""
    if keys is not None and ptype == PT_IPMI:
        payload = encrypt(keys, payload)
        ptype |= 0xC0
    sess = bytes([0x06, ptype]) + struct.pack("<IIH", session_id, seq, len(payload)) + payload
    if keys is not None and ptype & 0x40:
        pad = (4 - (len(sess) + 2) % 4) % 4
        sess += b"\xff" * pad + bytes([pad, 0x07])
        sess += hmac.new(keys.k1, sess, keys.hash).digest()[:keys.icv_len]
    return RMCP + sess


def parse_packet(pkt: bytes, keys: Keys | None = None) -> tuple[str, int, int, int, bytes]:
    """-> (format "v15"|"v20", payload type, session id, sequence, payload)."""
    if len(pkt) < 5 or pkt[:4] != RMCP:
        raise IpmiError("PROTOCOL_ERROR", "not an RMCP / IPMI packet")
    if pkt[4] != 0x06:                                               # IPMI v1.5 session header
        auth = pkt[4]
        seq, sid = struct.unpack("<II", pkt[5:13])
        off = 13 + (16 if auth else 0)
        n = pkt[off]
        return "v15", PT_IPMI, sid, seq, pkt[off + 1:off + 1 + n]
    ptype = pkt[5]
    sid, seq, n = struct.unpack("<IIH", pkt[6:16])
    payload = pkt[16:16 + n]
    if ptype & 0x40:
        if keys is None:
            raise IpmiError("PROTOCOL_ERROR", "authenticated packet outside a session")
        body = pkt[4:len(pkt) - keys.icv_len]
        if not hmac.compare_digest(hmac.new(keys.k1, body, keys.hash).digest()[:keys.icv_len], pkt[len(pkt) - keys.icv_len:]):
            raise IpmiError("AUTH_FAILED", "integrity check failed")
    if ptype & 0x80:
        if keys is None:
            raise IpmiError("PROTOCOL_ERROR", "encrypted packet outside a session")
        payload = decrypt(keys, payload)
    return "v20", ptype & 0x3F, sid, seq, payload


# ------------------------------------------------------------------ SDR and sensor readings
UNITS = {0: "", 1: "°C", 2: "°F", 3: "K", 4: "V", 5: "A", 6: "W", 7: "J", 8: "C", 9: "VA", 10: "nit", 11: "lm", 12: "lx", 13: "cd", 14: "kPa",
         15: "psi", 16: "N", 17: "CFM", 18: "RPM", 19: "Hz", 20: "µs", 21: "ms", 22: "s", 23: "min", 24: "h", 25: "d", 26: "week", 41: "mm", 42: "cm",
         43: "m"}
SENSOR_TYPES = {0x01: "Temperature", 0x02: "Voltage", 0x03: "Current", 0x04: "Fan", 0x05: "Physical Security", 0x07: "Processor", 0x08: "Power Supply",
                0x09: "Power Unit", 0x0B: "Other Units", 0x0C: "Memory", 0x0D: "Drive Slot", 0x0F: "System Firmware Progress", 0x10: "Event Logging Disabled",
                0x12: "System Event", 0x13: "Critical Interrupt", 0x14: "Button / Switch", 0x15: "Module / Board", 0x19: "Chip Set", 0x1D: "System Boot Initiated",
                0x20: "OS Stop / Shutdown", 0x21: "Slot / Connector", 0x22: "System ACPI Power State", 0x23: "Watchdog 2", 0x25: "Entity Presence",
                0x28: "Management Subsystem Health", 0x29: "Battery", 0x2B: "Version Change", 0x2C: "FRU State"}


@dataclass
class Sdr:
    record_id: int
    type: int
    name: str
    owner: int = BMC_ADDR
    lun: int = 0
    number: int = 0
    entity: tuple = (0, 0)
    sensor_type: int = 0
    event_type: int = 0
    analog: int = 3                  # 0 unsigned, 1 one's complement, 2 two's complement, 3 no analog reading
    units: str = ""
    linearization: int = 0
    m: int = 1
    b: int = 0
    b_exp: int = 0
    r_exp: int = 0
    thresholds: dict = field(default_factory=dict)

    @property
    def threshold_based(self) -> bool:
        return self.event_type == 0x01

    def convert(self, raw: int) -> float | None:
        if self.type != 0x01 or self.analog == 3:
            return None
        if self.analog == 1 and raw & 0x80:
            x = -((~raw) & 0x7F)
        elif self.analog == 2 and raw & 0x80:
            x = raw - 256
        else:
            x = raw
        y = (self.m * x + self.b * 10 ** self.b_exp) * 10 ** self.r_exp
        if self.linearization == 1:                                   # ln
            import math
            y = math.log(y) if y > 0 else None
        return round(y, 6) if y is not None else None


def _s10(lo: int, hi: int) -> int:
    v = lo | ((hi & 0xC0) << 2)
    return v - 1024 if v & 0x200 else v


def _s4(v: int) -> int:
    return v - 16 if v & 0x8 else v


def parse_sdr(rec: bytes) -> Sdr | None:
    """One SDR record (header included) -> Sdr; None for record types without a sensor (locators, OEM)."""
    if len(rec) < 5:
        return None
    rid, rtype = struct.unpack("<H", rec[:2])[0], rec[3]
    b = rec   # 0-based: offset n = spec byte n+1
    if rtype == 0x01 and len(rec) >= 48:
        s = Sdr(rid, 1, _idstr(rec, 47), b[5], b[6] & 0x3, b[7], (b[8], b[9]), b[12], b[13])
        s.analog = b[20] >> 6
        mod = b[22]
        s.units = "%" if b[20] & 0x01 else UNITS.get(b[21], f"unit {b[21]}") + (f"/{UNITS.get(mod, '')}" if (b[20] >> 1) & 0x3 == 1 and mod else "")
        s.linearization = b[23] & 0x7F
        s.m = _s10(b[24], b[25])
        s.b = _s10(b[26], b[27])
        s.r_exp, s.b_exp = _s4(b[29] >> 4), _s4(b[29] & 0x0F)
        readable = b[18] | (b[19] << 8)                                # readable threshold mask (bits 0-5)
        for bit, name, off in ((5, "upper_non_recoverable", 36), (4, "upper_critical", 37), (3, "upper_non_critical", 38),
                               (2, "lower_non_recoverable", 39), (1, "lower_critical", 40), (0, "lower_non_critical", 41)):
            if s.threshold_based and readable & (1 << bit):
                s.thresholds[name] = s.convert(b[off])
        return s
    if rtype == 0x02 and len(rec) >= 32:
        return Sdr(rid, 2, _idstr(rec, 31), b[5], b[6] & 0x3, b[7], (b[8], b[9]), b[12], b[13])
    return None


def _idstr(rec: bytes, off: int) -> str:
    if off >= len(rec):
        return ""
    tl = rec[off]
    n = tl & 0x1F
    raw = rec[off + 1:off + 1 + n]
    return raw.decode("latin-1").rstrip("\x00 ").strip() if (tl >> 6) == 3 else raw.hex()


THRESH_BITS = ["lower_non_critical", "lower_critical", "lower_non_recoverable", "upper_non_critical", "upper_critical", "upper_non_recoverable"]


def threshold_state(bits: int) -> str:
    for i, name in ((5, "upper_non_recoverable"), (2, "lower_non_recoverable"), (4, "upper_critical"), (1, "lower_critical"),
                    (3, "upper_non_critical"), (0, "lower_non_critical")):
        if bits & (1 << i):
            return name
    return "ok"


# ------------------------------------------------------------------ the client session
class Session:
    """One RMCP+ session to a BMC over UDP. Every request passes the owner's read-only guard first."""

    def __init__(self, host: str, port: int, user: str, password: str, kg: str | None = None, privilege: str = "user",
                 suites: tuple = (17, 3), timeout: float = 2.0, retries: int = 2, guard=None):
        self.host, self.port, self.user, self.password = host, port, user.encode(), password.encode()
        self.kg = kg.encode() if kg else None
        self.privilege, self.suites, self.timeout, self.retries = privilege, suites, timeout, retries
        self.guard = guard
        self.transport = None
        self.queue: asyncio.Queue = asyncio.Queue()
        self.keys: Keys | None = None
        self.sid_bmc = 0
        self.sid_me = 0
        self.seq = 0
        self.rq_seq = 0
        self.suite = None
        self.lock = asyncio.Lock()
        self.round_trips = 0

    class _Proto(asyncio.DatagramProtocol):
        def __init__(self, q):
            self.q = q

        def datagram_received(self, data, addr):
            self.q.put_nowait(data)

        def error_received(self, exc):
            self.q.put_nowait(exc)

    def _check(self, verb: str) -> None:
        if self.guard is not None:
            self.guard.check(verb)

    async def _exchange(self, pkt: bytes, accept) -> bytes:
        for attempt in range(self.retries + 1):
            while not self.queue.empty():
                self.queue.get_nowait()
            self.transport.sendto(pkt)
            self.round_trips += 1
            end = asyncio.get_running_loop().time() + self.timeout
            while True:
                left = end - asyncio.get_running_loop().time()
                if left <= 0:
                    break
                try:
                    data = await asyncio.wait_for(self.queue.get(), left)
                except asyncio.TimeoutError:
                    break
                if isinstance(data, Exception):
                    raise IpmiError("CONN_REFUSED", f"{self.host}:{self.port}: {data}")
                try:
                    r = accept(data)
                except IpmiError:
                    raise
                except Exception:                                    # noqa: BLE001 — not ours, keep waiting
                    continue
                if r is not None:
                    return r
        raise IpmiError("CONN_TIMEOUT", f"no answer from {self.host}:{self.port} (UDP)")

    async def open(self) -> None:
        loop = asyncio.get_running_loop()
        try:
            self.transport, _ = await loop.create_datagram_endpoint(lambda: self._Proto(self.queue), remote_addr=(self.host, self.port))
        except OSError as e:
            raise IpmiError("CONN_REFUSED", f"{self.host}:{self.port}: {e}") from None
        try:
            await self._handshake()
        except BaseException:
            self.transport.close()
            self.transport = None
            raise

    async def _handshake(self) -> None:
        # Get Channel Authentication Capabilities (session-less, v1.5 framing, asking for the v2.0 data)
        self._check("GET_CHANNEL_AUTH_CAPABILITIES")
        priv = PRIV[self.privilege]
        req = ipmi_request(NETFN_APP, 0x38, bytes([0x8E, priv]), 0)
        rsp = await self._exchange(v15_packet(req), lambda d: parse_packet(d)[4])
        _, _, _, cc, data = ipmi_response_parse(rsp)
        if cc != 0:
            raise IpmiError("PROTOCOL_ERROR", f"Get Channel Authentication Capabilities: {COMPLETION.get(cc, hex(cc))}", cc)
        if len(data) < 4 or not data[1] & 0x80 or not data[3] & 0x02:
            raise IpmiError("OP_UNSUPPORTED", "the BMC does not offer IPMI v2.0 / RMCP+ (only IPMI v1.5, which is not supported)")
        last: IpmiError | None = None
        for suite in self.suites:
            try:
                await self._rakp(suite, priv)
                self.suite = suite
                return
            except IpmiError as e:
                last = e
                if e.code in ("AUTH_FAILED", "CONN_TIMEOUT", "CONN_REFUSED"):
                    raise
        raise last or IpmiError("PROTOCOL_ERROR", "no cipher suite accepted")

    async def _rakp(self, suite: int, priv: int) -> None:
        a, i, c, hf, alen, ilen = SUITES[suite]
        self.sid_me = int.from_bytes(os.urandom(4), "little") | 1
        tag = os.urandom(1)[0]
        self._check("OPEN_SESSION")
        body = bytes([tag, priv, 0, 0]) + struct.pack("<I", self.sid_me) + bytes([0, 0, 0, 8, a, 0, 0, 0, 1, 0, 0, 8, i, 0, 0, 0, 2, 0, 0, 8, c, 0, 0, 0])

        def want(pt):
            def f(d):
                fmt, ptype, _, _, payload = parse_packet(d)
                return payload if ptype == pt and payload[0] == tag else None
            return f
        r = await self._exchange(v20_packet(PT_OPEN_REQ, 0, 0, body), want(PT_OPEN_RSP))
        if r[1] != 0:
            raise IpmiError("OP_UNSUPPORTED" if r[1] in (0x11, 0x12, 0x13) else "PROTOCOL_ERROR",
                            f"Open Session: status 0x{r[1]:02x} (cipher suite {suite})")
        self.sid_bmc = struct.unpack("<I", r[8:12])[0]
        rm = os.urandom(16)
        role = priv | 0x10                                              # name-only lookup
        self._check("RAKP")
        r2 = await self._exchange(v20_packet(PT_RAKP1, 0, 0, bytes([tag, 0, 0, 0]) + struct.pack("<I", self.sid_bmc) + rm +
                                             bytes([role, 0, 0, len(self.user)]) + self.user), want(PT_RAKP2))
        if r2[1] != 0:
            raise IpmiError("AUTH_FAILED", f"RAKP 2: status 0x{r2[1]:02x} (unknown user name or not allowed)")
        rc, guid, code = r2[8:24], r2[24:40], r2[40:]
        kuid = pad_key(self.password)
        mine = hmac.new(kuid, struct.pack("<II", self.sid_me, self.sid_bmc) + rm + rc + guid + bytes([role, len(self.user)]) + self.user, hf).digest()
        if not hmac.compare_digest(mine, code[:len(mine)]):
            raise IpmiError("AUTH_FAILED", "RAKP 2: wrong password (key exchange authentication code mismatch)")
        keys = derive(suite, pad_key(self.kg) if self.kg else kuid, rm, rc, role, self.user)
        auth3 = hmac.new(kuid, rc + struct.pack("<I", self.sid_me) + bytes([role, len(self.user)]) + self.user, hf).digest()
        r4 = await self._exchange(v20_packet(PT_RAKP3, 0, 0, bytes([tag, 0, 0, 0]) + struct.pack("<I", self.sid_bmc) + auth3), want(PT_RAKP4))
        if r4[1] != 0:
            raise IpmiError("AUTH_FAILED", f"RAKP 4: status 0x{r4[1]:02x}")
        icv = hmac.new(keys.sik, rm + struct.pack("<I", self.sid_bmc) + guid, hf).digest()[:ilen]
        if not hmac.compare_digest(icv, r4[8:8 + ilen]):
            raise IpmiError("AUTH_FAILED", "RAKP 4: integrity check value mismatch (BMC key KG?)")
        self.keys, self.seq = keys, 0
        if priv > 1:
            await self.command(NETFN_APP, 0x3B, bytes([priv]), "SET_SESSION_PRIVILEGE")

    async def command(self, netfn: int, cmd: int, data: bytes, verb: str) -> bytes:
        """One IPMI request in the session -> response data (completion code checked)."""
        self._check(verb)
        async with self.lock:
            self.seq = (self.seq + 1) & 0xFFFFFFFF or 1
            self.rq_seq = (self.rq_seq + 1) & 0x3F
            rq = self.rq_seq
            pkt = v20_packet(PT_IPMI, self.sid_bmc, self.seq, ipmi_request(netfn, cmd, data, rq), self.keys)

            def accept(d):
                fmt, ptype, sid, _, payload = parse_packet(d, self.keys)
                if ptype != PT_IPMI or sid != self.sid_me:
                    return None
                nf, s, c, cc, out = ipmi_response_parse(payload)
                return (cc, out) if (s, c) == (rq, cmd) else None
            cc, out = await self._exchange(pkt, accept)
        if cc != 0:
            raise IpmiError("PROTOCOL_ERROR" if cc not in (0xD4,) else "AUTH_FAILED", f"{verb}: {COMPLETION.get(cc, f'completion code 0x{cc:02x}')}", cc)
        return out

    async def close(self) -> None:
        if self.transport is None:
            return
        try:
            if self.keys is not None:
                await asyncio.wait_for(self.command(NETFN_APP, 0x3C, struct.pack("<I", self.sid_bmc), "CLOSE_SESSION"), self.timeout + 0.5)
        except (IpmiError, asyncio.TimeoutError):
            pass
        finally:
            self.transport.close()
            self.transport = None
            self.keys = None
