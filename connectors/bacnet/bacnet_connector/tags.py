"""BACnet tag encoding (ASHRAE 135 clause 20.2): application and context tags, opening and closing tags, and the
primitive values (Null, Boolean, Unsigned, Signed, Real, Double, OctetString, CharacterString, BitString, Enumerated,
Date, Time, ObjectIdentifier).
"""
from __future__ import annotations

import struct
from dataclasses import dataclass

NULL, BOOLEAN, UNSIGNED, SIGNED, REAL, DOUBLE, OCTETS, CHARSTR, BITSTR, ENUM, DATE, TIME, OBJID = range(13)
WILDCARD_INSTANCE = 4194303


class TagError(ValueError):
    pass


class Enumerated(int):
    """An ENUMERATED value (keeps its BACnet type through decoding)."""

    def __repr__(self) -> str:
        return f"Enumerated({int(self)})"


@dataclass(frozen=True)
class ObjectId:
    type: int
    instance: int

    def __str__(self) -> str:
        return f"{self.type}:{self.instance}"


@dataclass(frozen=True)
class BitString:
    bits: tuple

    def __getitem__(self, i: int) -> bool:
        return i < len(self.bits) and bool(self.bits[i])


@dataclass(frozen=True)
class Date:
    year: int | None      # None = unspecified (0xFF)
    month: int | None
    day: int | None
    weekday: int | None

    def __str__(self) -> str:
        f = lambda v, w: "*" * w if v is None else f"{v:0{w}d}"  # noqa: E731
        return f"{f(self.year, 4)}-{f(self.month, 2)}-{f(self.day, 2)}"


@dataclass(frozen=True)
class Time:
    hour: int | None
    minute: int | None
    second: int | None
    hundredths: int | None

    def __str__(self) -> str:
        f = lambda v: "**" if v is None else f"{v:02d}"  # noqa: E731
        return f"{f(self.hour)}:{f(self.minute)}:{f(self.second)}.{f(self.hundredths)}"


# ------------------------------------------------------------------ encoding
def header(number: int, context: bool, length: int) -> bytes:
    first = (min(number, 15) << 4) | (0x08 if context else 0)
    ext = bytes([number]) if number >= 15 else b""
    if length < 5:
        return bytes([first | length]) + ext
    first |= 5
    if length < 254:
        return bytes([first]) + ext + bytes([length])
    if length < 65536:
        return bytes([first]) + ext + bytes([254]) + struct.pack(">H", length)
    return bytes([first]) + ext + bytes([255]) + struct.pack(">I", length)


def opening(number: int) -> bytes:
    return bytes([(min(number, 15) << 4) | 0x0E]) + (bytes([number]) if number >= 15 else b"")


def closing(number: int) -> bytes:
    return bytes([(min(number, 15) << 4) | 0x0F]) + (bytes([number]) if number >= 15 else b"")


