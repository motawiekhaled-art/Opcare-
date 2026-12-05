"""DLMS/COSEM data (IEC 62056-6-2, Blue Book): the A-XDR encoding of Data, OBIS codes, COSEM date-time, units.
Opcare code."""
from __future__ import annotations

import re
import struct
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone

NULL, ARRAY, STRUCTURE, BOOLEAN, BIT_STRING, INT32, UINT32 = 0, 1, 2, 3, 4, 5, 6
OCTET_STRING, VISIBLE_STRING, UTF8_STRING, BCD = 9, 10, 12, 13
INT8, INT16, UINT8, UINT16, COMPACT_ARRAY, INT64, UINT64, ENUM, FLOAT32, FLOAT64 = 15, 16, 17, 18, 19, 20, 21, 22, 23, 24
DATE_TIME, DATE, TIME, DONT_CARE = 25, 26, 27, 255
_FIXED = {BOOLEAN: (1, ">?"), INT32: (4, ">i"), UINT32: (4, ">I"), BCD: (1, ">B"), INT8: (1, ">b"), INT16: (2, ">h"),
          UINT8: (1, ">B"), UINT16: (2, ">H"), INT64: (8, ">q"), UINT64: (8, ">Q"), ENUM: (1, ">B"), FLOAT32: (4, ">f"),
          FLOAT64: (8, ">d")}


class DecodeError(ValueError):
    pass


@dataclass(frozen=True)
class Typed:
    """A value with an explicit DLMS type, for encoding (e.g. Typed(UINT16, 8))."""
    tag: int
    value: object


@dataclass(frozen=True)
class DateTime:
    """A COSEM date-time with its unspecified fields kept (None), as the meter sent it."""
    year: int | None
    month: int | None
    day: int | None
    hour: int | None
    minute: int | None
    second: int | None
    hundredths: int | None
    deviation: int | None           # minutes; Blue Book: local time + deviation = UTC
    status: int | None

    def to_utc(self, tz=None, inverted: bool = False) -> datetime | None:
        """-> an aware UTC datetime; None when the date is not fully specified. Without a deviation the meter's time
        zone (tz, a tzinfo) is used, else UTC."""
        if None in (self.year, self.month, self.day):
            return None
        try:
            local = datetime(self.year, self.month, self.day, self.hour or 0, self.minute or 0, self.second or 0,
                             (self.hundredths or 0) * 10000)
        except ValueError:
            return None
        if self.deviation is not None:
            dev = -self.deviation if inverted else self.deviation
            return (local + timedelta(minutes=dev)).replace(tzinfo=timezone.utc)
        if tz is not None:
            return local.replace(tzinfo=tz).astimezone(timezone.utc)
        return local.replace(tzinfo=timezone.utc)

    def iso(self, tz=None, inverted: bool = False) -> str | None:
        d = self.to_utc(tz, inverted)
        return d.isoformat(timespec="milliseconds").replace("+00:00", "Z") if d else None


def parse_datetime(b: bytes) -> DateTime:
    if len(b) != 12:
        raise DecodeError(f"a date-time has 12 bytes, not {len(b)}")
    year = struct.unpack(">H", b[0:2])[0]
    dev = struct.unpack(">h", b[9:11])[0]
    u = lambda v, none=0xFF: None if v == none else v                                  # noqa: E731
    return DateTime(None if year == 0xFFFF else year, u(b[2]) if b[2] not in (0xFD, 0xFE) else None,
                    u(b[3]) if b[3] not in (0xFD, 0xFE) else None, u(b[5]), u(b[6]), u(b[7]), u(b[8]),
                    None if dev == -0x8000 else dev, u(b[11]))


