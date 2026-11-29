"""HL7 v2.x message parsing (Opcare code; HL7 v2.5.1 chapter 2): segments, fields, repetitions, components,
escape sequences, date/time values, and the acknowledgement (ACK) the receiver returns.

Only what a receiver of observations needs: the connector never builds any message other than ACK.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone


class Hl7Error(ValueError):
    pass


@dataclass
class Delims:
    field: str = "|"
    component: str = "^"
    repetition: str = "~"
    escape: str = "\\"
    subcomponent: str = "&"
    truncation: str = ""                       # v2.7: the fifth encoding character "#"

    @property
    def encoding_chars(self) -> str:
        return self.component + self.repetition + self.escape + self.subcomponent + self.truncation


@dataclass
class Segment:
    name: str
    fields: list[str]                          # fields[0] = name; for MSH fields[1] = field separator
    d: Delims

    def raw(self, n: int) -> str:
        return self.fields[n] if n < len(self.fields) else ""

    def reps(self, n: int) -> list[str]:
        raw = self.raw(n)
        if self.name == "MSH" and n in (1, 2):
            return [raw]
        return raw.split(self.d.repetition) if raw else []

    def comp(self, n: int, c: int = 1, rep: int = 0) -> str:
        """Field n, component c (1-based), repetition rep, unescaped."""
        reps = self.reps(n)
        if rep >= len(reps):
            return ""
        if self.name == "MSH" and n in (1, 2):
            return reps[rep]
        parts = reps[rep].split(self.d.component)
        return unescape(parts[c - 1], self.d) if c - 1 < len(parts) else ""

    def components(self, n: int, rep: int = 0) -> list[str]:
        reps = self.reps(n)
        if rep >= len(reps):
            return []
        return [unescape(x, self.d) for x in reps[rep].split(self.d.component)]

    def text(self, n: int) -> str:
        """Whole field, unescaped (components kept with their separator)."""
        return unescape(self.raw(n), self.d)


@dataclass
class Message:
    segments: list[Segment]
    d: Delims
    encoding: str = "utf-8"
    extra: dict = field(default_factory=dict)

    @property
    def msh(self) -> Segment:
        return self.segments[0]

    def all(self, name: str) -> list[Segment]:
        return [s for s in self.segments if s.name == name]

    def first(self, name: str) -> Segment | None:
        return next((s for s in self.segments if s.name == name), None)

    @property
    def type(self) -> tuple[str, str]:
        return self.msh.comp(9, 1), self.msh.comp(9, 2)

    @property
    def control_id(self) -> str:
        return self.msh.comp(10)

    @property
    def version(self) -> str:
        return self.msh.comp(12) or "2.5.1"


CHARSETS = {"UNICODE UTF-8": "utf-8", "UTF-8": "utf-8", "8859/1": "latin-1", "ASCII": "ascii", "8859/15": "iso8859-15",
            "8859/2": "iso8859-2", "8859/5": "iso8859-5", "8859/6": "iso8859-6", "8859/7": "iso8859-7", "8859/8": "iso8859-8"}


def decode(data: bytes, default: str = "utf-8") -> tuple[str, str]:
    """Bytes -> (text, encoding). MSH-18 (character set) wins over the configured default."""
    head = data[:600].decode("latin-1", errors="replace")
    enc = default
    if head.startswith("MSH") and len(head) > 8:
        fs = head[3]
        msh = head.split("\r", 1)[0].split("\n", 1)[0].split(fs)
        if len(msh) > 17 and msh[17].strip():
            enc = CHARSETS.get(msh[17].split(head[4])[0].strip().upper(), default)
    return data.decode(enc, errors="replace"), enc


def parse(text: str, encoding: str = "utf-8") -> Message:
    text = text.strip("\x0b\x1c\r\n ")
    if not text.startswith("MSH") or len(text) < 8:
        raise Hl7Error("a message must start with an MSH segment")
    fs, enc = text[3], text[4:8]
    if fs.isalnum() or len(set(enc[:4])) < 4:
        raise Hl7Error("MSH-1 / MSH-2 encoding characters are not valid")
    d = Delims(fs, enc[0], enc[1], enc[2], enc[3])
    if len(text) > 8 and text[8] not in (fs,) and not text[8].isalnum():
        d.truncation = text[8]
    segs = []
    for line in re.split(r"\r\n|\r|\n", text):
        if not line.strip():
            continue
        name = line[:3]
        if not re.fullmatch(r"[A-Z][A-Z0-9]{2}", name):
            raise Hl7Error(f"segment name {name!r} is not valid")
        if name == "MSH":
            parts = line.split(fs)
            fields = ["MSH", fs] + parts[1:]        # MSH-1 is the separator itself, MSH-2 the encoding characters
        else:
            fields = line.split(fs)
        segs.append(Segment(name, fields, d))
    if segs[0].name != "MSH":
        raise Hl7Error("the first segment is not MSH")
    return Message(segs, d, encoding)


ESC = {"F": "field", "S": "component", "T": "subcomponent", "R": "repetition", "E": "escape"}


def unescape(s: str, d: Delims) -> str:
    if d.escape not in s:
        return s
    e = re.escape(d.escape)

    def sub(m):
        code = m.group(1)
        if code in ESC:
            return getattr(d, ESC[code])
        if code == ".br":
            return "\n"
        if code.startswith("X") and re.fullmatch(r"X([0-9A-Fa-f]{2})+", code):
            try:
                return bytes.fromhex(code[1:]).decode("latin-1")
            except ValueError:
                return ""
        return ""                                    # highlighting (H, N) and unknown sequences: dropped
    return re.sub(e + r"([^" + e + r"]*)" + e, sub, s)


def escape(s: str, d: Delims) -> str:
    out = s.replace(d.escape, f"{d.escape}E{d.escape}")
    for ch, code in ((d.field, "F"), (d.component, "S"), (d.subcomponent, "T"), (d.repetition, "R")):
        out = out.replace(ch, f"{d.escape}{code}{d.escape}")
    return out


_TS = re.compile(r"^(\d{4})(\d{2})?(\d{2})?(\d{2})?(\d{2})?(\d{2})?(?:\.(\d{1,4}))?([+-]\d{4})?$")


def parse_ts(value: str, tz=timezone.utc) -> str | None:
    """HL7 DTM / TS (YYYY[MM[DD[HH[MM[SS[.S[S[S[S]]]]]]]]][+/-ZZZZ]) -> RFC 3339 UTC with ms. A value
    without an offset is local time in tz."""
    v = (value or "").strip().split("^")[0]
    m = _TS.match(v)
    if not m:
        return None
    y, mo, dd, hh, mi, ss, frac, off = m.groups()
    try:
        dt = datetime(int(y), int(mo or 1), int(dd or 1), int(hh or 0), int(mi or 0), int(ss or 0),
                      int((frac or "0").ljust(6, "0")[:6]))
    except ValueError:
        return None
    if off:
        sign = 1 if off[0] == "+" else -1
        dt = dt.replace(tzinfo=timezone(sign * timedelta(hours=int(off[1:3]), minutes=int(off[3:5]))))
    else:
        dt = dt.replace(tzinfo=tz)
    return dt.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%f")[:-3] + "Z"


def hl7_now() -> str:
    return datetime.now(timezone.utc).strftime("%Y%m%d%H%M%S.%f")[:-3] + "+0000"


def build_ack(msg: Message, code: str = "AA", text: str = "", control_id: str = "") -> str:
    """Original-mode acknowledgement (HL7 v2.5.1 2.9.2): MSH with sender and receiver swapped, MSA with the
    acknowledgement code and the control ID of the message being acknowledged."""
    d, m = msg.d, msg.msh
    fs = d.field
    trigger = m.comp(9, 2)
    msh = fs.join(["MSH", d.encoding_chars, m.raw(5), m.raw(6), m.raw(3), m.raw(4), hl7_now(), "",
                   f"ACK{d.component}{trigger}{d.component}ACK" if trigger else "ACK",
                   control_id or f"ACK{msg.control_id}"[:20], m.raw(11) or "P", m.raw(12) or "2.5.1"])
    msa = fs.join(["MSA", code, escape(msg.control_id, d)] + ([escape(text[:80], d)] if text else []))
    return msh + "\r" + msa + "\r"
