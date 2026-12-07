"""Teltonika AVL protocol (FMB / FMC / FMM / FMT trackers, TCP) for the Teltonika connector: Opcare's own code.

Session: the tracker sends its IMEI (2-byte length + ASCII digits); the server answers 0x01 (accepted) or 0x00
(refused). Then AVL data packets: 4 zero bytes, data length (4), codec (0x08 or 0x8E), record count, records, record
count again, CRC-16/IBM (4 bytes) over codec..count; the server acknowledges with the number of records accepted
(4 bytes). Codec 12 (GPRS commands to the tracker) is never sent.

Records: time (ms since 1970), priority, GPS element (longitude, latitude ×1e7, altitude m, angle °, satellites,
speed km/h), and IO elements (1-, 2-, 4-, 8-byte values; Codec 8E also variable-length ones). IO_NAMES holds the IDs
common to FMB/FMC devices with their scaling and units.
"""
from __future__ import annotations

import dataclasses
import struct

CODEC8, CODEC8E, CODEC16 = 0x08, 0x8E, 0x10


def crc16(data: bytes) -> int:
    """CRC-16/IBM (ARC): polynomial 0xA001 reflected, initial value 0."""
    c = 0
    for b in data:
        c ^= b
        for _ in range(8):
            c = (c >> 1) ^ 0xA001 if c & 1 else c >> 1
    return c


# id: (name, factor, unit, signed)
IO_NAMES: dict[int, tuple[str, float, str, bool]] = {
    239: ("Ignition", 1, "", False), 240: ("Movement", 1, "", False), 80: ("Data mode", 1, "", False), 21: ("GSM signal", 1, "", False),
    200: ("Sleep mode", 1, "", False), 69: ("GNSS status", 1, "", False), 181: ("GNSS PDOP", 0.1, "", False), 182: ("GNSS HDOP", 0.1, "", False),
    66: ("External voltage", 0.001, "V", False), 24: ("Speed", 1, "km/h", False), 205: ("GSM cell ID", 1, "", False), 206: ("GSM area code", 1, "", False),
    67: ("Battery voltage", 0.001, "V", False), 68: ("Battery current", 0.001, "A", False), 241: ("Active GSM operator", 1, "", False),
    199: ("Trip odometer", 0.001, "km", False), 16: ("Total odometer", 0.001, "km", False), 1: ("Digital input 1", 1, "", False),
    2: ("Digital input 2", 1, "", False), 3: ("Digital input 3", 1, "", False), 9: ("Analog input 1", 0.001, "V", False),
    6: ("Analog input 2", 0.001, "V", False), 179: ("Digital output 1", 1, "", False), 180: ("Digital output 2", 1, "", False),
    12: ("Fuel used (GPS)", 0.001, "L", False), 13: ("Fuel rate (GPS)", 0.01, "L/100km", False), 17: ("Axis X", 1, "mG", True),
    18: ("Axis Y", 1, "mG", True), 19: ("Axis Z", 1, "mG", True), 113: ("Battery level", 1, "%", False), 72: ("Dallas temperature 1", 0.1, "°C", True),
    73: ("Dallas temperature 2", 0.1, "°C", True), 78: ("iButton", 1, "", False), 30: ("Number of DTC (OBD)", 1, "", False),
    31: ("Engine load (OBD)", 1, "%", False), 32: ("Coolant temperature (OBD)", 1, "°C", True), 36: ("Engine RPM (OBD)", 1, "rpm", False),
    37: ("Vehicle speed (OBD)", 1, "km/h", False), 48: ("Fuel level (OBD)", 1, "%", False), 81: ("Vehicle speed (CAN)", 1, "km/h", False),
    82: ("Accelerator pedal position (CAN)", 1, "%", False), 83: ("Fuel consumed (CAN)", 0.1, "L", False), 84: ("Fuel level (CAN)", 0.1, "L", False),
    85: ("Engine RPM (CAN)", 1, "rpm", False), 87: ("Total mileage (CAN)", 0.001, "km", False), 89: ("Fuel level (CAN)", 1, "%", False),
    102: ("Engine worktime", 1, "min", False), 103: ("Engine worktime counted", 1, "min", False), 105: ("Total mileage counted", 0.001, "km", False),
    107: ("Fuel consumed counted", 0.1, "L", False), 110: ("Fuel rate (CAN)", 0.1, "L/h", False), 115: ("Engine temperature (CAN)", 0.1, "°C", True),
    250: ("Trip", 1, "", False), 251: ("Idling", 1, "", False), 252: ("Unplug", 1, "", False), 253: ("Green driving type", 1, "", False),
    254: ("Green driving value", 1, "", False), 255: ("Overspeeding", 1, "km/h", False), 246: ("Towing", 1, "", False), 247: ("Crash detection", 1, "", False),
    248: ("Immobilizer", 1, "", False), 249: ("Jamming", 1, "", False), 236: ("Alarm (SOS)", 1, "", False), 175: ("Auto geofence", 1, "", False),
    11: ("ICCID", 1, "", False), 10: ("SD status", 1, "", False), 238: ("User ID", 1, "", False), 237: ("Network type", 1, "", False),
}
GPS_FIELDS = {"latitude": ("Latitude", "°"), "longitude": ("Longitude", "°"), "altitude": ("Altitude", "m"), "angle": ("Heading", "°"),
              "satellites": ("Satellites", ""), "speed": ("GPS speed", "km/h"), "priority": ("Record priority", "")}
