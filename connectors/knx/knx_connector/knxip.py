"""KNXnet/IP and cEMI (ISO/IEC 14543-3, KNX Standard 03_08 and 03_06_03), Opcare code on the standard library.

Read-only by construction: the only cEMI frame this module builds is an L_Data.req carrying A_GroupValue_Read.
There is no builder for A_GroupValue_Write, A_GroupValue_Response, property writes, memory writes or device
management. The KNXnet/IP services built are the ones a tunnelling client needs to connect, stay connected and
acknowledge received frames, plus search and description for discovery.
"""
from __future__ import annotations

import ipaddress
import struct
from dataclasses import dataclass

PORT = 3671
MULTICAST = "224.0.23.12"

# service types (03_08_02 section 7)
SEARCH_REQUEST, SEARCH_RESPONSE = 0x0201, 0x0202
DESCRIPTION_REQUEST, DESCRIPTION_RESPONSE = 0x0203, 0x0204
CONNECT_REQUEST, CONNECT_RESPONSE = 0x0205, 0x0206
CONNECTIONSTATE_REQUEST, CONNECTIONSTATE_RESPONSE = 0x0207, 0x0208
DISCONNECT_REQUEST, DISCONNECT_RESPONSE = 0x0209, 0x020A
TUNNELLING_REQUEST, TUNNELLING_ACK = 0x0420, 0x0421
ROUTING_INDICATION, ROUTING_LOST_MESSAGE, ROUTING_BUSY = 0x0530, 0x0531, 0x0532
SECURE_WRAPPER = 0x0950

# cEMI message codes (03_06_03 section 4.1.3)
L_DATA_REQ, L_DATA_CON, L_DATA_IND = 0x11, 0x2E, 0x29
# APCI (03_03_07)
GROUP_READ, GROUP_RESPONSE, GROUP_WRITE = 0x000, 0x040, 0x080

TUNNEL_CONNECTION, TUNNEL_LINKLAYER = 0x04, 0x02
STATUS = {0x00: "E_NO_ERROR", 0x01: "E_HOST_PROTOCOL_TYPE", 0x02: "E_VERSION_NOT_SUPPORTED", 0x04: "E_SEQUENCE_NUMBER",
          0x21: "E_CONNECTION_ID", 0x22: "E_CONNECTION_TYPE", 0x23: "E_CONNECTION_OPTION", 0x24: "E_NO_MORE_CONNECTIONS",
          0x25: "E_NO_MORE_UNIQUE_CONNECTIONS", 0x26: "E_DATA_CONNECTION", 0x27: "E_KNX_CONNECTION", 0x28: "E_AUTHORISATION_ERROR",
          0x29: "E_TUNNELLING_LAYER"}
FAMILIES = {0x02: "core", 0x03: "device management", 0x04: "tunnelling", 0x05: "routing", 0x06: "remote logging",
            0x07: "remote configuration", 0x08: "object server", 0x09: "security"}
MEDIUM = {0x01: "TP0", 0x02: "TP1", 0x04: "PL110", 0x10: "RF", 0x20: "KNX IP"}


class KnxIpError(Exception):
    pass


# ---------------------------------------------------------------- addresses
def parse_group(text) -> int:
    """'1/2/3' (3 levels), '1/515' (2 levels), '2563' or an int -> 16-bit group address."""
    if isinstance(text, int):
        ga = text
    else:
        s = str(text).strip()
        parts = s.split("/")
        try:
            if len(parts) == 3:
                m, mi, sub = (int(x) for x in parts)
                if not (0 <= m <= 31 and 0 <= mi <= 7 and 0 <= sub <= 255):
                    raise ValueError
                ga = (m << 11) | (mi << 8) | sub
            elif len(parts) == 2:
                m, sub = (int(x) for x in parts)
                if not (0 <= m <= 31 and 0 <= sub <= 2047):
                    raise ValueError
                ga = (m << 11) | sub
            elif len(parts) == 1:
                ga = int(parts[0])
            else:
                raise ValueError
        except ValueError:
            raise KnxIpError(f"'{text}' is not a group address (main/middle/sub, e.g. 1/2/3)") from None
    if not 1 <= ga <= 0xFFFF:
        raise KnxIpError(f"group address {text} is out of range")
    return ga


