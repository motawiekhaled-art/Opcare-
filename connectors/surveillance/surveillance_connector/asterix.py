"""EUROCONTROL ASTERIX surveillance data, Opcare's own code after the category specifications: data blocks, FSPEC and
the user application profiles (UAP) of CAT021 v2.4-2.6 (ADS-B target reports), CAT048 v1.21 (monoradar target
reports) and CAT062 v1.18 (SDPS system tracks). Every data item of these UAPs is framed (fixed, extended,
repetitive, explicit and compound items), so records with items this module does not interpret are still read;
the items that matter for tracking are interpreted. Blocks of other categories are skipped.

An encoder for the same items serves the simulator and the tests.
"""
from __future__ import annotations

import math
import struct

from opcare_connector_sdk import ConnectorError

ICAO6 = "#ABCDEFGHIJKLMNOPQRSTUVWXYZ##### ###############0123456789######"
NM_S_TO_KT = 3600.0

# item forms: ("F", n) fixed; ("V", n) extended in n-octet parts (FX = lsb); ("R", n) repetitive (1-octet count);
# ("E",) explicit (length octet includes itself); ("C", [subfield forms]) compound (FX-extended primary subfield)
F = lambda n: ("F", n)                                         # noqa: E731
V = lambda n=1: ("V", n)                                       # noqa: E731
R = lambda n: ("R", n)                                         # noqa: E731
E = ("E",)
C = lambda *subs: ("C", list(subs))                            # noqa: E731
_ = None                                                       # spare FRN

UAP = {
    21: ["010", "040", "161", "015", "071", "130", "131", "072", "150", "151", "080", "073", "074", "075", "076", "140", "090", "210", "070",
         "230", "145", "152", "200", "155", "157", "160", "165", "077", "170", "020", "220", "146", "148", "110", "016", "008", "271", "132",
         "250", "260", "400", "295", _, _, _, _, _, "RE", "SP"],
    48: ["010", "140", "020", "040", "070", "090", "130", "220", "240", "250", "161", "042", "200", "170", "210", "030", "080", "100", "110",
         "120", "230", "260", "055", "050", "065", "060", "SP", "RE"],
    62: ["010", _, "015", "070", "105", "100", "185", "210", "060", "245", "380", "040", "080", "290", "200", "295", "136", "130", "135", "220",
         "390", "270", "300", "110", "120", "510", "500", "340", _, _, _, _, _, "RE", "SP"],
}
ITEMS = {
    21: {"010": F(2), "040": V(), "161": F(2), "015": F(1), "071": F(3), "130": F(6), "131": F(8), "072": F(3), "150": F(2), "151": F(2),
         "080": F(3), "073": F(3), "074": F(4), "075": F(3), "076": F(4), "140": F(2), "090": V(), "210": F(1), "070": F(2), "230": F(2),
         "145": F(2), "152": F(2), "200": F(1), "155": F(2), "157": F(2), "160": F(4), "165": F(2), "077": F(3), "170": F(6), "020": F(1),
         "220": C(F(2), F(2), F(2), F(1)), "146": F(2), "148": F(2), "110": C(V(), R(15)), "016": F(1), "008": F(1), "271": V(), "132": F(1),
         "250": R(8), "260": F(7), "400": F(1), "295": C(*[F(1)] * 23), "RE": E, "SP": E},
    48: {"010": F(2), "140": F(3), "020": V(), "040": F(4), "070": F(2), "090": F(2), "130": C(*[F(1)] * 7), "220": F(3), "240": F(6),
         "250": R(8), "161": F(2), "042": F(4), "200": F(4), "170": V(), "210": F(4), "030": V(), "080": F(2), "100": F(4), "110": F(2),
         "120": C(F(2), R(6)), "230": F(2), "260": F(7), "055": F(1), "050": F(2), "065": F(1), "060": F(2), "SP": E, "RE": E},
    62: {"010": F(2), "015": F(1), "070": F(3), "105": F(8), "100": F(6), "185": F(4), "210": F(2), "060": F(2), "245": F(7),
         "380": C(F(3), F(6), F(2), F(2), F(2), F(2), F(2), V(), R(15), F(2), F(2), F(7), F(2), F(2), F(2), F(2), F(2), F(2), F(1), F(8), F(1),
                  F(6), F(2), F(1), R(8), F(2), F(2), F(2)),
         "040": F(2), "080": V(), "290": C(F(1), F(1), F(1), F(1), F(2), F(1), F(1), F(1), F(1), F(1)), "200": F(1), "295": C(*[F(1)] * 31),
         "136": F(2), "130": F(2), "135": F(2), "220": F(2),
         "390": C(F(2), F(7), F(4), F(1), F(4), F(1), F(4), F(4), F(3), F(2), F(2), R(4), F(6), F(1), F(7), F(7), F(2), F(7)),
         "270": V(), "300": F(1), "110": C(F(1), F(4), F(6), F(2), F(2), F(1), F(1)), "120": F(2), "510": V(3),
         "500": C(F(4), F(2), F(4), F(1), F(1), F(2), F(2), F(1)), "340": C(F(2), F(4), F(2), F(2), F(2), F(1)), "RE": E, "SP": E},
}
EMERGENCY = {1: "general", 2: "medical", 3: "minimum fuel", 4: "no communications", 5: "unlawful interference", 6: "downed aircraft"}


