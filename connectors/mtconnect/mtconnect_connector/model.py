"""MTConnect (ANSI/MTC1.4-2018 and later, versions 1.1–2.x), Opcare's own parsing on the standard library:

- MTConnectDevices (probe): devices, their components and data items (id, name, category SAMPLE / EVENT / CONDITION,
  type, subType, units, representation VALUE / TIME_SERIES / DATA_SET / TABLE).
- MTConnectStreams (current, sample): the header (instanceId, sequences) and every observation — values, time series,
  data sets and tables, conditions (Normal / Warning / Fault / Unavailable with native codes), UNAVAILABLE.
- MTConnectError: error codes (OUT_OF_RANGE, NO_DEVICE, INVALID_REQUEST …).
- SHDR, the adapter protocol (pipe-delimited lines on TCP 7878): values, conditions, messages, time series, data sets
  and tables, `* PONG` heartbeats.

Element names are matched by local name, so every schema version and namespace is read the same way.
"""
from __future__ import annotations

import re
import xml.etree.ElementTree as ET
from dataclasses import dataclass, field

from opcare_connector_sdk import ConnectorError

LEVELS = {"NORMAL": 0, "UNAVAILABLE": 1, "WARNING": 2, "FAULT": 3}
CONDITION_TAGS = {"Normal": "NORMAL", "Warning": "WARNING", "Fault": "FAULT", "Unavailable": "UNAVAILABLE"}


def local(tag: str) -> str:
    return tag.rsplit("}", 1)[-1]


@dataclass
class DataItem:
    id: str
    name: str
    category: str
    type: str
    sub_type: str
    units: str
    representation: str
    device: str
    device_uuid: str
    component: str                       # e.g. "Controller/Path[path1]"


@dataclass
class Probe:
    instance_id: str
    version: str
    devices: list[dict]
    items: dict[str, DataItem]

    def find(self, ref: str, device: str | None = None) -> DataItem | None:
        """A data item by id, or by name (within a device when given)."""
        it = self.items.get(ref)
        if it and (not device or device in (it.device, it.device_uuid)):
            return it
        for x in self.items.values():
            if x.name == ref and (not device or device in (x.device, x.device_uuid)):
                return x
        return None


@dataclass
class Observation:
    item_id: str
    device: str
    tag: str                             # element name, e.g. Position, Execution, Warning
    timestamp: str
    sequence: int
    value: object                        # str, list (time series), dict (data set / table); None = UNAVAILABLE
    level: str | None = None             # conditions
    native_code: str = ""
    qualifier: str = ""
    count: int | None = None             # data set / table count


@dataclass
class Streams:
    instance_id: str
    first: int
    last: int
    next: int
    observations: list[Observation] = field(default_factory=list)


def _root(xml: bytes | str) -> ET.Element:
    raw = xml.encode() if isinstance(xml, str) else xml
    if b"<!DOCTYPE" in raw[:4096].upper() or b"<!ENTITY" in raw.upper():      # no entity expansion tricks
        raise ConnectorError("PROTOCOL_ERROR", "XML with a DOCTYPE or ENTITY is not accepted")
    try:
        root = ET.fromstring(xml)
    except ET.ParseError as exc:
        raise ConnectorError("PROTOCOL_ERROR", f"not MTConnect XML: {exc}") from None
    if local(root.tag) == "MTConnectError":
        errs = [(e.get("errorCode", "?"), (e.text or "").strip()) for e in root.iter() if local(e.tag) == "Error"]
        code = errs[0][0] if errs else "?"
        err = ConnectorError("POINT_NOT_FOUND" if code in ("NO_DEVICE",) else "PROTOCOL_ERROR",
                             "MTConnect " + "; ".join(f"{c}: {t}" for c, t in errs))
        err.mtc_code = code
        raise err
    return root