def group_str(ga: int) -> str:
    return f"{ga >> 11}/{(ga >> 8) & 7}/{ga & 0xFF}"


def parse_individual(text: str) -> int:
    try:
        a, l, d = (int(x) for x in str(text).split("."))
        if 0 <= a <= 15 and 0 <= l <= 15 and 0 <= d <= 255:
            return (a << 12) | (l << 8) | d
    except ValueError:
        pass
    raise KnxIpError(f"'{text}' is not an individual address (area.line.device, e.g. 1.1.250)")


def individual_str(ia: int) -> str:
    return f"{ia >> 12}.{(ia >> 8) & 0xF}.{ia & 0xFF}"


# ---------------------------------------------------------------- frames
def frame(service: int, body: bytes) -> bytes:
    return struct.pack(">BBHH", 0x06, 0x10, service, 6 + len(body)) + body


def parse_frame(data: bytes) -> tuple[int, bytes]:
    if len(data) < 6 or data[0] != 0x06 or data[1] != 0x10:
        raise KnxIpError("not a KNXnet/IP 1.0 frame")
    service, total = struct.unpack_from(">HH", data, 2)
    if total > len(data) or total < 6:
        raise KnxIpError("KNXnet/IP length does not match the datagram")
    return service, data[6:total]


def hpai(host: str = "0.0.0.0", port: int = 0, tcp: bool = False) -> bytes:
    return struct.pack(">BB4sH", 8, 0x02 if tcp else 0x01, ipaddress.IPv4Address(host).packed, port)


def parse_hpai(b: bytes) -> tuple[str, int]:
    if len(b) < 8 or b[0] != 8:
        raise KnxIpError("bad HPAI")
    return str(ipaddress.IPv4Address(b[2:6])), struct.unpack_from(">H", b, 6)[0]


def search_request(local: tuple[str, int]) -> bytes:
    return frame(SEARCH_REQUEST, hpai(*local))


def description_request(local: tuple[str, int]) -> bytes:
    return frame(DESCRIPTION_REQUEST, hpai(*local))


def connect_request(control: tuple[str, int], data: tuple[str, int]) -> bytes:
    return frame(CONNECT_REQUEST, hpai(*control) + hpai(*data) + bytes([4, TUNNEL_CONNECTION, TUNNEL_LINKLAYER, 0]))


def connectionstate_request(channel: int, control: tuple[str, int]) -> bytes:
    return frame(CONNECTIONSTATE_REQUEST, bytes([channel, 0]) + hpai(*control))


def disconnect_request(channel: int, control: tuple[str, int]) -> bytes:
    return frame(DISCONNECT_REQUEST, bytes([channel, 0]) + hpai(*control))


def tunnelling_request(channel: int, seq: int, cemi: bytes) -> bytes:
    return frame(TUNNELLING_REQUEST, bytes([4, channel, seq & 0xFF, 0]) + cemi)


def tunnelling_ack(channel: int, seq: int, status: int = 0) -> bytes:
    return frame(TUNNELLING_ACK, bytes([4, channel, seq & 0xFF, status]))


def disconnect_response(channel: int, status: int = 0) -> bytes:
    return frame(DISCONNECT_RESPONSE, bytes([channel, status]))


def routing_indication(cemi: bytes) -> bytes:
    return frame(ROUTING_INDICATION, cemi)


@dataclass
class ConnectResponse:
    channel: int
    status: int
    data_endpoint: tuple[str, int] | None
    individual_address: int | None


def parse_connect_response(body: bytes) -> ConnectResponse:
    if len(body) < 2:
        raise KnxIpError("short CONNECT_RESPONSE")
    ch, st = body[0], body[1]
    if st != 0:
        return ConnectResponse(ch, st, None, None)
    if len(body) < 14:
        raise KnxIpError("short CONNECT_RESPONSE")
    ep = parse_hpai(body[2:10])
    crd = body[10:]
    ia = struct.unpack_from(">H", crd, 2)[0] if len(crd) >= 4 and crd[1] == TUNNEL_CONNECTION else None
    return ConnectResponse(ch, st, ep, ia)


@dataclass
class Connection:
    channel: int
    seq: int
    status: int
    cemi: bytes


