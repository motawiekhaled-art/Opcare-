"""NMEA 2000 parameter groups for the NMEA 2000 connector: Opcare's own definitions of the standard PGNs a vessel or
offshore asset monitoring system reads (engines, tanks, batteries, navigation, environment, devices), their field
layout and resolution, and the decoder.

Field values are converted to the units people use on board: angles in degrees, temperatures in °C, pressures in kPa,
speeds in knots, engine hours in hours. A field at its "not available" value (all ones; for signed fields the largest
positive value) decodes to None; one below it is "out of range".
"""
from __future__ import annotations

import dataclasses
import math

RAD = 180 / math.pi
KN = 1.943844492                                     # m/s -> knots


@dataclasses.dataclass(frozen=True)
class Field:
    key: str
    name: str
    bits: int
    res: float = 1
    signed: bool = False
    unit: str = ""
    conv: str = ""              # deg (rad), degc (K), kpa (Pa), kn (m/s), h (s), date, time, text, lookup, name64
    lookup: dict | None = None
    hidden: bool = False        # reserved bits, SID


@dataclasses.dataclass(frozen=True)
class Pgn:
    pgn: int
    name: str
    fields: tuple
    fast: bool = False
    instance: str | None = None   # the field that tells devices of the same kind apart


def F(key, name, bits, res=1, signed=False, unit="", conv="", lookup=None):
    return Field(key, name, bits, res, signed, unit, conv, lookup)


def R(bits, key="reserved"):
    return Field(key, "Reserved", bits, hidden=True)


SID = Field("sid", "Sequence ID", 8, hidden=True)
FLUID = {0: "fuel", 1: "fresh water", 2: "waste water", 3: "live well", 4: "oil", 5: "black water", 6: "fuel (gasoline)"}
TEMP_SOURCE = {0: "sea", 1: "outside", 2: "inside", 3: "engine room", 4: "main cabin", 5: "live well", 6: "bait well",
               7: "refrigeration", 8: "heating system", 9: "dew point", 10: "apparent wind chill", 11: "theoretical wind chill",
               12: "heat index", 13: "freezer", 14: "exhaust gas", 15: "shaft seal"}
WIND_REF = {0: "true (ground, north)", 1: "magnetic (ground, north)", 2: "apparent", 3: "true (boat)", 4: "true (water)"}
DIRECTION_REF = {0: "true", 1: "magnetic", 2: "error", 3: "null"}
GNSS_METHOD = {0: "no GNSS", 1: "GNSS fix", 2: "DGNSS fix", 3: "precise GNSS", 4: "RTK fixed", 5: "RTK float", 6: "estimated", 7: "manual", 8: "simulate"}
INDUSTRY = {0: "global", 1: "highway", 2: "agriculture", 3: "construction", 4: "marine", 5: "industrial"}
DEVICE_CLASS = {0: "reserved", 10: "system tools", 20: "safety", 25: "internetwork device", 30: "electrical distribution", 35: "electrical generation",
                40: "steering and control surfaces", 50: "propulsion", 60: "navigation", 70: "communication", 75: "sensor communication interface",
                80: "instrumentation / general systems", 85: "external environment", 90: "internal environment", 100: "deck, cargo and fishing",
                110: "human interface", 120: "display", 125: "entertainment"}
MANUFACTURERS = {135: "Airmar", 137: "Maretron", 140: "Lowrance", 144: "Mercury Marine", 147: "Nautibus", 163: "Evinrude/BRP", 165: "Furuno",
                 174: "Volvo Penta", 176: "Carling", 185: "Beede", 192: "Floscan", 198: "Mystic Valley", 211: "Nobeltec", 229: "Garmin",
                 257: "Honda", 273: "Actisense", 275: "Navico", 304: "Empir Bus", 355: "Mastervolt", 358: "Victron", 378: "Rose Point",
                 381: "B&G", 419: "Fusion", 437: "Digital Yacht", 451: "Parker Hannifin", 1851: "Raymarine", 1855: "Simrad", 1857: "Yamaha",
                 717: "Yacht Devices", 2046: "Opcare (simulated)"}

