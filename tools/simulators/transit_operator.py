"""A public transport operator for the connector tests and the demo (Opcare DAQ): three bus routes with buses moving
between stops, delays that build up, a cancelled trip and a detour alert — published as GTFS Realtime (vehicle
positions, trip updates, alerts; protocol buffers) and as SIRI 2.0 (VM, ET, SM, SX; XML, by GET and by
ServiceRequest).

GTFS Realtime is encoded with transit_connector.gtfsrt's encoder; CI also decodes these feeds with Google's
gtfs-realtime-bindings and the SIRI documents are validated against the SIRI 2.0 XSD (job transport-interop).

    python tools/simulators/transit_operator.py --port 8091
"""
from __future__ import annotations

import argparse
import asyncio
import math
import pathlib
import sys
import time
from datetime import datetime, timezone
from xml.sax.saxutils import escape

ROOT = pathlib.Path(__file__).resolve().parents[2]
for p in ("tools/simulators", "connectors/transit", "connectors/sdk-python"):
    sys.path.insert(0, str(ROOT / p))
from http_feeds import HttpFeeds  # noqa: E402
from transit_connector import gtfsrt  # noqa: E402

# route: (name, [(stop id, name, lat, lon)], headway s)
ROUTES = {
    "R10": ("10 Maadi - Downtown", [("S101", "Maadi Station", 29.9602, 31.2569), ("S102", "Degla Square", 29.9640, 31.2780),
                                     ("S103", "Corniche Maadi", 29.9790, 31.2420), ("S104", "Old Cairo", 30.0060, 31.2300),
                                     ("S105", "Tahrir", 30.0444, 31.2357)], 600),
    "R22": ("22 Nasr City - Airport", [("S201", "Rabaa", 30.0650, 31.3260), ("S202", "City Stars", 30.0729, 31.3460),
                                        ("S203", "Heliopolis", 30.0900, 31.3240), ("S204", "Airport T3", 30.1110, 31.4120)], 900),
    "R35": ("35 Ring Road Express", [("S301", "Mehwar", 30.0310, 31.1730), ("S302", "Mounib", 29.9830, 31.2120),
                                      ("S303", "Maadi Ring", 29.9700, 31.2900), ("S304", "Nasr City Ring", 30.0300, 31.3700)], 1200),
}
STOP_RUN_S = 240
TZ = timezone.utc


def iso(t: float) -> str:
    return datetime.fromtimestamp(t, TZ).strftime("%Y-%m-%dT%H:%M:%SZ")


class Network:
    """Vehicles run their route end to end; each vehicle's trip has a delay that grows and recovers."""

    def __init__(self, t0: float | None = None):
        self.t0 = time.time() if t0 is None else t0
        self.vehicles = []
        for rid, (_, stops, _hw) in ROUTES.items():
            for k in range(2):
                self.vehicles.append({"id": f"BUS-{rid[1:]}{k + 1}", "route": rid, "k": k, "trip": f"T-{rid}-{k + 1:02d}"})
        self.canceled_trip = "T-R35-03"
        self.detour_until = self.t0 + 3600

    def delay(self, v: dict, now: float) -> int:
        base = {"R10": 90, "R22": 240, "R35": 30}[v["route"]]
        return int(base + 60 * math.sin((now - self.t0) / 300 + v["k"]) + 30 * v["k"])

    def position(self, v: dict, now: float) -> dict:
        stops = ROUTES[v["route"]][1]
        run = len(stops) - 1
        x = ((now - self.t0) / STOP_RUN_S + v["k"] * run / 2) % run
        i, f = int(x), x - int(x)
        a, b = stops[i], stops[i + 1]
        lat, lon = a[2] + (b[2] - a[2]) * f, a[3] + (b[3] - a[3]) * f
        bearing = (math.degrees(math.atan2(b[3] - a[3], b[2] - a[2])) + 360) % 360
        at_stop = f < 0.08
        return {"lat": round(lat, 6), "lon": round(lon, 6), "bearing": round(bearing, 1), "speed": 0.0 if at_stop else round(8 + 3 * math.sin(now / 37), 1),
                "status": "STOPPED_AT" if at_stop else "IN_TRANSIT_TO", "stop": a[0] if at_stop else b[0], "next": i + 1,
                "seq": i + 1 if at_stop else i + 2, "occupancy": "STANDING_ROOM_ONLY" if v["route"] == "R22" else "MANY_SEATS_AVAILABLE"}

    def calls(self, v: dict, now: float) -> list[tuple[str, int, int]]:
        """[(stop id, aimed epoch, expected epoch)] for the stops still ahead."""
        pos, stops, d = self.position(v, now), ROUTES[v["route"]][1], self.delay(v, now)
        x = ((now - self.t0) / STOP_RUN_S + v["k"] * (len(stops) - 1) / 2) % (len(stops) - 1)
        out = []
        for j in range(pos["next"], len(stops)):
            aimed = int(now + (j - x) * STOP_RUN_S) - d
            out.append((stops[j][0], aimed, aimed + d))
        return out


