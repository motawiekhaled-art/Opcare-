"""SRTP and SRTCP (RFC 3711) with the AES_CM_128_HMAC_SHA1_80 profile: key derivation, AES counter mode, HMAC-SHA1
authentication, roll-over counters and replay protection. Opcare's own code; `cryptography` provides AES and HMAC."""
from __future__ import annotations

import hashlib
import hmac
import struct

from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes

TAG = 10


class SrtpError(Exception):
    pass


def _aes_cm(key: bytes, iv: int, data: bytes) -> bytes:
    enc = Cipher(algorithms.AES(key), modes.CTR(iv.to_bytes(16, "big"))).encryptor()
    return enc.update(data) + enc.finalize()


def derive(master_key: bytes, master_salt: bytes, label: int, n: int) -> bytes:
    x = int.from_bytes(master_salt, "big") ^ (label << 48)
    return _aes_cm(master_key, x << 16, b"\x00" * n)


def rtp_header_len(pkt: bytes) -> int:
    if len(pkt) < 12:
        raise SrtpError("short RTP packet")
    n = 12 + 4 * (pkt[0] & 0x0F)
    if pkt[0] & 0x10:
        if len(pkt) < n + 4:
            raise SrtpError("short RTP header extension")
        n += 4 + 4 * struct.unpack(">H", pkt[n + 2:n + 4])[0]
    return n


class Context:
    def __init__(self, master_key: bytes, master_salt: bytes):
        self.ke, self.ka, self.ks = derive(master_key, master_salt, 0, 16), derive(master_key, master_salt, 1, 20), derive(master_key, master_salt, 2, 14)
        self.cke, self.cka, self.cks = derive(master_key, master_salt, 3, 16), derive(master_key, master_salt, 4, 20), derive(master_key, master_salt, 5, 14)
        self.roc: dict[int, list] = {}            # ssrc -> [roc, highest seq]
        self.rtcp_index: dict[int, int] = {}
        self.seen: dict[int, set] = {}

    def _iv(self, salt: bytes, ssrc: int, index: int) -> int:
        return (int.from_bytes(salt, "big") << 16) ^ (ssrc << 64) ^ (index << 16)

    # ------------------------------------------------------------------ RTP
    def _estimate(self, ssrc: int, seq: int) -> int:
        st = self.roc.get(ssrc)
        if st is None:
            return seq
        roc, s_l = st
        if s_l < 32768:
            v = roc - 1 if seq - s_l > 32768 else roc
        else:
            v = roc + 1 if s_l - 32768 > seq else roc
        return (max(v, 0) << 16) | seq

    def _update(self, ssrc: int, index: int) -> None:
        roc, seq = index >> 16, index & 0xFFFF
        st = self.roc.get(ssrc)
        if st is None or index > ((st[0] << 16) | st[1]):
            self.roc[ssrc] = [roc, seq]

    def unprotect_rtp(self, pkt: bytes) -> bytes:
        if len(pkt) < 12 + TAG:
            raise SrtpError("short SRTP packet")
        body, tag = pkt[:-TAG], pkt[-TAG:]
        seq, ssrc = struct.unpack(">H", body[2:4])[0], struct.unpack(">I", body[8:12])[0]
        index = self._estimate(ssrc, seq)
        mac = hmac.new(self.ka, body + struct.pack(">I", index >> 16), hashlib.sha1).digest()[:TAG]
        if not hmac.compare_digest(mac, tag):
            raise SrtpError("SRTP authentication failed")
        seen = self.seen.setdefault(ssrc, set())
        if index in seen:
            raise SrtpError("replayed SRTP packet")
        seen.add(index)
        if len(seen) > 4096:
            for k in sorted(seen)[:2048]:
                seen.discard(k)
        self._update(ssrc, index)
        h = rtp_header_len(body)
        return body[:h] + _aes_cm(self.ke, self._iv(self.ks, ssrc, index), body[h:])

    def protect_rtp(self, pkt: bytes) -> bytes:
        seq, ssrc = struct.unpack(">H", pkt[2:4])[0], struct.unpack(">I", pkt[8:12])[0]
        st = self.roc.setdefault(ssrc, [0, seq])
        if seq < st[1] and st[1] - seq > 32768:
            st[0] += 1
        st[1] = seq
        index = (st[0] << 16) | seq
        h = rtp_header_len(pkt)
        out = pkt[:h] + _aes_cm(self.ke, self._iv(self.ks, ssrc, index), pkt[h:])
        return out + hmac.new(self.ka, out + struct.pack(">I", st[0]), hashlib.sha1).digest()[:TAG]

    # ------------------------------------------------------------------ RTCP
    def unprotect_rtcp(self, pkt: bytes) -> bytes:
        if len(pkt) < 8 + 4 + TAG:
            raise SrtpError("short SRTCP packet")
        body, tag = pkt[:-TAG], pkt[-TAG:]
        mac = hmac.new(self.cka, body, hashlib.sha1).digest()[:TAG]
        if not hmac.compare_digest(mac, tag):
            raise SrtpError("SRTCP authentication failed")
        e_index = struct.unpack(">I", body[-4:])[0]
        data = body[:-4]
        if e_index & 0x80000000:
            ssrc = struct.unpack(">I", data[4:8])[0]
            data = data[:8] + _aes_cm(self.cke, self._iv(self.cks, ssrc, e_index & 0x7FFFFFFF), data[8:])
        return data

    def protect_rtcp(self, pkt: bytes) -> bytes:
        ssrc = struct.unpack(">I", pkt[4:8])[0]
        index = self.rtcp_index.get(ssrc, 0)
        self.rtcp_index[ssrc] = (index + 1) & 0x7FFFFFFF
        out = pkt[:8] + _aes_cm(self.cke, self._iv(self.cks, ssrc, index), pkt[8:]) + struct.pack(">I", 0x80000000 | index)
        return out + hmac.new(self.cka, out, hashlib.sha1).digest()[:TAG]
