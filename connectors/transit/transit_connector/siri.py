"""SIRI (CEN/TS 15531, versions 1.x and 2.x) ServiceDelivery documents read by local element names: Vehicle Monitoring
(VM), Estimated Timetable (ET), Stop Monitoring (SM) and Situation Exchange (SX), mapped to the same snapshot
shape as GTFS Realtime (see model.Snapshot). Also builds the ServiceRequest for request/response servers.
"""
from __future__ import annotations

import re
import xml.etree.ElementTree as ET
from datetime import datetime, timezone
from xml.sax.saxutils import escape

from opcare_connector_sdk import ConnectorError

NS = "http://www.siri.org.uk/siri"
DUR = re.compile(r"^(-)?P(?:(\d+)D)?(?:T(?:(\d+)H)?(?:(\d+)M)?(?:(\d+(?:\.\d+)?)S)?)?$")
SEVERITY = {"verySlight": "info", "slight": "low", "normal": "medium", "severe": "high", "verySevere": "critical", "noImpact": "info",
            "undefined": "info", "unknown": "info"}


def local(tag: str) -> str:
    return tag.rsplit("}", 1)[-1]


def kid(e, *path):
    for name in path:
        if e is None:
            return None
        e = next((c for c in e if local(c.tag) == name), None)
    return e


def kids(e, name):
    return [c for c in e if local(c.tag) == name] if e is not None else []


def txt(e, *path) -> str | None:
    e = kid(e, *path) if path else e
    return e.text.strip() if e is not None and e.text and e.text.strip() else None


def duration(s: str | None) -> int | None:
    """xs:duration 'PT2M30S' / '-PT45S' -> seconds."""
    m = DUR.match(s or "")
    if not m or s in ("P", "PT", "-P", "-PT"):
        return None
    neg, d, h, mi, sec = m.groups()
    v = int(d or 0) * 86400 + int(h or 0) * 3600 + int(mi or 0) * 60 + float(sec or 0)
    return int(-v if neg else v)


def epoch(s: str | None) -> int | None:
    if not s:
        return None
    try:
        dt = datetime.fromisoformat(s.replace("Z", "+00:00"))
    except ValueError:
        return None
    return int((dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)).timestamp())


def _num(s):
    try:
        return float(s) if s is not None else None
    except ValueError:
        return None


def _journey(mvj) -> tuple[str | None, str | None]:
    fr = kid(mvj, "FramedVehicleJourneyRef")
    trip = txt(fr, "DatedVehicleJourneyRef") if fr is not None else None
    return trip or txt(mvj, "DatedVehicleJourneyRef") or txt(mvj, "VehicleJourneyRef"), txt(fr, "DataFrameRef") if fr is not None else None