# ------------------------------------------------------------------ GTFS Realtime
def gtfs_feed(net: Network, what: str = "all", now: float | None = None) -> bytes:
    now = time.time() if now is None else now
    ents = []
    for v in net.vehicles:
        pos = net.position(v, now)
        trip = {"trip_id": v["trip"], "route_id": v["route"], "direction_id": 0, "start_date": datetime.fromtimestamp(now, TZ).strftime("%Y%m%d")}
        if what in ("all", "vehicles"):
            ents.append({"id": f"vp-{v['id']}", "vehicle": {
                "trip": trip, "vehicle": {"id": v["id"], "label": ROUTES[v["route"]][0].split(" ")[0]},
                "position": {"latitude": pos["lat"], "longitude": pos["lon"], "bearing": pos["bearing"], "speed": pos["speed"]},
                "current_stop_sequence": pos["seq"], "stop_id": pos["stop"], "current_status": pos["status"], "timestamp": int(now) - 5,
                "occupancy_status": pos["occupancy"]}})
        if what in ("all", "trips"):
            d = net.delay(v, now)
            ents.append({"id": f"tu-{v['trip']}", "trip_update": {
                "trip": trip, "vehicle": {"id": v["id"]}, "timestamp": int(now) - 5, "delay": d,
                "stop_time_update": [{"stop_id": s, "arrival": {"delay": d, "time": exp}, "departure": {"delay": d, "time": exp + 20}}
                                     for s, _, exp in net.calls(v, now)]}})
    if what in ("all", "trips"):
        ents.append({"id": f"tu-{net.canceled_trip}", "trip_update": {"trip": {"trip_id": net.canceled_trip, "route_id": "R35",
                                                                               "schedule_relationship": "CANCELED"}}})
    if what in ("all", "alerts") and now < net.detour_until:
        ents.append({"id": "alert-detour-22", "alert": {
            "active_period": [{"start": int(net.t0), "end": int(net.detour_until)}],
            "informed_entity": [{"route_id": "R22"}, {"stop_id": "S203"}], "cause": "CONSTRUCTION", "effect": "DETOUR",
            "header_text": {"translation": [{"text": "Route 22 detour at Heliopolis", "language": "en"}, {"text": "تحويلة خط 22 عند مصر الجديدة", "language": "ar"}]},
            "description_text": {"translation": [{"text": "Stop S203 is moved 200 m north for road works.", "language": "en"}]},
            "severity_level": "WARNING"}})
    return gtfsrt.encode({"header": {"gtfs_realtime_version": "2.0", "incrementality": "FULL_DATASET", "timestamp": int(now)}, "entity": ents})


# ------------------------------------------------------------------ SIRI 2.0
def _siri(body: str, now: float) -> bytes:
    return (f'<?xml version="1.0" encoding="UTF-8"?>\n<Siri xmlns="http://www.siri.org.uk/siri" version="2.0"><ServiceDelivery>'
            f'<ResponseTimestamp>{iso(now)}</ResponseTimestamp><ProducerRef>OPCARE-BUS</ProducerRef>{body}</ServiceDelivery></Siri>').encode()


