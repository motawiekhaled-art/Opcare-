"""IODD (IO Device Description, IODD 1.0.1 and 1.1 XML), Opcare's own reader on the standard library: device identity,
texts (primary language), datatypes (with DatatypeRef to the device's DatatypeCollection or the standard definitions'
names), variables (index, access rights, datatype), process data in (one layout, or several selected by a condition
variable), record items with bit offsets and single values, and the user interface's scaling and units
(ProcessDataRecordItemInfo: gradient, offset, unitCode).

`decode(pd: bytes, layout)` turns the process data bytes a master reports into named values following IO-Link's
bit numbering (bit offset 0 = least significant bit of the last octet).
"""
from __future__ import annotations

import struct
import xml.etree.ElementTree as ET
from dataclasses import dataclass, field

XSI_TYPE = "{http://www.w3.org/2001/XMLSchema-instance}type"
# IO-Link standard unit codes (IODD-StandardUnitDefinitions; the PROFIBUS / FOUNDATION fieldbus unit numbers)
UNITS = {1000: "K", 1001: "°C", 1002: "°F", 1010: "m", 1012: "cm", 1013: "mm", 1054: "s", 1056: "ms", 1058: "min", 1059: "h",
         1061: "m/s", 1077: "Hz", 1083: "1/min", 1085: "rpm", 1130: "Pa", 1133: "kPa", 1137: "bar", 1138: "mbar", 1141: "psi",
         1209: "A", 1211: "mA", 1240: "V", 1243: "mV", 1342: "%", 1347: "m³/s", 1349: "m³/h", 1351: "L/s", 1352: "L/min", 1353: "L/h"}


class IoddError(ValueError):
    pass


def _l(tag: str) -> str:
    return tag.rsplit("}", 1)[-1]


@dataclass
class Datatype:
    kind: str                                      # UIntegerT, IntegerT, Float32T, BooleanT, StringT, OctetStringT, RecordT, ArrayT, TimeT …
    bit_length: int = 0
    fixed_length: int = 0                          # octets, strings
    single_values: dict = field(default_factory=dict)
    items: list = field(default_factory=list)      # RecordT: [RecordItem]


@dataclass
class RecordItem:
    subindex: int
    bit_offset: int
    name: str
    datatype: Datatype
    gradient: float | None = None
    offset: float | None = None
    unit: str | None = None


@dataclass
class Layout:
    id: str
    name: str
    bit_length: int
    datatype: Datatype
    condition: tuple[str, int] | None = None       # (variable id, value)
    gradient: float | None = None                  # scaling of a layout that is a single value
    offset: float | None = None
    unit: str | None = None


@dataclass
class Variable:
    id: str
    index: int
    name: str
    access: str
    datatype: Datatype | None


@dataclass
class Iodd:
    vendor_id: int
    device_id: int
    vendor_name: str
    product_name: str
    layouts: list[Layout]
    variables: dict[str, Variable]

    def layout(self, condition_value: int | None = None) -> Layout | None:
        if not self.layouts:
            return None
        if condition_value is not None:
            for x in self.layouts:
                if x.condition and x.condition[1] == condition_value:
                    return x
        return self.layouts[0]

    def items(self, layout: Layout | None = None) -> list[RecordItem]:
        lay = layout or self.layout()
        if lay is None:
            return []
        if lay.datatype.kind == "RecordT":
            return lay.datatype.items
        return [RecordItem(0, 0, lay.name or "value", lay.datatype, lay.gradient, lay.offset, lay.unit)]

    def item(self, ref: str | int, layout: Layout | None = None) -> RecordItem | None:
        for it in self.items(layout):
            if str(ref) in (it.name, str(it.subindex)) or str(ref).lower() == it.name.lower():
                return it
        return None