def parse_tunnelling(body: bytes) -> Connection:
    if len(body) < 4 or body[0] != 4:
        raise KnxIpError("bad connection header")
    return Connection(body[1], body[2], body[3], body[4:])


def parse_dibs(body: bytes) -> dict:
    """Device information and supported service families DIBs (03_08_02 section 7.5.4)."""
    out: dict = {}
    i = 0
    while i + 2 <= len(body):
        ln, typ = body[i], body[i + 1]
        if ln < 2 or i + ln > len(body):
            break
        d = body[i + 2:i + ln]
        if typ == 0x01 and len(d) >= 52:
            out.update(medium=MEDIUM.get(d[0], f"0x{d[0]:02x}"), programming_mode=bool(d[1] & 1),
                       individual_address=individual_str(struct.unpack_from(">H", d, 2)[0]),
                       serial=d[6:12].hex(), multicast=str(ipaddress.IPv4Address(d[12:16])),
                       mac=":".join(f"{x:02x}" for x in d[16:22]),
                       name=d[22:52].split(b"\x00", 1)[0].decode("latin-1").strip())
        elif typ == 0x02:
            out["services"] = {FAMILIES.get(d[k], f"0x{d[k]:02x}"): d[k + 1] for k in range(0, len(d) - 1, 2)}
        i += ln
    return out


# ---------------------------------------------------------------- cEMI
def group_read_req(ga: int, source: int = 0) -> bytes:
    """cEMI L_Data.req, standard frame, low priority, group destination, hop count 6, A_GroupValue_Read."""
    return bytes([L_DATA_REQ, 0x00, 0xBC, 0xE0]) + struct.pack(">HH", source, ga) + bytes([0x01, 0x00, GROUP_READ])


@dataclass
class Telegram:
    code: int                 # L_DATA_IND / L_DATA_CON / L_DATA_REQ
    source: int
    dest: int
    group: bool
    apci: int                 # GROUP_READ / GROUP_RESPONSE / GROUP_WRITE / other
    payload: bytes            # data bytes; for 6-bit values one byte holding the value
    small: bool               # value was inside the APCI octet (<= 6 bits)
    confirm_error: bool = False
    repeated: bool = False

    @property
    def kind(self) -> str:
        return {GROUP_READ: "read", GROUP_RESPONSE: "response", GROUP_WRITE: "write"}.get(self.apci, f"apci 0x{self.apci:03x}")


def parse_cemi(cemi: bytes) -> Telegram:
    if len(cemi) < 2:
        raise KnxIpError("short cEMI frame")
    code, addil = cemi[0], cemi[1]
    if code not in (L_DATA_IND, L_DATA_CON, L_DATA_REQ):
        raise KnxIpError(f"cEMI message code 0x{code:02x} is not L_Data")
    i = 2 + addil
    if len(cemi) < i + 8:
        raise KnxIpError("short cEMI L_Data frame")
    c1, c2 = cemi[i], cemi[i + 1]
    src, dst = struct.unpack_from(">HH", cemi, i + 2)
    length = cemi[i + 6]
    tpdu = cemi[i + 7:i + 8 + length]
    if len(tpdu) < 1:
        raise KnxIpError("empty TPDU")
    if len(tpdu) == 1:                                # T_Data without APCI (e.g. T_Connect) — not group data
        return Telegram(code, src, dst, bool(c2 & 0x80), -1, b"", False, bool(c1 & 1), not (c1 & 0x20))
    apci = ((tpdu[0] & 0x03) << 8) | tpdu[1]
    if length == 1:                                    # data in the low 6 bits of the APCI octet
        return Telegram(code, src, dst, bool(c2 & 0x80), apci & 0x3C0, bytes([apci & 0x3F]), True, bool(c1 & 1), not (c1 & 0x20))
    return Telegram(code, src, dst, bool(c2 & 0x80), apci & 0x3C0, bytes(tpdu[2:]), False, bool(c1 & 1), not (c1 & 0x20))


