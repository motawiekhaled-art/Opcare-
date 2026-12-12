"""Mode S and ADS-B (1090 MHz extended squitter) decoding, Opcare's own code after ICAO Annex 10 Vol IV and
RTCA DO-260B: the CRC-24 parity, downlink formats 0/4/5/11/16/17/18/20/21, and the ADS-B messages for
identification (TC 1-4), surface position (5-8), airborne position (9-18, 20-22) with CPR global and local
decoding, airborne velocity (19), aircraft status / emergency (28) and operational status (31).
"""
from __future__ import annotations

import math

POLY = 0xFFF409
CHARS = "#ABCDEFGHIJKLMNOPQRSTUVWXYZ##### ###############0123456789######"
NZ = 15
EMERGENCY = {0: None, 1: "general", 2: "medical", 3: "minimum fuel", 4: "no communications", 5: "unlawful interference",
             6: "downed aircraft", 7: "reserved"}
SQUAWK_EMERGENCY = {"7500": "unlawful interference", "7600": "no communications", "7700": "general"}
CATEGORY = {(4, 1): "light", (4, 2): "small", (4, 3): "large", (4, 4): "high vortex large", (4, 5): "heavy", (4, 6): "high performance",
            (4, 7): "rotorcraft", (3, 1): "glider", (3, 2): "lighter than air", (3, 3): "parachutist", (3, 4): "ultralight",
            (3, 6): "UAV", (3, 7): "space vehicle", (2, 1): "surface emergency vehicle", (2, 3): "surface service vehicle", (2, 4): "obstacle"}


def _table() -> list[int]:
    t = []
    for i in range(256):
        c = i << 16
        for _ in range(8):
            c = ((c << 1) ^ POLY) & 0xFFFFFF if c & 0x800000 else (c << 1) & 0xFFFFFF
        t.append(c)
    return t


_T = _table()


def crc(data: bytes) -> int:
    """The Mode S parity of all bytes but the last three; for DF17 the residual of the whole message is 0."""
    c = 0
    for b in data[:-3]:
        c = ((c << 8) & 0xFFFFFF) ^ _T[((c >> 16) ^ b) & 0xFF]
    return c ^ int.from_bytes(data[-3:], "big")


def bits(data: bytes, start: int, n: int) -> int:
    """Bits start..start+n-1 (1-based, as in the standards) of the message."""
    v = int.from_bytes(data, "big")
    return (v >> (len(data) * 8 - start - n + 1)) & ((1 << n) - 1)


def altitude_ac13(code: int) -> int | None:
    """13-bit AC field (DF 0/4/16/20) -> feet."""
    if code == 0:
        return None
    m, q = (code >> 6) & 1, (code >> 4) & 1
    if m:
        return None                                  # metric altitude: not used in practice
    if q:
        n = ((code & 0x1F80) >> 2) | ((code & 0x20) >> 1) | (code & 0xF)
        return n * 25 - 1000
    return gillham(code)


def altitude_ac12(code: int) -> int | None:
    """12-bit altitude field of an airborne position message -> feet (Q bit at position 8)."""
    if code == 0:
        return None
    if code & 0x10:
        n = ((code & 0xFE0) >> 1) | (code & 0xF)
        return n * 25 - 1000
    return gillham(((code & 0xFC0) << 1) | (code & 0x3F))


def gillham(code: int) -> int | None:
    """Gray-coded 100 ft altitude (C1 A1 C2 A2 C4 A4 M B1 Q B2 D2 B4 D4 order of the 13-bit field)."""
    c1, a1, c2, a2, c4, a4 = (code >> 12) & 1, (code >> 11) & 1, (code >> 10) & 1, (code >> 9) & 1, (code >> 8) & 1, (code >> 7) & 1
    b1, b2, d2, b4, d4 = (code >> 5) & 1, (code >> 3) & 1, (code >> 2) & 1, (code >> 1) & 1, code & 1
    gray500 = (d2 << 7) | (d4 << 6) | (a1 << 5) | (a2 << 4) | (a4 << 3) | (b1 << 2) | (b2 << 1) | b4
    n500 = gray500
    shift = gray500 >> 1
    while shift:                                     # Gray code -> binary
        n500 ^= shift
        shift >>= 1
    gray100 = (c1 << 2) | (c2 << 1) | c4
    n100 = {1: 1, 3: 2, 2: 3, 6: 4, 4: 5}.get(gray100)
    if n100 is None:
        return None
    if n500 & 1:
        n100 = 6 - n100
    return (n500 * 5 + n100) * 100 - 1300