def parse(xml: bytes | str) -> Iodd:
    raw = xml.encode() if isinstance(xml, str) else xml
    if b"<!DOCTYPE" in raw[:4096].upper() or b"<!ENTITY" in raw.upper():      # IODDs have no DTD: refuse entity tricks
        raise IoddError("an IODD with a DOCTYPE or ENTITY is not accepted")
    try:
        root = ET.fromstring(xml)
    except ET.ParseError as exc:
        raise IoddError(f"not an IODD (XML): {exc}") from None
    if _l(root.tag) != "IODevice":
        raise IoddError(f"not an IODD: the root is {_l(root.tag)}")
    texts = {}
    for coll in root.iter():
        if _l(coll.tag) == "ExternalTextCollection":
            prim = next((e for e in coll if _l(e.tag) == "PrimaryLanguage"), None)
            for t in (list(prim) if prim is not None else []):
                if _l(t.tag) == "Text":
                    texts[t.get("id")] = t.get("value", "")
    text = lambda el: texts.get(el.get("textId"), el.get("textId", "")) if el is not None else ""  # noqa: E731
    child = lambda el, name: next((e for e in el if _l(e.tag) == name), None)  # noqa: E731

    ident = next((e for e in root.iter() if _l(e.tag) == "DeviceIdentity"), None)
    if ident is None:
        raise IoddError("the IODD has no DeviceIdentity")
    collection = {}
    for e in root.iter():
        if _l(e.tag) == "DatatypeCollection":
            for d in e:
                if _l(d.tag) == "Datatype":
                    collection[d.get("id")] = d

    def dtype(el) -> Datatype | None:
        if el is None:
            return None
        if _l(el.tag) == "DatatypeRef":
            ref = el.get("datatypeId")
            if ref in collection:
                return dtype(collection[ref])
            return Datatype(ref or "?")                     # a standard datatype name the device does not repeat
        kind = (el.get(XSI_TYPE) or "").split(":")[-1] or _l(el.tag)
        d = Datatype(kind, int(el.get("bitLength", 0) or 0), int(el.get("fixedLength", 0) or 0))
        if kind == "BooleanT":
            d.bit_length = 1
        elif kind == "Float32T":
            d.bit_length = 32
        elif kind in ("StringT", "OctetStringT"):
            d.bit_length = d.fixed_length * 8
        elif kind == "TimeT":
            d.bit_length = 64
        for sv in el:
            if _l(sv.tag) == "SingleValue":
                v = sv.get("value", "")
                key = (v == "true") if kind == "BooleanT" else (float(v) if kind == "Float32T" else int(v) if v.lstrip("-").isdigit() else v)
                d.single_values[key] = text(child(sv, "Name"))
            elif _l(sv.tag) == "RecordItem":
                sub = child(sv, "SimpleDatatype")
                d.items.append(RecordItem(int(sv.get("subindex", 0)), int(sv.get("bitOffset", 0)), text(child(sv, "Name")),
                                          dtype(sub if sub is not None else child(sv, "DatatypeRef")) or Datatype("?")))
        return d

    def find_dt(el):
        return dtype(child(el, "Datatype") if child(el, "Datatype") is not None else child(el, "DatatypeRef"))

    variables = {}
    for e in root.iter():
        if _l(e.tag) == "Variable":
            variables[e.get("id")] = Variable(e.get("id"), int(e.get("index", 0)), text(child(e, "Name")), e.get("accessRights", "ro"), find_dt(e))
        elif _l(e.tag) == "StdVariableRef":
            vid = e.get("id")
            variables.setdefault(vid, Variable(vid, STD_INDEX.get(vid, -1), vid.replace("V_", ""), "ro", None))

    layouts = []
    for pd in root.iter():
        if _l(pd.tag) != "ProcessData":
            continue
        cond = child(pd, "Condition")
        pin = child(pd, "ProcessDataIn")
        if pin is None:
            continue
        layouts.append(Layout(pin.get("id", ""), text(child(pin, "Name")), int(pin.get("bitLength", 0)), find_dt(pin) or Datatype("?"),
                              (cond.get("variableId"), int(cond.get("value", 0))) if cond is not None else None))
    # scaling and units from the user interface
    infos = {}
    for ref in root.iter():
        if _l(ref.tag) == "ProcessDataRef":
            for info in ref:
                if _l(info.tag) == "ProcessDataRecordItemInfo":
                    infos[(ref.get("processDataId"), int(info.get("subindex", 0)))] = info
    def scale(target, info) -> None:
        target.gradient = float(info.get("gradient")) if info.get("gradient") else None
        target.offset = float(info.get("offset")) if info.get("offset") else None
        uc = info.get("unitCode")
        target.unit = UNITS.get(int(uc), f"unit {uc}") if uc else None
    for lay in layouts:
        for it in (lay.datatype.items if lay.datatype.kind == "RecordT" else []):
            if (lay.id, it.subindex) in infos:
                scale(it, infos[(lay.id, it.subindex)])
        if lay.datatype.kind != "RecordT" and (lay.id, 0) in infos:
            scale(lay, infos[(lay.id, 0)])
    return Iodd(int(ident.get("vendorId", 0)), int(ident.get("deviceId", 0)), ident.get("vendorName", ""),
                text(next((e for e in ident if _l(e.tag) == "DeviceName"), None)) or ident.get("deviceName", ""), layouts, variables)