def _header(root: ET.Element) -> ET.Element:
    h = next((e for e in root if local(e.tag) == "Header"), None)
    if h is None:
        raise ConnectorError("PROTOCOL_ERROR", "an MTConnect document without a Header")
    return h


def parse_probe(xml: bytes | str) -> Probe:
    root = _root(xml)
    if local(root.tag) != "MTConnectDevices":
        raise ConnectorError("PROTOCOL_ERROR", f"expected MTConnectDevices, got {local(root.tag)}")
    h = _header(root)
    ns = root.tag[1:].split("}")[0] if root.tag.startswith("{") else ""
    version = h.get("schemaVersion") or (ns.rsplit(":", 1)[-1] if ns else "")
    devices, items = [], {}
    devs = next((e for e in root if local(e.tag) == "Devices"), None)
    for dev in (list(devs) if devs is not None else []):
        if local(dev.tag) not in ("Device", "Agent"):
            continue
        name, uuid = dev.get("name", dev.get("id", "")), dev.get("uuid", "")
        count = 0

        def walk(el: ET.Element, path: str):
            nonlocal count
            for child in el:
                t = local(child.tag)
                if t == "DataItems":
                    for di in child:
                        if local(di.tag) != "DataItem":
                            continue
                        items[di.get("id", "")] = DataItem(
                            id=di.get("id", ""), name=di.get("name", ""), category=di.get("category", "EVENT"), type=di.get("type", ""),
                            sub_type=di.get("subType", ""), units=di.get("units", ""), representation=di.get("representation", "VALUE"),
                            device=name, device_uuid=uuid, component=path)
                        count += 1
                elif t == "Components":
                    for comp in child:
                        label = local(comp.tag) + (f"[{comp.get('name')}]" if comp.get("name") else "")
                        walk(comp, f"{path}/{label}" if path else label)
        walk(dev, "")
        devices.append({"name": name, "uuid": uuid, "id": dev.get("id", ""), "kind": local(dev.tag), "data_items": count,
                        "description": " ".join(x.strip() for e in dev if local(e.tag) == "Description" for x in [e.text or "", *(f"{k}={v}" for k, v in e.attrib.items())] if x.strip())})
    return Probe(h.get("instanceId", ""), version, devices, items)


def _value(el: ET.Element, tag: str):
    text = (el.text or "").strip()
    if tag.endswith("DataSet") or tag.endswith("Table"):
        entries = {}
        for e in el:
            if local(e.tag) != "Entry":
                continue
            if e.get("removed") == "true":
                continue
            cells = [c for c in e if local(c.tag) == "Cell"]
            entries[e.get("key", "")] = {c.get("key", ""): (c.text or "").strip() for c in cells} if cells else (e.text or "").strip()
        if not entries and text == "UNAVAILABLE":
            return None
        return entries
    if text == "UNAVAILABLE":
        return None
    if tag.endswith("TimeSeries"):
        return text.split()
    return text


def parse_streams(xml: bytes | str) -> Streams:
    root = _root(xml)
    if local(root.tag) != "MTConnectStreams":
        raise ConnectorError("PROTOCOL_ERROR", f"expected MTConnectStreams, got {local(root.tag)}")
    h = _header(root)
    s = Streams(h.get("instanceId", ""), int(h.get("firstSequence", 0)), int(h.get("lastSequence", 0)), int(h.get("nextSequence", 0)))
    streams = next((e for e in root if local(e.tag) == "Streams"), None)
    for ds in (list(streams) if streams is not None else []):
        dev = ds.get("name", "")
        for cs in ds:
            for group in cs:
                g = local(group.tag)
                if g not in ("Samples", "Events", "Condition"):
                    continue
                for el in group:
                    tag = local(el.tag)
                    obs = Observation(item_id=el.get("dataItemId", ""), device=dev, tag=tag, timestamp=el.get("timestamp", ""),
                                      sequence=int(el.get("sequence", 0) or 0), value=None)
                    if g == "Condition":
                        obs.level = CONDITION_TAGS.get(tag, tag.upper())
                        obs.native_code = el.get("nativeCode", "")
                        obs.qualifier = el.get("qualifier", "")
                        obs.value = (el.text or "").strip()
                    else:
                        obs.value = _value(el, tag)
                        if el.get("count"):
                            obs.count = int(el.get("count"))
                    s.observations.append(obs)
    s.observations.sort(key=lambda o: o.sequence)
    return s