PGNS: dict[int, Pgn] = {p.pgn: p for p in [
    Pgn(126992, "System time", (SID, F("source", "Time source", 4), R(4), F("date", "Date", 16, conv="date"), F("time", "Time", 32, 0.0001, conv="time"))),
    Pgn(127245, "Rudder", (F("instance", "Instance", 8), F("direction_order", "Direction order", 3), R(5),
                           F("angle_order", "Angle order", 16, 0.0001, True, "°", "deg"), F("position", "Position", 16, 0.0001, True, "°", "deg")), instance="instance"),
    Pgn(127250, "Vessel heading", (SID, F("heading", "Heading", 16, 0.0001, False, "°", "deg"), F("deviation", "Deviation", 16, 0.0001, True, "°", "deg"),
                                   F("variation", "Variation", 16, 0.0001, True, "°", "deg"), F("reference", "Reference", 2, conv="lookup", lookup=DIRECTION_REF), R(6))),
    Pgn(127257, "Attitude", (SID, F("yaw", "Yaw", 16, 0.0001, True, "°", "deg"), F("pitch", "Pitch", 16, 0.0001, True, "°", "deg"),
                             F("roll", "Roll", 16, 0.0001, True, "°", "deg"), R(8))),
    Pgn(127488, "Engine parameters, rapid update", (F("instance", "Engine instance", 8), F("speed", "Engine speed", 16, 0.25, False, "rpm"),
                                                    F("boost_pressure", "Boost pressure", 16, 100, False, "kPa", "kpa"), F("tilt_trim", "Tilt / trim", 8, 1, True, "%"), R(16)),
        instance="instance"),
    Pgn(127489, "Engine parameters, dynamic", (F("instance", "Engine instance", 8), F("oil_pressure", "Oil pressure", 16, 100, False, "kPa", "kpa"),
                                               F("oil_temperature", "Oil temperature", 16, 0.1, False, "°C", "degc"),
                                               F("temperature", "Coolant temperature", 16, 0.01, False, "°C", "degc"),
                                               F("alternator_potential", "Alternator voltage", 16, 0.01, True, "V"),
                                               F("fuel_rate", "Fuel rate", 16, 0.1, True, "L/h"), F("total_hours", "Total engine hours", 32, 1, False, "h", "h"),
                                               F("coolant_pressure", "Coolant pressure", 16, 100, False, "kPa", "kpa"),
                                               F("fuel_pressure", "Fuel pressure", 16, 1000, False, "kPa", "kpa"), R(8),
                                               F("discrete_status_1", "Discrete status 1", 16), F("discrete_status_2", "Discrete status 2", 16),
                                               F("load", "Engine load", 8, 1, True, "%"), F("torque", "Engine torque", 8, 1, True, "%")), fast=True, instance="instance"),
    Pgn(127501, "Binary switch bank status", (F("instance", "Bank instance", 8), *(F(f"indicator_{i}", f"Indicator {i}", 2) for i in range(1, 29))), instance="instance"),
    Pgn(127505, "Fluid level", (F("instance", "Tank instance", 4), F("fluid_type", "Fluid type", 4, conv="lookup", lookup=FLUID),
                                F("level", "Level", 16, 0.004, True, "%"), F("capacity", "Capacity", 32, 0.1, False, "L"), R(8)), instance="instance"),
    Pgn(127508, "Battery status", (F("instance", "Battery instance", 8), F("voltage", "Voltage", 16, 0.01, True, "V"), F("current", "Current", 16, 0.1, True, "A"),
                                   F("temperature", "Temperature", 16, 0.01, False, "°C", "degc"), SID), instance="instance"),
    Pgn(128259, "Speed", (SID, F("speed_water", "Speed through water", 16, 0.01, False, "kn", "kn"), F("speed_ground", "Speed over ground", 16, 0.01, False, "kn", "kn"),
                          F("speed_water_type", "Speed water sensor type", 8), F("speed_direction", "Speed direction", 4), R(12))),
    Pgn(128267, "Water depth", (SID, F("depth", "Depth below transducer", 32, 0.01, False, "m"), F("offset", "Transducer offset", 16, 0.001, True, "m"),
                                F("range", "Range", 8, 10, False, "m"))),
    Pgn(129025, "Position, rapid update", (F("latitude", "Latitude", 32, 1e-7, True, "°"), F("longitude", "Longitude", 32, 1e-7, True, "°"))),
    Pgn(129026, "COG and SOG, rapid update", (SID, F("cog_reference", "COG reference", 2, conv="lookup", lookup=DIRECTION_REF), R(6),
                                              F("cog", "Course over ground", 16, 0.0001, False, "°", "deg"), F("sog", "Speed over ground", 16, 0.01, False, "kn", "kn"), R(16))),
    Pgn(129029, "GNSS position data", (SID, F("date", "Date", 16, conv="date"), F("time", "Time", 32, 0.0001, conv="time"),
                                       F("latitude", "Latitude", 64, 1e-16, True, "°"), F("longitude", "Longitude", 64, 1e-16, True, "°"),
                                       F("altitude", "Altitude", 64, 1e-6, True, "m"), F("gnss_type", "GNSS type", 4), F("method", "Method", 4, conv="lookup", lookup=GNSS_METHOD),
                                       F("integrity", "Integrity", 2), R(6), F("satellites", "Satellites used", 8), F("hdop", "HDOP", 16, 0.01, True),
                                       F("pdop", "PDOP", 16, 0.01, True), F("geoidal_separation", "Geoidal separation", 32, 0.01, True, "m"),
                                       F("reference_stations", "Reference stations", 8)), fast=True),
    Pgn(130306, "Wind data", (SID, F("wind_speed", "Wind speed", 16, 0.01, False, "kn", "kn"), F("wind_angle", "Wind angle", 16, 0.0001, False, "°", "deg"),
                              F("reference", "Reference", 3, conv="lookup", lookup=WIND_REF), R(5), R(16))),
    Pgn(130310, "Environmental parameters", (SID, F("water_temperature", "Water temperature", 16, 0.01, False, "°C", "degc"),
                                             F("air_temperature", "Outside air temperature", 16, 0.01, False, "°C", "degc"),
                                             F("pressure", "Atmospheric pressure", 16, 100, False, "kPa", "kpa"), R(8))),
    Pgn(130312, "Temperature", (SID, F("instance", "Instance", 8), F("source", "Source", 8, conv="lookup", lookup=TEMP_SOURCE),
                                F("temperature", "Actual temperature", 16, 0.01, False, "°C", "degc"), F("set_temperature", "Set temperature", 16, 0.01, False, "°C", "degc"), R(8)),
        instance="instance"),
    Pgn(130314, "Actual pressure", (SID, F("instance", "Instance", 8), F("source", "Source", 8), F("pressure", "Pressure", 32, 0.1, True, "kPa", "kpa"), R(8)),
        instance="instance"),
    Pgn(130316, "Temperature, extended range", (SID, F("instance", "Instance", 8), F("source", "Source", 8, conv="lookup", lookup=TEMP_SOURCE),
                                                F("temperature", "Temperature", 24, 0.001, False, "°C", "degc"), F("set_temperature", "Set temperature", 16, 0.1, False, "°C", "degc")),
        instance="instance"),
    Pgn(126996, "Product information", (F("nmea2000_version", "NMEA 2000 version", 16, 0.001), F("product_code", "Product code", 16),
                                        F("model_id", "Model ID", 256, conv="text"), F("software_version", "Software version", 256, conv="text"),
                                        F("model_version", "Model version", 256, conv="text"), F("serial_code", "Model serial code", 256, conv="text"),
                                        F("certification_level", "Certification level", 8), F("load_equivalency", "Load equivalency", 8)), fast=True),
    Pgn(60928, "ISO address claim", (F("unique_number", "Unique number", 21), F("manufacturer", "Manufacturer code", 11, conv="lookup", lookup=MANUFACTURERS),
                                     F("instance_lower", "Device instance lower", 3), F("instance_upper", "Device instance upper", 5),
                                     F("function", "Device function", 8), R(1), F("device_class", "Device class", 7, conv="lookup", lookup=DEVICE_CLASS),
                                     F("system_instance", "System instance", 4), F("industry_group", "Industry group", 3, conv="lookup", lookup=INDUSTRY),
                                     F("arbitrary_address", "Arbitrary address capable", 1))),
]}
ISO_REQUEST, ADDRESS_CLAIM, PRODUCT_INFO = 59904, 60928, 126996


