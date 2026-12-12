"""SunSpec Modbus information models (Opcare's own decoder): the 'SunS' marker, the model chain, and the values of a
model's registers — point types, scale factors (sunssf, from the same group or an enclosing one), 'not implemented'
values, enumerations and bit fields, fixed and repeating groups (count given, taken from a count point, or 0 =
repeats to the end of the model), nested to any depth.

Model definitions: models.json, converted from the SunSpec Alliance's model repository (Apache-2.0) by
tools/gen_models.py. Point paths: "W", "module[2].DCW", "curve[1].pt[3].V" (1-based repeat indexes).
"""
from __future__ import annotations

import json
import math
import pathlib
import re
import struct
from dataclasses import dataclass

MODELS: dict[str, dict] = json.loads((pathlib.Path(__file__).with_name("models.json")).read_text(encoding="utf-8"))["models"]
SUNS = (0x5375, 0x6E53)                         # "SunS"
BASE_ADDRESSES = (40000, 0, 50000)
END = 0xFFFF
NOT_IMPLEMENTED = {"int16": 0x8000, "uint16": 0xFFFF, "count": None, "acc16": 0, "enum16": 0xFFFF, "bitfield16": 0xFFFF, "sunssf": 0x8000,
                   "int32": 0x80000000, "uint32": 0xFFFFFFFF, "acc32": 0, "enum32": 0xFFFFFFFF, "bitfield32": 0xFFFFFFFF,
                   "ipaddr": 0, "int64": 0x8000000000000000, "uint64": 0xFFFFFFFFFFFFFFFF, "acc64": 0}
SIGNED = {"int16": 16, "sunssf": 16, "int32": 32, "int64": 64}
UNITS = {"C": "°C", "Pct": "%", "Secs": "s", "tmh": "h", "Degrees": "°", "VAr": "var", "VArh": "varh", "Ohm": "Ω", "mSecs": "ms", "Mins": "min"}
PATH_RE = re.compile(r"^([A-Za-z0-9_]+)(\[([0-9]+)\])?$")


class SunSpecError(ValueError):
    pass


@dataclass
class Value:
    path: str
    value: object               # scaled number, text, symbol name, or None (not implemented)
    raw: object
    type: str
    units: str = ""
    label: str = ""
    symbols: dict | None = None
    access: str = "R"


def model_name(mid: int) -> str:
    m = MODELS.get(str(mid))
    return m["label"] if m else f"Model {mid}"


def _raw(t: str, regs: list[int]):
    if t == "string":
        b = b"".join(struct.pack(">H", r) for r in regs)
        return b.split(b"\x00", 1)[0].decode("utf-8", "replace").strip() or None
    if t in ("pad",):
        return None
    if t == "float32":
        f = struct.unpack(">f", struct.pack(">HH", *regs[:2]))[0]
        return None if math.isnan(f) else f
    if t in ("eui48", "ipv6addr"):
        b = b"".join(struct.pack(">H", r) for r in regs)
        if t == "eui48":
            b = b[-6:]
            return None if b in (b"\xff" * 6, b"\x00" * 6) else ":".join(f"{x:02X}" for x in b)
        return None if not any(b) else ":".join(f"{b[i] << 8 | b[i + 1]:x}" for i in range(0, 16, 2))
    v = 0
    for r in regs:
        v = (v << 16) | r
    if NOT_IMPLEMENTED.get(t) is not None and v == NOT_IMPLEMENTED[t]:
        return None
    if t == "ipaddr":
        return ".".join(str((v >> s) & 0xFF) for s in (24, 16, 8, 0))
    bits = SIGNED.get(t)
    if bits and v >= 1 << (bits - 1):
        v -= 1 << bits
    return v


def group_size(g: dict) -> int | None:
    """Registers of one instance of a group, if fixed."""
    n = sum(p[2] for p in g["p"])
    for s in g.get("g", []):
        c = s.get("c", 1)
        if isinstance(c, str) or c == 0:
            return None
        inner = group_size(s)
        if inner is None:
            return None
        n += c * inner
    return n


def decode_model(mid: int, regs: list[int]) -> dict[str, Value]:
    """All points of a model. `regs` starts at the model's ID register (ID, L, then L registers)."""
    m = MODELS.get(str(mid))
    if m is None:
        raise SunSpecError(f"model {mid} is not defined")
    out: dict[str, Value] = {}
    _group(m["g"], regs, 0, "", [], out, len(regs))
    return out


def _group(g: dict, regs: list[int], pos: int, prefix: str, scopes: list, out: dict, end: int) -> int:
    raw, defs = {}, []
    for name, t, size, sf, units, label, access, mand, *sym in g["p"]:
        if pos + size > end:
            raise SunSpecError(f"model data ends inside {prefix}{name}")
        raw[name] = _raw(t, regs[pos:pos + size])
        defs.append((name, t, sf, units, label, access, sym[0] if sym else None))
        pos += size
    chain = [raw] + scopes
    for name, t, sf, units, label, access, sym in defs:
        if t == "pad":
            continue
        v = raw[name]
        val = v
        if sf is not None and v is not None and t not in ("string",):
            s = None
            if isinstance(sf, int) or (isinstance(sf, str) and re.fullmatch(r"-?[0-9]+", sf)):
                s = int(sf)
            else:
                s = next((c[sf] for c in chain if sf in c), None)
            val = None if s is None else (v * 10 ** s if s >= 0 else round(v * 10 ** s, -s))
        if sym and v is not None and t.startswith("enum"):
            val = sym.get(str(v), v)
        out[prefix + name] = Value(prefix + name, val, v, t, UNITS.get(units or "", units or ""), label, sym, access)
    for s in g.get("g", []):
        c = s.get("c", 1)
        if isinstance(c, str):
            n = next((x[c] for x in chain if c in x), 0) or 0
        elif c == 0:
            size = group_size(s)
            n = (end - pos) // size if size else 0
        else:
            n = c
        repeat = "c" in s
        for i in range(1, int(n) + 1):
            pos = _group(s, regs, pos, f"{prefix}{s['n']}[{i}]." if repeat else f"{prefix}{s['n']}.", chain, out, end)
    return pos


def bits_text(v: Value) -> str:
    if v.raw is None:
        return ""
    sym = v.symbols or {}
    return ",".join(sym.get(str(b), f"BIT{b}") for b in range(64) if v.raw >> b & 1)


def point_def(mid: int, path: str):
    """(type, units, label, symbols) of a point path in a model, or None."""
    m = MODELS.get(str(mid))
    if m is None:
        return None
    g = m["g"]
    parts = path.split(".")
    for part in parts[:-1]:
        mm = PATH_RE.match(part)
        if not mm:
            return None
        g = next((s for s in g.get("g", []) if s["n"] == mm.group(1)), None)
        if g is None or (("c" in g) != (mm.group(3) is not None)):
            return None
    p = next((q for q in g["p"] if q[0] == parts[-1]), None)
    if p is None:
        return None
    return p[1], UNITS.get(p[4] or "", p[4] or ""), p[5], (p[8] if len(p) > 8 else None)
