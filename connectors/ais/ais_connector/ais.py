"""AIS (ITU-R M.1371) over NMEA 0183 (IEC 61162-1 !AIVDM / !AIVDO sentences) for the AIS connector: Opcare's own
sentence parser (checksums, multi-sentence messages), six-bit payload decoder, and the message types a port, terminal
or offshore asset watches: position reports (1, 2, 3 class A; 18 class B; 19), base stations (4), static and voyage
data (5), aids to navigation (21) and class B static data (24 A / B). An encoder for the same types serves the
simulators and the tests.
"""
from __future__ import annotations

import dataclasses

SIXBIT_TEXT = "@ABCDEFGHIJKLMNOPQRSTUVWXYZ[\\]^_ !\"#$%&'()*+,-./0123456789:;<=>?"
NAV_STATUS = {0: "under way using engine", 1: "at anchor", 2: "not under command", 3: "restricted manoeuvrability", 4: "constrained by draught",
              5: "moored", 6: "aground", 7: "engaged in fishing", 8: "under way sailing", 11: "power-driven vessel towing astern",
              12: "power-driven vessel pushing ahead", 14: "AIS-SART / MOB / EPIRB active", 15: "not defined"}
SHIP_TYPES = {20: "wing in ground", 30: "fishing", 31: "towing", 32: "towing, large", 33: "dredging or underwater ops", 34: "diving ops",
              35: "military ops", 36: "sailing", 37: "pleasure craft", 40: "high speed craft", 50: "pilot vessel", 51: "search and rescue",
              52: "tug", 53: "port tender", 54: "anti-pollution", 55: "law enforcement", 58: "medical transport", 60: "passenger",
              70: "cargo", 80: "tanker", 90: "other"}
ATON_TYPES = {0: "not specified", 1: "reference point", 2: "RACON", 3: "fixed structure off shore", 5: "light, without sectors", 6: "light, with sectors",
              9: "beacon, cardinal N", 13: "beacon, port hand", 14: "beacon, starboard hand", 20: "cardinal mark N", 24: "port hand mark",
              25: "starboard hand mark", 28: "isolated danger", 29: "safe water", 30: "special mark", 31: "light vessel / LANBY / rig"}
FIELDS = {"latitude": ("Latitude", "°"), "longitude": ("Longitude", "°"), "sog": ("Speed over ground", "kn"), "cog": ("Course over ground", "°"),
          "heading": ("True heading", "°"), "rot": ("Rate of turn", "°/min"), "nav_status": ("Navigational status", ""),
          "name": ("Name", ""), "callsign": ("Call sign", ""), "imo": ("IMO number", ""), "ship_type": ("Ship type", ""),
          "destination": ("Destination", ""), "eta": ("ETA (month-day hour:minute UTC)", ""), "draught": ("Draught", "m"),
          "length": ("Length", "m"), "beam": ("Beam", "m"), "class": ("AIS class", ""), "aid_type": ("Aid to navigation type", ""),
          "off_position": ("Off position", ""), "utc": ("Base station time", "")}