def squawk(code: int) -> str:
    """13-bit identity field -> 4-digit octal squawk."""
    c1, a1, c2, a2, c4, a4 = (code >> 12) & 1, (code >> 11) & 1, (code >> 10) & 1, (code >> 9) & 1, (code >> 8) & 1, (code >> 7) & 1
    b1, d1, b2, d2, b4, d4 = (code >> 5) & 1, (code >> 4) & 1, (code >> 3) & 1, (code >> 2) & 1, (code >> 1) & 1, code & 1
    return f"{a4 * 4 + a2 * 2 + a1}{b4 * 4 + b2 * 2 + b1}{c4 * 4 + c2 * 2 + c1}{d4 * 4 + d2 * 2 + d1}"


# ------------------------------------------------------------------ CPR
def _nl(lat: float) -> int:
    if abs(lat) >= 87:
        return 1 if abs(lat) > 87 else 2
    if lat == 0:
        return 59
    a = 1 - math.cos(math.pi / (2 * NZ))
    b = math.cos(math.pi / 180 * abs(lat)) ** 2
    return int(math.floor(2 * math.pi / math.acos(1 - a / b)))


def cpr_global(even: tuple[int, int], odd: tuple[int, int], odd_newest: bool, surface: bool = False,
               ref: tuple[float, float] | None = None) -> tuple[float, float] | None:
    """Two CPR frames (17-bit lat, lon) of opposite parity -> (lat, lon), or None across a latitude-zone change."""
    span = 90.0 if surface else 360.0
    lat_e, lon_e = even[0] / 131072, even[1] / 131072
    lat_o, lon_o = odd[0] / 131072, odd[1] / 131072
    d_e, d_o = span / 60, span / 59
    j = math.floor(59 * lat_e - 60 * lat_o + 0.5)
    rlat_e, rlat_o = d_e * (j % 60 + lat_e), d_o * (j % 59 + lat_o)
    if not surface:
        rlat_e = rlat_e - 360 if rlat_e >= 270 else rlat_e
        rlat_o = rlat_o - 360 if rlat_o >= 270 else rlat_o
    elif ref:                                         # surface: four solutions, the one nearest the receiver
        rlat_e = min((rlat_e + k for k in (0, -90)), key=lambda x: abs(x - ref[0]))
        rlat_o = min((rlat_o + k for k in (0, -90)), key=lambda x: abs(x - ref[0]))
    if _nl(rlat_e) != _nl(rlat_o):
        return None
    lat = rlat_o if odd_newest else rlat_e
    nl = _nl(lat)
    ni = max(nl - (1 if odd_newest else 0), 1)
    m = math.floor(lon_e * (nl - 1) - lon_o * nl + 0.5)
    lon = (span / ni) * (m % ni + (lon_o if odd_newest else lon_e))
    if surface and ref:
        lon = min((lon + k for k in (0, 90, 180, 270, -90, -180, -270)), key=lambda x: abs(((x - ref[1]) + 180) % 360 - 180))
    lon = lon - 360 if lon >= 180 else lon
    return round(lat, 6), round(lon, 6)


def cpr_local(frame: tuple[int, int], odd: bool, ref: tuple[float, float], surface: bool = False) -> tuple[float, float]:
    """One CPR frame decoded near a reference position (the receiver, or the aircraft's last position; < 180 NM)."""
    span = 90.0 if surface else 360.0
    d_lat = span / (59 if odd else 60)
    lat_c, lon_c = frame[0] / 131072, frame[1] / 131072
    j = math.floor(ref[0] / d_lat) + math.floor((ref[0] % d_lat) / d_lat - lat_c + 0.5)
    lat = d_lat * (j + lat_c)
    ni = max(_nl(lat) - (1 if odd else 0), 1)
    d_lon = span / ni
    m = math.floor(ref[1] / d_lon) + math.floor((ref[1] % d_lon) / d_lon - lon_c + 0.5)
    return round(lat, 6), round(d_lon * (m + lon_c), 6)


