"""WITS level 0 (Wellsite Information Transfer Specification), Opcare's own code: the ASCII record stream a rig's
electronic drilling recorder or mud-logging unit sends over a serial line or TCP.

    &&
    0108 3512.42        <- record 01, item 08 (bit depth)
    0110 3515.06
    !!

Each data line is a four-digit item code (two digits record, two digits item) and the value; the block runs from
'&&' to '!!'. Some EDRs expect the receiver to send an empty block now and then (a heartbeat) to keep the feed alive.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field

LINE = re.compile(r"^\s*(\d{4})\s*(.*?)\s*$")

# Record 01 (General time-based) and a few common items of records 02 (drilling depth-based), 08 (MWD) and 11 (mud tank)
ITEMS = {
    "0101": ("Well identifier", ""), "0102": ("Sidetrack/hole sect no.", ""), "0103": ("Record identifier", ""),
    "0104": ("Sequence identifier", ""), "0105": ("Date", "YYMMDD"), "0106": ("Time", "HHMMSS"),
    "0107": ("Activity code", ""), "0108": ("Depth bit (meas)", "m"), "0109": ("Depth bit (vert)", "m"),
    "0110": ("Depth hole (meas)", "m"), "0111": ("Depth hole (vert)", "m"), "0112": ("Block position", "m"),
    "0113": ("Rate of penetration (avg)", "m/h"), "0114": ("Hookload (avg)", "kN"), "0115": ("Hookload (max)", "kN"),
    "0116": ("Weight-on-bit (surf, avg)", "kN"), "0117": ("Weight-on-bit (surf, max)", "kN"),
    "0118": ("Rotary torque (surf, avg)", "kN·m"), "0119": ("Rotary torque (surf, max)", "kN·m"),
    "0120": ("Rotary speed (surf, avg)", "rpm"), "0121": ("Standpipe pressure (avg)", "kPa"),
    "0122": ("Casing (choke) pressure", "kPa"), "0123": ("Pump stroke rate #1", "spm"), "0124": ("Pump stroke rate #2", "spm"),
    "0125": ("Pump stroke rate #3", "spm"), "0126": ("Tank volume (active)", "m³"), "0127": ("Tank volume change (act)", "m³"),
    "0128": ("Mud flow out %", "%"), "0129": ("Mud flow out (avg)", "L/min"), "0130": ("Mud flow in (avg)", "L/min"),
    "0131": ("Mud density out (avg)", "kg/m³"), "0132": ("Mud density in (avg)", "kg/m³"), "0133": ("Mud temp out (avg)", "°C"),
    "0134": ("Mud temp in (avg)", "°C"), "0135": ("Mud conductivity out (avg)", "mS/cm"), "0136": ("Mud conductivity in (avg)", "mS/cm"),
    "0137": ("Pump stroke count (cum)", ""), "0138": ("Lag strokes", ""), "0139": ("Depth returns (meas)", "m"),
    "0140": ("Gas (avg)", "%"), "0141": ("Spare 1", ""), "0142": ("Spare 2", ""), "0143": ("Spare 3", ""),
    "0144": ("Spare 4", ""), "0145": ("Spare 5", ""),
    "1108": ("Tank volume total", "m³"), "1110": ("Tank 1 volume", "m³"), "1111": ("Tank 2 volume", "m³"),
    "0808": ("MWD depth (meas)", "m"), "0812": ("MWD inclination", "°"), "0813": ("MWD azimuth", "°"),
    "0814": ("MWD toolface (magnetic)", "°"), "0815": ("MWD toolface (gravity)", "°"),
}


@dataclass
class Block:
    items: dict[str, str] = field(default_factory=dict)

    @property
    def records(self) -> list[str]:
        return sorted({k[:2] for k in self.items})


class Parser:
    """Feed it bytes; it yields complete blocks. Tolerates CR/LF variants, junk between blocks and feeds that send
    lines without the && / !! framing (each line is then its own block)."""

    def __init__(self, framed: bool | None = None):
        self.buf = ""
        self.current: Block | None = None
        self.framed = framed                       # None: learn it from the stream
        self.bad_lines = 0

    def feed(self, data: bytes) -> list[Block]:
        self.buf += data.decode("ascii", "replace")
        out = []
        while True:
            m = re.search(r"\r\n|\n|\r", self.buf)
            if not m:
                if len(self.buf) > 65536:
                    self.buf = ""
                return out
            line, self.buf = self.buf[:m.start()], self.buf[m.end():]
            line = line.strip().strip("\x00")
            if not line:
                continue
            if line.startswith("&&"):
                self.framed = True
                self.current = Block()
                continue
            if line.startswith("!!"):
                if self.current is not None and self.current.items:
                    out.append(self.current)
                self.current = None
                continue
            lm = LINE.match(line)
            if not lm:
                self.bad_lines += 1
                continue
            code, value = lm.group(1), lm.group(2)
            if self.current is not None:
                self.current.items[code] = value
            elif not self.framed:
                out.append(Block({code: value}))
            else:
                self.bad_lines += 1


def value_of(raw: str, data_type: str):
    """WITS values are ASCII: numbers ('3512.42', '-999.25' = absent) or text."""
    raw = raw.strip()
    if data_type == "string":
        return raw
    if raw in ("", "-999.25", "-9999", "-8888"):
        return None
    if data_type == "bool":
        return raw not in ("0", "0.0")
    v = float(raw)
    return int(v) if data_type in ("int", "enum") else v


def item_name(code: str) -> tuple[str, str]:
    return ITEMS.get(code, (f"Record {code[:2]} item {code[2:]}", ""))


def heartbeat() -> bytes:
    return b"&&\r\n!!\r\n"


def encode(items: dict[str, object]) -> bytes:
    """A block (for the simulator and tests)."""
    lines = ["&&"] + [f"{k}{v}" for k, v in items.items()] + ["!!"]
    return ("\r\n".join(lines) + "\r\n").encode("ascii")