# IO events reported as platform events: id -> (event type, severity, text)
EVENTS = {236: ("teltonika.alarm", "high", "alarm (SOS) button"), 247: ("teltonika.crash", "high", "crash detected"),
          249: ("teltonika.jamming", "medium", "GSM jamming detected"), 246: ("teltonika.towing", "medium", "towing detected"),
          252: ("teltonika.unplug", "medium", "tracker unplugged from vehicle power"), 255: ("teltonika.overspeeding", "medium", "overspeeding")}


@dataclasses.dataclass
class Record:
    time_ms: int
    priority: int
    longitude: float | None
    latitude: float | None
    altitude: int
    angle: int
    satellites: int
    speed: int
    event_io: int
    io: dict[int, int | bytes]
    sizes: dict[int, int] = dataclasses.field(default_factory=dict)       # IO id -> value size in bytes

    def gps(self) -> dict:
        return {"latitude": self.latitude, "longitude": self.longitude, "altitude": self.altitude, "angle": self.angle,
                "satellites": self.satellites, "speed": self.speed, "priority": self.priority}


class AvlError(ValueError):
    pass


def parse_imei(buf: bytes) -> tuple[str | None, int]:
    """-> (IMEI, bytes used) or (None, 0) when more bytes are needed."""
    if len(buf) < 2:
        return None, 0
    n = struct.unpack(">H", buf[:2])[0]
    if n < 8 or n > 20:
        raise AvlError(f"not an IMEI message (length {n})")
    if len(buf) < 2 + n:
        return None, 0
    imei = buf[2:2 + n].decode("ascii", "replace")
    if not imei.isdigit():
        raise AvlError("the IMEI is not made of digits")
    return imei, 2 + n


def packet_length(buf: bytes) -> int | None:
    """Total length of the AVL packet at the start of buf, or None when the header is incomplete."""
    if len(buf) < 8:
        return None
    if buf[:4] != b"\x00\x00\x00\x00":
        raise AvlError("an AVL packet starts with four zero bytes")
    n = struct.unpack(">I", buf[4:8])[0]
    if n > 65536:
        raise AvlError(f"AVL data length {n} is implausible")
    return 8 + n + 4