def parse(body: bytes, lang: str | None = None) -> dict:
    """-> {"time", "producer", "vehicles", "trips", "alerts", "kinds"} (see model)."""
    if b"<!DOCTYPE" in body[:4096].upper() or b"<!ENTITY" in body.upper():
        raise ConnectorError("PROTOCOL_ERROR", "XML with a DOCTYPE or ENTITY is not accepted")
    try:
        root = ET.fromstring(body)
    except ET.ParseError as exc:
        raise ConnectorError("PROTOCOL_ERROR", f"not a SIRI document: {exc}") from None
    if local(root.tag) == "Envelope":
        root = next((d for d in root.iter() if local(d.tag) in ("Siri", "ServiceDelivery")), root)
    sd = root if local(root.tag) == "ServiceDelivery" else kid(root, "ServiceDelivery")
    if sd is None:
        err = next((d for d in root.iter() if local(d.tag) == "ErrorText"), None)
        raise ConnectorError("PROTOCOL_ERROR", f"not a SIRI ServiceDelivery ({local(root.tag)})" + (f": {err.text}" if err is not None else ""))
    out = {"time": txt(sd, "ResponseTimestamp"), "producer": txt(sd, "ProducerRef"), "vehicles": {}, "trips": {}, "alerts": {}, "kinds": set()}
    for d in sd:
        n = local(d.tag)
        if txt(d, "Status") == "false":
            raise ConnectorError("PROTOCOL_ERROR", f"SIRI {n}: {txt(next((x for x in d.iter() if local(x.tag) == 'ErrorText'), None)) or 'Status false'}")
        if n == "VehicleMonitoringDelivery":
            out["kinds"].add("vm")
            for va in kids(d, "VehicleActivity"):
                _vehicle(out, kid(va, "MonitoredVehicleJourney"), txt(va, "RecordedAtTime"))
        elif n == "StopMonitoringDelivery":
            out["kinds"].add("sm")
            for vis in kids(d, "MonitoredStopVisit"):
                mvj = kid(vis, "MonitoredVehicleJourney")
                _vehicle(out, mvj, txt(vis, "RecordedAtTime"))
                trip, _ = _journey(mvj)
                call = kid(mvj, "MonitoredCall")
                if trip and call is not None:
                    t = out["trips"].setdefault(trip, _trip(mvj, trip))
                    _call(t, call, txt(vis, "MonitoringRef"))
        elif n == "EstimatedTimetableDelivery":
            out["kinds"].add("et")
            for ev in d.iter():
                if local(ev.tag) != "EstimatedVehicleJourney":
                    continue
                trip, _ = _journey(ev)
                trip = trip or txt(ev, "EstimatedVehicleJourneyCode") or f"{txt(ev, 'LineRef')}-{len(out['trips'])}"
                t = out["trips"].setdefault(trip, _trip(ev, trip))
                if txt(ev, "Cancellation") == "true":
                    t["status"] = "CANCELED"
                for c in ev.iter():
                    if local(c.tag) in ("EstimatedCall", "RecordedCall"):
                        _call(t, c)
                delays = [s["delay"] for s in t["stops"].values() if s.get("delay") is not None]
                t["delay"] = delays[-1] if delays else None
        elif n == "SituationExchangeDelivery":
            out["kinds"].add("sx")
            for el in d.iter():
                if local(el.tag) == "PtSituationElement":
                    _situation(out, el, lang)
    return out


def _trip(mvj, trip: str) -> dict:
    return {"id": trip, "route": txt(mvj, "LineRef"), "direction": txt(mvj, "DirectionRef"), "vehicle": txt(mvj, "VehicleRef"),
            "status": "SCHEDULED", "delay": None, "stops": {}, "ts": None}


def _call(t: dict, c, stop_ref: str | None = None) -> None:
    stop = txt(c, "StopPointRef") or stop_ref
    if not stop:
        return
    aim_a, exp_a = epoch(txt(c, "AimedArrivalTime")), epoch(txt(c, "ExpectedArrivalTime") or txt(c, "ActualArrivalTime"))
    aim_d, exp_d = epoch(txt(c, "AimedDepartureTime")), epoch(txt(c, "ExpectedDepartureTime") or txt(c, "ActualDepartureTime"))
    delay = (exp_a - aim_a) if exp_a and aim_a else (exp_d - aim_d) if exp_d and aim_d else None
    status = "SKIPPED" if txt(c, "Cancellation") == "true" or txt(c, "ArrivalStatus") == "cancelled" else "SCHEDULED"
    t["stops"][stop] = {"arrival": exp_a or aim_a, "departure": exp_d or aim_d, "delay": delay, "status": status,
                        "order": txt(c, "Order"), "name": txt(c, "StopPointName")}
    if delay is not None:
        t["delay"] = delay


