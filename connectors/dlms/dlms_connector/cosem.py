"""DLMS/COSEM application layer (IEC 62056-5-3, Green Book): association (AARQ / AARE), GET (normal, with list,
block transfer, selective access), the HLS-GMAC reply, release, and security suite 0 (AES-GCM-128). Opcare code.

Read-only: the only requests are GET, plus the one ACTION the protocol requires for high-level security
(reply_to_HLS_authentication on the current association, 0.0.40.0.0.255 method 1, spec 15.28).
"""
from __future__ import annotations

import os
import struct
from dataclasses import dataclass, field

from opcare_connector_sdk import ConnectorError

from . import axdr as X

LN, LN_CIPHERED = 1, 3
MECH_NONE, MECH_LOW, MECH_HLS_GMAC = 0, 1, 5
CONFORMANCE = 0x001215          # block-transfer-with-get, multiple-references, get, selective-access, action
ASSOCIATION = bytes([0, 0, 40, 0, 0, 255])
SC_AUTH, SC_AUTH_ENC = 0x10, 0x30
GLO = {0xC0: 0xC8, 0xC3: 0xCB}  # get-request, action-request -> ciphered (global key)
UNGLO = {0xCC: 0xC4, 0xCF: 0xC7, 0xD8: 0xD8}

ACCESS_RESULT = {1: "hardware fault", 2: "temporary failure", 3: "read-write denied", 4: "object undefined",
                 9: "object class inconsistent", 11: "object unavailable", 12: "type unmatched", 13: "scope of access violated",
                 14: "data block unavailable", 15: "long get aborted", 16: "no long get in progress", 250: "other reason"}
ASSOCIATION_DIAG = {1: "no reason given", 2: "application context name not supported", 11: "authentication mechanism not recognised",
                    12: "authentication mechanism required", 13: "authentication failure", 14: "authentication required"}
STATE_ERROR = {1: "service not allowed", 2: "service unknown"}
SERVICE_ERROR = {1: "operation not possible", 2: "service not supported", 3: "other reason", 4: "PDU too long",
                 5: "deciphering error", 6: "invocation counter error"}


class AccessError(ConnectorError):
    """A data-access-result other than success, for one attribute."""

    def __init__(self, code: int):
        super().__init__("POINT_NOT_FOUND" if code in (4, 11) else "OP_FORBIDDEN" if code in (3, 13) else "PROTOCOL_ERROR",
                         ACCESS_RESULT.get(code, f"data access result {code}"))
        self.result = code


# ---------------------------------------------------------------- BER helpers (ACSE)
def tlv(tag: int, content: bytes) -> bytes:
    return bytes([tag]) + _blen(len(content)) + content


def _blen(n: int) -> bytes:
    return bytes([n]) if n < 0x80 else bytes([0x81, n]) if n < 0x100 else bytes([0x82]) + struct.pack(">H", n)


def parse_ber(b: bytes) -> dict[int, bytes]:
    out, i = {}, 0
    while i < len(b):
        tag = b[i]
        n = b[i + 1]
        i += 2
        if n & 0x80:
            k = n & 0x7F
            n = int.from_bytes(b[i:i + k], "big")
            i += k
        out[tag] = b[i:i + n]
        i += n
    return out


def context_name(ctx: int) -> bytes:
    return tlv(0xA1, tlv(0x06, bytes([0x60, 0x85, 0x74, 0x05, 0x08, 0x01, ctx])))


def mechanism_name(mech: int) -> bytes:
    return tlv(0x8B, bytes([0x60, 0x85, 0x74, 0x05, 0x08, 0x02, mech]))


def initiate_request(max_pdu: int) -> bytes:
    return bytes([0x01, 0x00, 0x00, 0x00, 0x06, 0x5F, 0x1F, 0x04, 0x00]) + CONFORMANCE.to_bytes(3, "big") + struct.pack(">H", max_pdu)


