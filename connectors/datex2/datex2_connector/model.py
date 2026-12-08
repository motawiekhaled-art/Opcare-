"""DATEX II publications (CEN/TS 16157 v2.x and EN 16157 v3.x) read without a schema binding: elements are matched by
their local names and the xsi:type of the polymorphic ones, so v2 (one namespace, d2LogicalModel/payloadPublication)
and v3 (common, roadTrafficData, situation, vms namespaces; d2Payload/payload) are read by the same code.

Publications read: MeasuredDataPublication, ElaboratedDataPublication, MeasurementSiteTablePublication,
SituationPublication and VmsPublication (v2 VmsPublication / v3 VmsPublication). Values keep the publisher's time
stamps (measurementTimeDefault, measurementOrCalculationTime); dataError marks a value bad.
"""
from __future__ import annotations

import gzip
import re
import xml.etree.ElementTree as ET
import zlib
from dataclasses import dataclass, field

from opcare_connector_sdk import ConnectorError

XSI_TYPE = "{http://www.w3.org/2001/XMLSchema-instance}type"
MAX_XML = 256 * 1024 * 1024

# basicData xsi:type -> (quantity, value element, unit)
TRAFFIC = {
    "TrafficFlow": ("flow", "vehicleFlowRate", "veh/h"),
    "TrafficSpeed": ("speed", "speed", "km/h"),
    "TrafficConcentration": ("occupancy", "percentage", "%"),
    "TravelTimeData": ("travel_time", "duration", "s"),
    "TrafficHeadway": ("headway", "duration", "s"),
}
# leaf names that only carry a value: the quantity is their parent's name (airTemperature/temperature -> airTemperature)
GENERIC_LEAVES = {"temperature", "percentage", "speed", "duration", "integerMetreDistance", "floatingPointMetreDistance",
                  "millimetresPerHourIntensity", "kilogramsConcentration", "microgramsConcentration", "directionBearing",
                  "concentrationOfVehicles", "vehicleFlowRate", "metresPerSecond", "value", "pressure", "rate"}
SEVERITY = {"highest": "critical", "high": "high", "medium": "medium", "low": "low", "lowest": "info", "none": "info", "unknown": "info"}


def local(tag: str) -> str:
    return tag.rsplit("}", 1)[-1]


def xtype(e: ET.Element) -> str:
    return (e.get(XSI_TYPE) or "").rsplit(":", 1)[-1]


def kids(e: ET.Element, name: str) -> list[ET.Element]:
    return [c for c in e if local(c.tag) == name]


def kid(e: ET.Element | None, *path: str) -> ET.Element | None:
    for name in path:
        if e is None:
            return None
        e = next((c for c in e if local(c.tag) == name), None)
    return e


def first(*els):
    """The first element that is not None (Elements are falsy when they have no children, so `a or b` is wrong)."""
    return next((e for e in els if e is not None), None)


def find(e: ET.Element, name: str) -> ET.Element | None:
    return next((d for d in e.iter() if local(d.tag) == name), None)


def text(e: ET.Element | None) -> str | None:
    return e.text.strip() if e is not None and e.text and e.text.strip() else None


def when(e: ET.Element | None) -> str | None:
    """A time stamp: plain (v2 measurementTimeDefault) or a MeasurementOrCalculationTime with timeValue (v3)."""
    return text(e) or text(find(e, "timeValue")) if e is not None else None


def multilingual(e: ET.Element | None, lang: str | None = None) -> str | None:
    """<values><value lang="en">…</value></values> -> the text in `lang`, else the first."""
    if e is None:
        return None
    vals = [v for v in e.iter() if local(v.tag) == "value" and v.text and v.text.strip()]
    if not vals:
        return text(e)
    pick = next((v for v in vals if lang and v.get("lang", "").lower().startswith(lang)), vals[0])
    return pick.text.strip()


def number(s: str | None):
    if s is None:
        return None
    try:
        f = float(s)
    except ValueError:
        return None
    return int(f) if f.is_integer() and "." not in s and "e" not in s.lower() else f


