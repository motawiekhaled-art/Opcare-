"""A DATEX II traffic centre for the connector tests and the demo (Opcare DAQ): measured data (loop detectors on a
ring road, per lane flow / speed / occupancy, one site with a data error), a measurement site table, elaborated
travel times, situations (an accident that clears, roadworks, congestion) and VMS — each in DATEX II v2.3 and v3.

The documents are built to the published XML schemas (CEN/TS 16157 v2.3 and EN 16157 v3.3); CI validates them
against the official XSDs (OPCARE_DATEX2_XSD), so the connector is tested against schema-valid input.

    python tools/simulators/traffic_centre.py --port 8090        # http://127.0.0.1:8090/v2/measured.xml etc.
"""
from __future__ import annotations

import argparse
import asyncio
import math
import pathlib
import sys
import time
from datetime import datetime, timedelta, timezone
from xml.sax.saxutils import escape

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))
from http_feeds import HttpFeeds  # noqa: E402

XSI = 'xmlns:xsi="http://www.w3.org/2001/XMLSchema-instance"'
V2 = 'xmlns="http://datex2.eu/schema/2/2_0"'
V3 = ('xmlns:d2="http://datex2.eu/schema/3/d2Payload" xmlns:com="http://datex2.eu/schema/3/common" '
      'xmlns:loc="http://datex2.eu/schema/3/locationReferencing" xmlns:roa="http://datex2.eu/schema/3/roadTrafficData" '
      'xmlns:sit="http://datex2.eu/schema/3/situation" xmlns:vms="http://datex2.eu/schema/3/vms"')
# site id, name, lanes, lat, lon
SITES = [("RR-N-0101", "Ring Road North km 1.0 (clockwise)", 3, 30.0811, 31.2402),
         ("RR-N-0145", "Ring Road North km 4.5 (clockwise)", 3, 30.0842, 31.2788),
         ("RR-E-0210", "Ring Road East km 21.0 (anticlockwise)", 2, 30.0302, 31.3920),
         ("AX-0007", "Airport axis km 0.7", 2, 30.1101, 31.3742)]
ERROR_SITE = "AX-0007"                 # lane 2 of this site reports a data error
ROUTES = [("TT-RR-N", "Ring Road North: Mehwar to Airport", 9.8), ("TT-RR-E", "Ring Road East: Airport to Maadi", 21.5)]