# ---------------------------------------------------------------- security suite 0
@dataclass
class Security:
    system_title: bytes                 # ours, 8 bytes
    ek: bytes                           # global unicast encryption key
    ak: bytes                           # authentication key
    ic: int = 1                         # our invocation counter (next value to use)
    server_title: bytes = b""
    server_ic: int = -1

    def _gcm(self):
        from cryptography.hazmat.primitives.ciphers.aead import AESGCM
        return AESGCM(self.ek)

    def encrypt(self, tag: int, apdu: bytes) -> bytes:
        ic = self.ic
        self.ic += 1
        iv = self.system_title + struct.pack(">I", ic)
        ct = self._gcm().encrypt(iv, apdu, bytes([SC_AUTH_ENC]) + self.ak)
        ct, t = ct[:-16], ct[-16:-4]                          # suite 0: 12-byte tags
        body = bytes([SC_AUTH_ENC]) + struct.pack(">I", ic) + ct + t
        return bytes([tag]) + X.enc_len(len(body)) + body

    def decrypt(self, b: bytes) -> bytes:
        """A glo-ciphered APDU (tag + length + SC + IC + ciphertext + tag) -> the plain APDU."""
        n, i = X.dec_len(b, 1)
        body = b[i:i + n]
        sc, ic = body[0], struct.unpack(">I", body[1:5])[0]
        if ic <= self.server_ic:
            raise ConnectorError("PROTOCOL_ERROR", "the meter repeated an invocation counter (replay?)")
        iv = (self.server_title or b"\0" * 8) + body[1:5]
        try:
            if sc & 0x20:
                plain = self._decrypt_gcm(iv, body[5:], bytes([sc]) + self.ak)
            else:
                plain = body[5:-12]
                self._check_gmac(iv, bytes([sc]) + self.ak + plain, body[-12:])
        except Exception:                                      # noqa: BLE001 — InvalidTag and friends
            raise ConnectorError("AUTH_FAILED", "cannot decipher the meter's answer: wrong encryption or authentication key") from None
        self.server_ic = ic
        return plain

    def _decrypt_gcm(self, iv: bytes, ct_tag: bytes, aad: bytes) -> bytes:
        from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes
        dec = Cipher(algorithms.AES(self.ek), modes.GCM(iv, ct_tag[-12:], min_tag_length=12)).decryptor()
        dec.authenticate_additional_data(aad)
        return dec.update(ct_tag[:-12]) + dec.finalize()

    def _check_gmac(self, iv: bytes, aad: bytes, tag: bytes) -> None:
        if self.gmac(iv, aad) != tag:
            raise ValueError("bad tag")

    def gmac(self, iv: bytes, aad: bytes) -> bytes:
        from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes
        enc = Cipher(algorithms.AES(self.ek), modes.GCM(iv)).encryptor()
        enc.authenticate_additional_data(aad)
        enc.finalize()
        return enc.tag[:12]

    def hls_reply(self, challenge: bytes) -> bytes:
        """f(StoC) = SC || IC || GMAC(SC || AK || StoC)."""
        ic = self.ic
        self.ic += 1
        tag = self.gmac(self.system_title + struct.pack(">I", ic), bytes([SC_AUTH]) + self.ak + challenge)
        return bytes([SC_AUTH]) + struct.pack(">I", ic) + tag

    def check_server_reply(self, reply: bytes, our_challenge: bytes) -> bool:
        if len(reply) != 17 or reply[0] != SC_AUTH:
            return False
        iv = self.server_title + reply[1:5]
        return self.gmac(iv, bytes([SC_AUTH]) + self.ak + our_challenge) == reply[5:]


def _cipher_gcm_encrypt(ek: bytes, iv: bytes, plain: bytes, aad: bytes) -> tuple[bytes, bytes]:
    from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes
    enc = Cipher(algorithms.AES(ek), modes.GCM(iv)).encryptor()
    enc.authenticate_additional_data(aad)
    ct = enc.update(plain) + enc.finalize()
    return ct, enc.tag[:12]


# ---------------------------------------------------------------- the client
@dataclass
class Attr:
    class_id: int
    obis: bytes
    attribute: int
    selector: int = 0
    params: bytes = b""                  # encoded Data for the selective access


@dataclass
class Session:
    max_pdu: int = 0
    conformance: int = 0
    server_title: bytes = b""
    authenticated: bool = False
    stats: dict = field(default_factory=lambda: {"requests": 0, "blocks": 0, "bytes": 0})