class Conditions:
    """Active conditions of one condition data item, by native code (MTConnect allows several at once)."""

    def __init__(self):
        self.active: dict[str, tuple[str, str]] = {}          # native code -> (level, message)

    def update(self, level: str, native_code: str, message: str) -> None:
        if level in ("NORMAL", "UNAVAILABLE"):
            if native_code:
                self.active.pop(native_code, None)
            else:
                self.active.clear()
                if level == "UNAVAILABLE":
                    self.active[""] = ("UNAVAILABLE", "")
            return
        if self.active.get("", ("",))[0] == "UNAVAILABLE":
            del self.active[""]
        self.active[native_code] = (level, message)

    def level(self) -> str:
        if not self.active:
            return "NORMAL"
        return max((lv for lv, _ in self.active.values()), key=lambda x: LEVELS.get(x, 0))

    def worst(self) -> tuple[str, str, str]:
        if not self.active:
            return "NORMAL", "", ""
        code, (lv, msg) = max(self.active.items(), key=lambda kv: LEVELS.get(kv[1][0], 0))
        return lv, code, msg


# ------------------------------------------------------------------ SHDR (adapter protocol)
SHDR_KINDS = ("value", "condition", "message", "time_series", "data_set", "table")


def _shdr_dataset(text: str) -> dict:
    out = {}
    for m in re.finditer(r"([^\s=]+)=(\{[^}]*\}|\"[^\"]*\"|'[^']*'|\S*)", text):
        v = m.group(2)
        if v.startswith("{"):
            v = _shdr_dataset(v[1:-1])
        elif v[:1] in "\"'":
            v = v[1:-1]
        out[m.group(1)] = v
    return out


def parse_shdr(line: str, kinds: dict[str, str]) -> tuple[str, list[tuple[str, object, dict]]]:
    """One SHDR line -> (timestamp or "", [(key, value, extra)]). `kinds` says which keys are conditions, messages,
    time series, data sets or tables (from the configuration); others are guessed: a value followed by four more
    fields whose first is a condition level is a condition."""
    parts = line.rstrip("\r\n").split("|")
    if len(parts) < 3:
        return "", []
    ts, rest = parts[0], parts[1:]
    out, i = [], 0
    while i < len(rest) - 1:
        key = rest[i]
        kind = kinds.get(key)
        if kind is None and rest[i + 1].upper() in LEVELS and len(rest) - i >= 6:
            kind = "condition"
        if kind == "condition":
            lv, code, sev, qual = (rest[i + 1:i + 5] + ["", "", "", ""])[:4]
            msg = "|".join(rest[i + 5:])
            out.append((key, msg, {"level": lv.upper(), "native_code": code, "native_severity": sev, "qualifier": qual}))
            break
        if kind == "message":
            code = rest[i + 1]
            out.append((key, "|".join(rest[i + 2:]), {"native_code": code}))
            break
        if kind == "time_series":
            vals = (rest[i + 3] if len(rest) > i + 3 else "").split()
            out.append((key, vals if vals else None, {"count": rest[i + 1], "rate": rest[i + 2] if len(rest) > i + 2 else ""}))
            break
        if kind in ("data_set", "table"):
            v = rest[i + 1]
            out.append((key, None if v == "UNAVAILABLE" else _shdr_dataset(v), {}))
            i += 2
            continue
        v = rest[i + 1]
        out.append((key, None if v == "UNAVAILABLE" else v, {}))
        i += 2
    return ts, out