def _mvj(net: Network, v: dict, now: float, call_stop: str | None = None) -> str:
    pos, d = net.position(v, now), net.delay(v, now)
    stops = {s[0]: s for s in ROUTES[v["route"]][1]}
    calls = net.calls(v, now)
    call = next((c for c in calls if c[0] == call_stop), calls[0] if calls else None) if call_stop else (calls[0] if calls else None)
    mc = ""
    if call:
        mc = (f'<MonitoredCall><StopPointRef>{call[0]}</StopPointRef><StopPointName>{escape(stops[call[0]][1])}</StopPointName>'
              f'<VehicleAtStop>{"true" if pos["status"] == "STOPPED_AT" and pos["stop"] == call[0] else "false"}</VehicleAtStop>'
              f'<AimedArrivalTime>{iso(call[1])}</AimedArrivalTime><ExpectedArrivalTime>{iso(call[2])}</ExpectedArrivalTime></MonitoredCall>')
    sign = "-" if d < 0 else ""
    return (f'<MonitoredVehicleJourney><LineRef>{v["route"]}</LineRef><DirectionRef>outbound</DirectionRef>'
            f'<FramedVehicleJourneyRef><DataFrameRef>{datetime.fromtimestamp(now, TZ):%Y-%m-%d}</DataFrameRef>'
            f'<DatedVehicleJourneyRef>{v["trip"]}</DatedVehicleJourneyRef></FramedVehicleJourneyRef>'
            f'<PublishedLineName>{escape(ROUTES[v["route"]][0].split(" ")[0])}</PublishedLineName><OperatorRef>OPCARE-BUS</OperatorRef>'
            f'<DestinationName>{escape(ROUTES[v["route"]][1][-1][1])}</DestinationName><Monitored>true</Monitored>'
            f'<VehicleLocation><Longitude>{pos["lon"]}</Longitude><Latitude>{pos["lat"]}</Latitude></VehicleLocation><Bearing>{pos["bearing"]}</Bearing>'
            f'<Occupancy>{"standingAvailable" if pos["occupancy"] == "STANDING_ROOM_ONLY" else "seatsAvailable"}</Occupancy>'
            f'<Delay>{sign}PT{abs(d) // 60}M{abs(d) % 60}S</Delay><VehicleRef>{v["id"]}</VehicleRef>{mc}</MonitoredVehicleJourney>')


def siri_vm(net: Network, now: float | None = None, line: str | None = None) -> bytes:
    now = time.time() if now is None else now
    acts = "".join(f'<VehicleActivity><RecordedAtTime>{iso(now - 5)}</RecordedAtTime><ValidUntilTime>{iso(now + 60)}</ValidUntilTime>'
                   f'{_mvj(net, v, now)}</VehicleActivity>' for v in net.vehicles if not line or v["route"] == line)
    return _siri(f'<VehicleMonitoringDelivery version="2.0"><ResponseTimestamp>{iso(now)}</ResponseTimestamp>{acts}</VehicleMonitoringDelivery>', now)


def siri_et(net: Network, now: float | None = None) -> bytes:
    now = time.time() if now is None else now
    js = []
    for v in net.vehicles:
        calls = "".join(f'<EstimatedCall><StopPointRef>{s}</StopPointRef><Order>{i}</Order><AimedArrivalTime>{iso(a)}</AimedArrivalTime>'
                        f'<ExpectedArrivalTime>{iso(e)}</ExpectedArrivalTime></EstimatedCall>' for i, (s, a, e) in enumerate(net.calls(v, now), 1))
        js.append(f'<EstimatedVehicleJourney><LineRef>{v["route"]}</LineRef><DirectionRef>outbound</DirectionRef>'
                  f'<FramedVehicleJourneyRef><DataFrameRef>{datetime.fromtimestamp(now, TZ):%Y-%m-%d}</DataFrameRef>'
                  f'<DatedVehicleJourneyRef>{v["trip"]}</DatedVehicleJourneyRef></FramedVehicleJourneyRef><VehicleRef>{v["id"]}</VehicleRef>'
                  f'<EstimatedCalls>{calls}</EstimatedCalls></EstimatedVehicleJourney>')
    js.append(f'<EstimatedVehicleJourney><LineRef>R35</LineRef><DirectionRef>outbound</DirectionRef><FramedVehicleJourneyRef>'
              f'<DataFrameRef>{datetime.fromtimestamp(now, TZ):%Y-%m-%d}</DataFrameRef><DatedVehicleJourneyRef>{net.canceled_trip}</DatedVehicleJourneyRef>'
              f'</FramedVehicleJourneyRef><Cancellation>true</Cancellation></EstimatedVehicleJourney>')
    return _siri(f'<EstimatedTimetableDelivery version="2.0"><ResponseTimestamp>{iso(now)}</ResponseTimestamp><EstimatedJourneyVersionFrame>'
                 f'<RecordedAtTime>{iso(now)}</RecordedAtTime>{"".join(js)}</EstimatedJourneyVersionFrame></EstimatedTimetableDelivery>', now)