class CosemClient:
    """One association with one logical device, over a transport with request(apdu) -> apdu (Hdlc or Wrapper)."""

    def __init__(self, link, guard, *, mechanism: int = MECH_NONE, password: bytes = b"", security: Security | None = None,
                 max_pdu: int = 1024):
        self.link, self.guard = link, guard
        self.mechanism, self.password, self.security = mechanism, password, security
        self.max_pdu = max_pdu
        self.invoke = 0
        self.session = Session()

    def _iid(self) -> int:
        self.invoke = (self.invoke + 1) & 0x0F
        return 0xC0 | self.invoke                     # high priority, confirmed

    async def _exchange(self, apdu: bytes) -> bytes:
        if self.security and apdu[0] in GLO:
            apdu = self.security.encrypt(GLO[apdu[0]], apdu)
        self.session.stats["requests"] += 1
        res = await self.link.request(apdu)
        self.session.stats["bytes"] += len(res)
        if not res:
            raise ConnectorError("PROTOCOL_ERROR", "empty answer from the meter")
        if self.security and res[0] in UNGLO and res[0] != 0xD8:
            res = self.security.decrypt(res)
        if res[0] == 0xD8:
            state = STATE_ERROR.get(res[1], res[1]) if len(res) > 1 else "?"
            svc = SERVICE_ERROR.get(res[2], res[2]) if len(res) > 2 else "?"
            raise ConnectorError("PROTOCOL_ERROR", f"the meter answered an exception: {state}, {svc}")
        if res[0] == 0x0E:                                    # confirmed-service-error
            raise ConnectorError("PROTOCOL_ERROR", f"the meter refused the service (confirmed-service-error {res[1:].hex()})")
        return res

    # ---------------------------------------------------------------- association
    async def associate(self) -> Session:
        self.guard.check("ASSOCIATE")
        ctx = LN_CIPHERED if self.security else LN
        body = context_name(ctx)
        ctos = b""
        if self.security:
            body += tlv(0xA6, tlv(0x04, self.security.system_title))
        if self.mechanism != MECH_NONE:
            body += tlv(0x8A, b"\x07\x80") + mechanism_name(self.mechanism)
            if self.mechanism == MECH_LOW:
                value = self.password
            else:
                ctos = os.urandom(16)
                value = ctos
            body += tlv(0xAC, tlv(0x80, value))
        init = initiate_request(self.max_pdu)
        if self.security:
            init = self._glo_initiate(init)
        body += tlv(0xBE, tlv(0x04, init))
        res = await self.link.request(tlv(0x60, body))
        if not res or res[0] != 0x61:
            raise ConnectorError("PROTOCOL_ERROR", f"no AARE from the meter (got {res[:4].hex()})")
        f = parse_ber(res[2:] if res[1] < 0x80 else res[2 + (res[1] & 0x7F):])
        result = f.get(0xA2, b"\x02\x01\x00")[-1]
        diag_raw = f.get(0xA3, b"")
        diag = diag_raw[-1] if diag_raw else 0
        if 0xA4 in f:
            self.session.server_title = parse_ber(f[0xA4]).get(0x04, b"")
            if self.security:
                self.security.server_title = self.session.server_title
        if result == 0 and 0xBE in f:
            self._initiate_response(parse_ber(f[0xBE]).get(0x04, b""))
        if result != 0:
            if diag in (11, 12, 13, 14):
                raise ConnectorError("AUTH_FAILED", f"the meter refused the association: {ASSOCIATION_DIAG.get(diag, diag)} "
                                     "(check the client address, password or keys)")
            raise ConnectorError("OP_FORBIDDEN", f"the meter refused the association: {ASSOCIATION_DIAG.get(diag, f'diagnostic {diag}')} "
                                 "(check the client address and the authentication level)")
        if self.mechanism == MECH_HLS_GMAC:
            stoc = parse_ber(f.get(0xAA, b"")).get(0x80, b"")
            if not stoc:
                raise ConnectorError("PROTOCOL_ERROR", "the meter sent no HLS challenge")
            await self._hls(stoc, ctos)
        self.session.authenticated = True
        return self.session

    def _glo_initiate(self, init: bytes) -> bytes:
        sec = self.security
        ic = sec.ic
        sec.ic += 1
        ct, tag = _cipher_gcm_encrypt(sec.ek, sec.system_title + struct.pack(">I", ic), init, bytes([SC_AUTH_ENC]) + sec.ak)
        body = bytes([SC_AUTH_ENC]) + struct.pack(">I", ic) + ct + tag
        return bytes([0x21]) + X.enc_len(len(body)) + body

    def _initiate_response(self, b: bytes) -> None:
        if not b:
            return
        if b[0] == 0x28 and self.security:
            b = self.security.decrypt(b)
        if b[0] == 0x0E:
            raise ConnectorError("PROTOCOL_ERROR", f"the meter refused the xDLMS initiate (error {b[1:].hex()}): DLMS version or "
                                 "conformance not supported")
        if b[0] != 0x08:
            return
        i = 1
        if b[i] == 0x01:                                      # negotiated quality of service present
            i += 2
        else:
            i += 1
        i += 1                                                # DLMS version (6)
        if b[i:i + 2] == b"\x5F\x1F":
            self.session.conformance = int.from_bytes(b[i + 4:i + 7], "big")
            i += 7
        self.session.max_pdu = struct.unpack(">H", b[i:i + 2])[0]

    async def _hls(self, stoc: bytes, ctos: bytes) -> None:
        self.guard.check("HLS_REPLY")
        reply = self.security.hls_reply(stoc)
        apdu = bytes([0xC3, 0x01, self._iid()]) + struct.pack(">H", 15) + ASSOCIATION + b"\x01\x01" + X.encode(reply)
        res = await self._exchange(apdu)
        if res[0] != 0xC7 or len(res) < 4:
            raise ConnectorError("PROTOCOL_ERROR", "unexpected answer to the HLS reply")
        if res[3] != 0:
            raise ConnectorError("AUTH_FAILED", "the meter rejected our HLS-GMAC reply: wrong authentication key or system title")
        if len(res) > 6 and res[4] == 0x01 and res[5] == 0x00:
            server_reply, _ = X.decode(res, 6)
            if not self.security.check_server_reply(server_reply, ctos):
                raise ConnectorError("AUTH_FAILED", "the meter's HLS-GMAC answer does not verify: wrong authentication key?")

    async def release(self) -> None:
        try:
            self.guard.check("RELEASE")
            await self.link.request(bytes([0x62, 0x03, 0x80, 0x01, 0x00]))
        except ConnectorError:
            pass

    # ---------------------------------------------------------------- GET
    async def get(self, a: Attr):
        """One attribute -> its decoded value. Raises AccessError for a refused or unknown attribute."""
        self.guard.check("GET")
        res = await self._exchange(bytes([0xC0, 0x01, self._iid()]) + _descriptor(a))
        try:
            return self._get_result(res)
        except _NeedBlocks as nb:
            return await self._blocks(nb.res, single=True)

    async def get_list(self, attrs: list[Attr]) -> list:
        """Several attributes in one request (multiple references) -> [value or AccessError]."""
        self.guard.check("GET")
        if len(attrs) == 1 or not self.session.conformance & 0x000200:
            out = []
            for a in attrs:
                try:
                    out.append(await self.get(a))
                except AccessError as exc:
                    out.append(exc)
            return out
        res = await self._exchange(bytes([0xC0, 0x03, self._iid()]) + X.enc_len(len(attrs)) + b"".join(_descriptor(a) for a in attrs))
        try:
            return self._get_result(res)
        except _NeedBlocks as nb:
            return await self._blocks(nb.res, single=False)

    def _get_result(self, res: bytes):
        if res[0] != 0xC4:
            raise ConnectorError("PROTOCOL_ERROR", f"unexpected answer 0x{res[0]:02x} to GET")
        kind = res[1]
        if kind == 0x01:
            if res[3] == 0x00:
                return X.decode(res, 4)[0]
            raise AccessError(res[4])
        if kind == 0x03:
            return self._list_results(res, 3)
        if kind == 0x02:
            raise _NeedBlocks(res)
        raise ConnectorError("PROTOCOL_ERROR", f"unexpected GET response type {kind}")

    @staticmethod
    def _list_results(b: bytes, i: int) -> list:
        n, i = X.dec_len(b, i)
        out = []
        for _ in range(n):
            if b[i] == 0x00:
                v, i = X.decode(b, i + 1)
                out.append(v)
            else:
                out.append(AccessError(b[i + 1]))
                i += 2
        return out

    async def _blocks(self, first: bytes, single: bool):
        raw, res = b"", first
        while True:
            last, block = res[3], struct.unpack(">I", res[4:8])[0]
            if res[8] != 0x00:
                raise AccessError(res[9])
            n, i = X.dec_len(res, 9)
            raw += res[i:i + n]
            self.session.stats["blocks"] += 1
            if last:
                break
            self.guard.check("GET")
            res = await self._exchange(bytes([0xC0, 0x02, self._iid()]) + struct.pack(">I", block))
            if res[0] != 0xC4 or res[1] != 0x02:
                raise ConnectorError("PROTOCOL_ERROR", "the block transfer was interrupted")
        if single:
            return X.decode(raw, 0)[0]
        return self._list_results(raw, 0)