def _vehicle(out: dict, mvj, recorded: str | None) -> None:
    if mvj is None:
        return
    vid = txt(mvj, "VehicleRef")
    trip, _ = _journey(mvj)
    loc = kid(mvj, "VehicleLocation")
    call = kid(mvj, "MonitoredCall")
    v = {"id": vid, "route": txt(mvj, "LineRef"), "trip": trip, "direction": txt(mvj, "DirectionRef"),
         "lat": _num(txt(loc, "Latitude")), "lon": _num(txt(loc, "Longitude")), "bearing": _num(txt(mvj, "Bearing")),
         "speed": _num(txt(mvj, "Velocity")),
         "status": "STOPPED_AT" if call is not None and txt(call, "VehicleAtStop") == "true" else "IN_TRANSIT_TO",
         "stop": txt(call, "StopPointRef") if call is not None else None, "occupancy": txt(mvj, "Occupancy"),
         "delay": duration(txt(mvj, "Delay")), "label": txt(mvj, "PublishedLineName"), "destination": txt(mvj, "DestinationName"),
         "ts": epoch(recorded), "monitored": txt(mvj, "Monitored") != "false"}
    if vid:
        out["vehicles"][vid] = v
    if trip and trip not in out["trips"]:
        out["trips"][trip] = {"id": trip, "route": v["route"], "direction": v["direction"], "vehicle": vid, "status": "SCHEDULED",
                              "delay": v["delay"], "stops": {}, "ts": v["ts"]}


def _situation(out: dict, el, lang: str | None) -> None:
    sid = txt(el, "SituationNumber") or txt(el, "SituationRef") or f"sx-{len(out['alerts'])}"

    def tr(name):
        vals = [x for x in el if local(x.tag) == name and x.text and x.text.strip()]
        if not vals:
            return None
        pick = next((x for x in vals if lang and (x.get("{http://www.w3.org/XML/1998/namespace}lang") or "").startswith(lang)), vals[0])
        return pick.text.strip()
    periods = kids(el, "ValidityPeriod")
    routes = sorted({txt(x) for x in el.iter() if local(x.tag) == "LineRef" and txt(x)})
    stops = sorted({txt(x) for x in el.iter() if local(x.tag) == "StopPointRef" and txt(x)})
    reason = next((txt(x) for x in el if local(x.tag).endswith("Reason") and txt(x)), None)
    out["alerts"][sid] = {"id": sid, "version": txt(el, "Version"), "header": tr("Summary"), "description": tr("Description"),
                          "cause": reason, "effect": txt(el, "ReportType"), "severity": SEVERITY.get(txt(el, "Severity") or "", "info"),
                          "periods": [(epoch(txt(p, "StartTime")), epoch(txt(p, "EndTime"))) for p in periods],
                          "progress": txt(el, "Progress"), "routes": routes, "stops": stops}


def service_request(kind: str, requestor: str, stop: str | None = None, line: str | None = None, now: datetime | None = None) -> bytes:
    """A SIRI 2.0 ServiceRequest (request/response mode) for VM, ET, SM or SX — a read, never a subscription."""
    ts = (now or datetime.now(timezone.utc)).strftime("%Y-%m-%dT%H:%M:%SZ")
    sub = {"vm": ("VehicleMonitoringRequest", f"<LineRef>{escape(line)}</LineRef>" if line else ""),
           "et": ("EstimatedTimetableRequest", f"<Lines><LineDirection><LineRef>{escape(line)}</LineRef></LineDirection></Lines>" if line else ""),
           "sm": ("StopMonitoringRequest", f"<MonitoringRef>{escape(stop or '')}</MonitoringRef>" + (f"<LineRef>{escape(line)}</LineRef>" if line else "")),
           "sx": ("SituationExchangeRequest", "")}[kind]
    return (f'<?xml version="1.0" encoding="UTF-8"?><Siri xmlns="{NS}" version="2.0"><ServiceRequest><RequestTimestamp>{ts}</RequestTimestamp>'
            f'<RequestorRef>{escape(requestor)}</RequestorRef><{sub[0]} version="2.0"><RequestTimestamp>{ts}</RequestTimestamp>{sub[1]}</{sub[0]}>'
            f'</ServiceRequest></Siri>').encode()
