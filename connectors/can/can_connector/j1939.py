"""SAE J1939 for the CAN connector: the parameters (SPNs) most read from engines, gensets, trucks and machines,
decoding with the J1939-71 "not available" and "error" ranges, and DM1 active diagnostic trouble codes (J1939-73).

The table below holds standard parameter positions and scalings (SAE J1939-71 / -75, public summaries); any other
parameter is configured by PGN, start bit, length, factor and offset, or from a DBC file.
"""
from __future__ import annotations

import dataclasses


@dataclasses.dataclass(frozen=True)
class Spn:
    spn: int
    pgn: int
    start_bit: int          # 0-based bit position in the data field, little endian (J1939 byte 1 bit 1 = 0)
    length: int
    factor: float
    offset: float
    unit: str
    name: str
    acronym: str = ""


def _s(spn, pgn, byte, bit, length, factor, offset, unit, name, acronym):
    return Spn(spn, pgn, (byte - 1) * 8 + (bit - 1), length, factor, offset, unit, name, acronym)


SPNS: dict[int, Spn] = {s.spn: s for s in [
    _s(899, 61444, 1, 1, 4, 1, 0, "", "Engine torque mode", "EEC1"),
    _s(512, 61444, 2, 1, 8, 1, -125, "%", "Driver's demand engine percent torque", "EEC1"),
    _s(513, 61444, 3, 1, 8, 1, -125, "%", "Actual engine percent torque", "EEC1"),
    _s(190, 61444, 4, 1, 16, 0.125, 0, "rpm", "Engine speed", "EEC1"),
    _s(1483, 61444, 6, 1, 8, 1, 0, "", "Source address of controlling device", "EEC1"),
    _s(91, 61443, 2, 1, 8, 0.4, 0, "%", "Accelerator pedal position 1", "EEC2"),
    _s(92, 61443, 3, 1, 8, 1, 0, "%", "Engine percent load at current speed", "EEC2"),
    _s(110, 65262, 1, 1, 8, 1, -40, "°C", "Engine coolant temperature", "ET1"),
    _s(174, 65262, 2, 1, 8, 1, -40, "°C", "Engine fuel temperature 1", "ET1"),
    _s(175, 65262, 3, 1, 16, 0.03125, -273, "°C", "Engine oil temperature 1", "ET1"),
    _s(94, 65263, 1, 1, 8, 4, 0, "kPa", "Engine fuel delivery pressure", "EFL/P1"),
    _s(98, 65263, 3, 1, 8, 0.4, 0, "%", "Engine oil level", "EFL/P1"),
    _s(100, 65263, 4, 1, 8, 4, 0, "kPa", "Engine oil pressure", "EFL/P1"),
    _s(109, 65263, 7, 1, 8, 2, 0, "kPa", "Engine coolant pressure", "EFL/P1"),
    _s(111, 65263, 8, 1, 8, 0.4, 0, "%", "Engine coolant level", "EFL/P1"),
    _s(183, 65266, 1, 1, 16, 0.05, 0, "L/h", "Engine fuel rate", "LFE"),
    _s(184, 65266, 3, 1, 16, 1 / 512, 0, "km/L", "Engine instantaneous fuel economy", "LFE"),
    _s(51, 65266, 7, 1, 8, 0.4, 0, "%", "Engine throttle valve 1 position", "LFE"),
    _s(247, 65253, 1, 1, 32, 0.05, 0, "h", "Engine total hours of operation", "HOURS"),
    _s(249, 65253, 5, 1, 32, 1000, 0, "r", "Engine total revolutions", "HOURS"),
    _s(182, 65257, 1, 1, 32, 0.5, 0, "L", "Engine trip fuel", "LFC"),
    _s(250, 65257, 5, 1, 32, 0.5, 0, "L", "Engine total fuel used", "LFC"),
    _s(84, 65265, 2, 1, 16, 1 / 256, 0, "km/h", "Wheel-based vehicle speed", "CCVS"),
    _s(70, 65265, 1, 3, 2, 1, 0, "", "Parking brake switch", "CCVS"),
    _s(96, 65276, 2, 1, 8, 0.4, 0, "%", "Fuel level 1", "DD"),
    _s(38, 65276, 7, 1, 8, 0.4, 0, "%", "Fuel level 2", "DD"),
    _s(167, 65271, 3, 1, 16, 0.05, 0, "V", "Charging system potential (voltage)", "VEP1"),
    _s(168, 65271, 5, 1, 16, 0.05, 0, "V", "Battery potential / power input 1", "VEP1"),
    _s(102, 65270, 2, 1, 8, 2, 0, "kPa", "Engine intake manifold 1 pressure", "IC1"),
    _s(105, 65270, 3, 1, 8, 1, -40, "°C", "Engine intake manifold 1 temperature", "IC1"),
    _s(173, 65270, 6, 1, 16, 0.03125, -273, "°C", "Engine exhaust gas temperature", "IC1"),
    _s(108, 65269, 1, 1, 8, 0.5, 0, "kPa", "Barometric pressure", "AMB"),
    _s(171, 65269, 4, 1, 16, 0.03125, -273, "°C", "Ambient air temperature", "AMB"),
    _s(245, 65248, 5, 1, 32, 0.125, 0, "km", "Total vehicle distance", "VD"),
    _s(917, 65217, 1, 1, 32, 0.005, 0, "km", "High resolution total vehicle distance", "VDHR"),
    _s(1761, 65110, 1, 1, 8, 0.4, 0, "%", "Aftertreatment 1 DEF tank level", "AT1T1I"),
    _s(2440, 65030, 1, 1, 16, 1, 0, "V", "Generator average line-line AC RMS voltage", "GAAC"),
    _s(2441, 65030, 3, 1, 16, 1, 0, "V", "Generator average line-neutral AC RMS voltage", "GAAC"),
    _s(2436, 65030, 5, 1, 16, 1 / 128, 0, "Hz", "Generator average AC frequency", "GAAC"),
    _s(2448, 65030, 7, 1, 16, 1, 0, "A", "Generator average AC RMS current", "GAAC"),
    _s(2452, 65029, 1, 1, 32, 1, -2000000000, "W", "Generator total real power", "GTACP"),
    _s(2456, 65029, 5, 1, 32, 1, -2000000000, "VA", "Generator total apparent power", "GTACP"),
]}