def siri_sm(net: Network, stop: str, now: float | None = None) -> bytes:
    now = time.time() if now is None else now
    visits = "".join(f'<MonitoredStopVisit><RecordedAtTime>{iso(now - 5)}</RecordedAtTime><MonitoringRef>{stop}</MonitoringRef>'
                     f'{_mvj(net, v, now, stop)}</MonitoredStopVisit>' for v in net.vehicles if any(c[0] == stop for c in net.calls(v, now)))
    return _siri(f'<StopMonitoringDelivery version="2.0"><ResponseTimestamp>{iso(now)}</ResponseTimestamp>{visits}</StopMonitoringDelivery>', now)


def siri_sx(net: Network, now: float | None = None) -> bytes:
    now = time.time() if now is None else now
    body = ""
    if now < net.detour_until:
        body = (f'<Situations><PtSituationElement><CreationTime>{iso(net.t0)}</CreationTime><ParticipantRef>OPCARE-BUS</ParticipantRef>'
                f'<SituationNumber>SX-DETOUR-22</SituationNumber><Version>1</Version><Source><SourceType>directReport</SourceType></Source>'
                f'<Progress>open</Progress><ValidityPeriod><StartTime>{iso(net.t0)}</StartTime><EndTime>{iso(net.detour_until)}</EndTime></ValidityPeriod>'
                f'<UnknownReason>roadworks</UnknownReason><Severity>normal</Severity><ReportType>incident</ReportType>'
                f'<Summary xml:lang="en">Route 22 detour at Heliopolis</Summary><Description xml:lang="en">Stop S203 is moved 200 m north for road works.</Description>'
                f'<Affects><Networks><AffectedNetwork><AffectedLine><LineRef>R22</LineRef></AffectedLine></AffectedNetwork></Networks>'
                f'<StopPoints><AffectedStopPoint><StopPointRef>S203</StopPointRef></AffectedStopPoint></StopPoints></Affects></PtSituationElement></Situations>')
    return _siri(f'<SituationExchangeDelivery version="2.0"><ResponseTimestamp>{iso(now)}</ResponseTimestamp>{body}</SituationExchangeDelivery>', now)


def service(net: Network, request: bytes) -> bytes:
    """Answer a SIRI ServiceRequest (request/response mode)."""
    r = request.decode("utf-8", "replace")
    if "VehicleMonitoringRequest" in r:
        line = r.split("<LineRef>")[1].split("</LineRef>")[0] if "<LineRef>" in r else None
        return siri_vm(net, line=line)
    if "StopMonitoringRequest" in r:
        return siri_sm(net, r.split("<MonitoringRef>")[1].split("</MonitoringRef>")[0])
    if "EstimatedTimetableRequest" in r:
        return siri_et(net)
    return siri_sx(net)


def feeds(net: Network | None = None, **auth) -> HttpFeeds:
    net = net or Network()
    pb, x = "application/x-protobuf", "application/xml"
    srv = HttpFeeds({"/gtfs-rt/vehicle-positions.pb": lambda q: (pb, gtfs_feed(net, "vehicles")),
                     "/gtfs-rt/trip-updates.pb": lambda q: (pb, gtfs_feed(net, "trips")),
                     "/gtfs-rt/alerts.pb": lambda q: (pb, gtfs_feed(net, "alerts")),
                     "/gtfs-rt/all.pb": lambda q: (pb, gtfs_feed(net, "all")),
                     "/siri/vm.xml": lambda q: (x, siri_vm(net, line=q.get("LineRef"))), "/siri/et.xml": lambda q: (x, siri_et(net)),
                     "/siri/sx.xml": lambda q: (x, siri_sx(net)), "/siri/sm.xml": lambda q: (x, siri_sm(net, q.get("MonitoringRef", "S105")))}, **auth)
    srv.post_routes["/siri/service"] = lambda body: (x, service(net, body))
    srv.network = net
    return srv


async def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--port", type=int, default=8091)
    args = ap.parse_args()
    srv = await feeds().start("0.0.0.0", args.port)
    print(f"Transit operator on {srv.url}: " + ", ".join(sorted(srv.routes)) + ", POST /siri/service")
    await asyncio.Event().wait()


if __name__ == "__main__":
    asyncio.run(main())
