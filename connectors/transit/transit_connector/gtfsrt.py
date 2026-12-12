"""GTFS Realtime (gtfs-realtime.proto, version 2.0) on Opcare's own protocol buffers wire code: FeedMessage ->
plain dicts with the proto field names, enums as their names. Unknown fields are skipped, so feeds with newer
fields or agency extensions still read. An encoder for the same schema serves the simulator and the tests.

Field numbers and enum values follow the GTFS Realtime reference (gtfs.org/realtime/reference).
"""
from __future__ import annotations

import struct

from opcare_connector_sdk import ConnectorError

# message -> {field number: (name, kind, repeated)}; kind: a message name, "enum:<Name>", or a scalar type
SCHEMA = {
    "FeedMessage": {1: ("header", "FeedHeader", False), 2: ("entity", "FeedEntity", True)},
    "FeedHeader": {1: ("gtfs_realtime_version", "string", False), 2: ("incrementality", "enum:Incrementality", False),
                   3: ("timestamp", "uint64", False), 4: ("feed_version", "string", False)},
    "FeedEntity": {1: ("id", "string", False), 2: ("is_deleted", "bool", False), 3: ("trip_update", "TripUpdate", False),
                   4: ("vehicle", "VehiclePosition", False), 5: ("alert", "Alert", False)},
    "TripUpdate": {1: ("trip", "TripDescriptor", False), 2: ("stop_time_update", "StopTimeUpdate", True),
                   3: ("vehicle", "VehicleDescriptor", False), 4: ("timestamp", "uint64", False), 5: ("delay", "int32", False)},
    "StopTimeUpdate": {1: ("stop_sequence", "uint32", False), 2: ("arrival", "StopTimeEvent", False), 3: ("departure", "StopTimeEvent", False),
                       4: ("stop_id", "string", False), 5: ("schedule_relationship", "enum:StopScheduleRelationship", False)},
    "StopTimeEvent": {1: ("delay", "int32", False), 2: ("time", "int64", False), 3: ("uncertainty", "int32", False)},
    "VehiclePosition": {1: ("trip", "TripDescriptor", False), 2: ("position", "Position", False), 3: ("current_stop_sequence", "uint32", False),
                        4: ("current_status", "enum:VehicleStopStatus", False), 5: ("timestamp", "uint64", False),
                        6: ("congestion_level", "enum:CongestionLevel", False), 7: ("stop_id", "string", False),
                        8: ("vehicle", "VehicleDescriptor", False), 9: ("occupancy_status", "enum:OccupancyStatus", False),
                        10: ("occupancy_percentage", "uint32", False)},
    "Position": {1: ("latitude", "float", False), 2: ("longitude", "float", False), 3: ("bearing", "float", False),
                 4: ("odometer", "double", False), 5: ("speed", "float", False)},
    "TripDescriptor": {1: ("trip_id", "string", False), 2: ("start_time", "string", False), 3: ("start_date", "string", False),
                       4: ("schedule_relationship", "enum:TripScheduleRelationship", False), 5: ("route_id", "string", False),
                       6: ("direction_id", "uint32", False)},
    "VehicleDescriptor": {1: ("id", "string", False), 2: ("label", "string", False), 3: ("license_plate", "string", False)},
    "Alert": {1: ("active_period", "TimeRange", True), 5: ("informed_entity", "EntitySelector", True), 6: ("cause", "enum:Cause", False),
              7: ("effect", "enum:Effect", False), 8: ("url", "TranslatedString", False), 10: ("header_text", "TranslatedString", False),
              11: ("description_text", "TranslatedString", False), 14: ("severity_level", "enum:SeverityLevel", False)},
    "TimeRange": {1: ("start", "uint64", False), 2: ("end", "uint64", False)},
    "EntitySelector": {1: ("agency_id", "string", False), 2: ("route_id", "string", False), 3: ("route_type", "int32", False),
                       4: ("trip", "TripDescriptor", False), 5: ("stop_id", "string", False), 6: ("direction_id", "uint32", False)},
    "TranslatedString": {1: ("translation", "Translation", True)},
    "Translation": {1: ("text", "string", False), 2: ("language", "string", False)},
}
ENUMS = {
    "Incrementality": {0: "FULL_DATASET", 1: "DIFFERENTIAL"},
    "StopScheduleRelationship": {0: "SCHEDULED", 1: "SKIPPED", 2: "NO_DATA", 3: "UNSCHEDULED"},
    "TripScheduleRelationship": {0: "SCHEDULED", 1: "ADDED", 2: "UNSCHEDULED", 3: "CANCELED", 5: "REPLACEMENT", 6: "DUPLICATED", 7: "DELETED"},
    "VehicleStopStatus": {0: "INCOMING_AT", 1: "STOPPED_AT", 2: "IN_TRANSIT_TO"},
    "CongestionLevel": {0: "UNKNOWN_CONGESTION_LEVEL", 1: "RUNNING_SMOOTHLY", 2: "STOP_AND_GO", 3: "CONGESTION", 4: "SEVERE_CONGESTION"},
    "OccupancyStatus": {0: "EMPTY", 1: "MANY_SEATS_AVAILABLE", 2: "FEW_SEATS_AVAILABLE", 3: "STANDING_ROOM_ONLY",
                        4: "CRUSHED_STANDING_ROOM_ONLY", 5: "FULL", 6: "NOT_ACCEPTING_PASSENGERS", 7: "NO_DATA_AVAILABLE", 8: "NOT_BOARDABLE"},
    "Cause": {1: "UNKNOWN_CAUSE", 2: "OTHER_CAUSE", 3: "TECHNICAL_PROBLEM", 4: "STRIKE", 5: "DEMONSTRATION", 6: "ACCIDENT", 7: "HOLIDAY",
              8: "WEATHER", 9: "MAINTENANCE", 10: "CONSTRUCTION", 11: "POLICE_ACTIVITY", 12: "MEDICAL_EMERGENCY"},
    "Effect": {1: "NO_SERVICE", 2: "REDUCED_SERVICE", 3: "SIGNIFICANT_DELAYS", 4: "DETOUR", 5: "ADDITIONAL_SERVICE", 6: "MODIFIED_SERVICE",
               7: "OTHER_EFFECT", 8: "UNKNOWN_EFFECT", 9: "STOP_MOVED", 10: "NO_EFFECT", 11: "ACCESSIBILITY_ISSUE"},
    "SeverityLevel": {1: "UNKNOWN_SEVERITY", 2: "INFO", 3: "WARNING", 4: "SEVERE"},
}
MAX_DEPTH = 16