def _len(form, b: bytes, i: int) -> int:
    """Length of one item (or subfield) starting at b[i]."""
    kind = form[0]
    if kind == "F":
        return form[1]
    if kind == "V":
        n, j = form[1], i
        while True:
            if j + n > len(b):
                raise ConnectorError("PROTOCOL_ERROR", "ASTERIX: extended item runs past the record")
            j += n
            if not b[j - 1] & 1:
                return j - i
    if kind == "R":
        return 1 + b[i] * form[1]
    if kind == "E":
        return b[i] or 1
    if kind == "C":
        subs, j, present = form[1], i, []
        while True:                                    # primary subfield: 7 presence bits per octet + FX
            o = b[j]
            j += 1
            present += [bool(o & (0x80 >> k)) for k in range(7)]
            if not o & 1:
                break
        for k, on in enumerate(present):
            if on:
                if k >= len(subs):
                    raise ConnectorError("PROTOCOL_ERROR", "ASTERIX: compound subfield beyond the specification")
                j += _len(subs[k], b, j)
        return j - i
    raise ConnectorError("PROTOCOL_ERROR", f"ASTERIX: unknown item form {form}")


def _compound(form, raw: bytes) -> dict[int, bytes]:
    """A compound item -> {subfield number (1-based): bytes}."""
    subs, j, present = form[1], 0, []
    while True:
        o = raw[j]
        j += 1
        present += [bool(o & (0x80 >> k)) for k in range(7)]
        if not o & 1:
            break
    out = {}
    for k, on in enumerate(present):
        if on:
            n = _len(subs[k], raw, j)
            out[k + 1] = raw[j:j + n]
            j += n
    return out


def records(block: bytes) -> list[tuple[int, dict[str, bytes]]]:
    """A datagram (one or more data blocks) -> [(category, {item id: raw bytes})]; unknown categories are skipped."""
    out, i = [], 0
    while i + 3 <= len(block):
        cat, ln = block[i], int.from_bytes(block[i + 1:i + 3], "big")
        if ln < 3 or i + ln > len(block):
            raise ConnectorError("PROTOCOL_ERROR", f"ASTERIX: bad data block length {ln}")
        body, j = block[i + 3:i + ln], 0
        if cat in UAP:
            uap, items = UAP[cat], ITEMS[cat]
            while j < len(body):
                fspec = []
                while True:
                    o = body[j]
                    j += 1
                    fspec += [bool(o & (0x80 >> k)) for k in range(7)]
                    if not o & 1:
                        break
                rec = {}
                for frn, on in enumerate(fspec):
                    if not on:
                        continue
                    if frn >= len(uap) or uap[frn] is None:
                        raise ConnectorError("PROTOCOL_ERROR", f"ASTERIX CAT{cat:03d}: FRN {frn + 1} is not in the UAP")
                    iid = uap[frn]
                    n = _len(items[iid], body, j)
                    rec[iid] = body[j:j + n]
                    j += n
                if j > len(body):
                    raise ConnectorError("PROTOCOL_ERROR", f"ASTERIX CAT{cat:03d}: record runs past the block")
                out.append((cat, rec))
        i += ln
    return out