# ------------------------------------------------------------------ messages
def decode(msg: bytes) -> dict | None:
    """A 7- or 14-byte Mode S message -> {'df', 'icao', ... fields}, or None when the parity is wrong.

    DF11/17/18 carry the address in clear (parity must be 0, DF11 may carry an interrogator code); for DF0/4/5/16/20/21
    the parity is overlaid with the address, which is returned as 'icao_ap' for the caller to accept only if known."""
    if len(msg) not in (7, 14):
        return None
    df = msg[0] >> 3
    if df >= 24:
        df = 24
    if (df in (0, 4, 5, 11) and len(msg) != 7) or (df in (16, 17, 18, 20, 21) and len(msg) != 14):
        return None
    out: dict = {"df": df}
    p = crc(msg)
    if df in (17, 18):
        if p != 0:
            return None
        out["icao"] = msg[1:4].hex().upper()
        if df == 18 and (msg[0] & 7) not in (0, 1, 6):
            out["non_icao"] = True                    # TIS-B / ADS-R with a non-ICAO address
        out.update(es(msg[4:11]))
        return out
    if df == 11:
        if p & 0xFFFF80:                              # parity zero except the interrogator (II/SI) bits
            return None
        out["icao"] = msg[1:4].hex().upper()
        return out
    out["icao_ap"] = f"{p:06X}"
    if df in (0, 4, 16, 20):
        out["altitude"] = altitude_ac13(bits(msg, 20, 13))
    if df in (5, 21):
        out["squawk"] = squawk(bits(msg, 20, 13))
    if df in (4, 5, 20, 21):
        fs = msg[0] & 7
        out["on_ground"] = True if fs == 1 else False if fs == 0 else None
        out["alert"] = fs in (2, 3, 4)
    return out


def es(me: bytes) -> dict:
    """The 56-bit ME field of an extended squitter."""
    tc = me[0] >> 3
    out: dict = {"tc": tc}
    if 1 <= tc <= 4:
        cs = "".join(CHARS[bits(me, 9 + 6 * i, 6)] for i in range(8))
        out["callsign"] = cs.replace("#", "").strip()
        out["category"] = CATEGORY.get((tc, me[0] & 7))
    elif 5 <= tc <= 8:
        out.update(kind="surface", odd=bool(bits(me, 22, 1)), cpr=(bits(me, 23, 17), bits(me, 40, 17)), on_ground=True)
        mov = bits(me, 6, 7)
        out["ground_speed"] = _movement(mov)
        if bits(me, 13, 1):
            out["track"] = round(bits(me, 14, 7) * 360 / 128, 1)
    elif 9 <= tc <= 18 or 20 <= tc <= 22:
        out.update(kind="airborne", odd=bool(bits(me, 22, 1)), cpr=(bits(me, 23, 17), bits(me, 40, 17)), on_ground=False)
        alt = bits(me, 9, 12)
        if tc <= 18:
            out["altitude"] = altitude_ac12(alt)
        else:
            out["altitude_gnss_m"] = alt or None
        ss = bits(me, 6, 2)
        if ss == 1:
            out["emergency"] = "permanent alert"
        elif ss == 2:
            out["emergency"] = "temporary alert"
    elif tc == 19:
        out.update(_velocity(me))
    elif tc == 28 and bits(me, 6, 3) == 1:
        e = bits(me, 9, 3)
        out["emergency"] = EMERGENCY.get(e)
        out["squawk"] = squawk(bits(me, 12, 13))
    elif tc == 31:
        out["adsb_version"] = bits(me, 41, 3)
    return out


def _movement(m: int) -> float | None:
    if m == 0 or m > 124:
        return None
    if m == 1:
        return 0.0
    ranges = [(2, 8, 0.125, 0.125), (9, 12, 1.0, 0.25), (13, 38, 2.0, 0.5), (39, 93, 15.0, 1.0), (94, 108, 70.0, 2.0), (109, 123, 100.0, 5.0)]
    for lo, hi, base, step in ranges:
        if lo <= m <= hi:
            return round(base + (m - lo) * step, 3)
    return 175.0


def _velocity(me: bytes) -> dict:
    st = bits(me, 6, 3)
    out: dict = {}
    vr = bits(me, 38, 9)
    if vr:
        out["vertical_rate"] = (-1 if bits(me, 37, 1) else 1) * (vr - 1) * 64
    if st in (1, 2):
        f = 4 if st == 2 else 1
        vew, vns = bits(me, 15, 10), bits(me, 26, 10)
        if vew and vns:
            vx = (vew - 1) * f * (-1 if bits(me, 14, 1) else 1)
            vy = (vns - 1) * f * (-1 if bits(me, 25, 1) else 1)
            out["ground_speed"] = round(math.hypot(vx, vy), 1)
            out["track"] = round(math.degrees(math.atan2(vx, vy)) % 360, 2)
    elif st in (3, 4):
        if bits(me, 14, 1):
            out["heading"] = round(bits(me, 15, 10) * 360 / 1024, 2)
        asp = bits(me, 26, 10)
        if asp:
            out["airspeed"] = (asp - 1) * (4 if st == 4 else 1)
            out["airspeed_type"] = "TAS" if bits(me, 25, 1) else "IAS"
    return out