def unpack(body: bytes, encoding: str = "") -> bytes:
    """gzip or deflate (header or magic) -> bytes, never more than MAX_XML."""
    if body[:2] == b"\x1f\x8b" or "gzip" in encoding:
        d = zlib.decompressobj(16 + zlib.MAX_WBITS)
    elif "deflate" in encoding:
        d = zlib.decompressobj()
    else:
        return body
    try:
        out = d.decompress(body, MAX_XML)
    except zlib.error as exc:
        raise ConnectorError("PROTOCOL_ERROR", f"the answer could not be decompressed: {exc}") from None
    if d.unconsumed_tail:
        raise ConnectorError("PROTOCOL_ERROR", f"the publication is larger than {MAX_XML // 2 ** 20} MB uncompressed")
    return out


@dataclass
class Value:
    index: str
    quantity: str
    value: object
    unit: str = ""
    time: str | None = None
    error: bool = False
    basic: str = ""


@dataclass
class Site:
    id: str
    time: str | None
    values: list[Value] = field(default_factory=list)


@dataclass
class Record:
    id: str
    version: str
    type: str
    status: str | None
    start: str | None
    end: str | None
    severity: str | None
    comment: str | None
    created: str | None
    detail: dict = field(default_factory=dict)


@dataclass
class Situation:
    id: str
    version: str
    severity: str | None
    records: list[Record]


@dataclass
class Sign:
    unit: str
    index: str
    working: bool | None
    text: str
    time: str | None


@dataclass
class SiteInfo:
    id: str
    name: str | None
    lanes: int | None
    indexes: dict = field(default_factory=dict)       # index -> description ("lane 1 · flow · anyVehicle")
    lat: float | None = None
    lon: float | None = None


@dataclass
class Publication:
    kind: str                          # measured | elaborated | sitetable | situation | vms | other
    version: str                       # "2" | "3"
    time: str | None
    creator: str | None
    sites: dict = field(default_factory=dict)          # measured / elaborated: id -> Site
    situations: list = field(default_factory=list)
    signs: dict = field(default_factory=dict)          # (unit, index) -> Sign
    table: dict = field(default_factory=dict)          # site table: id -> SiteInfo
    raw_type: str = ""


KINDS = {"MeasuredDataPublication": "measured", "ElaboratedDataPublication": "elaborated",
         "MeasurementSiteTablePublication": "sitetable", "SituationPublication": "situation", "VmsPublication": "vms"}


def _values(basic: ET.Element, index: str, default_time: str | None) -> list[Value]:
    """One basicData / physicalQuantity element -> its values."""
    bt = xtype(basic)
    t = when(find(basic, "measurementOrCalculationTime")) or default_time
    err = any(local(d.tag) == "dataError" and (d.text or "").strip() == "true" for d in basic.iter())
    if bt in TRAFFIC:
        q, leaf, unit = TRAFFIC[bt]
        if bt == "TrafficConcentration" and find(basic, "percentage") is None:
            q, leaf, unit = "concentration", "concentrationOfVehicles", "veh/km"
        e = find(basic, leaf)
        v = number(text(e))
        if bt in ("TrafficSpeed", "TravelTimeData") and isinstance(v, (int, float)) and v < 0:
            err = True                               # NDW and others publish -1 with dataError for "no speed / no travel time"
        return [Value(index, q, v, unit, t, err or v is None, bt)]
    if bt == "TrafficStatus":
        e = first(find(basic, "trafficStatusValue"), find(basic, "trafficStatus"))
        val = text(e) if e is not None and not len(e) else text(find(e, "trafficStatusValue")) if e is not None else None
        return [Value(index, "status", val, "", t, err or val is None, bt)]
    out = []                                         # weather, pollution, road surface …: every numeric or coded leaf
    for parent in basic.iter():
        for leaf in parent:
            if len(leaf) or local(leaf.tag) in ("dataError", "measurementOrCalculationTime", "timeValue", "timeMeaning") or text(leaf) is None:
                continue
            name = local(parent.tag) if local(leaf.tag) in GENERIC_LEAVES else local(leaf.tag)
            if name in ("basicData", "physicalQuantity", "measuredValue", "pertinentLocation") and local(leaf.tag) in GENERIC_LEAVES:
                name = local(leaf.tag)
            v = number(text(leaf))
            if v is None and name in ("pertinentLocation", "measurementOrCalculationPeriod"):
                continue
            out.append(Value(index, name, v if v is not None else text(leaf), "", t, err, bt))
    return out