def _convert(f: Field, raw: int):
    if f.conv == "lookup":
        return f.lookup.get(raw, raw) if f.lookup else raw
    v = raw * f.res
    if f.conv == "deg":
        return round(v * RAD, 4)
    if f.conv == "degc":
        return round(v - 273.15, 3)
    if f.conv == "kpa":
        return round(v / 1000, 3)
    if f.conv == "kn":
        return round(v * KN, 3)
    if f.conv == "h":
        return round(v / 3600, 3)
    if f.conv == "date":
        import datetime as dt
        return (dt.date(1970, 1, 1) + dt.timedelta(days=raw)).isoformat()
    if f.conv == "time":
        s = raw * f.res
        return f"{int(s // 3600):02d}:{int(s % 3600 // 60):02d}:{s % 60:06.3f}"
    if isinstance(v, float):
        digits = min(9, max(0, -int(math.floor(math.log10(f.res))))) if f.res < 1 else 0
        return round(v, digits + 1)
    return v


def decode(pgn: int, data: bytes) -> dict[str, object] | None:
    """Field key -> value (None when not available or out of range). None for an unknown PGN."""
    p = PGNS.get(pgn)
    if p is None:
        return None
    n = int.from_bytes(data, "little")
    total = len(data) * 8
    out, pos = {}, 0
    for f in p.fields:
        if pos + f.bits > total:
            if not f.hidden:
                out[f.key] = None
            pos += f.bits
            continue
        if f.conv == "text":
            raw_b = data[pos // 8:(pos + f.bits) // 8]
            out[f.key] = raw_b.split(b"\x00")[0].split(b"\xff")[0].decode("ascii", "replace").strip("@ ").strip() or None
            pos += f.bits
            continue
        raw = (n >> pos) & ((1 << f.bits) - 1)
        pos += f.bits
        if f.hidden:
            continue
        top = (1 << f.bits) - 1
        if f.signed:
            na = (1 << (f.bits - 1)) - 1
            if f.bits >= 8 and raw in (na, na - 1):
                out[f.key] = None
                continue
            if raw >= 1 << (f.bits - 1):
                raw -= 1 << f.bits
        elif f.conv == "lookup" or f.bits < 8:
            if f.bits >= 2 and raw == top and not (f.lookup and raw in f.lookup):
                out[f.key] = None
                continue
        elif raw >= top - 1:                                 # not available, out of range
            out[f.key] = None
            continue
        out[f.key] = _convert(f, raw)
    return out


def encode(pgn: int, values: dict) -> bytes:
    """Field key -> value in the field's own units (for the simulators): the inverse of decode, unset fields not
    available. Returns the message bytes."""
    p = PGNS[pgn]
    n, pos = 0, 0
    for f in p.fields:
        top = (1 << f.bits) - 1
        if f.conv == "text":
            b = str(values.get(f.key, "")).encode("ascii")[:f.bits // 8].ljust(f.bits // 8, b"\xff")
            n |= int.from_bytes(b, "little") << pos
            pos += f.bits
            continue
        v = values.get(f.key)
        if v is None:
            raw = ((1 << (f.bits - 1)) - 1) if f.signed else top
            if f.hidden:
                raw = top
        else:
            if f.conv == "lookup" and isinstance(v, str):
                v = next(k for k, t in f.lookup.items() if t == v)
            x = float(v)
            x = {"deg": x / RAD, "degc": x + 273.15, "kpa": x * 1000, "kn": x / KN, "h": x * 3600}.get(f.conv, x)
            raw = int(round(x / f.res)) if f.conv not in ("lookup",) else int(v)
            if f.signed and raw < 0:
                raw += 1 << f.bits
            raw &= top
        n |= raw << pos
        pos += f.bits
    return n.to_bytes((pos + 7) // 8, "little")


def fields_of(pgn: int) -> list[Field]:
    p = PGNS.get(pgn)
    return [f for f in p.fields if not f.hidden] if p else []