def iso(t: float) -> str:
    return datetime.fromtimestamp(t, timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.000Z")


class Traffic:
    """Deterministic traffic: per-minute flows and speeds that follow the time of day."""

    def __init__(self, t0: float | None = None):
        self.t0 = time.time() if t0 is None else t0
        self.accident_ends = self.t0 + 120

    def minute(self, now: float | None = None) -> float:
        now = time.time() if now is None else now
        return now - now % 60

    def lane(self, site: int, lane: int, now: float | None = None) -> tuple[int, float, float]:
        m = self.minute(now) / 60
        peak = 0.6 + 0.4 * math.sin(m / 30 + site)
        flow = int(1200 * peak * (1.15 - 0.15 * lane) + 20 * ((m + lane) % 3))
        speed = round(max(18.0, 98 - 55 * peak + 3 * lane + 2 * math.sin(m + site)), 1)
        occ = round(min(95.0, flow / speed / 1.8), 1)
        return flow, speed, occ

    def travel_time(self, km: float, now: float | None = None) -> int:
        m = self.minute(now) / 60
        return int(km / max(20, 85 - 40 * (0.6 + 0.4 * math.sin(m / 30))) * 3600)

    def accident_active(self, now: float | None = None) -> bool:
        return (time.time() if now is None else now) < self.accident_ends


# ------------------------------------------------------------------ DATEX II v2.3
def _v2_head(kind: str, now: float, lang: str = "en") -> str:
    return (f'<?xml version="1.0" encoding="UTF-8"?>\n<d2LogicalModel {V2} {XSI} modelBaseVersion="2">'
            f'<exchange><supplierIdentification><country>other</country><nationalIdentifier>OPCARE-TMC</nationalIdentifier></supplierIdentification></exchange>'
            f'<payloadPublication xsi:type="{kind}" lang="{lang}"><publicationTime>{iso(now)}</publicationTime>'
            f'<publicationCreator><country>other</country><nationalIdentifier>OPCARE-TMC</nationalIdentifier></publicationCreator>')


HEADER_V2 = "<headerInformation><confidentiality>noRestriction</confidentiality><informationStatus>real</informationStatus></headerInformation>"


def _v2_value(index: int, basic: str, inner: str) -> str:
    return f'<measuredValue index="{index}"><measuredValue><basicData xsi:type="{basic}">{inner}</basicData></measuredValue></measuredValue>'


def measured_v2(tr: Traffic, now: float | None = None) -> bytes:
    now = time.time() if now is None else now
    t = tr.minute(now)
    out = [_v2_head("MeasuredDataPublication", now),
           '<measurementSiteTableReference targetClass="MeasurementSiteTable" id="OPCARE_MST" version="1"/>', HEADER_V2]
    for s, (sid, _, lanes, _, _) in enumerate(SITES):
        out.append(f'<siteMeasurements><measurementSiteReference targetClass="MeasurementSiteRecord" id="{sid}" version="1"/>'
                   f'<measurementTimeDefault>{iso(t)}</measurementTimeDefault>')
        idx = 0
        for lane in range(1, lanes + 1):
            flow, speed, occ = tr.lane(s, lane, now)
            err = sid == ERROR_SITE and lane == 2
            idx += 1
            used = "" if err else ' numberOfInputValuesUsed="60"'
            out.append(_v2_value(idx, "TrafficFlow", f'<vehicleFlow{used}>'
                                 + ("<dataError>true</dataError><vehicleFlowRate>0</vehicleFlowRate>" if err else f"<vehicleFlowRate>{flow}</vehicleFlowRate>")
                                 + "</vehicleFlow>"))
            idx += 1
            out.append(_v2_value(idx, "TrafficSpeed", "<averageVehicleSpeed>" + ("<dataError>true</dataError><speed>-1</speed>" if err else
                                 f'<speed>{speed}</speed>') + "</averageVehicleSpeed>"))
            idx += 1
            out.append(_v2_value(idx, "TrafficConcentration", f"<occupancy><percentage>{0 if err else occ}</percentage></occupancy>"))
        out.append("</siteMeasurements>")
    out.append("</payloadPublication></d2LogicalModel>")
    return "".join(out).encode()


def site_table_v2(now: float | None = None) -> bytes:
    now = time.time() if now is None else now
    out = [_v2_head("MeasurementSiteTablePublication", now), HEADER_V2,
           '<measurementSiteTable id="OPCARE_MST" version="1">']
    for sid, name, lanes, lat, lon in SITES:
        out.append(f'<measurementSiteRecord id="{sid}" version="1"><measurementSiteRecordVersionTime>{iso(now - 86400)}</measurementSiteRecordVersionTime>'
                   f'<computationMethod>arithmeticAverageOfSamplesBasedOnAFixedNumberOfSamples</computationMethod>'
                   f'<measurementEquipmentTypeUsed><values><value lang="en">inductive loop</value></values></measurementEquipmentTypeUsed>'
                   f'<measurementSiteName><values><value lang="en">{escape(name)}</value></values></measurementSiteName>'
                   f'<measurementSiteNumberOfLanes>{lanes}</measurementSiteNumberOfLanes>')
        idx = 0
        for lane in range(1, lanes + 1):
            for vt in ("trafficFlow", "trafficSpeed", "trafficConcentration"):
                idx += 1
                out.append(f'<measurementSpecificCharacteristics index="{idx}"><measurementSpecificCharacteristics>'
                           f'<period>60.0</period><specificLane>lane{lane}</specificLane><specificMeasurementValueType>{vt}</specificMeasurementValueType>'
                           f'<specificVehicleCharacteristics><vehicleType>anyVehicle</vehicleType></specificVehicleCharacteristics>'
                           f'</measurementSpecificCharacteristics></measurementSpecificCharacteristics>')
        out.append(f'<measurementSiteLocation xsi:type="Point"><locationForDisplay><latitude>{lat}</latitude><longitude>{lon}</longitude></locationForDisplay>'
                   f'<pointByCoordinates><pointCoordinates><latitude>{lat}</latitude><longitude>{lon}</longitude></pointCoordinates></pointByCoordinates>'
                   f'</measurementSiteLocation></measurementSiteRecord>')
    out.append("</measurementSiteTable></payloadPublication></d2LogicalModel>")
    return "".join(out).encode()


def travel_times_v2(tr: Traffic, now: float | None = None) -> bytes:
    now = time.time() if now is None else now
    out = [_v2_head("ElaboratedDataPublication", now), HEADER_V2]
    for rid, _, km in ROUTES:
        out.append(f'<elaboratedData><basicData xsi:type="TravelTimeData"><measurementOrCalculationTime>{iso(tr.minute(now))}</measurementOrCalculationTime>'
                   f'<pertinentLocation xsi:type="LocationByReference"><predefinedLocationReference targetClass="PredefinedLocation" id="{rid}" version="1"/>'
                   f'</pertinentLocation><travelTimeType>reconstituted</travelTimeType>'
                   f'<travelTime><duration>{tr.travel_time(km, now)}.0</duration></travelTime>'
                   f'<freeFlowSpeed><speed>90.0</speed></freeFlowSpeed></basicData></elaboratedData>')
    out.append("</payloadPublication></d2LogicalModel>")
    return "".join(out).encode()


def _v2_record(kind: str, rid: str, version: int, created: float, start: float, end: float | None, severity: str,
               comment: str, specific: str, lat: float, lon: float, status: str = "definedByValidityTimeSpec") -> str:
    return (f'<situationRecord xsi:type="{kind}" id="{rid}" version="{version}">'
            f'<situationRecordCreationTime>{iso(created)}</situationRecordCreationTime><situationRecordVersionTime>{iso(created)}</situationRecordVersionTime>'
            f'<probabilityOfOccurrence>certain</probabilityOfOccurrence><severity>{severity}</severity>'
            f'<validity><validityStatus>{status}</validityStatus><validityTimeSpecification><overallStartTime>{iso(start)}</overallStartTime>'
            + (f'<overallEndTime>{iso(end)}</overallEndTime>' if end else "") + '</validityTimeSpecification></validity>'
            f'<generalPublicComment><comment><values><value lang="en">{escape(comment)}</value></values></comment></generalPublicComment>'
            f'<groupOfLocations xsi:type="Point"><locationForDisplay><latitude>{lat}</latitude><longitude>{lon}</longitude></locationForDisplay>'
            f'<pointByCoordinates><pointCoordinates><latitude>{lat}</latitude><longitude>{lon}</longitude></pointCoordinates></pointByCoordinates></groupOfLocations>'
            f'{specific}</situationRecord>')


def situations_v2(tr: Traffic, now: float | None = None) -> bytes:
    now = time.time() if now is None else now
    out = [_v2_head("SituationPublication", now)]
    if tr.accident_active(now):
        out.append(f'<situation id="SIT-ACC-1" version="1"><overallSeverity>high</overallSeverity><headerInformation>'
                   f'<confidentiality>noRestriction</confidentiality><informationStatus>real</informationStatus></headerInformation>'
                   + _v2_record("Accident", "SIT-ACC-1-R1", 1, tr.t0, tr.t0, None, "high", "Collision on Ring Road North, left lane blocked",
                                "<accidentType>collision</accidentType>", 30.0830, 31.2600, "active") + "</situation>")
    out.append(f'<situation id="SIT-RW-7" version="2"><overallSeverity>medium</overallSeverity><headerInformation>'
               f'<confidentiality>noRestriction</confidentiality><informationStatus>real</informationStatus></headerInformation>'
               + _v2_record("MaintenanceWorks", "SIT-RW-7-R1", 2, tr.t0 - 86400, tr.t0 - 86400, tr.t0 + 7 * 86400, "medium",
                            "Resurfacing on the Airport axis, one lane closed at night", "<roadMaintenanceType>resurfacingWork</roadMaintenanceType>",
                            30.1101, 31.3742) + "</situation>")
    out.append(f'<situation id="SIT-AT-3" version="1"><overallSeverity>low</overallSeverity><headerInformation>'
               f'<confidentiality>noRestriction</confidentiality><informationStatus>real</informationStatus></headerInformation>'
               + _v2_record("AbnormalTraffic", "SIT-AT-3-R1", 1, tr.t0, tr.t0, tr.t0 + 3600, "low", "Slow traffic towards the airport",
                            "<abnormalTrafficType>slowTraffic</abnormalTrafficType>", 30.1000, 31.3600) + "</situation>")
    out.append("</payloadPublication></d2LogicalModel>")
    return "".join(out).encode()


def vms_v2(tr: Traffic, now: float | None = None) -> bytes:
    now = time.time() if now is None else now
    text = ["ACCIDENT 2 KM AHEAD", "LEFT LANE CLOSED"] if tr.accident_active(now) else ["AIRPORT 18 MIN", "MAADI 25 MIN"]
    out = [_v2_head("VmsPublication", now), HEADER_V2,
           '<vmsUnit><vmsUnitTableReference targetClass="VmsUnitTable" id="OPCARE_VMS" version="1"/>'
           '<vmsUnitReference targetClass="VmsUnitRecord" id="VMS-RR-N-01" version="1"/>'
           '<vms vmsIndex="1"><vms><vmsWorking>true</vmsWorking><vmsMessage messageIndex="1"><vmsMessage>'
           f'<timeLastSet>{iso(tr.t0)}</timeLastSet><textPage pageNumber="1"><vmsText>']
    for i, line in enumerate(text, 1):
        out.append(f'<vmsTextLine lineIndex="{i}"><vmsTextLine><vmsTextLine>{escape(line)}</vmsTextLine></vmsTextLine></vmsTextLine>')
    out.append("</vmsText></textPage></vmsMessage></vmsMessage></vms></vms></vmsUnit></payloadPublication></d2LogicalModel>")
    return "".join(out).encode()


# ------------------------------------------------------------------ DATEX II v3
def _v3_head(kind: str, now: float) -> str:
    return (f'<?xml version="1.0" encoding="UTF-8"?>\n<d2:payload {V3} {XSI} xsi:type="{kind}" lang="en" modelBaseVersion="3">'
            f'<com:publicationTime>{iso(now)}</com:publicationTime>'
            f'<com:publicationCreator><com:country>eg</com:country><com:nationalIdentifier>OPCARE-TMC</com:nationalIdentifier></com:publicationCreator>')


def measured_v3(tr: Traffic, now: float | None = None) -> bytes:
    now = time.time() if now is None else now
    t = tr.minute(now)
    out = [_v3_head("roa:MeasuredDataPublication", now),
           '<roa:measurementSiteTableReference targetClass="roa:MeasurementSiteTable" id="OPCARE_MST" version="1"/>',
           '<roa:headerInformation><com:confidentiality>noRestriction</com:confidentiality><com:informationStatus>real</com:informationStatus></roa:headerInformation>']

    def pq(i: int, basic: str, inner: str) -> str:
        return f'<roa:physicalQuantity index="{i}"><roa:physicalQuantity xsi:type="roa:SinglePhysicalQuantity"><roa:basicData xsi:type="roa:{basic}">{inner}</roa:basicData></roa:physicalQuantity></roa:physicalQuantity>'
    for s, (sid, _, lanes, _, _) in enumerate(SITES):
        out.append(f'<roa:siteMeasurements><roa:measurementSiteReference targetClass="roa:MeasurementSite" id="{sid}" version="1"/>')
        idx = 0
        for lane in range(1, lanes + 1):
            flow, speed, occ = tr.lane(s, lane, now)
            err = sid == ERROR_SITE and lane == 2
            idx += 1
            out.append(pq(idx, "TrafficFlow", "<roa:vehicleFlow>" + ("<com:dataError>true</com:dataError><com:vehicleFlowRate>0</com:vehicleFlowRate>"
                                                                    if err else f"<com:vehicleFlowRate>{flow}</com:vehicleFlowRate>") + "</roa:vehicleFlow>"))
            idx += 1
            out.append(pq(idx, "TrafficSpeed", "<roa:averageVehicleSpeed>" + ("<com:dataError>true</com:dataError><com:speed>-1</com:speed>"
                                                                              if err else f"<com:speed>{speed}</com:speed>") + "</roa:averageVehicleSpeed>"))
            idx += 1
            out.append(pq(idx, "TrafficConcentration", f"<roa:occupancy><com:percentage>{0 if err else occ}</com:percentage></roa:occupancy>"))
        out.append(f"<roa:measurementTimeDefault><roa:timeValue>{iso(t)}</roa:timeValue></roa:measurementTimeDefault></roa:siteMeasurements>")   # v3: after the values
    out.append("</d2:payload>")
    return "".join(out).encode()


def situations_v3(tr: Traffic, now: float | None = None) -> bytes:
    now = time.time() if now is None else now
    out = [_v3_head("sit:SituationPublication", now)]

    def rec(kind, rid, ver, start, end, sev, comment, specific, lat, lon, status="definedByValidityTimeSpec"):
        return (f'<sit:situationRecord xsi:type="sit:{kind}" id="{rid}" version="{ver}">'
                f'<sit:situationRecordCreationTime>{iso(start)}</sit:situationRecordCreationTime><sit:situationRecordVersionTime>{iso(start)}</sit:situationRecordVersionTime>'
                f'<sit:probabilityOfOccurrence>certain</sit:probabilityOfOccurrence><sit:severity>{sev}</sit:severity>'
                f'<sit:validity><com:validityStatus>{status}</com:validityStatus><com:validityTimeSpecification><com:overallStartTime>{iso(start)}</com:overallStartTime>'
                + (f'<com:overallEndTime>{iso(end)}</com:overallEndTime>' if end else "") + '</com:validityTimeSpecification></sit:validity>'
                f'<sit:generalPublicComment><sit:comment><com:values><com:value lang="en">{escape(comment)}</com:value></com:values></sit:comment></sit:generalPublicComment>'
                f'<sit:locationReference xsi:type="loc:PointLocation"><loc:pointByCoordinates><loc:pointCoordinates><loc:latitude>{lat}</loc:latitude>'
                f'<loc:longitude>{lon}</loc:longitude></loc:pointCoordinates></loc:pointByCoordinates></sit:locationReference>{specific}</sit:situationRecord>')
    head = '<sit:headerInformation><com:confidentiality>noRestriction</com:confidentiality><com:informationStatus>real</com:informationStatus></sit:headerInformation>'
    if tr.accident_active(now):
        out.append(f'<sit:situation id="SIT-ACC-1"><sit:overallSeverity>high</sit:overallSeverity>{head}'
                   + rec("Accident", "SIT-ACC-1-R1", 1, tr.t0, None, "high", "Collision on Ring Road North, left lane blocked",
                         "<sit:accidentType>collision</sit:accidentType>", 30.0830, 31.2600, "active") + "</sit:situation>")
    out.append(f'<sit:situation id="SIT-RW-7"><sit:overallSeverity>medium</sit:overallSeverity>{head}'
               + rec("MaintenanceWorks", "SIT-RW-7-R1", 2, tr.t0 - 86400, tr.t0 + 7 * 86400, "medium",
                     "Resurfacing on the Airport axis, one lane closed at night", "<sit:roadMaintenanceType>resurfacingWork</sit:roadMaintenanceType>",
                     30.1101, 31.3742) + "</sit:situation>")
    out.append("</d2:payload>")
    return "".join(out).encode()


def feeds(tr: Traffic | None = None, **auth) -> HttpFeeds:
    tr = tr or Traffic()
    x = "application/xml"
    srv = HttpFeeds({
        "/v2/measured.xml": lambda q: (x, measured_v2(tr)), "/v2/measured.xml.gz": lambda q: (x, measured_v2(tr)),
        "/v2/sites.xml": lambda q: (x, site_table_v2(tr.t0)), "/v2/traveltimes.xml": lambda q: (x, travel_times_v2(tr)),
        "/v2/situations.xml": lambda q: (x, situations_v2(tr)), "/v2/vms.xml": lambda q: (x, vms_v2(tr)),
        "/v3/measured.xml": lambda q: (x, measured_v3(tr)), "/v3/situations.xml": lambda q: (x, situations_v3(tr)),
    }, **auth)
    srv.traffic = tr
    return srv


async def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--port", type=int, default=8090)
    args = ap.parse_args()
    srv = await feeds().start("0.0.0.0", args.port)
    print(f"DATEX II traffic centre on {srv.url}: " + ", ".join(sorted(srv.routes)))
    await asyncio.Event().wait()


if __name__ == "__main__":
    asyncio.run(main())