def _measured(pub: ET.Element, p: Publication) -> None:
    for sm in pub.iter():
        if local(sm.tag) != "siteMeasurements":
            continue
        ref = kid(sm, "measurementSiteReference")
        if ref is None:
            continue
        site = Site(ref.get("id", ""), when(kid(sm, "measurementTimeDefault")))
        for mv in sm:
            if local(mv.tag) not in ("measuredValue", "physicalQuantity"):
                continue
            inner = first(next((c for c in mv if local(c.tag) in ("measuredValue", "physicalQuantity")), None), mv)
            basic = first(kid(inner, "basicData"), inner)
            site.values += _values(basic, mv.get("index", "1"), site.time)
        p.sites[site.id] = site


def _elaborated(pub: ET.Element, p: Publication) -> None:
    n = 0
    for ed in pub.iter():
        if local(ed.tag) != "elaboratedData":
            continue
        n += 1
        basic = first(kid(ed, "basicData"), kid(ed, "physicalQuantity"), ed)
        loc = first(find(basic, "predefinedLocationReference"), find(basic, "predefinedLocation"))
        key = ed.get("id") or (loc.get("id") if loc is not None else None) or f"item-{n}"
        site = p.sites.setdefault(key, Site(key, None))
        site.values += _values(basic, str(len(site.values) + 1), text(find(pub, "publicationTime")))


def _site_table(pub: ET.Element, p: Publication) -> None:
    for rec in pub.iter():
        if local(rec.tag) not in ("measurementSiteRecord", "measurementSite") or rec.get("id") is None:
            continue
        info = SiteInfo(rec.get("id"), multilingual(kid(rec, "measurementSiteName")), number(text(kid(rec, "measurementSiteNumberOfLanes"))))
        lat, lon = find(rec, "latitude"), find(rec, "longitude")
        info.lat, info.lon = number(text(lat)), number(text(lon))
        for msc in rec:
            if local(msc.tag) != "measurementSpecificCharacteristics":
                continue
            inner = first(kid(msc, "measurementSpecificCharacteristics"), msc)
            parts = [text(find(inner, "specificLane")),
                     text(find(inner, "specificMeasurementValueType")), text(find(inner, "vehicleType")),
                     (f"length {text(find(inner, 'comparisonOperator'))} {text(find(inner, 'vehicleLength'))} m"
                      if find(inner, "vehicleLength") is not None else None)]
            info.indexes[msc.get("index", "")] = " · ".join(x for x in parts if x)
        p.table[info.id] = info


def _situations(pub: ET.Element, p: Publication, lang: str | None) -> None:
    for s in pub.iter():
        if local(s.tag) != "situation":
            continue
        recs = []
        for r in s:
            if local(r.tag) != "situationRecord":
                continue
            val = kid(r, "validity")
            span = kid(val, "validityTimeSpecification")
            detail = {}
            for name in ("accidentType", "abnormalTrafficType", "roadMaintenanceType", "constructionWorkType", "obstructionType",
                         "poorEnvironmentType", "roadOrCarriagewayOrLaneManagementType", "vehicleObstructionType", "trafficTrendType",
                         "queueLength", "delayTimeValue", "numberOfVehiclesWaiting", "complianceOption", "roadName", "roadNumber"):
                e = find(r, name)
                if e is not None and text(e):
                    detail[name] = text(e)
            comment = None
            for gpc in r:
                if local(gpc.tag) == "generalPublicComment":
                    comment = multilingual(kid(gpc, "comment"), lang)
                    break
            recs.append(Record(r.get("id", ""), r.get("version", ""), xtype(r) or "SituationRecord", text(kid(val, "validityStatus")),
                               text(kid(span, "overallStartTime")), text(kid(span, "overallEndTime")), text(kid(r, "severity")),
                               comment, text(kid(r, "situationRecordCreationTime")), detail))
        p.situations.append(Situation(s.get("id", ""), s.get("version", ""), text(kid(s, "overallSeverity")), recs))


