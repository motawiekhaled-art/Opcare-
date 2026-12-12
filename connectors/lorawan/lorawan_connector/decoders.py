"""Payload decoders for LoRaWAN devices: Cayenne LPP and a byte-layout decoder (fields at offsets, with type,
endianness, scale and offset). Opcare's own code, standard library only."""
from __future__ import annotations

import struct

# type: (name, size, scale, signed) ; multi-value types are handled below
LPP = {0: ("digital_input", 1, 1, False), 1: ("digital_output", 1, 1, False), 2: ("analog_input", 2, 0.01, True), 3: ("analog_output", 2, 0.01, True),
       100: ("generic", 4, 1, False), 101: ("illuminance", 2, 1, False), 102: ("presence", 1, 1, False), 103: ("temperature", 2, 0.1, True),
       104: ("humidity", 1, 0.5, False), 115: ("barometer", 2, 0.1, False), 116: ("voltage", 2, 0.01, False), 117: ("current", 2, 0.001, False),
       118: ("frequency", 4, 1, False), 120: ("percentage", 1, 1, False), 121: ("altitude", 2, 1, True), 125: ("concentration", 2, 1, False),
       128: ("power", 2, 1, False), 130: ("distance", 4, 0.001, False), 131: ("energy", 4, 0.001, False), 132: ("direction", 2, 1, False),
       133: ("unixtime", 4, 1, False), 142: ("switch", 1, 1, False)}
LPP_MULTI = {113: ("accelerometer", 6), 134: ("gyrometer", 6), 136: ("gps", 9), 135: ("colour", 3)}
TYPES = {"u8": ("B", 1), "s8": ("b", 1), "u16": ("H", 2), "s16": ("h", 2), "u32": ("I", 4), "s32": ("i", 4), "f32": ("f", 4),
         "u24": (None, 3), "s24": (None, 3)}


class DecodeError(Exception):
    pass


def _int(b: bytes, signed: bool) -> int:
    return int.from_bytes(b, "big", signed=signed)


def cayenne(data: bytes) -> dict:
    """{'temperature_1': 21.5, 'gps_3': {'lat':…, 'lon':…, 'alt':…}, …}"""
    out, i = {}, 0
    while i + 2 <= len(data):
        ch, t = data[i], data[i + 1]
        i += 2
        if t in LPP:
            name, size, scale, signed = LPP[t]
            if i + size > len(data):
                raise DecodeError(f"Cayenne LPP: channel {ch} runs past the payload")
            v = _int(data[i:i + size], signed) * scale
            out[f"{name}_{ch}"] = round(v, 6) if scale != 1 else v
            i += size
        elif t in LPP_MULTI:
            name, size = LPP_MULTI[t]
            if i + size > len(data):
                raise DecodeError(f"Cayenne LPP: channel {ch} runs past the payload")
            b = data[i:i + size]
            if t == 136:
                out[f"{name}_{ch}"] = {"lat": _int(b[0:3], True) / 10000, "lon": _int(b[3:6], True) / 10000, "alt": _int(b[6:9], True) / 100}
            elif t == 135:
                out[f"{name}_{ch}"] = {"r": b[0], "g": b[1], "b": b[2]}
            else:
                s = 0.001 if t == 113 else 0.01
                out[f"{name}_{ch}"] = {k: round(_int(b[2 * n:2 * n + 2], True) * s, 6) for n, k in enumerate("xyz")}
            i += size
        else:
            raise DecodeError(f"Cayenne LPP: unknown type {t} on channel {ch}")
    return out


def layout(data: bytes, fport: int | None, fields: list[dict]) -> dict:
    out = {}
    for f in fields:
        if f.get("fport") is not None and f["fport"] != fport:
            continue
        typ, off = f.get("type", "u8"), f["offset"]
        fmt, size = TYPES[typ]
        if off + size > len(data):
            continue                                          # this frame is shorter: the field is absent
        b = data[off:off + size]
        big = f.get("endian", "big") == "big"
        if fmt is None:
            v = int.from_bytes(b, "big" if big else "little", signed=typ == "s24")
        else:
            v = struct.unpack((">" if big else "<") + fmt, b)[0]
        if "bit" in f:
            v = (int(v) >> f["bit"]) & ((1 << f.get("bits", 1)) - 1)
        v = v * f.get("scale", 1) + f.get("add", 0)
        out[f["name"]] = round(v, 6) if isinstance(v, float) else v
    return out


def get_path(obj, path: str):
    """'temperatureSensor.1' or 'gps_3.lat' in a decoded object."""
    cur = obj
    for part in path.split("."):
        if isinstance(cur, dict) and part in cur:
            cur = cur[part]
        elif isinstance(cur, list) and part.isdigit() and int(part) < len(cur):
            cur = cur[int(part)]
        else:
            return None
    return cur


def flatten(obj, prefix: str = "") -> dict:
    out = {}
    if isinstance(obj, dict):
        for k, v in obj.items():
            out.update(flatten(v, f"{prefix}{k}."))
    elif isinstance(obj, list):
        for i, v in enumerate(obj[:16]):
            out.update(flatten(v, f"{prefix}{i}."))
    else:
        out[prefix[:-1]] = obj
    return out
