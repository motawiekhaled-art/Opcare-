"""Standard network variable types (LonMark SNVT master list) and raw types: bytes -> value.

Each type: (size, decoder, default data type, unit, fields). Structured types expose named fields; a point picks
one with address.field (SNVT_switch: value / state). Values outside the type's valid range, or the type's
"invalid" code, raise ValueError so the point gets Bad quality instead of a wrong number.
"""
from __future__ import annotations

import struct


def _s16(b):
    return struct.unpack(">h", b)[0]


def _u16(b):
    return struct.unpack(">H", b)[0]


def _f32(b):
    v = struct.unpack(">f", b)[0]
    if v != v:
        raise ValueError("not a number")
    return round(v, 6)


def scaled_s16(k, invalid=None):
    def f(b):
        r = _s16(b)
        if invalid is not None and r == invalid:
            raise ValueError("invalid value")
        return round(r * k, 6)
    return f


def scaled_u16(k, offset=0.0, invalid=None):
    def f(b):
        r = _u16(b)
        if invalid is not None and r == invalid:
            raise ValueError("invalid value")
        return round(r * k + offset, 6)
    return f


def _kwh_l(b):
    r = struct.unpack(">i", b)[0]
    if r == 0x7FFFFFFF:
        raise ValueError("invalid value")
    return round(r * 0.1, 1)


def _switch(b):
    state = struct.unpack(">b", b[1:2])[0]
    if state == -1:
        raise ValueError("invalid (state -1)")
    return {"value": round(b[0] * 0.5, 1), "state": state, "on": bool(state)}


def _time_stamp(b):
    year = _u16(b[:2])
    return f"{year:04d}-{b[2]:02d}-{b[3]:02d}T{b[4]:02d}:{b[5]:02d}:{b[6]:02d}"


def _state(b):
    bits = _u16(b)
    return {"bits": bits, **{f"bit{i}": bool(bits & (0x8000 >> i)) for i in range(16)}}


HVAC_MODES = {0: "auto", 1: "heat", 2: "morning warm-up", 3: "cool", 4: "night purge", 5: "pre-cool", 6: "off", 7: "test",
              8: "emergency heat", 9: "fan only", 10: "free cool", 11: "ice", 12: "max heat", 13: "economy", 14: "dehumidify",
              15: "calibrate", 16: "emergency cool", 17: "emergency steam", 255: "null"}
OCCUPANCY = {0: "occupied", 1: "unoccupied", 2: "bypass", 3: "standby", -1: "null"}

# name -> (size, decoder, data type, unit)
SNVT = {
    "SNVT_temp_p": (2, scaled_s16(0.01, 0x7FFF), "float", "°C"),
    "SNVT_temp": (2, scaled_u16(0.1, -274.0), "float", "°C"),
    "SNVT_temp_f": (4, _f32, "float", "°C"),
    "SNVT_switch": (2, _switch, "float", "%"),
    "SNVT_lev_percent": (2, scaled_s16(0.005, 0x7FFF), "float", "%"),
    "SNVT_lev_cont": (1, lambda b: round(b[0] * 0.5, 1), "float", "%"),
    "SNVT_lev_disc": (1, lambda b: b[0], "enum", ""),
    "SNVT_hvac_mode": (1, lambda b: b[0], "enum", ""),
    "SNVT_occupancy": (1, lambda b: struct.unpack(">b", b)[0], "enum", ""),
    "SNVT_amp": (2, scaled_s16(0.1), "float", "A"),
    "SNVT_amp_f": (4, _f32, "float", "A"),
    "SNVT_volt": (2, scaled_s16(0.1), "float", "V"),
    "SNVT_volt_f": (4, _f32, "float", "V"),
    "SNVT_power": (2, scaled_u16(0.1), "float", "W"),
    "SNVT_power_f": (4, _f32, "float", "W"),
    "SNVT_power_kilo": (2, scaled_u16(0.1), "float", "kW"),
    "SNVT_elec_kwh": (2, scaled_u16(1), "int", "kWh"),
    "SNVT_elec_kwh_l": (4, _kwh_l, "float", "kWh"),
    "SNVT_elec_whr_f": (4, _f32, "float", "Wh"),
    "SNVT_freq_hz": (2, scaled_u16(0.1), "float", "Hz"),
    "SNVT_press_p": (2, scaled_s16(1), "float", "Pa"),
    "SNVT_press_f": (4, _f32, "float", "Pa"),
    "SNVT_flow": (2, scaled_u16(1), "float", "l/s"),
    "SNVT_flow_f": (4, _f32, "float", "l/s"),
    "SNVT_lux": (2, scaled_u16(1), "float", "lx"),
    "SNVT_ppm": (2, scaled_u16(1), "float", "ppm"),
    "SNVT_rpm": (2, scaled_u16(1), "float", "rpm"),
    "SNVT_count": (2, scaled_u16(1), "int", ""),
    "SNVT_count_f": (4, _f32, "float", ""),
    "SNVT_state": (2, _state, "int", ""),
    "SNVT_time_stamp": (7, _time_stamp, "string", ""),
}
RAW = {
    "raw:u8": (1, lambda b: b[0], "int", ""), "raw:s8": (1, lambda b: struct.unpack(">b", b)[0], "int", ""),
    "raw:u16": (2, _u16, "int", ""), "raw:s16": (2, _s16, "int", ""),
    "raw:u32": (4, lambda b: struct.unpack(">I", b)[0], "int", ""), "raw:s32": (4, lambda b: struct.unpack(">i", b)[0], "int", ""),
    "raw:f32": (4, _f32, "float", ""), "raw:hex": (0, lambda b: b.hex(), "string", ""),
}
TYPES = {**SNVT, **RAW}
FIELDS = {"SNVT_switch": ("value", "state", "on"), "SNVT_state": ("bits",) + tuple(f"bit{i}" for i in range(16))}
TEXTS = {"SNVT_hvac_mode": HVAC_MODES, "SNVT_occupancy": OCCUPANCY}


def decode(type_name: str, data: bytes, field: str | None = None):
    t = TYPES.get(type_name)
    if t is None:
        raise KeyError(type_name)
    size, fn = t[0], t[1]
    if size and len(data) != size:
        raise ValueError(f"{type_name} has {size} byte(s), the network variable has {len(data)}")
    v = fn(data)
    if isinstance(v, dict):
        return v[field or FIELDS[type_name][0]]
    return v


def default_field(type_name: str) -> str | None:
    return FIELDS.get(type_name, (None,))[0]


def candidates(data: bytes) -> list[tuple[str, object]]:
    """Types that fit the variable's length, with the reading each would give (browse)."""
    out = []
    for name in ("SNVT_temp_p", "SNVT_switch", "SNVT_lev_percent", "SNVT_power", "SNVT_count", "SNVT_temp_f", "SNVT_elec_kwh_l",
                 "SNVT_hvac_mode", "SNVT_occupancy", "SNVT_time_stamp", "raw:u16", "raw:s32"):
        size = TYPES[name][0]
        if size == len(data):
            try:
                out.append((name, decode(name, data)))
            except ValueError:
                pass
    return out