def parse_packet(pkt: bytes) -> tuple[int, list[Record]]:
    """A complete AVL packet -> (codec, records). Raises AvlError on a CRC or layout error."""
    n = struct.unpack(">I", pkt[4:8])[0]
    body = pkt[8:8 + n]
    crc = struct.unpack(">I", pkt[8 + n:12 + n])[0]
    if crc16(body) != crc:
        raise AvlError(f"CRC {crc16(body):04X} does not match {crc:04X}")
    codec, count = body[0], body[1]
    if codec not in (CODEC8, CODEC8E):
        raise AvlError(f"codec 0x{codec:02X} is not read (8 and 8E are)")
    if body[-1] != count:
        raise AvlError("the two record counts differ")
    ext = codec == CODEC8E
    pos, recs = 2, []
    try:
        for _ in range(count):
            ts, prio = struct.unpack(">QB", body[pos:pos + 9])
            lon, lat, alt, ang, sats, spd = struct.unpack(">iihHBH", body[pos + 9:pos + 24])
            pos += 24
            if ext:
                ev, total = struct.unpack(">HH", body[pos:pos + 4])
                pos += 4
            else:
                ev, total = body[pos], body[pos + 1]
                pos += 2
            io: dict[int, int | bytes] = {}
            sizes: dict[int, int] = {}
            for size in (1, 2, 4, 8):
                if ext:
                    k = struct.unpack(">H", body[pos:pos + 2])[0]
                    pos += 2
                else:
                    k = body[pos]
                    pos += 1
                for _ in range(k):
                    if ext:
                        iid = struct.unpack(">H", body[pos:pos + 2])[0]
                        pos += 2
                    else:
                        iid = body[pos]
                        pos += 1
                    io[iid] = int.from_bytes(body[pos:pos + size], "big")
                    sizes[iid] = size
                    pos += size
            if ext:
                k = struct.unpack(">H", body[pos:pos + 2])[0]
                pos += 2
                for _ in range(k):
                    iid, ln = struct.unpack(">HH", body[pos:pos + 4])
                    io[iid] = bytes(body[pos + 4:pos + 4 + ln])
                    pos += 4 + ln
            fix = lat != 0 or lon != 0
            recs.append(Record(ts, prio, lon / 1e7 if fix else None, lat / 1e7 if fix else None, alt, ang, sats, spd, ev, io, sizes))
    except (struct.error, IndexError):
        raise AvlError("the records do not fit the packet") from None
    if pos != len(body) - 1:
        raise AvlError("bytes left after the last record")
    return codec, recs


def io_value(iid: int, raw: int | bytes, size: int = 4, factor: float | None = None, signed: bool | None = None):
    """Scaled value of an IO element (variable-length ones stay hex text)."""
    if isinstance(raw, bytes):
        return raw.hex().upper()
    name, f, unit, s = IO_NAMES.get(iid, (None, 1, "", False))
    factor = f if factor is None else factor
    if (s if signed is None else signed) and raw >= 1 << (8 * size - 1):
        raw -= 1 << (8 * size)
    v = raw * factor
    return round(v, 6) if isinstance(v, float) else v


# ------------------------------------------------------------------------------------------------- encoder (simulators)
def encode_packet(records: list[Record], codec: int = CODEC8) -> bytes:
    """records' io maps an id to (value, size in bytes), or to bytes for Codec 8E variable-length elements."""
    ext = codec == CODEC8E
    body = bytearray([codec, len(records)])
    for r in records:
        body += struct.pack(">QB", r.time_ms, r.priority)
        body += struct.pack(">iihHBH", int(round((r.longitude or 0) * 1e7)), int(round((r.latitude or 0) * 1e7)), r.altitude, r.angle, r.satellites, r.speed)
        groups = {1: [], 2: [], 4: [], 8: []}
        var = []
        for iid, item in r.io.items():
            if isinstance(item, bytes):
                var.append((iid, item))
            else:
                groups[item[1]].append((iid, item[0]))
        total = sum(len(g) for g in groups.values()) + len(var)
        body += struct.pack(">HH", r.event_io, total) if ext else bytes([r.event_io, total])
        for size, items in groups.items():
            body += struct.pack(">H", len(items)) if ext else bytes([len(items)])
            for iid, v in items:
                body += (struct.pack(">H", iid) if ext else bytes([iid])) + (v & ((1 << 8 * size) - 1)).to_bytes(size, "big")
        if ext:
            body += struct.pack(">H", len(var))
            for iid, v in var:
                body += struct.pack(">HH", iid, len(v)) + v
    body.append(len(records))
    return b"\x00\x00\x00\x00" + struct.pack(">I", len(body)) + bytes(body) + struct.pack(">I", crc16(bytes(body)))


def encode_imei(imei: str) -> bytes:
    return struct.pack(">H", len(imei)) + imei.encode()