PGN_NAMES = {61444: "EEC1 Electronic engine controller 1", 61443: "EEC2 Electronic engine controller 2", 65262: "ET1 Engine temperature 1",
             65263: "EFL/P1 Engine fluid level / pressure 1", 65266: "LFE Fuel economy (liquid)", 65253: "HOURS Engine hours, revolutions",
             65257: "LFC Fuel consumption (liquid)", 65265: "CCVS Cruise control / vehicle speed", 65276: "DD Dash display",
             65271: "VEP1 Vehicle electrical power 1", 65270: "IC1 Inlet / exhaust conditions 1", 65269: "AMB Ambient conditions",
             65248: "VD Vehicle distance", 65217: "VDHR High resolution vehicle distance", 65110: "AT1T1I Aftertreatment 1 DEF tank",
             65030: "GAAC Generator average basic AC quantities", 65029: "GTACP Generator total AC power", 65226: "DM1 Active diagnostic trouble codes",
             65227: "DM2 Previously active diagnostic trouble codes", 59904: "Request", 60928: "Address claimed", 65259: "CI Component identification",
             65260: "VI Vehicle identification"}

DM1, REQUEST, ADDRESS_CLAIM = 65226, 59904, 60928
ON_REQUEST = {65253, 65257, 65248, 65259, 65260, 65227}   # usually sent only when asked (J1939-71 transmission rates)
FMI_TEXT = {0: "above normal (most severe)", 1: "below normal (most severe)", 2: "erratic or incorrect", 3: "voltage above normal",
            4: "voltage below normal", 5: "current below normal or open circuit", 6: "current above normal or grounded",
            7: "mechanical system not responding", 8: "abnormal frequency or period", 9: "abnormal update rate",
            10: "abnormal rate of change", 11: "root cause not known", 12: "bad device or component", 13: "out of calibration",
            14: "special instructions", 15: "above normal (least severe)", 16: "above normal (moderately severe)",
            17: "below normal (least severe)", 18: "below normal (moderately severe)", 19: "received network data in error",
            31: "condition exists"}


