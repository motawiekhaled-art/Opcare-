"""LoRaWAN 1.0.x frames (LoRaWAN L2 1.0.4): PHYPayload parsing and building, MIC (AES-CMAC) and FRMPayload
encryption, join requests, and the Semtech UDP packet-forwarder protocol (PUSH_DATA / PUSH_ACK, PULL_DATA / PULL_ACK).
Opcare's own code; `cryptography` (Apache-2.0 / BSD) provides AES and CMAC."""
from __future__ import annotations

import base64
import json
import socket
import struct

from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes
from cryptography.hazmat.primitives.cmac import CMAC

JOIN_REQUEST, JOIN_ACCEPT, UNCONF_UP, UNCONF_DOWN, CONF_UP, CONF_DOWN, REJOIN, PROPRIETARY = range(8)
MTYPES = {0: "join_request", 1: "join_accept", 2: "unconfirmed_up", 3: "unconfirmed_down", 4: "confirmed_up", 5: "confirmed_down",
          6: "rejoin", 7: "proprietary"}
PUSH_DATA, PUSH_ACK, PULL_DATA, PULL_RESP, PULL_ACK, TX_ACK = 0, 1, 2, 3, 4, 5


class LoraError(Exception):
    pass


def _aes_ecb(key: bytes, data: bytes) -> bytes:
    e = Cipher(algorithms.AES(key), modes.ECB()).encryptor()
    return e.update(data) + e.finalize()


def _cmac(key: bytes, data: bytes) -> bytes:
    c = CMAC(algorithms.AES(key))
    c.update(data)
    return c.finalize()


