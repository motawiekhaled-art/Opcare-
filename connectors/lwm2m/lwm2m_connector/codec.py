"""LwM2M payloads (OMA LwM2M 1.0 / 1.1 / 1.2 Technical Specification, Core, section 7.4): TLV, LwM2M JSON, SenML JSON /
CBOR and plain text, and the names and types of the common OMA and IPSO objects. Opcare code.
"""
from __future__ import annotations

import json
import struct

from opcare_connector_sdk import coap as C

# object -> (name, {resource: (name, type, multiple)}); types: string integer float boolean opaque time objlnk unsigned
OBJECTS: dict[int, tuple[str, dict[int, tuple[str, str, bool]]]] = {
    1: ("LwM2M Server", {0: ("Short Server ID", "integer", False), 1: ("Lifetime", "integer", False), 7: ("Binding", "string", False)}),
    3: ("Device", {0: ("Manufacturer", "string", False), 1: ("Model Number", "string", False), 2: ("Serial Number", "string", False),
                   3: ("Firmware Version", "string", False), 6: ("Available Power Sources", "integer", True), 7: ("Power Source Voltage", "integer", True),
                   8: ("Power Source Current", "integer", True), 9: ("Battery Level", "integer", False), 10: ("Memory Free", "integer", False),
                   11: ("Error Code", "integer", True), 13: ("Current Time", "time", False), 14: ("UTC Offset", "string", False),
                   15: ("Timezone", "string", False), 16: ("Supported Binding and Modes", "string", False), 17: ("Device Type", "string", False),
                   18: ("Hardware Version", "string", False), 19: ("Software Version", "string", False), 20: ("Battery Status", "integer", False),
                   21: ("Memory Total", "integer", False)}),
    4: ("Connectivity Monitoring", {0: ("Network Bearer", "integer", False), 1: ("Available Network Bearer", "integer", True),
                                    2: ("Radio Signal Strength", "integer", False), 3: ("Link Quality", "integer", False), 4: ("IP Addresses", "string", True),
                                    5: ("Router IP Addresses", "string", True), 6: ("Link Utilization", "integer", False), 7: ("APN", "string", True),
                                    8: ("Cell ID", "integer", False), 9: ("SMNC", "integer", False), 10: ("SMCC", "integer", False),
                                    11: ("SignalSNR", "integer", False), 12: ("LAC", "integer", False)}),
    5: ("Firmware Update", {3: ("State", "integer", False), 5: ("Update Result", "integer", False), 6: ("PkgName", "string", False),
                            7: ("PkgVersion", "string", False)}),
    6: ("Location", {0: ("Latitude", "float", False), 1: ("Longitude", "float", False), 2: ("Altitude", "float", False), 3: ("Radius", "float", False),
                     4: ("Velocity", "opaque", False), 5: ("Timestamp", "time", False), 6: ("Speed", "float", False)}),
    7: ("Connectivity Statistics", {0: ("SMS Tx Counter", "integer", False), 1: ("SMS Rx Counter", "integer", False), 2: ("Tx Data", "integer", False),
                                    3: ("Rx Data", "integer", False), 4: ("Max Message Size", "integer", False), 5: ("Average Message Size", "integer", False)}),
}
IPSO = {5500: ("Digital Input State", "boolean"), 5501: ("Digital Input Counter", "integer"), 5502: ("Digital Input Polarity", "boolean"),
        5550: ("Digital Output State", "boolean"), 5600: ("Analog Input Current Value", "float"), 5601: ("Min Measured Value", "float"),
        5602: ("Max Measured Value", "float"), 5603: ("Min Range Value", "float"), 5604: ("Max Range Value", "float"), 5700: ("Sensor Value", "float"),
        5701: ("Sensor Units", "string"), 5702: ("X Value", "float"), 5703: ("Y Value", "float"), 5704: ("Z Value", "float"),
        5750: ("Application Type", "string"), 5751: ("Sensor Type", "string"), 5800: ("Instantaneous active power", "float"),
        5801: ("Min Measured active power", "float"), 5802: ("Max Measured active power", "float"), 5805: ("Cumulative active power", "float"),
        5820: ("Current", "float"), 5821: ("Current Calibration", "float"), 5850: ("On/Off", "boolean"), 5851: ("Dimmer", "integer"),
        5852: ("On Time", "integer"), 5853: ("Multi-state Output", "string"), 5900: ("Set Point Value", "float"), 5906: ("Max Measured Value", "float"),
        5518: ("Timestamp", "time"), 6050: ("Fractional Timestamp", "float")}
IPSO_OBJECTS = {3200: "Digital Input", 3201: "Digital Output", 3202: "Analog Input", 3203: "Analog Output", 3300: "Generic Sensor",
                3301: "Illuminance", 3302: "Presence", 3303: "Temperature", 3304: "Humidity", 3305: "Power Measurement", 3306: "Actuation",
                3308: "Set Point", 3311: "Light Control", 3312: "Power Control", 3313: "Accelerometer", 3315: "Barometer", 3316: "Voltage",
                3317: "Current", 3318: "Frequency", 3319: "Depth", 3320: "Percentage", 3321: "Altitude", 3322: "Load", 3323: "Pressure",
                3324: "Loudness", 3325: "Concentration", 3326: "Acidity", 3327: "Conductivity", 3328: "Power", 3329: "Power Factor",
                3330: "Distance", 3331: "Energy", 3336: "Location", 3341: "Addressable Text Display", 3342: "On/Off switch", 3347: "Push button",
                3348: "Multi-state Selector", 3442: "LwM2M v1.0 Test Object"}