def _s(b: bytes) -> int:
    return int.from_bytes(b, "big", signed=True)


def _u(b: bytes) -> int:
    return int.from_bytes(b, "big")


def _sbits(v: int, n: int) -> int:
    return v - (1 << n) if v & (1 << (n - 1)) else v


def callsign(b: bytes) -> str:
    v = _u(b)
    return "".join(ICAO6[(v >> (42 - 6 * k)) & 0x3F] for k in range(8)).replace("#", "").strip()


def squawk(b: bytes) -> str:
    return f"{_u(b) & 0xFFF:04o}"


def interpret(cat: int, rec: dict[str, bytes]) -> dict:
    """The items that tracking needs -> one target report (units: ft, kt, deg, ft/min; time of day in s)."""
    t: dict = {"cat": cat}
    if "010" in rec:
        t["sac"], t["sic"] = rec["010"][0], rec["010"][1]
    if cat == 21:
        if "161" in rec:
            t["track_number"] = _u(rec["161"]) & 0xFFF
        for iid in ("073", "071", "077"):
            if iid in rec:
                t["tod"] = _u(rec[iid]) / 128
                break
        if "131" in rec:
            t["lat"], t["lon"] = round(_s(rec["131"][:4]) * 180 / 2 ** 30, 7), round(_s(rec["131"][4:]) * 180 / 2 ** 30, 7)
        elif "130" in rec:
            t["lat"], t["lon"] = round(_s(rec["130"][:3]) * 180 / 2 ** 23, 6), round(_s(rec["130"][3:]) * 180 / 2 ** 23, 6)
        if "080" in rec:
            t["icao"] = rec["080"].hex().upper()
        if "145" in rec:
            t["altitude"] = round(_s(rec["145"]) * 25)                     # 1/4 FL = 25 ft
        if "140" in rec:
            t["geo_altitude"] = round(_s(rec["140"]) * 6.25)
        for iid in ("155", "157"):
            if iid in rec and "vertical_rate" not in t:
                v = _u(rec[iid])
                if not v & 0x8000:
                    t["vertical_rate"] = round(_sbits(v & 0x7FFF, 15) * 6.25)
        if "160" in rec:
            gs = _u(rec["160"][:2])
            if not gs & 0x8000:
                t["ground_speed"] = round((gs & 0x7FFF) * 2 ** -14 * NM_S_TO_KT, 1)
            t["track"] = round(_u(rec["160"][2:]) * 360 / 2 ** 16, 2)
        if "170" in rec:
            t["callsign"] = callsign(rec["170"])
        if "070" in rec:
            t["squawk"] = squawk(rec["070"])
        if "200" in rec:
            ps = (rec["200"][0] >> 2) & 7
            t["emergency"] = EMERGENCY.get(ps)
        if "040" in rec and len(rec["040"]) >= 2:
            t["on_ground"] = bool(rec["040"][1] & 0x40)
    elif cat == 48:
        if "161" in rec:
            t["track_number"] = _u(rec["161"]) & 0xFFF
        if "140" in rec:
            t["tod"] = _u(rec["140"]) / 128
        if "040" in rec:
            t["range_nm"] = round(_u(rec["040"][:2]) / 256, 3)
            t["azimuth"] = round(_u(rec["040"][2:]) * 360 / 2 ** 16, 3)
        if "070" in rec:
            t["squawk"] = squawk(rec["070"])
        if "090" in rec:
            t["altitude"] = round(_sbits(_u(rec["090"]) & 0x3FFF, 14) * 25)
        if "220" in rec:
            t["icao"] = rec["220"].hex().upper()
        if "240" in rec:
            t["callsign"] = callsign(rec["240"])
        if "200" in rec:
            t["ground_speed"] = round(_u(rec["200"][:2]) * 2 ** -14 * NM_S_TO_KT, 1)
            t["track"] = round(_u(rec["200"][2:]) * 360 / 2 ** 16, 2)
        if "170" in rec:
            t["ended"] = bool(len(rec["170"]) > 1 and rec["170"][1] & 0x80)        # TRE (first extent, bit 8): end of track
    elif cat == 62:
        if "040" in rec:
            t["track_number"] = _u(rec["040"])
        if "070" in rec:
            t["tod"] = _u(rec["070"]) / 128
        if "105" in rec:
            t["lat"], t["lon"] = round(_s(rec["105"][:4]) * 180 / 2 ** 25, 6), round(_s(rec["105"][4:]) * 180 / 2 ** 25, 6)
        if "185" in rec:
            vx, vy = _s(rec["185"][:2]) * 0.25, _s(rec["185"][2:]) * 0.25
            t["ground_speed"] = round(math.hypot(vx, vy) * 3600 / 1852, 1)
            t["track"] = round(math.degrees(math.atan2(vx, vy)) % 360, 2)
        if "060" in rec:
            t["squawk"] = squawk(rec["060"])
        if "245" in rec:
            t["callsign"] = callsign(rec["245"][1:])
        if "136" in rec:
            t["altitude"] = round(_s(rec["136"]) * 25)
        elif "135" in rec:
            t["altitude"] = round(_sbits(_u(rec["135"]) & 0x7FFF, 15) * 25)
        if "130" in rec:
            t["geo_altitude"] = round(_s(rec["130"]) * 6.25)
        if "220" in rec:
            t["vertical_rate"] = round(_s(rec["220"]) * 6.25)
        if "380" in rec:
            sub = _compound(ITEMS[62]["380"], rec["380"])
            if 1 in sub:
                t["icao"] = sub[1].hex().upper()
            if 2 in sub and "callsign" not in t:
                t["callsign"] = callsign(sub[2])
        if "080" in rec and len(rec["080"]) >= 2:
            t["ended"] = bool(rec["080"][1] & 0x40)                        # TSE: last message of the track
    return t