class _NeedBlocks(Exception):
    def __init__(self, res: bytes):
        self.res = res


def _descriptor(a: Attr) -> bytes:
    out = struct.pack(">H", a.class_id) + a.obis + struct.pack(">b", a.attribute)
    if a.selector:
        return out + bytes([0x01, a.selector]) + a.params
    return out + b"\x00"


# ---------------------------------------------------------------- selective access helpers
CLOCK = bytes([0, 0, 1, 0, 0, 255])


def range_params(start, end, inverted: bool = False, deviation: int | None = None) -> bytes:
    """Selector 1 (range by the clock column): from start to end (aware datetimes); all columns."""
    restricting = X.Typed(X.STRUCTURE, [X.Typed(X.UINT16, 8), CLOCK, X.Typed(X.INT8, 2), X.Typed(X.UINT16, 0)])
    return X.encode(X.Typed(X.STRUCTURE, [restricting, X.encode_datetime(start, deviation, inverted),
                                          X.encode_datetime(end, deviation, inverted), X.Typed(X.ARRAY, [])]))


def entry_params(first: int, last: int) -> bytes:
    """Selector 2 (by entry number, 1-based; last 0 = to the newest)."""
    return X.encode(X.Typed(X.STRUCTURE, [X.Typed(X.UINT32, first), X.Typed(X.UINT32, last), X.Typed(X.UINT16, 1),
                                          X.Typed(X.UINT16, 0)]))