def ship_type_text(t: int | None) -> str | None:
    if t is None or t == 0:
        return None
    return SHIP_TYPES.get(t) or SHIP_TYPES.get(t // 10 * 10, f"type {t}")


def checksum(body: str) -> str:
    c = 0
    for ch in body:
        c ^= ord(ch)
    return f"{c:02X}"


def armor_to_bits(payload: str, fill: int) -> str:
    bits = []
    for ch in payload:
        v = ord(ch) - 48
        if v > 40:
            v -= 8
        if not 0 <= v < 64:
            raise ValueError(f"character {ch!r} is not six-bit armoured")
        bits.append(format(v, "06b"))
    s = "".join(bits)
    return s[:len(s) - fill] if fill else s


def bits_to_armor(bits: str) -> tuple[str, int]:
    fill = (6 - len(bits) % 6) % 6
    bits += "0" * fill
    out = []
    for i in range(0, len(bits), 6):
        v = int(bits[i:i + 6], 2)
        out.append(chr(v + 48 if v < 40 else v + 56))
    return "".join(out), fill


class Bits:
    def __init__(self, s: str):
        self.s = s

    def u(self, start: int, n: int) -> int | None:
        if start + n > len(self.s):
            return None
        return int(self.s[start:start + n], 2)

    def i(self, start: int, n: int) -> int | None:
        v = self.u(start, n)
        if v is None:
            return None
        return v - (1 << n) if v >= 1 << (n - 1) else v

    def text(self, start: int, n: int) -> str | None:
        if start + n > len(self.s):
            n = (len(self.s) - start) // 6 * 6
            if n <= 0:
                return None
        t = "".join(SIXBIT_TEXT[int(self.s[k:k + 6], 2)] for k in range(start, start + n, 6))
        t = t.rstrip("@ ").replace("@", " ").strip()
        return t or None


def _lon(v):
    return None if v is None or v == 0x6791AC0 or abs(v) > 108000000 else round(v / 600000, 6)


def _lat(v):
    return None if v is None or v == 0x3412140 or abs(v) > 54000000 else round(v / 600000, 6)


def _sog(v):
    return None if v is None or v == 1023 else round(v / 10, 1)


def _cog(v):
    return None if v is None or v >= 3600 else round(v / 10, 1)


def _hdg(v):
    return None if v is None or v == 511 else v


def _rot(v):
    if v is None or v == -128:
        return None
    if v in (127, -127):
        return v                                            # turning faster than 5°/30 s, no rate indicator
    return round((v / 4.733) ** 2 * (1 if v >= 0 else -1), 1)


@dataclasses.dataclass
class Report:
    msg_type: int
    mmsi: int
    fields: dict
    own: bool = False                                       # !AIVDO: the receiving station's own ship


def decode(bits: str, own: bool = False) -> Report | None:
    """A message's bit string -> Report, or None for types not read here."""
    b = Bits(bits)
    t, mmsi = b.u(0, 6), b.u(8, 30)
    if t is None or mmsi is None:
        return None
    f: dict = {}
    if t in (1, 2, 3):
        f = {"class": "A", "nav_status": NAV_STATUS.get(b.u(38, 4), "not defined"), "rot": _rot(b.i(42, 8)), "sog": _sog(b.u(50, 10)),
             "longitude": _lon(b.i(61, 28)), "latitude": _lat(b.i(89, 27)), "cog": _cog(b.u(116, 12)), "heading": _hdg(b.u(128, 9))}
    elif t == 4:
        y, mo, d, h, mi, s = b.u(38, 14), b.u(52, 4), b.u(56, 5), b.u(61, 5), b.u(66, 6), b.u(72, 6)
        f = {"class": "base station", "longitude": _lon(b.i(79, 28)), "latitude": _lat(b.i(107, 27)),
             "utc": f"{y:04d}-{mo:02d}-{d:02d}T{h:02d}:{mi:02d}:{s:02d}Z" if y and mo and d and h is not None and h < 24 else None}
    elif t == 5:
        mo, d, h, mi = b.u(274, 4), b.u(278, 5), b.u(283, 5), b.u(288, 6)
        f = {"class": "A", "imo": b.u(40, 30) or None, "callsign": b.text(70, 42), "name": b.text(112, 120), "ship_type": ship_type_text(b.u(232, 8)),
             "length": (b.u(240, 9) or 0) + (b.u(249, 9) or 0) or None, "beam": (b.u(258, 6) or 0) + (b.u(264, 6) or 0) or None,
             "eta": f"{mo:02d}-{d:02d} {h:02d}:{mi:02d}" if mo and d and h is not None and h < 24 and mi is not None and mi < 60 else None,
             "draught": (b.u(294, 8) or 0) / 10 or None, "destination": b.text(302, 120)}
    elif t in (18, 19):
        f = {"class": "B", "sog": _sog(b.u(46, 10)), "longitude": _lon(b.i(57, 28)), "latitude": _lat(b.i(85, 27)), "cog": _cog(b.u(112, 12)),
             "heading": _hdg(b.u(124, 9))}
        if t == 19:
            f.update(name=b.text(143, 120), ship_type=ship_type_text(b.u(263, 8)),
                     length=(b.u(271, 9) or 0) + (b.u(280, 9) or 0) or None, beam=(b.u(289, 6) or 0) + (b.u(295, 6) or 0) or None)
    elif t == 21:
        f = {"class": "aid to navigation", "aid_type": ATON_TYPES.get(b.u(38, 5), f"type {b.u(38, 5)}"), "name": b.text(43, 120),
             "longitude": _lon(b.i(164, 28)), "latitude": _lat(b.i(192, 27)), "off_position": bool(b.u(259, 1))}
    elif t == 24:
        part = b.u(38, 2)
        if part == 0:
            f = {"class": "B", "name": b.text(40, 120)}
        elif part == 1:
            f = {"class": "B", "ship_type": ship_type_text(b.u(40, 8)), "callsign": b.text(90, 42),
                 "length": (b.u(132, 9) or 0) + (b.u(141, 9) or 0) or None, "beam": (b.u(150, 6) or 0) + (b.u(156, 6) or 0) or None}
        else:
            return None
    else:
        return None
    return Report(t, mmsi, {k: v for k, v in f.items() if v is not None}, own)


class SentenceAssembler:
    """!AIVDM / !AIVDO lines -> Reports. Multi-sentence messages are joined by sequence id and channel; a sentence
    with a wrong checksum, or a part that arrives out of order, is counted and dropped."""

    def __init__(self):
        self.parts: dict[tuple, list] = {}
        self.stats = {"sentences": 0, "bad_checksum": 0, "messages": 0, "unsupported": 0, "broken": 0}

    def feed(self, line: str) -> Report | None:
        line = line.strip()
        i = line.find("!AIVD")
        if i < 0 or "*" not in line:
            return None
        line = line[i:]
        body, cs = line[1:].rsplit("*", 1)
        self.stats["sentences"] += 1
        if checksum(body) != cs[:2].upper():
            self.stats["bad_checksum"] += 1
            return None
        p = body.split(",")
        if len(p) < 7:
            self.stats["broken"] += 1
            return None
        try:
            count, num, seq, chan, payload, fill = int(p[1]), int(p[2]), p[3], p[4], p[5], int(p[6] or 0)
        except ValueError:
            self.stats["broken"] += 1
            return None
        own = p[0].endswith("VDO")
        if count > 1:
            key = (seq, chan, own)
            got = self.parts.setdefault(key, [])
            if num != len(got) + 1:
                self.parts.pop(key, None)
                self.stats["broken"] += 1
                return None
            got.append((payload, fill))
            if num < count:
                return None
            self.parts.pop(key, None)
            try:
                bits = "".join(armor_to_bits(pl, fl if k == len(got) - 1 else 0) for k, (pl, fl) in enumerate(got))
            except ValueError:
                self.stats["broken"] += 1
                return None
        else:
            try:
                bits = armor_to_bits(payload, fill)
            except ValueError:
                self.stats["broken"] += 1
                return None
        r = decode(bits, own)
        if r is None:
            self.stats["unsupported"] += 1
            return None
        self.stats["messages"] += 1
        return r


# ------------------------------------------------------------------------------------------------- encoder (simulators)
def _ub(v: int, n: int) -> str:
    return format(v & ((1 << n) - 1), f"0{n}b")


def _tb(text: str, n: int) -> str:
    text = (text or "").upper()[:n // 6].ljust(n // 6, "@")
    return "".join(format(SIXBIT_TEXT.index(c) if c in SIXBIT_TEXT else 0, "06b") for c in text)


def encode_position(mmsi: int, lat: float, lon: float, sog: float, cog: float, heading: int, status: int = 0, msg_type: int = 1, rot: int = 0) -> str:
    return (_ub(msg_type, 6) + _ub(0, 2) + _ub(mmsi, 30) + _ub(status, 4) + _ub(rot, 8) + _ub(int(round(sog * 10)), 10) + _ub(1, 1)
            + _ub(int(round(lon * 600000)), 28) + _ub(int(round(lat * 600000)), 27) + _ub(int(round(cog * 10)), 12) + _ub(heading, 9)
            + _ub(30, 6) + _ub(0, 2) + _ub(0, 3) + _ub(0, 1) + _ub(0, 19))


def encode_class_b(mmsi: int, lat: float, lon: float, sog: float, cog: float, heading: int = 511) -> str:
    return (_ub(18, 6) + _ub(0, 2) + _ub(mmsi, 30) + _ub(0, 8) + _ub(int(round(sog * 10)), 10) + _ub(0, 1) + _ub(int(round(lon * 600000)), 28)
            + _ub(int(round(lat * 600000)), 27) + _ub(int(round(cog * 10)), 12) + _ub(heading, 9) + _ub(30, 6) + _ub(0, 2)
            + "1" + "0" + "1" + "1" + "1" + "0" + "0" + _ub(0, 20))


def encode_static(mmsi: int, imo: int, callsign: str, name: str, ship_type: int, bow: int, stern: int, port: int, starboard: int,
                  eta: tuple, draught: float, destination: str) -> str:
    mo, d, h, mi = eta
    return (_ub(5, 6) + _ub(0, 2) + _ub(mmsi, 30) + _ub(0, 2) + _ub(imo, 30) + _tb(callsign, 42) + _tb(name, 120) + _ub(ship_type, 8)
            + _ub(bow, 9) + _ub(stern, 9) + _ub(port, 6) + _ub(starboard, 6) + _ub(1, 4) + _ub(mo, 4) + _ub(d, 5) + _ub(h, 5) + _ub(mi, 6)
            + _ub(int(round(draught * 10)), 8) + _tb(destination, 120) + "0" + "0")


def encode_static_b(mmsi: int, part: int, name: str = "", ship_type: int = 0, callsign: str = "", dims=(0, 0, 0, 0)) -> str:
    head = _ub(24, 6) + _ub(0, 2) + _ub(mmsi, 30) + _ub(part, 2)
    if part == 0:
        return head + _tb(name, 120)
    return head + _ub(ship_type, 8) + _tb("OPC", 18) + _ub(1, 4) + _ub(1234, 20) + _tb(callsign, 42) + _ub(dims[0], 9) + _ub(dims[1], 9) \
        + _ub(dims[2], 6) + _ub(dims[3], 6) + _ub(0, 6)


def encode_base_station(mmsi: int, lat: float, lon: float, when) -> str:
    return (_ub(4, 6) + _ub(0, 2) + _ub(mmsi, 30) + _ub(when.year, 14) + _ub(when.month, 4) + _ub(when.day, 5) + _ub(when.hour, 5)
            + _ub(when.minute, 6) + _ub(when.second, 6) + "1" + _ub(int(round(lon * 600000)), 28) + _ub(int(round(lat * 600000)), 27)
            + _ub(7, 4) + _ub(0, 10) + "0" + _ub(0, 19))


def encode_aton(mmsi: int, aid_type: int, name: str, lat: float, lon: float, off: bool = False) -> str:
    return (_ub(21, 6) + _ub(0, 2) + _ub(mmsi, 30) + _ub(aid_type, 5) + _tb(name, 120) + "1" + _ub(int(round(lon * 600000)), 28)
            + _ub(int(round(lat * 600000)), 27) + _ub(0, 30) + _ub(7, 4) + _ub(60, 6) + ("1" if off else "0") + _ub(0, 8) + "0" + "0" + "0" + "0")


def sentences(bits: str, seq: int = 0, channel: str = "A", talker: str = "AIVDM") -> list[str]:
    """Split a message into !AIVDM sentences (at most 60 payload characters each)."""
    payload, fill = bits_to_armor(bits)
    chunks = [payload[i:i + 60] for i in range(0, len(payload), 60)]
    out = []
    for k, ch in enumerate(chunks, 1):
        body = f"{talker},{len(chunks)},{k},{seq if len(chunks) > 1 else ''},{channel},{ch},{fill if k == len(chunks) else 0}"
        out.append(f"!{body}*{checksum(body)}")
    return out