# ------------------------------------------------------------------ encoder (simulator and tests)
def _fspec(present: list[int]) -> bytes:
    n = (max(present) // 7) + 1 if present else 1
    out = bytearray(n)
    for frn in present:
        out[frn // 7] |= 0x80 >> (frn % 7)
    for k in range(n - 1):
        out[k] |= 1
    return bytes(out)


def _chars(cs: str) -> bytes:
    v = 0
    for ch in (cs + " " * 8)[:8].upper():
        v = (v << 6) | (ICAO6.index(ch) if ch in ICAO6 and ch != "#" else 32)
    return v.to_bytes(6, "big")


def encode(cat: int, reports: list[dict]) -> bytes:
    """Target reports (same keys as interpret()) -> one data block."""
    body = bytearray()
    for t in reports:
        items: dict[str, bytes] = {"010": bytes([t.get("sac", 0), t.get("sic", 1)])}
        tod = int(round(t.get("tod", 0) * 128)) & 0xFFFFFF
        if cat == 21:
            items["040"] = bytes([0x01, 0x40 if t.get("on_ground") else 0x00])
            if "track_number" in t:
                items["161"] = t["track_number"].to_bytes(2, "big")
            items["073"] = tod.to_bytes(3, "big")
            if "lat" in t:
                items["131"] = round(t["lat"] * 2 ** 30 / 180).to_bytes(4, "big", signed=True) + round(t["lon"] * 2 ** 30 / 180).to_bytes(4, "big", signed=True)
            items["080"] = bytes.fromhex(t["icao"])
            if "altitude" in t:
                items["145"] = round(t["altitude"] / 25).to_bytes(2, "big", signed=True)
            if "vertical_rate" in t:
                items["155"] = (round(t["vertical_rate"] / 6.25) & 0x7FFF).to_bytes(2, "big")
            if "ground_speed" in t:
                items["160"] = round(t["ground_speed"] / NM_S_TO_KT * 2 ** 14).to_bytes(2, "big") + round(t["track"] * 2 ** 16 / 360 % 2 ** 16).to_bytes(2, "big")
            if "squawk" in t:
                items["070"] = int(t["squawk"], 8).to_bytes(2, "big")
            items["200"] = bytes([({v: k for k, v in EMERGENCY.items()}.get(t.get("emergency"), 0)) << 2])
            if "callsign" in t:
                items["170"] = _chars(t["callsign"])
        elif cat == 48:
            items["140"] = tod.to_bytes(3, "big")
            items["020"] = bytes([0xA0])                                   # SSR + Mode S, single
            items["040"] = round(t["range_nm"] * 256).to_bytes(2, "big") + round(t["azimuth"] * 2 ** 16 / 360 % 2 ** 16).to_bytes(2, "big")
            if "squawk" in t:
                items["070"] = int(t["squawk"], 8).to_bytes(2, "big")
            if "altitude" in t:
                items["090"] = (round(t["altitude"] / 25) & 0x3FFF).to_bytes(2, "big")
            if "icao" in t:
                items["220"] = bytes.fromhex(t["icao"])
            if "callsign" in t:
                items["240"] = _chars(t["callsign"])
            if "track_number" in t:
                items["161"] = t["track_number"].to_bytes(2, "big")
            if "ground_speed" in t:
                items["200"] = round(t["ground_speed"] / NM_S_TO_KT * 2 ** 14).to_bytes(2, "big") + round(t["track"] * 2 ** 16 / 360 % 2 ** 16).to_bytes(2, "big")
            if "track_number" in t:
                items["170"] = bytes([0x01, 0x80 if t.get("ended") else 0x00])
        elif cat == 62:
            items["015"] = bytes([1])
            items["070"] = tod.to_bytes(3, "big")
            items["105"] = round(t["lat"] * 2 ** 25 / 180).to_bytes(4, "big", signed=True) + round(t["lon"] * 2 ** 25 / 180).to_bytes(4, "big", signed=True)
            if "ground_speed" in t:
                v = t["ground_speed"] * 1852 / 3600
                vx, vy = v * math.sin(math.radians(t["track"])), v * math.cos(math.radians(t["track"]))
                items["185"] = round(vx / 0.25).to_bytes(2, "big", signed=True) + round(vy / 0.25).to_bytes(2, "big", signed=True)
            if "squawk" in t:
                items["060"] = int(t["squawk"], 8).to_bytes(2, "big")
            if "callsign" in t:
                items["245"] = bytes([0]) + _chars(t["callsign"])
            if "icao" in t:
                items["380"] = bytes([0x80]) + bytes.fromhex(t["icao"])
            items["040"] = t["track_number"].to_bytes(2, "big")
            items["080"] = bytes([0x01, 0x40 if t.get("ended") else 0x00])
            if "altitude" in t:
                items["136"] = round(t["altitude"] / 25).to_bytes(2, "big", signed=True)
            if "vertical_rate" in t:
                items["220"] = round(t["vertical_rate"] / 6.25).to_bytes(2, "big", signed=True)
        uap = UAP[cat]
        present = sorted(uap.index(k) for k in items)
        body += _fspec(present) + b"".join(items[uap[f]] for f in present)
    return bytes([cat]) + (len(body) + 3).to_bytes(2, "big") + bytes(body)