def _varint(b: bytes, i: int) -> tuple[int, int]:
    v = shift = 0
    while True:
        if i >= len(b):
            raise ConnectorError("PROTOCOL_ERROR", "GTFS-RT: truncated varint")
        c = b[i]
        i += 1
        v |= (c & 0x7F) << shift
        if c < 0x80:
            return v, i
        shift += 7
        if shift > 63:
            raise ConnectorError("PROTOCOL_ERROR", "GTFS-RT: varint too long")


def _signed(v: int, bits: int) -> int:
    return v - (1 << 64) if v >= 1 << 63 else v if bits == 64 else (v - (1 << 64) if v >= 1 << 63 else v)


def _f32(raw: bytes) -> float:
    x = struct.unpack("<f", raw)[0]
    for digits in range(6, 10):
        v = float(f"{x:.{digits}g}")
        if struct.pack("<f", v) == raw:
            return v
    return x


def decode(data: bytes, msg: str = "FeedMessage", depth: int = 0) -> dict:
    if depth > MAX_DEPTH:
        raise ConnectorError("PROTOCOL_ERROR", "GTFS-RT: messages nested too deep")
    fields, out, i = SCHEMA[msg], {}, 0
    while i < len(data):
        key, i = _varint(data, i)
        num, wt = key >> 3, key & 7
        if wt == 0:
            raw, i = _varint(data, i)
        elif wt == 1:
            raw, i = data[i:i + 8], i + 8
        elif wt == 5:
            raw, i = data[i:i + 4], i + 4
        elif wt == 2:
            n, i = _varint(data, i)
            raw, i = data[i:i + n], i + n
        else:
            raise ConnectorError("PROTOCOL_ERROR", f"GTFS-RT: unsupported wire type {wt}")
        if i > len(data):
            raise ConnectorError("PROTOCOL_ERROR", "GTFS-RT: truncated message")
        f = fields.get(num)
        if f is None:
            continue                                        # an extension or a newer field
        name, kind, rep = f
        if kind in SCHEMA:
            val = decode(raw, kind, depth + 1)
        elif kind.startswith("enum:"):
            val = ENUMS[kind[5:]].get(raw, raw)
        elif kind == "string":
            val = raw.decode("utf-8", "replace")
        elif kind == "bool":
            val = bool(raw)
        elif kind == "float":
            val = _f32(raw)                                          # float32: the shortest decimal that is the same float32
        elif kind == "double":
            val = struct.unpack("<d", raw)[0]
        elif kind in ("int32", "int64"):
            val = _signed(raw, 64)
        else:
            val = raw
        if rep:
            out.setdefault(name, []).append(val)
        else:
            out[name] = val
    return out


# ------------------------------------------------------------------ encoder (simulator and tests)
def _uv(v: int) -> bytes:
    if v < 0:
        v += 1 << 64
    out = bytearray()
    while True:
        b = v & 0x7F
        v >>= 7
        out.append(b | (0x80 if v else 0))
        if not v:
            return bytes(out)


def encode(obj: dict, msg: str = "FeedMessage") -> bytes:
    by_name = {f[0]: (num, f[1], f[2]) for num, f in SCHEMA[msg].items()}
    out = bytearray()
    for name, val in obj.items():
        if val is None:
            continue
        num, kind, rep = by_name[name]
        for v in (val if rep else [val]):
            if kind in SCHEMA:
                b = encode(v, kind)
                out += _uv(num << 3 | 2) + _uv(len(b)) + b
            elif kind.startswith("enum:"):
                code = v if isinstance(v, int) else {n: c for c, n in ENUMS[kind[5:]].items()}[v]
                out += _uv(num << 3) + _uv(code)
            elif kind == "string":
                b = v.encode()
                out += _uv(num << 3 | 2) + _uv(len(b)) + b
            elif kind == "float":
                out += _uv(num << 3 | 5) + struct.pack("<f", v)
            elif kind == "double":
                out += _uv(num << 3 | 1) + struct.pack("<d", v)
            else:
                out += _uv(num << 3) + _uv(int(v))
    return bytes(out)


def text(ts: dict | None, lang: str | None = None) -> str | None:
    """TranslatedString -> the text in `lang`, else the first."""
    tr = (ts or {}).get("translation") or []
    if not tr:
        return None
    pick = next((t for t in tr if lang and str(t.get("language", "")).lower().startswith(lang)), tr[0])
    return pick.get("text")