# ---------------------------------------------------------------- datapoint types (03_07_02)
DPT_INFO = {   # main type -> (bytes, default data type, label); bytes 0 = 6-bit value inside the APCI octet
    1: (0, "bool", "1-bit"), 2: (0, "int", "1-bit controlled"), 3: (0, "int", "3-bit controlled (dimming / blinds)"),
    4: (1, "string", "character"), 5: (1, "float", "8-bit unsigned"), 6: (1, "int", "8-bit signed"),
    7: (2, "int", "16-bit unsigned"), 8: (2, "int", "16-bit signed"), 9: (2, "float", "2-byte float"),
    10: (3, "string", "time of day"), 11: (3, "string", "date"), 12: (4, "int", "32-bit unsigned"),
    13: (4, "int", "32-bit signed"), 14: (4, "float", "4-byte float"), 16: (14, "string", "string"),
    17: (1, "int", "scene number"), 18: (1, "int", "scene control"), 19: (8, "string", "date and time"),
    20: (1, "enum", "8-bit enumeration"), 29: (8, "int", "64-bit signed"), 232: (3, "string", "RGB colour"),
    251: (6, "string", "RGBW colour"),
}
SUB_LABELS = {"1.001": "switch", "1.002": "boolean", "1.003": "enable", "1.005": "alarm", "1.008": "up/down", "1.009": "open/close",
              "1.011": "state", "1.018": "occupancy", "1.019": "window/door", "3.007": "dimming", "3.008": "blinds",
              "5.001": "percent (0..100 %)", "5.003": "angle (°)", "5.004": "percent (0..255 %)", "5.010": "counter pulses",
              "7.001": "pulses", "7.012": "current (mA)", "7.013": "brightness (lux)", "8.001": "pulses difference",
              "9.001": "temperature (°C)", "9.002": "temperature difference (K)", "9.004": "lux", "9.005": "wind speed (m/s)",
              "9.006": "pressure (Pa)", "9.007": "humidity (%)", "9.008": "air quality (ppm)", "9.020": "voltage (mV)",
              "9.021": "current (mA)", "9.024": "power (kW)", "12.001": "counter pulses", "13.001": "counter pulses",
              "13.010": "active energy (Wh)", "13.013": "active energy (kWh)", "14.019": "electric current (A)",
              "14.027": "electric potential (V)", "14.033": "frequency (Hz)", "14.056": "power (W)", "14.068": "temperature (°C)",
              "16.000": "ASCII string", "16.001": "ISO 8859-1 string", "17.001": "scene number", "20.102": "HVAC mode",
              "20.105": "HVAC control mode", "232.600": "RGB"}
UNITS = {"5.001": "%", "5.003": "°", "7.012": "mA", "7.013": "lx", "9.001": "°C", "9.002": "K", "9.004": "lx", "9.005": "m/s",
         "9.006": "Pa", "9.007": "%", "9.008": "ppm", "9.020": "mV", "9.021": "mA", "9.024": "kW", "13.010": "Wh", "13.013": "kWh",
         "14.019": "A", "14.027": "V", "14.033": "Hz", "14.056": "W", "14.068": "°C"}
HVAC_MODE = {0: "auto", 1: "comfort", 2: "standby", 3: "economy", 4: "building protection"}


def dpt_parse(text: str) -> tuple[int, int | None]:
    """'9.001', '9', 'DPST-9-1', 'DPT-9' -> (9, 1) / (9, None)."""
    s = str(text).strip().upper()
    try:
        if s.startswith(("DPST-", "DPT-")):
            parts = s.split("-")[1:]
            return int(parts[0]), (int(parts[1]) if len(parts) > 1 else None)
        main, _, sub = s.partition(".")
        return int(main), (int(sub) if sub else None)
    except ValueError:
        raise KnxIpError(f"'{text}' is not a datapoint type (e.g. 9.001)") from None


def dpt_name(main: int, sub: int | None) -> str:
    return f"{main}.{sub:03d}" if sub is not None else str(main)


def float16(b: bytes) -> float | None:
    raw = struct.unpack(">H", b)[0]
    if raw == 0x7FFF:
        return None                                    # "invalid data" (03_07_02 3.10)
    exp = (raw >> 11) & 0x0F
    mant = raw & 0x07FF
    if raw & 0x8000:
        mant -= 2048
    return round(0.01 * mant * (1 << exp), 2)