def unsigned_bytes(v: int) -> bytes:
    if v < 0:
        raise TagError("unsigned value below 0")
    return v.to_bytes(max(1, (v.bit_length() + 7) // 8), "big")


def signed_bytes(v: int) -> bytes:
    n = 1
    while not -(1 << (8 * n - 1)) <= v < (1 << (8 * n - 1)):
        n += 1
    return v.to_bytes(n, "big", signed=True)


def objid_value(type_: int, instance: int) -> int:
    if not (0 <= type_ < 1024 and 0 <= instance <= WILDCARD_INSTANCE):
        raise TagError(f"object identifier {type_}:{instance} out of range")
    return (type_ << 22) | instance


def _bitstring_content(bits) -> bytes:
    bits = list(bits)
    unused = (8 - len(bits) % 8) % 8
    out = bytearray([unused])
    for i in range(0, len(bits), 8):
        byte = 0
        for j, b in enumerate(bits[i:i + 8]):
            if b:
                byte |= 0x80 >> j
        out.append(byte)
    return bytes(out)


def app(value, kind: int | None = None) -> bytes:
    """Application-tagged value. kind forces the BACnet type; otherwise it follows the Python type."""
    if kind is None:
        kind = (NULL if value is None else BOOLEAN if isinstance(value, bool) else ENUM if isinstance(value, Enumerated)
                else UNSIGNED if isinstance(value, int) and value >= 0 else SIGNED if isinstance(value, int)
                else REAL if isinstance(value, float) else CHARSTR if isinstance(value, str)
                else OCTETS if isinstance(value, (bytes, bytearray)) else BITSTR if isinstance(value, BitString)
                else OBJID if isinstance(value, ObjectId) else DATE if isinstance(value, Date)
                else TIME if isinstance(value, Time) else None)
    if kind == NULL:
        return header(NULL, False, 0)
    if kind == BOOLEAN:
        return bytes([(BOOLEAN << 4) | (1 if value else 0)])
    if kind in (UNSIGNED, ENUM):
        return _with(kind, False, unsigned_bytes(int(value)))
    if kind == SIGNED:
        return _with(kind, False, signed_bytes(int(value)))
    if kind == REAL:
        return _with(kind, False, struct.pack(">f", float(value)))
    if kind == DOUBLE:
        return _with(kind, False, struct.pack(">d", float(value)))
    if kind == OCTETS:
        return _with(kind, False, bytes(value))
    if kind == CHARSTR:
        return _with(kind, False, b"\x00" + str(value).encode("utf-8"))
    if kind == BITSTR:
        return _with(kind, False, _bitstring_content(value.bits if isinstance(value, BitString) else value))
    if kind == OBJID:
        return _with(kind, False, struct.pack(">I", objid_value(value.type, value.instance)))
    if kind == DATE:
        return _with(kind, False, bytes(255 if v is None else (v - 1900 if i == 0 else v)
                                        for i, v in enumerate((value.year, value.month, value.day, value.weekday))))
    if kind == TIME:
        return _with(kind, False, bytes(255 if v is None else v for v in (value.hour, value.minute, value.second,
                                                                          value.hundredths)))
    raise TagError(f"cannot encode {value!r}")


def _with(number: int, context: bool, content: bytes) -> bytes:
    return header(number, context, len(content)) + content


def ctx_unsigned(number: int, v: int) -> bytes:
    return _with(number, True, unsigned_bytes(v))


def ctx_enum(number: int, v: int) -> bytes:
    return ctx_unsigned(number, v)


def ctx_bool(number: int, v: bool) -> bytes:
    return _with(number, True, bytes([1 if v else 0]))


def ctx_objid(number: int, type_: int, instance: int) -> bytes:
    return _with(number, True, struct.pack(">I", objid_value(type_, instance)))


# ------------------------------------------------------------------ decoding
@dataclass
class Tag:
    number: int
    context: bool
    kind: str               # "primitive", "open" or "close"
    lvt: int                # length, or the value of an application BOOLEAN
    data: bytes = b""


class Reader:
    """Walks a buffer of tags."""

    def __init__(self, buf: bytes, pos: int = 0):
        self.buf, self.pos = bytes(buf), pos

    def done(self) -> bool:
        return self.pos >= len(self.buf)

    def _head(self, pos: int) -> tuple[Tag, int]:
        if pos >= len(self.buf):
            raise TagError("tag expected, end of data")
        b = self.buf[pos]
        pos += 1
        number, context, lvt = b >> 4, bool(b & 0x08), b & 0x07
        if number == 15:
            number = self.buf[pos]
            pos += 1
        if context and lvt == 6:
            return Tag(number, True, "open", 0), pos
        if context and lvt == 7:
            return Tag(number, True, "close", 0), pos
        if not context and number == BOOLEAN:
            return Tag(number, False, "primitive", lvt), pos
        length = lvt
        if lvt == 5:
            length = self.buf[pos]
            pos += 1
            if length == 254:
                length = struct.unpack_from(">H", self.buf, pos)[0]
                pos += 2
            elif length == 255:
                length = struct.unpack_from(">I", self.buf, pos)[0]
                pos += 4
        if pos + length > len(self.buf):
            raise TagError("tag content runs past the end of data")
        return Tag(number, context, "primitive", length, self.buf[pos:pos + length]), pos + length

    def peek(self) -> Tag | None:
        return None if self.done() else self._head(self.pos)[0]

    def next(self) -> Tag:
        tag, self.pos = self._head(self.pos)
        return tag

    def is_context(self, number: int, kind: str = "primitive") -> bool:
        t = self.peek()
        return t is not None and t.context and t.number == number and t.kind == kind

    def context(self, number: int) -> bytes:
        t = self.next()
        if not (t.context and t.number == number and t.kind == "primitive"):
            raise TagError(f"context tag [{number}] expected")
        return t.data

    def ctx_unsigned(self, number: int) -> int:
        return int.from_bytes(self.context(number), "big")

    def ctx_objid(self, number: int) -> ObjectId:
        v = int.from_bytes(self.context(number), "big")
        return ObjectId(v >> 22, v & WILDCARD_INSTANCE)

    def open(self, number: int) -> None:
        t = self.next()
        if not (t.kind == "open" and t.number == number):
            raise TagError(f"opening tag [{number}] expected")

    def close(self, number: int) -> None:
        t = self.next()
        if not (t.kind == "close" and t.number == number):
            raise TagError(f"closing tag [{number}] expected")

    def app_value(self):
        t = self.next()
        if t.context:
            raise TagError("application tag expected")
        return decode_app(t)

    def values_until_close(self, number: int) -> list:
        """Values up to closing tag [number] (consumed). Application tags become Python values; constructed
        context data becomes {tag number: [values]} entries."""
        out = []
        while True:
            t = self.peek()
            if t is None:
                raise TagError(f"closing tag [{number}] missing")
            if t.kind == "close":
                self.next()
                if t.number != number:
                    raise TagError(f"closing tag [{t.number}] where [{number}] was expected")
                return out
            if t.kind == "open":
                self.next()
                out.append({t.number: self.values_until_close(t.number)})
            elif t.context:
                self.next()
                out.append({t.number: t.data})
            else:
                out.append(self.app_value())


def decode_app(t: Tag):
    n, d = t.number, t.data
    if n == NULL:
        return None
    if n == BOOLEAN:
        return bool(t.lvt)
    if n == UNSIGNED:
        return int.from_bytes(d, "big")
    if n == SIGNED:
        return int.from_bytes(d, "big", signed=True)
    if n == REAL:
        x = struct.unpack(">f", d)[0]
        return x if x != x or x in (float("inf"), float("-inf")) else float(f"{x:.7g}")
    if n == DOUBLE:
        return struct.unpack(">d", d)[0]
    if n == OCTETS:
        return bytes(d)
    if n == CHARSTR:
        if not d:
            return ""
        codec = {0: "utf-8", 4: "utf-16-be", 5: "latin-1", 3: "utf-32-be"}.get(d[0], "latin-1")
        return d[1:].decode(codec, errors="replace")
    if n == BITSTR:
        if not d:
            return BitString(())
        bits = [bool(byte & (0x80 >> j)) for byte in d[1:] for j in range(8)]
        return BitString(tuple(bits[:len(bits) - d[0]]))
    if n == ENUM:
        return Enumerated(int.from_bytes(d, "big"))
    if n == DATE:
        y, m, day, wd = d
        return Date(None if y == 255 else 1900 + y, None if m == 255 else m, None if day == 255 else day,
                    None if wd == 255 else wd)
    if n == TIME:
        return Time(*(None if v == 255 else v for v in d))
    if n == OBJID:
        v = int.from_bytes(d, "big")
        return ObjectId(v >> 22, v & WILDCARD_INSTANCE)
    return bytes(d)                                   # reserved application tags: raw octets
