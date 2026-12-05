"""DLMS transports (IEC 62056-46 HDLC and IEC 62056-47 wrapper) over a byte stream. Opcare code.

HDLC: frame format type 3, CRC-16/X-25 header and frame check, SNRM / UA parameter negotiation, I-frames with
N(S) / N(R), RR, segmentation both ways, DISC. Wrapper: the 8-byte TCP/UDP header.
"""
from __future__ import annotations

import asyncio
import struct

from opcare_connector_sdk import ConnectorError

FLAG = 0x7E
SNRM, UA, DISC, DM, FRMR, UI = 0x93, 0x73, 0x53, 0x1F, 0x97, 0x13
LLC_REQUEST, LLC_RESPONSE = b"\xE6\xE6\x00", b"\xE6\xE7\x00"


def crc16(data: bytes) -> int:
    """CRC-16/X-25 (the HDLC FCS)."""
    crc = 0xFFFF
    for byte in data:
        crc ^= byte
        for _ in range(8):
            crc = (crc >> 1) ^ 0x8408 if crc & 1 else crc >> 1
    return crc ^ 0xFFFF


def enc_addr(value: int, size: int) -> bytes:
    """An HDLC address of 1, 2 or 4 bytes; the last byte has bit 0 set."""
    if size == 1:
        return bytes([((value & 0x7F) << 1) | 1])
    if size == 2:
        upper, lower = value >> 16, value & 0xFFFF
        return bytes([(upper & 0x7F) << 1, ((lower & 0x7F) << 1) | 1])
    upper, lower = value >> 16, value & 0xFFFF
    return bytes([((upper >> 7) & 0x7F) << 1, (upper & 0x7F) << 1, ((lower >> 7) & 0x7F) << 1, ((lower & 0x7F) << 1) | 1])


def server_address(logical: int, physical: int | None) -> tuple[int, int]:
    """-> (value, size): logical only (1 byte), or logical + physical (2 bytes when both < 128, else 4)."""
    if physical is None:
        return logical, 1
    size = 2 if logical < 0x80 and physical < 0x80 else 4
    return (logical << 16) | physical, size


def dec_addr(b: bytes, i: int) -> tuple[int, int, int]:
    """-> (value, size, next index). Value packs upper << 16 | lower for 2- and 4-byte addresses."""
    raw = []
    while True:
        if i >= len(b):
            raise ConnectorError("PROTOCOL_ERROR", "truncated HDLC address")
        raw.append(b[i])
        i += 1
        if b[i - 1] & 1:
            break
    groups = [x >> 1 for x in raw]
    if len(groups) == 1:
        return groups[0], 1, i
    if len(groups) == 2:
        return (groups[0] << 16) | groups[1], 2, i
    if len(groups) == 4:
        return (((groups[0] << 7) | groups[1]) << 16) | ((groups[2] << 7) | groups[3]), 4, i
    raise ConnectorError("PROTOCOL_ERROR", f"HDLC address of {len(groups)} bytes")


def build_frame(dest: bytes, src: bytes, control: int, info: bytes = b"", segmented: bool = False) -> bytes:
    length = 2 + len(dest) + len(src) + 1 + 2 + (len(info) + 2 if info else 0)
    fmt = 0xA000 | (0x0800 if segmented else 0) | length
    head = struct.pack(">H", fmt) + dest + src + bytes([control])
    if info:
        hcs = struct.pack("<H", crc16(head))
        body = head + hcs + info
    else:
        body = head
    return bytes([FLAG]) + body + struct.pack("<H", crc16(body)) + bytes([FLAG])