def object_name(obj: int) -> str:
    return OBJECTS[obj][0] if obj in OBJECTS else IPSO_OBJECTS.get(obj, f"Object {obj}")


def resource_info(obj: int, res: int) -> tuple[str, str | None]:
    if obj in OBJECTS and res in OBJECTS[obj][1]:
        n, t, _m = OBJECTS[obj][1][res]
        return n, t
    if res in IPSO:
        return IPSO[res]
    return f"Resource {res}", None


def data_type_of(rtype: str | None) -> str:
    return {"float": "float", "integer": "int", "unsigned": "int", "time": "int", "boolean": "bool"}.get(rtype or "", "string")


# ---------------------------------------------------------------- TLV
def parse_tlv(b: bytes) -> list[tuple[int, int, object]]:
    """TLV -> [(kind, id, value or nested list)]; kind 0 object instance, 1 resource instance, 2 multiple resource, 3 resource."""
    out, i = [], 0
    while i < len(b):
        t = b[i]
        i += 1
        kind = t >> 6
        ident = struct.unpack_from(">H", b, i)[0] if t & 0x20 else b[i]
        i += 2 if t & 0x20 else 1
        lt = (t >> 3) & 3
        if lt == 0:
            ln = t & 7
        else:
            ln = int.from_bytes(b[i:i + lt], "big")
            i += lt
        val = b[i:i + ln]
        if len(val) < ln:
            raise ValueError("truncated TLV")
        i += ln
        out.append((kind, ident, parse_tlv(val) if kind in (0, 2) else val))
    return out


def tlv_value(raw: bytes, rtype: str | None):
    """A resource value from TLV bytes: by its type when known, else the most likely reading."""
    if rtype == "string":
        return raw.decode("utf-8", "replace")
    if rtype == "boolean":
        return bool(raw[0]) if raw else False
    if rtype == "float":
        return struct.unpack(">f" if len(raw) == 4 else ">d", raw)[0]
    if rtype in ("integer", "time", "unsigned"):
        return int.from_bytes(raw, "big", signed=rtype != "unsigned")
    if rtype == "opaque":
        return raw.hex()
    if rtype == "objlnk":
        return "{}:{}".format(*struct.unpack(">HH", raw))
    if len(raw) in (1, 2, 4, 8):
        return int.from_bytes(raw, "big", signed=True)
    try:
        text = raw.decode("utf-8")
        if text.isprintable():
            return text
    except UnicodeDecodeError:
        pass
    return raw.hex()


def tlv_records(b: bytes, path: list[int]) -> dict[str, object]:
    """TLV payload of a read on `path` ([obj], [obj, inst], [obj, inst, res]) -> {"/3/0/0": value, …}."""
    out: dict[str, object] = {}
    obj = path[0]

    def walk(entries, prefix):
        for kind, ident, val in entries:
            if kind == 0:
                walk(val, prefix + [ident])
            elif kind == 3:
                p = prefix + [ident]
                out["/" + "/".join(map(str, p))] = tlv_value(val, resource_info(obj, p[-1])[1])
            elif kind == 2:
                for _k, ri, rv in val:
                    p = prefix + [ident, ri]
                    out["/" + "/".join(map(str, p))] = tlv_value(rv, resource_info(obj, ident)[1])
            elif kind == 1:
                p = prefix + [ident]
                out["/" + "/".join(map(str, p))] = tlv_value(val, resource_info(obj, prefix[-1] if len(prefix) == 3 else path[-1])[1])
    walk(parse_tlv(b), list(path[:2]) if len(path) >= 2 else [obj])
    return out


# ---------------------------------------------------------------- LwM2M JSON (11543) and SenML
def lwm2m_json_records(payload: bytes) -> dict[str, object]:
    doc = json.loads(payload)
    base = doc.get("bn", "")
    out = {}
    for e in doc.get("e", []):
        name = base + str(e.get("n", ""))
        for k in ("v", "sv", "bv", "ov"):
            if k in e:
                out["/" + name.strip("/")] = e[k]
                break
    return out


def senml_records(payload: bytes, fmt: int) -> dict[str, object]:
    return {"/" + r["name"].strip("/"): r["value"] for r in C.senml_loads(payload, fmt)}


def records(payload: bytes, fmt: int | None, path: list[int]) -> dict[str, object]:
    """Any LwM2M read payload -> {"/obj/inst/res[/ri]": value}."""
    p = "/" + "/".join(map(str, path))
    if fmt == C.CF_LWM2M_TLV:
        return tlv_records(payload, path)
    if fmt == C.CF_LWM2M_JSON:
        return lwm2m_json_records(payload)
    if fmt in (C.CF_SENML_JSON, C.CF_SENML_CBOR):
        return senml_records(payload, fmt)
    if fmt in (C.CF_TEXT, None):
        text = payload.decode("utf-8", "replace")
        rtype = resource_info(path[0], path[2])[1] if len(path) >= 3 else None
        if rtype == "boolean":
            return {p: text.strip() in ("1", "true")}
        if rtype == "string":
            return {p: text}
        return {p: C.number_or_text(text.strip())}
    if fmt == C.CF_OCTETS:
        return {p: payload.hex()}
    raise ValueError(f"content format {fmt} is not supported")
