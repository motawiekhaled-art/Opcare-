"""DBC files (the de-facto CAN database format) for the CAN connector: Opcare's own parser for the parts a reader
needs (messages, signals with byte order, sign, scaling, units, multiplexing, value tables and comments), and the
signal extraction shared by DBC points and J1939 / CANopen bit fields.

A DBC file is imported into points (one per signal) when a source is configured, so the configuration stays one
JSON document; the connector never needs the file at run time.
"""
from __future__ import annotations

import dataclasses
import re


@dataclasses.dataclass
class Signal:
    name: str
    start_bit: int
    length: int
    byte_order: str                # little_endian (Intel, @1) or big_endian (Motorola, @0)
    signed: bool
    factor: float
    offset: float
    minimum: float | None
    maximum: float | None
    unit: str
    mux: str | None = None         # "M" for the multiplexer switch, "m<n>" for a multiplexed signal
    comment: str = ""
    values: dict[int, str] = dataclasses.field(default_factory=dict)


@dataclasses.dataclass
class Message:
    can_id: int
    extended: bool
    name: str
    dlc: int
    sender: str
    signals: list[Signal] = dataclasses.field(default_factory=list)
    comment: str = ""

    @property
    def multiplexer(self) -> Signal | None:
        return next((s for s in self.signals if s.mux == "M"), None)


BO_RE = re.compile(r"^BO_\s+(\d+)\s+(\w+)\s*:\s*(\d+)\s+(\S+)")
SG_RE = re.compile(r"^SG_\s+(\w+)\s*(M|m\d+M?|m\d+)?\s*:\s*(\d+)\|(\d+)@([01])([+-])\s*\(\s*([-+0-9.eE]+)\s*,\s*([-+0-9.eE]+)\s*\)\s*"
                   r"\[\s*([-+0-9.eE]*)\s*\|\s*([-+0-9.eE]*)\s*\]\s*\"([^\"]*)\"")
CM_SG_RE = re.compile(r'^CM_\s+SG_\s+(\d+)\s+(\w+)\s+"((?:[^"\\]|\\.)*)"\s*;', re.S)
CM_BO_RE = re.compile(r'^CM_\s+BO_\s+(\d+)\s+"((?:[^"\\]|\\.)*)"\s*;', re.S)
VAL_RE = re.compile(r"^VAL_\s+(\d+)\s+(\w+)\s+(.*?);", re.S)


def _num(s: str) -> float | None:
    try:
        return float(s) if s not in ("", None) else None
    except ValueError:
        return None


def parse(text: str) -> list[Message]:
    """Messages with their signals. Raises ValueError with the line number on a malformed BO_ / SG_ line."""
    messages: dict[int, Message] = {}
    cur = None
    lines = text.replace("\r\n", "\n").split("\n")
    for no, raw in enumerate(lines, 1):
        line = raw.strip()
        if line.startswith("BO_ "):
            m = BO_RE.match(line)
            if not m:
                raise ValueError(f"line {no}: cannot read the message definition")
            rid = int(m.group(1))
            ext = bool(rid & 0x80000000)
            cid = rid & 0x1FFFFFFF if ext else rid
            cur = Message(cid, ext, m.group(2), int(m.group(3)), m.group(4))
            messages[rid] = cur
        elif line.startswith("SG_ "):
            m = SG_RE.match(line)
            if not m or cur is None:
                raise ValueError(f"line {no}: cannot read the signal definition")
            cur.signals.append(Signal(m.group(1), int(m.group(3)), int(m.group(4)), "little_endian" if m.group(5) == "1" else "big_endian",
                                      m.group(6) == "-", float(m.group(7)), float(m.group(8)), _num(m.group(9)), _num(m.group(10)), m.group(11),
                                      None if not m.group(2) else "M" if m.group(2) == "M" else m.group(2).rstrip("M")))
        elif line and not line.startswith(("SG_", "BO_")):
            cur = None
    # comments and value tables can span lines: read them from the whole text
    for m in re.finditer(r"^CM_\s+SG_.*?;\s*$", text, re.M | re.S):
        c = CM_SG_RE.match(m.group(0))
        if c and int(c.group(1)) in messages:
            for s in messages[int(c.group(1))].signals:
                if s.name == c.group(2):
                    s.comment = c.group(3).replace('\\"', '"')
    for m in re.finditer(r"^CM_\s+BO_.*?;\s*$", text, re.M | re.S):
        c = CM_BO_RE.match(m.group(0))
        if c and int(c.group(1)) in messages:
            messages[int(c.group(1))].comment = c.group(2)
    for m in re.finditer(r"^VAL_\s+\d+\s+\w+\s.*?;", text, re.M | re.S):
        v = VAL_RE.match(m.group(0))
        if v and int(v.group(1)) in messages:
            pairs = re.findall(r'(-?\d+)\s+"((?:[^"\\]|\\.)*)"', v.group(3))
            for s in messages[int(v.group(1))].signals:
                if s.name == v.group(2):
                    s.values = {int(k): t for k, t in pairs}
    return list(messages.values())


def extract(data: bytes, start_bit: int, length: int, byte_order: str = "little_endian", signed: bool = False) -> int | None:
    """The raw integer of a signal (DBC bit numbering: Intel start = least significant bit; Motorola start = most
    significant bit, counted in the 'sawtooth' order 7..0, 15..8, ...). None if the frame is too short."""
    if byte_order == "little_endian":
        if (start_bit + length + 7) // 8 > len(data):
            return None
        raw = (int.from_bytes(data, "little") >> start_bit) & ((1 << length) - 1)
    else:
        raw, pos = 0, start_bit
        for _ in range(length):
            byte, bit = divmod(pos, 8)
            if byte >= len(data):
                return None
            raw = raw << 1 | (data[byte] >> bit) & 1
            pos = pos + 15 if bit == 0 else pos - 1
    if signed and raw >= 1 << (length - 1):
        raw -= 1 << length
    return raw


def insert(data: bytearray, value: int, start_bit: int, length: int, byte_order: str = "little_endian") -> None:
    """Put a raw value into a frame (used by the simulators)."""
    value &= (1 << length) - 1
    if byte_order == "little_endian":
        n = int.from_bytes(data, "little")
        n = n & ~(((1 << length) - 1) << start_bit) | value << start_bit
        data[:] = n.to_bytes(len(data), "little")
        return
    pos = start_bit
    for i in range(length - 1, -1, -1):
        byte, bit = divmod(pos, 8)
        data[byte] = data[byte] & ~(1 << bit) | ((value >> i) & 1) << bit
        pos = pos + 15 if bit == 0 else pos - 1


def to_address(msg: Message, sig: Signal) -> dict:
    """A point address for a DBC signal (spec 15.37 address form 'signal')."""
    a = {"can_id": msg.can_id, "extended": msg.extended, "start_bit": sig.start_bit, "length": sig.length,
         "byte_order": sig.byte_order, "signed": sig.signed, "factor": sig.factor, "offset": sig.offset}
    if sig.mux and sig.mux.startswith("m"):
        mx = msg.multiplexer
        if mx:
            a.update(mux_start_bit=mx.start_bit, mux_length=mx.length, mux_byte_order=mx.byte_order, mux_value=int(sig.mux[1:]))
    return a