def parse_frame(frame: bytes) -> dict:
    """frame without the flags -> {dest, dest_size, src, src_size, control, info, segmented}."""
    if len(frame) < 7:
        raise ConnectorError("PROTOCOL_ERROR", "HDLC frame too short")
    fmt = struct.unpack(">H", frame[0:2])[0]
    if fmt >> 12 != 0xA or (fmt & 0x7FF) != len(frame):
        raise ConnectorError("PROTOCOL_ERROR", "bad HDLC frame format or length")
    if crc16(frame[:-2]) != struct.unpack("<H", frame[-2:])[0]:
        raise ConnectorError("PROTOCOL_ERROR", "HDLC frame check sequence mismatch")
    dest, dsize, i = dec_addr(frame, 2)
    src, ssize, i = dec_addr(frame, i)
    control = frame[i]
    i += 1
    info = b""
    if len(frame) > i + 2:
        if crc16(frame[:i]) != struct.unpack("<H", frame[i:i + 2])[0]:
            raise ConnectorError("PROTOCOL_ERROR", "HDLC header check sequence mismatch")
        info = frame[i + 2:-2]
    return {"dest": dest, "dest_size": dsize, "src": src, "src_size": ssize, "control": control, "info": info,
            "segmented": bool(fmt & 0x0800)}


class FrameReader:
    """Splits a byte stream into HDLC frames (between 0x7E flags)."""

    def __init__(self, stream):
        self.stream, self.buf = stream, b""

    async def frame(self, timeout: float) -> bytes:
        loop = asyncio.get_running_loop()
        end = loop.time() + timeout
        while True:
            while self.buf[:1] not in (b"", bytes([FLAG])):
                self.buf = self.buf[1:]
            if len(self.buf) >= 3 and self.buf[0] == FLAG:
                if self.buf[1] == FLAG:                       # back-to-back flags: drop one
                    self.buf = self.buf[1:]
                    continue
                n = ((self.buf[1] & 0x07) << 8 | self.buf[2]) if len(self.buf) >= 3 else 0
                if len(self.buf) >= n + 2:
                    if self.buf[n + 1] == FLAG:
                        f, self.buf = self.buf[1:n + 1], self.buf[n + 1:]
                        return f
                    self.buf = self.buf[1:]                   # not a frame: resynchronise
                    continue
            left = end - loop.time()
            if left <= 0:
                raise ConnectorError("TIMEOUT", "no HDLC answer from the meter")
            try:
                data = await asyncio.wait_for(self.stream.read(4096), left)
            except asyncio.TimeoutError:
                raise ConnectorError("TIMEOUT", "no HDLC answer from the meter") from None
            if not data:
                raise ConnectorError("CONN_CLOSED", "the line closed")
            self.buf += data