def decode(dpt: str, payload: bytes, small: bool):
    """Telegram data -> Python value for a datapoint type. Raises KnxIpError when the length does not fit."""
    main, sub = dpt_parse(dpt)
    info = DPT_INFO.get(main)
    if info is None:
        raise KnxIpError(f"datapoint type {dpt} is not supported")
    size = info[0]
    if size == 0:
        if not small or len(payload) != 1:
            raise KnxIpError(f"DPT {dpt} is a 6-bit value, the telegram has {len(payload)} byte(s)")
        v = payload[0]
        if main == 1:
            return bool(v & 1)
        if main == 2:
            return v & 3
        step = v & 7                                   # DPT 3: control bit + 3-bit step code
        return (step if v & 8 else -step)
    if small or len(payload) != size:
        raise KnxIpError(f"DPT {dpt} has {size} byte(s), the telegram has {0 if small else len(payload)}")
    b = payload
    if main == 4:
        return b.decode("latin-1")
    if main == 5:
        if sub == 1:
            return round(b[0] * 100 / 255, 1)
        if sub == 3:
            return round(b[0] * 360 / 255, 1)
        return b[0]
    if main == 6:
        return struct.unpack(">b", b)[0]
    if main == 7:
        return struct.unpack(">H", b)[0]
    if main == 8:
        v = struct.unpack(">h", b)[0]
        return round(v * 0.01, 2) if sub in (10,) else v
    if main == 9:
        v = float16(b)
        if v is None:
            raise KnxIpError("invalid value (0x7FFF)")
        return v
    if main == 10:
        return f"{b[0] & 0x1F:02d}:{b[1] & 0x3F:02d}:{b[2] & 0x3F:02d}"
    if main == 11:
        y = b[2] & 0x7F
        return f"{2000 + y if y < 90 else 1900 + y:04d}-{b[1] & 0x0F:02d}-{b[0] & 0x1F:02d}"
    if main == 12:
        return struct.unpack(">I", b)[0]
    if main == 13:
        return struct.unpack(">i", b)[0]
    if main == 14:
        return round(struct.unpack(">f", b)[0], 6)
    if main == 16:
        return b.split(b"\x00", 1)[0].decode("latin-1" if sub == 1 else "ascii", "replace")
    if main == 17:
        return (b[0] & 0x3F) + 1
    if main == 18:
        return (b[0] & 0x3F) + 1
    if main == 19:
        return f"{1900 + b[0]:04d}-{b[1] & 0x0F:02d}-{b[2] & 0x1F:02d}T{b[3] & 0x1F:02d}:{b[4] & 0x3F:02d}:{b[5] & 0x3F:02d}"
    if main == 20:
        return b[0]
    if main == 29:
        return struct.unpack(">q", b)[0]
    if main == 232:
        return "#" + b.hex()
    if main == 251:
        return "#" + b[:4].hex()
    raise KnxIpError(f"datapoint type {dpt} is not supported")


def guess(payload: bytes, small: bool) -> list[tuple[str, object]]:
    """Plausible readings of an unknown telegram, for browse (most likely first)."""
    if small:
        return [("1.001", bool(payload[0] & 1))] if payload[0] <= 1 else [("3.007", decode("3.007", payload, True)), ("2.001", payload[0] & 3)]
    n = len(payload)
    if n == 1:
        return [("5.001", decode("5.001", payload, False)), ("5.010", payload[0]), ("20.102", payload[0])]
    if n == 2:
        v = float16(payload)
        return ([("9.001", v)] if v is not None else []) + [("7.001", decode("7.001", payload, False)), ("8.001", decode("8.001", payload, False))]
    if n == 3:
        return [("10.001", decode("10.001", payload, False)), ("232.600", decode("232.600", payload, False))]
    if n == 4:
        f, i = decode("14.000", payload, False), decode("13.001", payload, False)
        exact = struct.unpack(">f", payload)[0]
        plausible = payload == b"\x00" * 4 or 1e-3 <= abs(exact) <= 1e9
        out = [("14.000", f), ("13.001", i)] if plausible else [("13.001", i), ("14.000", f)]
        return out + [("12.001", decode("12.001", payload, False))]
    if n == 14:
        return [("16.001", decode("16.001", payload, False))]
    if n == 8:
        return [("19.001", decode("19.001", payload, False)), ("29.000", decode("29.000", payload, False))]
    return []