# standard variables (IO-Link Interface Spec, Annex B.2) that an IODD includes by reference
STD_INDEX = {"V_VendorName": 16, "V_VendorText": 17, "V_ProductName": 18, "V_ProductID": 19, "V_ProductText": 20, "V_SerialNumber": 21,
             "V_HardwareRevision": 22, "V_FirmwareRevision": 23, "V_ApplicationSpecificTag": 24, "V_FunctionTag": 25, "V_LocationTag": 26,
             "V_ErrorCount": 32, "V_DeviceStatus": 36, "V_DetailedDeviceStatus": 37, "V_ProcessDataInput": 40, "V_ProcessDataOutput": 41}


def extract(pd: bytes, bit_offset: int, dt: Datatype):
    """One value at a bit offset (IO-Link numbering: offset 0 is the LSB of the last octet)."""
    total = len(pd) * 8
    n = dt.bit_length or 8
    if bit_offset + n > total:
        raise IoddError(f"bits {bit_offset}..{bit_offset + n - 1} are outside the {total}-bit process data")
    if dt.kind in ("StringT", "OctetStringT") or (n % 8 == 0 and bit_offset % 8 == 0 and dt.kind in ("TimeT",)):
        end = len(pd) - bit_offset // 8
        raw = pd[end - n // 8:end]
        return raw.decode("utf-8", "replace").rstrip("\x00") if dt.kind == "StringT" else raw.hex()
    bits = (int.from_bytes(pd, "big") >> bit_offset) & ((1 << n) - 1)
    if dt.kind == "BooleanT":
        return bool(bits)
    if dt.kind == "Float32T":
        return struct.unpack(">f", bits.to_bytes(4, "big"))[0]
    if dt.kind == "IntegerT" and bits >= 1 << (n - 1):
        return bits - (1 << n)
    return bits


def decode_item(pd: bytes, it: RecordItem, names: bool = False):
    v = extract(pd, it.bit_offset, it.datatype)
    if names and it.datatype.single_values and v in it.datatype.single_values:
        return it.datatype.single_values[v]
    if isinstance(v, (int, float)) and not isinstance(v, bool) and (it.gradient is not None or it.offset is not None):
        v = v * (it.gradient if it.gradient is not None else 1) + (it.offset or 0)
    return v


def decode(pd: bytes, iodd: Iodd, layout: Layout | None = None) -> dict:
    """All items of the process data by name."""
    return {it.name: decode_item(pd, it) for it in iodd.items(layout)}