class Hdlc:
    """The client side of an HDLC link to one meter."""

    def __init__(self, stream, client_sap: int, logical: int, physical: int | None, timeout_s: float = 5.0,
                 max_info: int = 128, retries: int = 2):
        self.stream, self.reader = stream, FrameReader(stream)
        self.client = enc_addr(client_sap, 1)
        value, size = server_address(logical, physical)
        self.server = enc_addr(value, size)
        self.server_value, self.client_value = value, client_sap
        self.timeout_s, self.retries = timeout_s, retries
        self.max_tx = self.max_rx = max_info
        self.ns = self.nr = 0
        self.frames_tx = self.frames_rx = 0

    async def _send(self, control: int, info: bytes = b"", segmented: bool = False) -> None:
        await self.stream.write(build_frame(self.server, self.client, control, info, segmented))
        self.frames_tx += 1

    async def _recv(self) -> dict:
        while True:
            f = parse_frame(await self.reader.frame(self.timeout_s))
            self.frames_rx += 1
            if f["src"] == self.server_value and f["dest"] == self.client_value:
                return f                                      # frames for other stations on a shared bus are ignored

    async def connect(self) -> None:
        params = b"\x05\x01" + bytes([self.max_tx]) + b"\x06\x01" + bytes([self.max_rx]) + \
            b"\x07\x04\x00\x00\x00\x01\x08\x04\x00\x00\x00\x01"
        info = b"\x81\x80" + bytes([len(params)]) + params
        for attempt in range(self.retries + 1):
            await self._send(SNRM, info)
            try:
                f = await self._recv()
                break
            except ConnectorError as exc:
                if exc.code != "TIMEOUT" or attempt == self.retries:
                    raise ConnectorError("CONN_TIMEOUT", "no answer to HDLC SNRM: check the physical / logical address, "
                                         "baud rate and that the meter's port is HDLC") from None
        if f["control"] == DM:
            raise ConnectorError("CONN_REFUSED", "the meter answered DM (disconnected mode) to SNRM: busy with another client?")
        if f["control"] != UA:
            raise ConnectorError("PROTOCOL_ERROR", f"unexpected HDLC answer 0x{f['control']:02x} to SNRM")
        self._negotiated(f["info"])
        self.ns = self.nr = 0

    def _negotiated(self, info: bytes) -> None:
        if len(info) < 3 or info[0] != 0x81:
            return
        i, end = 3, 3 + info[2]
        while i + 2 <= min(end, len(info)):
            pid, ln = info[i], info[i + 1]
            val = int.from_bytes(info[i + 2:i + 2 + ln], "big")
            if pid == 0x05:                                   # the meter's max transmit = our receive
                self.max_rx = val
            elif pid == 0x06:
                self.max_tx = min(self.max_tx, val) if val else self.max_tx
            i += 2 + ln

    async def request(self, apdu: bytes) -> bytes:
        """Send an APDU (with the LLC header), return the meter's APDU (segments joined)."""
        data = LLC_REQUEST + apdu
        chunks = [data[k:k + self.max_tx] for k in range(0, len(data), self.max_tx)] or [b""]
        for n, chunk in enumerate(chunks):
            last = n == len(chunks) - 1
            control = (self.nr << 5) | 0x10 | (self.ns << 1)
            self.ns = (self.ns + 1) & 7
            await self._send(control, chunk, segmented=not last)
            if not last:
                f = await self._recv()                        # RR for each segment
                if f["control"] & 0x0F != 0x01:
                    raise ConnectorError("PROTOCOL_ERROR", "the meter did not acknowledge a segment")
        out = b""
        while True:
            f = await self._recv()
            c = f["control"]
            if c & 0x01 == 0:                                 # I-frame
                self.nr = (((c >> 1) & 7) + 1) & 7
                out += f["info"]
                if not f["segmented"]:
                    break
                await self._send((self.nr << 5) | 0x11)       # RR: next segment please
            elif c in (DM, DISC):
                raise ConnectorError("CONN_CLOSED", "the meter closed the HDLC link")
            elif c == FRMR:
                raise ConnectorError("PROTOCOL_ERROR", "the meter rejected a frame (FRMR)")
        if out[:3] == LLC_RESPONSE:
            out = out[3:]
        return out

    async def close(self) -> None:
        try:
            await self._send(DISC)
            await self._recv()
        except ConnectorError:
            pass


class Wrapper:
    """IEC 62056-47 wrapper (TCP, usually port 4059)."""

    def __init__(self, stream, client_sap: int, logical: int, timeout_s: float = 10.0):
        self.stream, self.client, self.server, self.timeout_s = stream, client_sap, logical, timeout_s
        self.buf = b""

    async def connect(self) -> None:
        pass

    async def request(self, apdu: bytes) -> bytes:
        await self.stream.write(struct.pack(">HHHH", 1, self.client, self.server, len(apdu)) + apdu)
        loop = asyncio.get_running_loop()
        end = loop.time() + self.timeout_s
        while True:
            if len(self.buf) >= 8:
                ver, src, dst, n = struct.unpack(">HHHH", self.buf[:8])
                if ver != 1:
                    raise ConnectorError("PROTOCOL_ERROR", f"wrapper version {ver}: is this port the meter's DLMS wrapper port?")
                if len(self.buf) >= 8 + n:
                    apdu, self.buf = self.buf[8:8 + n], self.buf[8 + n:]
                    if src == self.server and dst == self.client:
                        return apdu
                    continue
            left = end - loop.time()
            if left <= 0:
                raise ConnectorError("TIMEOUT", "no answer from the meter")
            try:
                data = await asyncio.wait_for(self.stream.read(4096), left)
            except asyncio.TimeoutError:
                raise ConnectorError("TIMEOUT", "no answer from the meter") from None
            if not data:
                raise ConnectorError("CONN_CLOSED", "the meter closed the connection")
            self.buf += data

    async def close(self) -> None:
        pass