def _vms(pub: ET.Element, p: Publication) -> None:
    for unit in pub.iter():
        if local(unit.tag) != "vmsUnit":
            continue
        ref = kid(unit, "vmsUnitReference")
        uid = ref.get("id") if ref is not None else unit.get("id", "")
        for outer in unit:
            if local(outer.tag) != "vms":
                continue
            v = first(kid(outer, "vms"), outer)
            pages = []
            for page in v.iter():
                if local(page.tag) not in ("textPage", "vmsTextPage"):
                    continue
                lines = [text(e) for e in page.iter() if local(e.tag) == "vmsTextLine" and not len(e) and text(e)]
                if lines:
                    pages.append(" / ".join(lines))
            if not pages:
                lines = [text(e) for e in v.iter() if local(e.tag) == "vmsTextLine" and not len(e) and text(e)]
                if lines:
                    pages.append(" / ".join(lines))
            working = text(find(v, "vmsWorking"))
            p.signs[(uid, outer.get("vmsIndex", outer.get("index", "1")))] = Sign(
                uid, outer.get("vmsIndex", outer.get("index", "1")), None if working is None else working == "true", " || ".join(pages),
                text(find(v, "timeLastSet")) or text(find(v, "lastUpdatedTime")))


def parse(body: bytes, lang: str | None = None) -> Publication:
    head = body[:4096].upper()
    if b"<!DOCTYPE" in head or b"<!ENTITY" in body.upper():
        raise ConnectorError("PROTOCOL_ERROR", "XML with a DOCTYPE or ENTITY is not accepted")
    try:
        root = ET.fromstring(body)
    except ET.ParseError as exc:
        raise ConnectorError("PROTOCOL_ERROR", f"not a DATEX II XML document: {exc}") from None
    rl = local(root.tag)
    if rl == "Envelope":                              # a SOAP answer: the publication is inside the Body
        body_el = kid(root, "Body")
        root = next(iter(body_el), None) if body_el is not None else None
        if root is None:
            raise ConnectorError("PROTOCOL_ERROR", "an empty SOAP answer")
        if local(root.tag) == "Fault":
            raise ConnectorError("PROTOCOL_ERROR", f"SOAP fault: {text(find(root, 'faultstring')) or text(find(root, 'Text'))}")
        rl = local(root.tag)
    if rl == "d2LogicalModel":
        version, pub = "2", kid(root, "payloadPublication")
    elif rl in ("payload", "messageContainer"):
        version, pub = "3", root if rl == "payload" else find(root, "payload")
    else:
        raise ConnectorError("PROTOCOL_ERROR", f"not a DATEX II publication (root element '{rl}')")
    if pub is None:
        raise ConnectorError("PROTOCOL_ERROR", "the DATEX II document holds no publication")
    t = xtype(pub)
    creator = kid(pub, "publicationCreator")
    p = Publication(KINDS.get(t, "other"), version, text(kid(pub, "publicationTime")),
                    "/".join(x for x in (text(kid(creator, "country")), text(kid(creator, "nationalIdentifier"))) if x) or None, raw_type=t)
    {"measured": _measured, "elaborated": _elaborated, "sitetable": _site_table, "vms": _vms}.get(p.kind, lambda *_: None)(pub, p)
    if p.kind == "situation":
        _situations(pub, p, lang)
    return p


def severity(level: str | None) -> str:
    return SEVERITY.get((level or "").strip(), "info")


def record_active(r: Record, now_iso: str) -> bool:
    if r.status == "active":
        return True
    if r.status in ("suspended", "planned"):
        return False
    return bool(r.start and r.start <= now_iso and (not r.end or r.end > now_iso))


def decode_name(s: str) -> str:
    return re.sub(r"(?<=[a-z])(?=[A-Z])", " ", s).lower()