def raw_field(data: bytes, start_bit: int, length: int) -> int | None:
    """Little-endian bit field; None when the frame is too short for it."""
    if (start_bit + length + 7) // 8 > len(data):
        return None
    return (int.from_bytes(data, "little") >> start_bit) & ((1 << length) - 1)


def status_of(raw: int, length: int) -> str:
    """J1939-71 parameter ranges: the top of each field marks 'not available' (all ones) or 'error' (one less, or the
    0xFE.. band for whole bytes); between valid and error lies a reserved band."""
    top = (1 << length) - 1
    if length < 8:
        return "na" if length >= 2 and raw == top else "error" if length >= 2 and raw == top - 1 else "ok"
    bands = {8: (250, 254, 255), 16: (0xFAFF, 0xFE00, 0xFF00), 32: (0xFAFFFFFF, 0xFE000000, 0xFF000000)}
    if length not in bands:
        return "na" if raw == top else "ok"
    valid, err, na = bands[length]
    if raw >= na:
        return "na"
    if raw >= err:
        return "error"
    if raw > valid:
        return "reserved"
    return "ok"


def decode(data: bytes, start_bit: int, length: int, factor: float, offset: float, signed: bool = False) -> tuple[float | None, str]:
    """-> (value, status) with status ok | na (not available) | error | reserved | short."""
    raw = raw_field(data, start_bit, length)
    if raw is None:
        return None, "short"
    if signed:
        if raw >= 1 << (length - 1):
            raw -= 1 << length
        return raw * factor + offset, "ok"
    st = status_of(raw, length)
    if st != "ok":
        return None, st
    v = raw * factor + offset
    return (round(v, 6) if isinstance(v, float) else v), "ok"


@dataclasses.dataclass
class Dtc:
    spn: int
    fmi: int
    occurrences: int

    def text(self) -> str:
        s = SPNS.get(self.spn)
        return f"SPN {self.spn}{' ' + s.name if s else ''} FMI {self.fmi} ({FMI_TEXT.get(self.fmi, 'reserved')}), {self.occurrences}x"


def parse_dm1(data: bytes) -> dict:
    """DM1: lamp status (byte 1: protect, amber warning, red stop, malfunction indicator, 2 bits each) and DTCs of
    4 bytes (SPN 19 bits, FMI 5 bits, conversion method, occurrence count 7 bits). An empty DTC (all zero) = none."""
    if len(data) < 6:
        return {"lamps": {}, "dtcs": []}
    b = data[0]
    lamps = {"protect": b & 3, "amber": (b >> 2) & 3, "red": (b >> 4) & 3, "mil": (b >> 6) & 3}
    dtcs = []
    for i in range(2, len(data) - 3, 4):
        d = data[i:i + 4]
        spn = d[0] | d[1] << 8 | (d[2] >> 5) << 16
        fmi, oc = d[2] & 0x1F, d[3] & 0x7F
        if spn == 0 and fmi == 0:
            continue
        if spn == 0x7FFFF and fmi == 0x1F:
            continue
        dtcs.append(Dtc(spn, fmi, oc))
    return {"lamps": {k: (1 if v == 1 else 0) for k, v in lamps.items()}, "dtcs": dtcs}


def encode_dm1(lamps: dict, dtcs: list[tuple[int, int, int]]) -> bytes:
    """For the simulator: lamps {mil, red, amber, protect} 0/1; dtcs [(spn, fmi, occurrences)]."""
    b0 = (lamps.get("protect", 0) & 3) | (lamps.get("amber", 0) & 3) << 2 | (lamps.get("red", 0) & 3) << 4 | (lamps.get("mil", 0) & 3) << 6
    out = bytes([b0, 0xFF])
    for spn, fmi, oc in dtcs or [(0, 0, 0)]:
        out += bytes([spn & 0xFF, (spn >> 8) & 0xFF, ((spn >> 16) & 7) << 5 | (fmi & 0x1F), oc & 0x7F])
    return out.ljust(8, b"\xff")