def encode_datetime(d: datetime, deviation: int | None = None, inverted: bool = False) -> bytes:
    """d in UTC (aware) or local; with a deviation the local time is d - deviation (Blue Book sign)."""
    if d.tzinfo is not None:
        d = d.astimezone(timezone.utc).replace(tzinfo=None)
        if deviation is not None:
            d = d - timedelta(minutes=-deviation if inverted else deviation)
    dev = 0x8000 if deviation is None else deviation & 0xFFFF
    return struct.pack(">HBBBBBBBHB", d.year, d.month, d.day, d.isoweekday(), d.hour, d.minute, d.second,
                       d.microsecond // 10000, dev, 0x00)


# ---------------------------------------------------------------- lengths and Data
def enc_len(n: int) -> bytes:
    if n < 0x80:
        return bytes([n])
    b = n.to_bytes((n.bit_length() + 7) // 8, "big")
    return bytes([0x80 | len(b)]) + b


def dec_len(b: bytes, i: int) -> tuple[int, int]:
    if i >= len(b):
        raise DecodeError("truncated length")
    n = b[i]
    if n < 0x80:
        return n, i + 1
    k = n & 0x7F
    if k == 0 or k > 4 or i + 1 + k > len(b):
        raise DecodeError("bad length")
    return int.from_bytes(b[i + 1:i + 1 + k], "big"), i + 1 + k


def encode(v) -> bytes:
    """Python -> Data: None null, bool, int (int32 / int64 by size), float (float64), str (visible-string),
    bytes (octet-string), list (array), tuple (structure), Typed for any other type."""
    if isinstance(v, Typed):
        t, x = v.tag, v.value
        if t in _FIXED:
            return bytes([t]) + struct.pack(_FIXED[t][1], x)
        if t in (OCTET_STRING, VISIBLE_STRING, UTF8_STRING):
            raw = x if isinstance(x, bytes) else str(x).encode("utf-8" if t == UTF8_STRING else "ascii")
            return bytes([t]) + enc_len(len(raw)) + raw
        if t == BIT_STRING:
            bits, n = x
            return bytes([t]) + enc_len(n) + bits
        if t in (DATE_TIME, DATE, TIME):
            return bytes([t]) + x
        if t == ARRAY:
            return bytes([t]) + enc_len(len(x)) + b"".join(encode(e) for e in x)
        if t == STRUCTURE:
            return bytes([t]) + enc_len(len(x)) + b"".join(encode(e) for e in x)
        raise ValueError(f"cannot encode DLMS type {t}")
    if v is None:
        return bytes([NULL])
    if isinstance(v, bool):
        return bytes([BOOLEAN, 1 if v else 0])
    if isinstance(v, int):
        return encode(Typed(INT32, v)) if -2 ** 31 <= v < 2 ** 31 else encode(Typed(INT64, v))
    if isinstance(v, float):
        return encode(Typed(FLOAT64, v))
    if isinstance(v, str):
        return encode(Typed(VISIBLE_STRING, v))
    if isinstance(v, (bytes, bytearray)):
        return encode(Typed(OCTET_STRING, bytes(v)))
    if isinstance(v, list):
        return encode(Typed(ARRAY, v))
    if isinstance(v, tuple):
        return encode(Typed(STRUCTURE, list(v)))
    raise ValueError(f"cannot encode {type(v).__name__}")


def decode(b: bytes, i: int = 0):
    """Data -> (python value, next index). Arrays -> list, structures -> tuple, octet strings -> bytes,
    date-time octet strings stay bytes (see parse_datetime), date-time / date / time types -> DateTime / bytes."""
    if i >= len(b):
        raise DecodeError("truncated data")
    return _value(b[i], b, i + 1)


def _value(t: int, b: bytes, i: int):
    if t == NULL or t == DONT_CARE:
        return None, i
    if t in _FIXED:
        n, fmt = _FIXED[t]
        if i + n > len(b):
            raise DecodeError("truncated value")
        v = struct.unpack(fmt, b[i:i + n])[0]
        if t == BCD:
            v = (v >> 4) * 10 + (v & 0x0F)
        return v, i + n
    if t in (ARRAY, STRUCTURE):
        n, i = dec_len(b, i)
        items = []
        for _ in range(n):
            v, i = decode(b, i)
            items.append(v)
        return (items if t == ARRAY else tuple(items)), i
    if t in (OCTET_STRING, VISIBLE_STRING, UTF8_STRING):
        n, i = dec_len(b, i)
        raw = b[i:i + n]
        if len(raw) < n:
            raise DecodeError("truncated string")
        if t == OCTET_STRING:
            return bytes(raw), i + n
        return raw.decode("utf-8" if t == UTF8_STRING else "latin-1"), i + n
    if t == BIT_STRING:
        n, i = dec_len(b, i)
        k = (n + 7) // 8
        bits = int.from_bytes(b[i:i + k], "big") >> (k * 8 - n) if k else 0
        return format(bits, f"0{n}b") if n else "", i + k
    if t == DATE_TIME:
        return parse_datetime(b[i:i + 12]), i + 12
    if t == DATE:
        return bytes(b[i:i + 5]), i + 5
    if t == TIME:
        return bytes(b[i:i + 4]), i + 4
    if t == COMPACT_ARRAY:
        desc, i = _type_desc(b, i)
        n, i = dec_len(b, i)
        end, items = i + n, []
        while i < end:
            v, i = _decode_typed(desc, b, i)
            items.append(v)
        return items, end
    raise DecodeError(f"unknown DLMS data type {t}")


def _type_desc(b: bytes, i: int):
    t = b[i]
    i += 1
    if t == ARRAY:
        n = struct.unpack(">H", b[i:i + 2])[0]
        inner, i = _type_desc(b, i + 2)
        return (ARRAY, n, inner), i
    if t == STRUCTURE:
        n, i = dec_len(b, i)
        fields = []
        for _ in range(n):
            f, i = _type_desc(b, i)
            fields.append(f)
        return (STRUCTURE, fields), i
    return (t,), i


def _decode_typed(desc, b: bytes, i: int):
    if desc[0] == STRUCTURE:
        out = []
        for f in desc[1]:
            v, i = _decode_typed(f, b, i)
            out.append(v)
        return tuple(out), i
    if desc[0] == ARRAY:
        out = []
        for _ in range(desc[1]):
            v, i = _decode_typed(desc[2], b, i)
            out.append(v)
        return out, i
    return _value(desc[0], b, i)


# ---------------------------------------------------------------- OBIS
_OBIS_RE = re.compile(r"^\s*(\d{1,3})[-.](\d{1,3})[:.](\d{1,3})\.(\d{1,3})\.(\d{1,3})(?:[.*](\d{1,3}))?\s*$")


def obis_bytes(text: str) -> bytes:
    """'1.0.1.8.0.255', '1-0:1.8.0.255', '1-0:1.8.0*255' or '1-0:1.8.0' (F = 255) -> 6 bytes."""
    m = _OBIS_RE.match(text)
    if not m:
        raise ValueError(f"'{text}' is not an OBIS code (A.B.C.D.E.F or A-B:C.D.E*F)")
    parts = [int(x) if x is not None else 255 for x in m.groups()]
    if any(p > 255 for p in parts):
        raise ValueError(f"'{text}': OBIS groups are 0..255")
    return bytes(parts)


def obis_text(b: bytes) -> str:
    return ".".join(str(x) for x in b)


def obis_norm(text: str) -> str:
    return obis_text(obis_bytes(text))


# ---------------------------------------------------------------- units and names
UNITS = {1: "a", 2: "mo", 3: "wk", 4: "d", 5: "h", 6: "min", 7: "s", 8: "°", 9: "°C", 10: "currency", 11: "m", 12: "m/s",
         13: "m³", 14: "m³", 15: "m³/h", 16: "m³/h", 17: "m³/d", 18: "m³/d", 19: "l", 20: "kg", 21: "N", 22: "Nm", 23: "Pa",
         24: "bar", 25: "J", 26: "J/h", 27: "W", 28: "VA", 29: "var", 30: "Wh", 31: "VAh", 32: "varh", 33: "A", 34: "C",
         35: "V", 36: "V/m", 37: "F", 38: "Ω", 39: "Ωm²/m", 40: "Wb", 41: "T", 42: "A/m", 43: "H", 44: "Hz", 45: "1/(Wh)",
         46: "1/(varh)", 47: "1/(VAh)", 48: "V²h", 49: "A²h", 50: "kg/s", 51: "S", 52: "K", 53: "1/(V²h)", 54: "1/(A²h)",
         55: "1/m³", 56: "%", 57: "Ah", 60: "Wh/m³", 61: "J/m³", 62: "mol %", 63: "g/m³", 64: "Pa s", 65: "J/kg",
         70: "dBm", 71: "dBµV", 72: "dB", 254: "other", 255: ""}

CLASSES = {1: "Data", 3: "Register", 4: "Extended register", 5: "Demand register", 7: "Profile generic", 8: "Clock",
           9: "Script table", 11: "Special days table", 15: "Association LN", 17: "SAP assignment", 18: "Image transfer",
           20: "Activity calendar", 21: "Register monitor", 22: "Single action schedule", 23: "IEC HDLC setup",
           40: "Push setup", 41: "TCP-UDP setup", 42: "IPv4 setup", 43: "MAC address setup", 45: "GPRS modem setup",
           47: "GSM diagnostic", 64: "Security setup", 70: "Disconnect control", 71: "Limiter", 72: "M-Bus client",
           74: "M-Bus master port setup", 77: "M-Bus diagnostic"}

_C = {1: "+A active energy import", 2: "-A active energy export", 3: "+R reactive energy import", 4: "-R reactive energy export",
      9: "+S apparent energy import", 10: "-S apparent energy export", 13: "Power factor", 14: "Frequency",
      15: "|A| active energy (absolute)", 16: "A active energy (net)", 21: "+A L1", 22: "-A L1", 31: "Current L1",
      32: "Voltage L1", 33: "Power factor L1", 41: "+A L2", 42: "-A L2", 51: "Current L2", 52: "Voltage L2",
      53: "Power factor L2", 61: "+A L3", 62: "-A L3", 71: "Current L3", 72: "Voltage L3", 73: "Power factor L3",
      91: "Current neutral", 81: "Phase angle"}
_D = {4: "current average", 5: "last average", 6: "maximum demand", 7: "instantaneous", 8: "time integral (energy)",
      9: "time integral 2", 24: "average", 25: "average 2", 29: "time integral 5"}
NAMES = {"0.0.1.0.0.255": "Clock", "0.0.40.0.0.255": "Current association", "0.0.42.0.0.255": "COSEM logical device name",
         "0.0.96.1.0.255": "Meter serial number", "0.0.96.1.1.255": "Manufacturer serial number",
         "0.0.96.1.2.255": "Device ID 3", "1.0.0.2.0.255": "Firmware version", "0.0.96.3.10.255": "Disconnect control",
         "0.0.96.7.21.255": "Number of power failures", "0.0.96.7.9.255": "Number of long power failures",
         "0.0.96.10.1.255": "Status register", "0.0.96.14.0.255": "Current tariff", "1.0.99.1.0.255": "Load profile 1",
         "1.0.99.2.0.255": "Load profile 2", "0.0.99.98.0.255": "Standard event log", "1.0.98.1.0.255": "Daily / billing values",
         "0.0.43.1.0.255": "Invocation counter (management)", "0.0.43.1.1.255": "Invocation counter (client 1)",
         "0.0.43.0.0.255": "Security setup", "7.0.3.0.0.255": "Gas volume", "8.0.1.0.0.255": "Water volume",
         "0.0.24.2.1.255": "M-Bus value 1", "0.0.24.1.0.255": "M-Bus client"}


def obis_name(text: str) -> str:
    """A readable name for common OBIS codes (electricity group C / D), else ''."""
    if text in NAMES:
        return NAMES[text]
    a, b, c, d, e, f = (int(x) for x in text.split("."))
    if a == 1 and c in _C:
        base = _C[c]
        if d in _D and d != 8:                        # D = 8 (energy register) is what the name already says
            base += f", {_D[d]}"
        if e:
            base += f", tariff {e}"
        if f != 255:
            base += f" (billing period {f})"
        return base
    return ""