def crypt_frm(key: bytes, dev_addr: int, fcnt: int, uplink: bool, data: bytes) -> bytes:
    """FRMPayload encryption = decryption (AES-128 in a counter-like mode, 4.3.3)."""
    out = bytearray()
    for i in range((len(data) + 15) // 16):
        a = bytes([1, 0, 0, 0, 0, 0 if uplink else 1]) + struct.pack("<II", dev_addr, fcnt) + bytes([0, i + 1])
        s = _aes_ecb(key, a)
        chunk = data[16 * i:16 * i + 16]
        out += bytes(x ^ y for x, y in zip(chunk, s))
    return bytes(out)


def data_mic(nwk_s_key: bytes, dev_addr: int, fcnt: int, uplink: bool, msg: bytes) -> bytes:
    b0 = bytes([0x49, 0, 0, 0, 0, 0 if uplink else 1]) + struct.pack("<II", dev_addr, fcnt) + bytes([0, len(msg)])
    return _cmac(nwk_s_key, b0 + msg)[:4]


def join_mic(app_key: bytes, msg: bytes) -> bytes:
    return _cmac(app_key, msg)[:4]


def parse(phy: bytes) -> dict:
    """PHYPayload -> fields. FRMPayload stays encrypted (see decrypt())."""
    if len(phy) < 5:
        raise LoraError("PHYPayload too short")
    mtype, major = phy[0] >> 5, phy[0] & 3
    out = {"mtype": MTYPES[mtype], "major": major, "mic": phy[-4:].hex(), "raw": phy}
    if mtype == JOIN_REQUEST:
        if len(phy) != 23:
            raise LoraError("join request must be 23 bytes")
        out.update(join_eui=phy[1:9][::-1].hex(), dev_eui=phy[9:17][::-1].hex(), dev_nonce=struct.unpack("<H", phy[17:19])[0])
        return out
    if mtype not in (UNCONF_UP, UNCONF_DOWN, CONF_UP, CONF_DOWN):
        return out
    if len(phy) < 12:
        raise LoraError("data frame too short")
    dev_addr, fctrl, fcnt = struct.unpack("<IBH", phy[1:8])
    fopts_len = fctrl & 0x0F
    pos = 8 + fopts_len
    if pos > len(phy) - 4:
        raise LoraError("FOpts run past the frame")
    body = phy[pos:-4]
    out.update(dev_addr=f"{dev_addr:08x}", dev_addr_int=dev_addr, adr=bool(fctrl & 0x80), ack=bool(fctrl & 0x20),
               fcnt16=fcnt, fopts=phy[8:pos].hex(), uplink=mtype in (UNCONF_UP, CONF_UP), confirmed=mtype in (CONF_UP, CONF_DOWN),
               fport=body[0] if body else None, frm=body[1:] if body else b"")
    return out


def full_fcnt(fcnt16: int, last: int | None) -> int:
    """The 32-bit frame counter from its 16 transmitted bits and the last one seen."""
    if last is None:
        return fcnt16
    cand = (last & ~0xFFFF) | fcnt16
    if cand < last - 0x8000:
        cand += 0x10000
    return cand


def check_mic(f: dict, nwk_s_key: bytes, fcnt32: int) -> bool:
    return data_mic(nwk_s_key, f["dev_addr_int"], fcnt32, f["uplink"], f["raw"][:-4]).hex() == f["mic"]


def decrypt(f: dict, app_s_key: bytes, nwk_s_key: bytes | None, fcnt32: int) -> bytes:
    key = nwk_s_key if f["fport"] == 0 else app_s_key
    if key is None:
        raise LoraError("no key for FPort 0")
    return crypt_frm(key, f["dev_addr_int"], fcnt32, f["uplink"], f["frm"])


def build_data_up(dev_addr: int, fcnt: int, fport: int, payload: bytes, nwk_s_key: bytes, app_s_key: bytes,
                  confirmed: bool = False, adr: bool = True) -> bytes:
    """An uplink data frame (simulators and tests)."""
    mhdr = bytes([(CONF_UP if confirmed else UNCONF_UP) << 5])
    msg = mhdr + struct.pack("<IBH", dev_addr, 0x80 if adr else 0, fcnt & 0xFFFF) + bytes([fport]) + crypt_frm(app_s_key, dev_addr, fcnt, True, payload)
    return msg + data_mic(nwk_s_key, dev_addr, fcnt, True, msg)


def build_join_request(join_eui: str, dev_eui: str, dev_nonce: int, app_key: bytes) -> bytes:
    msg = bytes([JOIN_REQUEST << 5]) + bytes.fromhex(join_eui)[::-1] + bytes.fromhex(dev_eui)[::-1] + struct.pack("<H", dev_nonce)
    return msg + join_mic(app_key, msg)


# ------------------------------------------------------------------ Semtech UDP packet forwarder (v2)
def parse_udp(data: bytes) -> dict:
    if len(data) < 4 or data[0] not in (1, 2):
        raise LoraError("not a Semtech UDP packet")
    ver, token, ident = data[0], struct.unpack(">H", data[1:3])[0], data[3]
    out = {"version": ver, "token": token, "type": ident}
    if ident in (PUSH_DATA, PULL_DATA, TX_ACK):
        if len(data) < 12:
            raise LoraError("short packet")
        out["gateway"] = data[4:12].hex()
        if ident in (PUSH_DATA, TX_ACK) and len(data) > 12:
            try:
                out["json"] = json.loads(data[12:].decode("utf-8"))
            except (UnicodeDecodeError, ValueError):
                raise LoraError("bad JSON in PUSH_DATA") from None
    return out


def ack(pkt: dict) -> bytes | None:
    """PUSH_ACK for PUSH_DATA, PULL_ACK for PULL_DATA (the protocol's acknowledgements; nothing else is ever sent)."""
    t = {PUSH_DATA: PUSH_ACK, PULL_DATA: PULL_ACK}.get(pkt["type"])
    return None if t is None else bytes([pkt["version"]]) + struct.pack(">H", pkt["token"]) + bytes([t])


def push_data(gateway: str, rxpk: list[dict] | None = None, stat: dict | None = None, token: int = 0) -> bytes:
    body = {}
    if rxpk:
        body["rxpk"] = rxpk
    if stat:
        body["stat"] = stat
    return bytes([2]) + struct.pack(">H", token) + bytes([PUSH_DATA]) + bytes.fromhex(gateway) + json.dumps(body).encode()


def rxpk(phy: bytes, rssi: int = -80, snr: float = 7.5, freq: float = 868.1, sf: int = 7, bw: int = 125, tmst: int = 0, chan: int = 0) -> dict:
    return {"tmst": tmst, "chan": chan, "rfch": 0, "freq": freq, "stat": 1, "modu": "LORA", "datr": f"SF{sf}BW{bw}", "codr": "4/5",
            "rssi": rssi, "lsnr": snr, "size": len(phy), "data": base64.b64encode(phy).decode()}


# Same helpers as connectors/srt/srt_connector/srt.py (Opcare's own code), copied so this image needs no SRT package.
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
