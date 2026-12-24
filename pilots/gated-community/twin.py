"""The digital twin of Opcare Gardens: the model's values served by simulated devices on the protocols a real compound
uses, and the platform source configuration that reads them — both built from one point table, so they cannot drift.

    system (source)        protocol                 what it stands for on a real site
    gc-ami-electricity     MQTT JSON                smart-meter head-end publishing each villa's electricity meter
    gc-amr-water-gas       MQTT Sparkplug B         water and gas meter data concentrator, one device per villa
    gc-pump-station        OPC UA                   pump-station PLC: tanks, 3 booster pumps, analysers
    gc-utility-plc         Modbus TCP               inlet bulk meter and sewage lift station PLC
    gc-lighting            Modbus TCP               street-lighting gateway, one unit per feeder pillar
    gc-lv-meters           Modbus TCP               LV multifunction meters: T1, T2 and the large loads
    gc-mv-rtu              IEC 60870-5-104          11 kV intake and substation RTU: breakers, P, Q, V, f, energy, temperatures
    gc-bms                 BACnet/IP                clubhouse controller, mosque and school controllers behind it
    gc-solar               SunSpec (Modbus TCP)     rooftop PV inverters
    gc-lorawan             LoRaWAN (ChirpStack)     soil-moisture sensors, irrigation valve controllers, waste-bin sensors
    gc-access-control      REST (JSON)              gate and visitor management server
    gc-perimeter           MQTT JSON                fence intrusion panel
    gc-cam-*               ONVIF / RTSP             CCTV cameras (health, stream, motion events)
    gc-ev-chargers         OCPP 1.6J / 2.0.1        EV chargers (the connector is a proxy to the operator's CSMS)

    twin = Twin(); await twin.start(); twin.sources() -> configs; twin.model.incident("pump_trip", pump=1); await twin.stop()
"""
from __future__ import annotations

import asyncio
import json
import pathlib
import sys
import threading
import time
from dataclasses import dataclass, field
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any, Callable

HERE = pathlib.Path(__file__).resolve().parent
ROOT = HERE.parents[1]
for p in [HERE, ROOT / "tools" / "simulators", ROOT / "platform", ROOT / "edge", *sorted((ROOT / "connectors").iterdir())]:
    if p.is_dir() and str(p) not in sys.path:
        sys.path.append(str(p))

import community as C  # noqa: E402
from model import Model  # noqa: E402

SITE = C.SITE
NS = "urn:opcare:gated-community:ps1"
ACQ = {"batch_max_ms": 500, "integrity_s": 900, "request_timeout_ms": 3000}


@dataclass
class P:
    tag: str                       # without the site prefix
    dtype: str                     # bool int float string enum
    get: Callable[[dict], Any]     # value from the model's v
    addr: dict
    unit: str | None = None
    scaling: float | None = None   # gain of an integer register (value = raw x gain)

    def point(self) -> dict:
        d = {"tag_id": f"{SITE}.{self.tag}", "address": self.addr, "data_type": self.dtype}
        if self.unit:
            d["unit"] = self.unit
        if self.scaling:
            d["scaling"] = {"gain": self.scaling, "offset": 0}
        return d


@dataclass
class System:
    source_id: str
    name: str
    type: str
    points: list[P] = field(default_factory=list)
    connection: dict = field(default_factory=dict)
    acquisition: dict = field(default_factory=dict)

    def config(self) -> dict:
        return {"site": SITE, "source_id": self.source_id, "name": self.name, "type": self.type, "enabled": True,
                "connection": self.connection, "acquisition": {**ACQ, **self.acquisition}, "points": [p.point() for p in self.points]}


def _bool(x) -> bool:
    return bool(x)


class _AccessHandler(BaseHTTPRequestHandler):
    twin: "Twin" = None

    def do_GET(self):                     # noqa: N802
        if self.path.split("?")[0] != "/api/v1/gates":
            self.send_error(404)
            return
        g = self.twin.model.v["gates"]
        body = json.dumps({"site": "Opcare Gardens", "ts": int(time.time() * 1000),
                           "gates": [{"id": gid, **vals} for gid, vals in g.items()]}).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *a):            # quiet
        pass


class Twin:
    def __init__(self, community: C.Community | None = None, ami_period_s: float = 10.0, amr_period_s: float = 30.0,
                 lora_period_s: float = 60.0, cameras: bool = True, chargers: bool = True, model: Model | None = None):
        self.community = model.c if model else (community or C.build())
        self.model = model or Model(self.community)
        self.ami_period, self.amr_period, self.lora_period = ami_period_s, amr_period_s, lora_period_s
        self.with_cameras, self.with_chargers = cameras, chargers
        self.systems: dict[str, System] = {}
        self._tasks: list[asyncio.Task] = []
        self._last: dict = {}
        self.started = False

    # ------------------------------------------------------------------ lifecycle
    def pause(self) -> None:
        """Stop feeding the simulators (the values stay as they are): lets a test read a still snapshot."""
        for t in self._tasks:
            t.cancel()
        self._tasks = []

    def resume(self) -> None:
        if not self._tasks:
            self._tasks.append(asyncio.create_task(self._loop()))

    def publish_all(self) -> None:
        """Send every value once now (all meters, sensors and panels), as if every device reported at the same moment."""
        self.step(time.time(), 0)

    async def start(self) -> "Twin":
        from bacnet_device import BacnetSite
        from iec104_station import Iec104Station
        from modbus_sim import ModbusSimulator
        from mqtt_broker import MqttBroker
        from opcua_server import OpcUaServer

        self.broker = MqttBroker()
        self.broker_port = await self.broker.start()
        self.utility, self.lighting, self.meters, self.solar = ModbusSimulator(), ModbusSimulator(accept_writes=True), ModbusSimulator(), ModbusSimulator()
        self._light_writes = 0                   # the street-lighting gateway takes on / off writes to coil 0 (step 5.1)
        self.ports = {}
        for k in ("utility", "lighting", "meters", "solar"):
            self.ports[k] = await getattr(self, k).start()
        self.ua = OpcUaServer(namespace=NS)
        self.rtu = Iec104Station(cas=(1,))
        self.bms = BacnetSite(port=0, network=7)
        self._define()                                          # point table; registers / nodes / objects exist after this
        await self.ua.start()
        await self.rtu.start()
        await self.bms.start()
        _AccessHandler.twin = self
        self.http = ThreadingHTTPServer(("127.0.0.1", 0), _AccessHandler)
        threading.Thread(target=self.http.serve_forever, daemon=True).start()
        self.systems["gc-access-control"].connection["base_url"] = f"http://127.0.0.1:{self.http.server_address[1]}"
        self.systems["gc-pump-station"].connection["endpoint_url"] = self.ua.url
        self.systems["gc-mv-rtu"].connection["hosts"] = [{"host": "127.0.0.1", "port": self.rtu.port}]
        for d in self.systems["gc-bms"].connection["devices"]:
            d["port"] = self.bms.port
        if self.with_cameras:
            from onvif_camera import OnvifCamera
            self.cams = {}
            for cid, cname in C.CAMERAS:
                cam = OnvifCamera(name=cname, username="viewer", password="gc-view", width=640, height=360, fps=2, bitrate_kbps=256)
                await cam.start()
                self.cams[cid] = cam
                self.systems[f"gc-{cid}"].connection.update(host="127.0.0.1", onvif_port=cam.http_port)
        if self.with_chargers:
            from ocpp_sim import Charger, Csms
            self.csms = await Csms().start("127.0.0.1", 0)
            self.ocpp_port = _free_port()
            self.systems["gc-ev-chargers"].connection.update(bind_address="127.0.0.1", bind_port=self.ocpp_port, upstream={"url": self.csms.url})
            self.chargers = []
        self.step(time.time())
        self._tasks.append(asyncio.create_task(self._loop()))
        self.started = True
        return self

    def start_chargers(self) -> None:
        """Chargers connect to the OCPP connector's proxy port: call once the platform runs the gc-ev-chargers source."""
        if not self.with_chargers or self.chargers:
            return
        from ocpp_sim import Charger
        for _, cp, ver, kw in C.CHARGERS:
            self.chargers.append(Charger(cp, ver, connectors=1 if ver == "2.0.1" else 2, period_s=10, model="GC-DC50" if kw > 20 else "GC-AC22",
                                         power_kw=kw, session_every=20, session_len=10).start(f"ws://127.0.0.1:{self.ocpp_port}/ocpp"))

    async def stop(self) -> None:
        for t in self._tasks:
            t.cancel()
        await asyncio.gather(*self._tasks, return_exceptions=True)
        for ch in getattr(self, "chargers", []):
            ch.stop()
        if getattr(self, "csms", None):
            self.csms.stop()
        for cam in getattr(self, "cams", {}).values():
            await cam.stop()
        self.http.shutdown()
        await self.ua.stop()
        await self.rtu.stop()
        await self.bms.stop()
        for k in ("utility", "lighting", "meters", "solar"):
            await getattr(self, k).stop()
        await self.broker.stop()

    async def __aenter__(self):
        return await self.start()

    async def __aexit__(self, *exc):
        await self.stop()

    @classmethod
    def points_only(cls, model: Model | None = None, cameras: bool = True, chargers: bool = True) -> "Twin":
        """The point table without starting anything (for generating history): simulators are stand-ins."""
        t = cls(model=model, cameras=cameras, chargers=chargers)
        t.broker_port = 1
        t.ports = {"utility": 1, "lighting": 1, "meters": 1, "solar": 1}
        t.ua = t.rtu = t.bms = _Nothing()
        t._define()
        return t

    def sources(self) -> list[dict]:
        return [s.config() for s in self.systems.values() if (self.with_cameras or s.type != "camera") and (self.with_chargers or s.type != "ocpp")]

    def field_reading(self, tag_id: str):
        """What the device itself shows for a tag (its local display), from the last step: for the SAT (Gate 5)."""
        if not hasattr(self, "_points"):
            self._points = {f"{SITE}.{p.tag}": p for sys_ in self.systems.values() for p in sys_.points}
        p = self._points.get(tag_id)
        if p is None or not hasattr(self, "last_v"):
            return None
        try:
            return p.get(self.last_v)
        except (KeyError, IndexError, TypeError):
            return None

    def tag_count(self) -> int:
        return sum(len(c["points"]) for c in self.sources())

    # ------------------------------------------------------------------ the point table
    def _define(self) -> None:
        S = self.systems
        villas = self.community.villas

        # villa electricity (MQTT JSON), one topic per meter
        ami = S["gc-ami-electricity"] = System("gc-ami-electricity", "Villa electricity meters (AMI head-end, MQTT)", "mqtt",
                                               connection={"broker_url": f"mqtt://127.0.0.1:{self.broker_port}", "protocol_version": "5", "keepalive_s": 30,
                                                           "subscriptions": [{"topic_filter": "gc/ami/+/elec", "qos": 0}]})
        for vl in villas:
            for key, sig, dt, unit in (("kw", "elec-kw", "float", "kW"), ("kwh", "elec-kwh", "float", "kWh"), ("v", "elec-v", "float", "V"),
                                       ("pf", "elec-pf", "float", None), ("supply", "elec-supply", "bool", None)):
                ami.points.append(P(f"zone-{vl.zone}.{vl.id}.{sig}", dt, (lambda v, k=vl.id, key=key: v["villas"][k][key]),
                                    {"topic": f"gc/ami/{vl.id}/elec", "format": "json", "value_pointer": f"/{key}", "timestamp_pointer": "/ts",
                                     "timestamp_format": "epoch_ms"}, unit))
        # villa water and gas (Sparkplug B)
        amr = S["gc-amr-water-gas"] = System("gc-amr-water-gas", "Villa water and gas meters (data concentrator, Sparkplug B)", "mqtt",
                                             connection={"broker_url": f"mqtt://127.0.0.1:{self.broker_port}", "protocol_version": "5", "keepalive_s": 30,
                                                         "subscriptions": [{"topic_filter": "spBv1.0/gc-amr/#", "qos": 0}]})
        for vl in villas:
            for key, metric, sig, dt, unit in (("water_m3", "Water/Volume", "water-m3", "float", "m3"), ("water_lpm", "Water/Flow", "water-lpm", "float", "l/min"),
                                               ("leak", "Water/Leak", "water-leak", "bool", None), ("battery", "Battery", "meter-battery", "float", "%"),
                                               ("gas_m3", "Gas/Volume", "gas-m3", "float", "m3")):
                amr.points.append(P(f"zone-{vl.zone}.{vl.id}.{sig}", dt, (lambda v, k=vl.id, key=key: v["villas"][k][key]),
                                    {"format": "sparkplug_b", "group_id": "gc-amr", "edge_node_id": f"dcu-{vl.zone}", "device_id": vl.id, "metric": metric}, unit))

        # pump station (OPC UA)
        ps = S["gc-pump-station"] = System("gc-pump-station", "Pump station PS-1 PLC (OPC UA)", "opcua",
                                           connection={"endpoint_url": "", "security_policy": "None", "security_mode": "None"},
                                           acquisition={"default_scan_ms": 1000, "publishing_interval_ms": 500})
        def ua(tag, node, dt, get, unit=None):
            ps.points.append(P(tag, dt, get, {"node_id": f"nsu={NS};s=PS1.{node}"}, unit))
        ua("ps1.tank-1.level", "Tank1.Level", "float", lambda v: v["ps"]["tank1"], "%")
        ua("ps1.tank-2.level", "Tank2.Level", "float", lambda v: v["ps"]["tank2"], "%")
        ua("ps1.tank-low", "Tanks.LowLevel", "bool", lambda v: v["ps"]["tank_low"])
        ua("ps1.inflow", "Inlet.Flow", "float", lambda v: v["ps"]["inflow"], "m3/h")
        ua("ps1.outflow", "Header.Flow", "float", lambda v: v["ps"]["outflow"], "m3/h")
        ua("ps1.header-pressure", "Header.Pressure", "float", lambda v: v["ps"]["header_p"], "bar")
        ua("ps1.chlorine", "Analyser.FreeChlorine", "float", lambda v: v["ps"]["cl"], "mg/l")
        ua("ps1.turbidity", "Analyser.Turbidity", "float", lambda v: v["ps"]["turbidity"], "NTU")
        ua("ps1.station-power", "Station.Power", "float", lambda v: v["ps"]["kw"], "kW")
        ua("ps1.station-energy", "Station.Energy", "float", lambda v: v["ps"]["kwh"], "kWh")
        for i in range(C.PUMPS):
            n = i + 1
            g = lambda key, i=i: (lambda v: v["ps"]["pumps"][i][key])     # noqa: E731
            for sig, node, dt, key, unit in (("running", "RunStatus", "bool", "running", None), ("fault", "Trip", "bool", "fault", None),
                                             ("flow", "FlowRate", "float", "flow", "m3/h"), ("discharge-pressure", "OutletPressure", "float", "discharge_p", "bar"),
                                             ("suction-pressure", "InletPressure", "float", "suction_p", "bar"), ("motor-current", "MotorCurrent", "float", "current", "A"),
                                             ("power", "ActivePower", "float", "power", "kW"), ("speed", "VfdOutputFrequency", "float", "speed_hz", "Hz"),
                                             ("bearing-temp", "BearingTemp", "float", "bearing_t", "°C"), ("vibration", "VibrationVelocity", "float", "vibration", "mm/s"),
                                             ("run-hours", "OperatingHours", "float", "hours", "h"), ("energy", "EnergyTotal", "float", "kwh", "kWh")):
                ua(f"ps1.p{n}.{sig}", f"Pump{n}.{node}", dt, g(key), unit)
        for p in ps.points:
            node = p.addr["node_id"].split(";s=")[1]
            self.ua.add_variable(node, float(p.get(self.model.v)) if p.dtype != "bool" else bool(p.get(self.model.v)), folder="PS1")

        # inlet meter and sewage lift station (Modbus TCP)
        ut = S["gc-utility-plc"] = System("gc-utility-plc", "Inlet meter and sewage lift station PLC (Modbus TCP)", "modbus",
                                          connection={"transport": "tcp", "host": "127.0.0.1", "port": self.ports["utility"],
                                                      "devices": [{"id": "inlet", "unit_id": 1}, {"id": "sl1", "unit_id": 2}]},
                                          acquisition={"default_scan_ms": 2000})
        def mb(system, tag, dev, table, addr, enc, dt, get, unit=None, gain=None):
            a = {"device": dev, "table": table, "address": addr, "encoding": enc}
            pt = P(tag, dt, get, a, unit, scaling=gain)
            system.points.append(pt)
            return pt
        mb(ut, "water.inlet.flow", "inlet", "holding_register", 0, "float32", "float", lambda v: v["bulk"]["flow"], "m3/h")
        mb(ut, "water.inlet.total", "inlet", "holding_register", 2, "uint32", "float", lambda v: v["bulk"]["total"], "m3", 0.01)
        mb(ut, "water.inlet.pressure", "inlet", "holding_register", 4, "float32", "float", lambda v: v["bulk"]["pressure"], "bar")
        mb(ut, "sl1.wet-well-level", "sl1", "holding_register", 0, "float32", "float", lambda v: v["sewage"]["level"], "m")
        mb(ut, "sl1.p1.running", "sl1", "coil", 0, "bool", "bool", lambda v: v["sewage"]["p1"])
        mb(ut, "sl1.p2.running", "sl1", "coil", 1, "bool", "bool", lambda v: v["sewage"]["p2"])
        mb(ut, "sl1.high-level", "sl1", "coil", 2, "bool", "bool", lambda v: v["sewage"]["high"])
        mb(ut, "sl1.p1.motor-current", "sl1", "holding_register", 2, "float32", "float", lambda v: v["sewage"]["i1"], "A")
        mb(ut, "sl1.p2.motor-current", "sl1", "holding_register", 4, "float32", "float", lambda v: v["sewage"]["i2"], "A")
        mb(ut, "sl1.pumped-total", "sl1", "holding_register", 6, "uint32", "float", lambda v: v["sewage"]["total"], "m3", 0.01)
        mb(ut, "sl1.p1.fault", "sl1", "coil", 3, "bool", "bool", lambda v: v["sewage"]["f1"])
        mb(ut, "sl1.p2.fault", "sl1", "coil", 4, "bool", "bool", lambda v: v["sewage"]["f2"])
        ut.connection["devices"].append({"id": "irr-main", "unit_id": 3})
        mb(ut, "irrigation.main-meter.flow", "irr-main", "holding_register", 0, "float32", "float", lambda v: v["water_meters"]["irrigation"]["flow"], "m3/h")
        mb(ut, "irrigation.main-meter.total", "irr-main", "holding_register", 2, "uint32", "float", lambda v: v["water_meters"]["irrigation"]["total"], "m3", 0.01)

        # street lighting gateway (Modbus TCP, one unit per pillar)
        li = S["gc-lighting"] = System("gc-lighting", "Street-lighting gateway (Modbus TCP)", "modbus",
                                       connection={"transport": "tcp", "host": "127.0.0.1", "port": self.ports["lighting"],
                                                   "devices": [{"id": f"fp{i + 1:02d}", "unit_id": i + 1} for i in range(C.PILLARS)]},
                                       acquisition={"default_scan_ms": 5000})
        for i in range(C.PILLARS):
            d = f"fp{i + 1:02d}"
            g = lambda key, i=i: (lambda v: v["lighting"][i][key])     # noqa: E731
            mb(li, f"lighting.{d}.on", d, "coil", 0, "bool", "bool", g("on"))
            mb(li, f"lighting.{d}.photocell", d, "coil", 1, "bool", "bool", g("photocell"))
            mb(li, f"lighting.{d}.door-open", d, "coil", 2, "bool", "bool", g("door"))
            mb(li, f"lighting.{d}.power", d, "holding_register", 0, "float32", "float", g("kw"), "kW")
            mb(li, f"lighting.{d}.energy", d, "holding_register", 2, "uint32", "float", g("kwh"), "kWh", 0.1)

        # LV meters (Modbus TCP)
        lv = S["gc-lv-meters"] = System("gc-lv-meters", "LV multifunction meters (Modbus TCP)", "modbus",
                                        connection={"transport": "tcp", "host": "127.0.0.1", "port": self.ports["meters"], "devices": []},
                                        acquisition={"default_scan_ms": 2000})
        for uid, (mid, area, path) in enumerate((("t1", "ss1.t1-meter", ("tx", "t1")), ("t2", "ss2.t2-meter", ("tx", "t2"))), start=1):
            lv.connection["devices"].append({"id": mid, "unit_id": uid})
            g = lambda key, path=path: (lambda v: v[path[0]][path[1]][key])     # noqa: E731
            for addr, sig, key, unit in ((0, "p-total", "p", "kW"), (2, "q-total", "q", "kvar"), (4, "voltage-l1-l2", "v", "V"), (6, "current-l1", "i", "A"),
                                         (8, "pf", "pf", None), (10, "frequency", "hz", "Hz")):
                mb(lv, f"{area}.{sig}", mid, "holding_register", addr, "float32", "float", g(key), unit)
            mb(lv, f"{area}.energy-import", mid, "holding_register", 12, "uint32", "float", g("kwh"), "kWh", 0.1)
        for uid, (mid, key) in enumerate((("m-ps1", "pump_station"), ("m-club", "clubhouse"), ("m-mosque", "mosque"), ("m-school", "school"),
                                          ("m-lighting", "lighting"), ("m-ev", "ev")), start=3):
            lv.connection["devices"].append({"id": mid, "unit_id": uid})
            area = {"pump_station": "ps1", "clubhouse": "clubhouse", "mosque": "mosque", "school": "school", "lighting": "lighting", "ev": "ev"}[key]
            mb(lv, f"{area}.meter.p-total", mid, "holding_register", 0, "float32", "float", (lambda v, key=key: v["loads"][key]["kw"]), "kW")
            mb(lv, f"{area}.meter.energy-import", mid, "holding_register", 12, "uint32", "float", (lambda v, key=key: v["loads"][key]["kwh"]), "kWh", 0.1)
            if key == "clubhouse":                                     # two-way: the roof PV exports at times (step 3.1)
                mb(lv, f"{area}.meter.energy-export", mid, "holding_register", 14, "uint32", "float", (lambda v, key=key: v["loads"][key]["kwh_export"]), "kWh", 0.1)

        # MV intake and substations (IEC 104)
        rtu = S["gc-mv-rtu"] = System("gc-mv-rtu", "11 kV intake and substation RTU (IEC 104)", "iec104",
                                      connection={"hosts": [], "common_addresses": [1]},
                                      acquisition={"default_scan_ms": 1000, "gi_on_connect": True, "gi_period_s": 300, "counter_interrogation_period_s": 60})
        def ie(tag, ioa, typ, dt, get, unit=None):
            rtu.points.append(P(tag, dt, get, {"ca": 1, "ioa": ioa, "type": typ}, unit))
        ie("mv.intake.breaker", 2001, "M_DP_NA_1", "enum", lambda v: 2 if v["mv"]["breaker"] else 1)
        ie("mv.intake.p-total", 1001, "M_ME_NC_1", "float", lambda v: v["mv"]["p"], "kW")
        ie("mv.intake.q-total", 1002, "M_ME_NC_1", "float", lambda v: v["mv"]["q"], "kvar")
        ie("mv.intake.voltage", 1003, "M_ME_NC_1", "float", lambda v: v["mv"]["v"], "kV")
        ie("mv.intake.frequency", 1004, "M_ME_NC_1", "float", lambda v: v["mv"]["f"], "Hz")
        ie("mv.intake.energy-import", 3001, "M_IT_NA_1", "int", lambda v: int(v["mv"]["kwh"]), "kWh")
        for n, (t, ss) in enumerate((("t1", "ss1"), ("t2", "ss2"))):
            ie(f"{ss}.{t}.oil-temp", 1101 + 10 * n, "M_ME_NC_1", "float", (lambda v, t=t: v["tx"][t]["oil"]), "°C")
            ie(f"{ss}.{t}.winding-temp", 1102 + 10 * n, "M_ME_NC_1", "float", (lambda v, t=t: v["tx"][t]["wdg"]), "°C")
            ie(f"{ss}.{t}.load", 1103 + 10 * n, "M_ME_NC_1", "float", (lambda v, t=t: v["tx"][t]["load_pct"]), "%")
            ie(f"{ss}.{t}.breaker", 2101 + n, "M_DP_NA_1", "enum", lambda v: 2)
        for n, z in enumerate(C.ZONES):
            ss = "ss1" if z in C.T1_ZONES else "ss2"
            ie(f"{ss}.feeder-{z}.p-total", 1201 + n, "M_ME_NC_1", "float", (lambda v, z=z: v["feeders"][z]["p"]), "kW")
            ie(f"{ss}.feeder-{z}.energy-import", 3101 + n, "M_IT_NA_1", "int", (lambda v, z=z: int(v["feeders"][z]["kwh"])), "kWh")
        for p in rtu.points:
            self.rtu.add(1, p.addr["ioa"], p.addr["type"], p.get(self.model.v))

        # BMS (BACnet/IP): clubhouse controller, mosque and school behind it
        bms = S["gc-bms"] = System("gc-bms", "Clubhouse, mosque and school BMS (BACnet/IP)", "bacnet",
                                   connection={"devices": [{"id": "club", "host": "127.0.0.1", "device_instance": 100, "name": "Clubhouse controller"},
                                                           {"id": "mosque", "host": "127.0.0.1", "device_instance": 200, "network": 7, "mac": "02", "name": "Mosque controller"},
                                                           {"id": "school", "host": "127.0.0.1", "device_instance": 300, "network": 7, "mac": "03", "name": "School controller"}]},
                                   acquisition={"default_scan_ms": 5000, "cov": False})
        devs = {"club": self.bms.add_device(100, "Clubhouse controller"), "mosque": self.bms.add_device(200, "Mosque controller", routed_mac=2),
                "school": self.bms.add_device(300, "School controller", routed_mac=3)}
        inst = {"club": {"analog-input": 0, "binary-input": 0}, "mosque": {"analog-input": 0, "binary-input": 0}, "school": {"analog-input": 0, "binary-input": 0}}
        self._bacnet = []
        def bn(dev, tag, kind, get, unit=None, units_code=None, name=None):
            t = "binary-input" if kind == "bool" else "analog-input"
            inst[dev][t] += 1
            i = inst[dev][t]
            val = get(self.model.v)
            devs[dev].add(t, i, name or tag.split(".")[-1], (1 if val else 0) if t == "binary-input" else float(val), units=units_code)
            bms.points.append(P(tag, "bool" if t == "binary-input" else "float", get, {"device": dev, "object_type": t, "instance": i}, unit))
            self._bacnet.append((devs[dev].instance, t, i, get))
        for i in range(2):
            g = lambda key, i=i: (lambda v: v["club"]["chillers"][i][key])     # noqa: E731
            bn("club", f"clubhouse.chiller-{i + 1}.running", "bool", g("running"))
            bn("club", f"clubhouse.chiller-{i + 1}.alarm", "bool", g("alarm"))
            bn("club", f"clubhouse.chiller-{i + 1}.chws-temp", "float", g("chws"), "°C", 62)
            bn("club", f"clubhouse.chiller-{i + 1}.chwr-temp", "float", g("chwr"), "°C", 62)
            bn("club", f"clubhouse.chiller-{i + 1}.power", "float", g("kw"), "kW", 48)
            bn("club", f"clubhouse.chiller-{i + 1}.load-pct", "float", g("load_pct"), "%", 98)
        for i in range(4):
            g = lambda key, i=i: (lambda v: v["club"]["ahus"][i][key])     # noqa: E731
            bn("club", f"clubhouse.ahu-{i + 1}.fan-running", "bool", g("fan"))
            bn("club", f"clubhouse.ahu-{i + 1}.supply-air-temp", "float", g("sat"), "°C", 62)
            bn("club", f"clubhouse.ahu-{i + 1}.return-air-temp", "float", g("rat"), "°C", 62)
            bn("club", f"clubhouse.ahu-{i + 1}.co2", "float", g("co2"), "ppm", 96)
        bn("club", "clubhouse.pool.pump-running", "bool", lambda v: v["club"]["pool"]["pump"])
        bn("club", "clubhouse.pool.water-temp", "float", lambda v: v["club"]["pool"]["temp"], "°C", 62)
        bn("club", "clubhouse.pool.chlorine", "float", lambda v: v["club"]["pool"]["cl"], "mg/l", 95)
        bn("club", "clubhouse.pool.ph", "float", lambda v: v["club"]["pool"]["ph"], "pH", 95)
        for i in range(2):
            bn("club", f"clubhouse.lift-{i + 1}.in-service", "bool", (lambda v, i=i: v["club"]["lifts"][i]["in_service"]))
            bn("club", f"clubhouse.lift-{i + 1}.fault", "bool", (lambda v, i=i: v["club"]["lifts"][i]["fault"]))
            bn("club", f"clubhouse.lift-{i + 1}.floor", "float", (lambda v, i=i: v["club"]["lifts"][i]["floor"]), None, 95)
        bn("club", "clubhouse.fire-panel.alarm", "bool", lambda v: v["club"]["fire"]["alarm"])
        bn("club", "clubhouse.fire-panel.fault", "bool", lambda v: v["club"]["fire"]["fault"])
        bn("club", "clubhouse.fire-panel.zones-in-alarm", "float", lambda v: v["club"]["fire"]["zones_in_alarm"], None, 95)
        for i in range(4):
            bn("club", f"clubhouse.lighting-zone-{i + 1}.on", "bool", (lambda v, i=i: v["club"]["lighting"][i]))
        bn("club", "clubhouse.weather.outdoor-temp", "float", lambda v: v["temp"], "°C", 62)      # roof weather station (step 3.2)
        for b in ("mosque", "school"):
            bn(b, f"{b}.hvac.running", "bool", (lambda v, b=b: v[b]["ac_on"]))
            bn(b, f"{b}.hall-temp", "float", (lambda v, b=b: v[b]["temp"]), "°C", 62)
        bn("school", "school.occupied", "bool", lambda v: v["school"]["occupied"])
        for b, dev in (("clubhouse", "club"), ("mosque", "mosque"), ("school", "school")):
            key = "club" if b == "clubhouse" else b
            bn(dev, f"{b}.water-meter.flow", "float", (lambda v, key=key: v["water_meters"][key]["flow"]), "m3/h", 135)
            bn(dev, f"{b}.water-meter.total", "float", (lambda v, key=key: v["water_meters"][key]["total"]), "m3", 80)

        # solar (SunSpec)
        so = S["gc-solar"] = System("gc-solar", "Rooftop PV inverters (SunSpec)", "sunspec",
                                    connection={"transport": "tcp", "host": "127.0.0.1", "port": self.ports["solar"],
                                                "devices": [{"id": sid, "name": nm, "unit_id": n + 1} for n, (sid, nm, _) in enumerate(C.SOLAR)]},
                                    acquisition={"default_scan_ms": 5000})
        for sid, _, _ in C.SOLAR:
            area = "clubhouse" if sid == "pv-club" else "school"
            for pt, sig, dt, key, unit in (("W", "ac-power", "float", "w", "W"), ("WH", "energy", "float", "wh", "Wh"), ("St", "state", "string", "state", None),
                                           ("TmpCab", "cabinet-temp", "float", "tcab", "°C")):
                so.points.append(P(f"{area}.{sid}.{sig}", dt, (lambda v, sid=sid, key=key: v["solar"][sid][key]), {"device": sid, "model": 103, "point": pt}, unit))

        # LoRaWAN (ChirpStack integration on the broker)
        lw = S["gc-lorawan"] = System("gc-lorawan", "Irrigation and waste sensors (LoRaWAN, ChirpStack)", "lorawan",
                                      connection={"source": "chirpstack", "broker_url": f"mqtt://127.0.0.1:{self.broker_port}",
                                                  "chirpstack": {"application_ids": [LORA_APP]}, "devices": []},
                                      acquisition={"default_scan_ms": 1000, "offline_after_s": 3600})
        self.lora = []
        def lora(dev_id, name, eui, fields):
            lw.connection["devices"].append({"id": dev_id, "name": name, "dev_eui": eui})
            self.lora.append((dev_id, name, eui, fields))
            for fld, tag, dt, get, unit in fields:
                lw.points.append(P(tag, dt, get, {"device": dev_id, "field": fld}, unit))
        for i in range(C.SOIL_SENSORS):
            g = lambda key, i=i: (lambda v: v["soil"][i][key])     # noqa: E731
            lora(f"soil-{i + 1:02d}", f"Soil moisture {i + 1}", f"A84041000000{0x100 + i:04X}",
                 [("moisture", f"irrigation.soil-{i + 1:02d}.moisture", "float", g("moisture"), "%"),
                  ("temperature", f"irrigation.soil-{i + 1:02d}.temp", "float", g("temp"), "°C"), ("battery", f"irrigation.soil-{i + 1:02d}.battery", "float", g("battery"), "V")])
        for i in range(C.IRRIGATION_ZONES):
            g = lambda key, i=i: (lambda v: v["irrigation"][i][key])     # noqa: E731
            lora(f"valve-{i + 1:02d}", f"Irrigation valve zone {i + 1}", f"A84041000000{0x200 + i:04X}",
                 [("open", f"irrigation.zone-{i + 1:02d}.valve-open", "bool", g("open"), None), ("flow", f"irrigation.zone-{i + 1:02d}.flow", "float", g("flow"), "m3/h")])
        for i in range(C.BINS):
            g = lambda key, i=i: (lambda v: v["bins"][i][key])     # noqa: E731
            lora(f"bin-{i + 1:02d}", f"Waste bin {i + 1}", f"A84041000000{0x300 + i:04X}",
                 [("fill", f"waste.bin-{i + 1:02d}.fill", "float", g("fill"), "%"), ("temperature", f"waste.bin-{i + 1:02d}.temp", "float", g("temp"), "°C"),
                  ("battery", f"waste.bin-{i + 1:02d}.battery", "float", g("battery"), "V")])

        # access control (REST)
        ac = S["gc-access-control"] = System("gc-access-control", "Gates and visitor management (REST API)", "rest",
                                             connection={"base_url": "", "auth": "none", "timeout_ms": 5000},
                                             acquisition={"default_scan_ms": 5000, "requests": [{"id": "gates", "path": "/api/v1/gates", "scan_ms": 5000}]})
        for gid in ("gate-1", "gate-2"):
            for key, sig, dt in (("barrier", "barrier", "string"), ("entries_today", "entries-today", "int"), ("exits_today", "exits-today", "int"),
                                 ("visitors_inside", "visitors-inside", "int"), ("last_plate", "last-plate", "string"), ("last_event", "last-event", "string"),
                                 ("online", "online", "bool"), ("barrier_fault", "barrier-fault", "bool"), ("cycle_time", "barrier-cycle-time", "float")):
                ac.points.append(P(f"{gid}.{sig}", dt, (lambda v, gid=gid, key=key: v["gates"][gid][key]),
                                   {"request": "gates", "pointer": f"/gates/[id={gid}]/{key}", "time_pointer": "/ts"}))
        # perimeter (MQTT JSON)
        pe = S["gc-perimeter"] = System("gc-perimeter", "Perimeter intrusion panel (MQTT)", "mqtt",
                                        connection={"broker_url": f"mqtt://127.0.0.1:{self.broker_port}", "protocol_version": "5", "keepalive_s": 30,
                                                    "subscriptions": [{"topic_filter": "gc/perimeter/#", "qos": 1}]})
        for i in range(C.PERIMETER_ZONES):
            for key in ("alarm", "tamper"):
                pe.points.append(P(f"perimeter.zone-{i + 1}.{key}", "bool", (lambda v, i=i, key=key: v["perimeter"][i][key]),
                                   {"topic": f"gc/perimeter/zone/{i + 1}", "format": "json", "value_pointer": f"/{key}"}))
        for key, dt, unit in (("armed", "bool", None), ("mains", "bool", None), ("battery_v", "float", "V")):
            pe.points.append(P(f"perimeter.panel.{key.replace('_', '-')}", dt, (lambda v, key=key: v["perimeter_panel"][key]),
                               {"topic": "gc/perimeter/panel", "format": "json", "value_pointer": f"/{key}"}, unit))
        # cameras (ONVIF / RTSP)
        for cid, cname in C.CAMERAS:
            cam = S[f"gc-{cid}"] = System(f"gc-{cid}", cname, "camera",
                                          connection={"host": "127.0.0.1", "onvif": True, "onvif_port": 0, "username": "viewer", "password_ref": "gc-camera-password",
                                                      "rtsp_transport": "tcp"},
                                          acquisition={"default_scan_ms": 5000})
            for metric, dt, unit in (("online", "bool", None), ("fps", "float", "fps")):
                cam.points.append(P(f"cctv.{cid}.{metric}", dt, lambda v: None, {"metric": metric}, unit))
            cam.points.append(P(f"cctv.{cid}.motion", "bool", lambda v: None, {"metric": "onvif_event", "topic": "tns1:VideoSource/MotionAlarm"}))
        # EV chargers (OCPP proxy)
        ev = S["gc-ev-chargers"] = System("gc-ev-chargers", "EV chargers (OCPP proxy)", "ocpp",
                                          connection={"bind_port": 9000, "path_prefix": "/ocpp", "upstream": {"url": "ws://127.0.0.1:1/ocpp"},
                                                      "devices": [{"id": did, "name": f"{'DC' if kw > 20 else 'AC'} charger {did[-1]}", "charge_point_id": cp}
                                                                  for did, cp, _, kw in C.CHARGERS]}, acquisition={})
        for did, _, _, _ in C.CHARGERS:
            ev.points += [P(f"ev.{did}.status", "string", lambda v: None, {"device": did, "connector": 1, "field": "status"}),
                          P(f"ev.{did}.power", "float", lambda v: None, {"device": did, "connector": 1, "measurand": "Power.Active.Import"}, "W"),
                          P(f"ev.{did}.energy", "float", lambda v: None, {"device": did, "connector": 1, "measurand": "Energy.Active.Import.Register", "factor": 0.001}, "kWh")]

    # ------------------------------------------------------------------ feeding the simulators
    async def _loop(self) -> None:
        n = 0
        while True:
            await asyncio.sleep(1.0)
            try:
                self.step(time.time(), n)
            except Exception as exc:                            # the twin keeps running
                print(f"twin step: {exc!r}", file=sys.stderr)
            n += 1

    def _take_writes(self) -> None:
        """Writes the street-lighting gateway accepted since the last step: coil 0 of a pillar's unit switches it."""
        for uid, _fc, start, values in self.lighting.writes[self._light_writes:]:
            if start == 0:
                self.model.light_override[uid - 1] = bool(values[0])
        self._light_writes = len(self.lighting.writes)

    def step(self, now: float, n: int = 0) -> None:
        self._take_writes()
        v = self.model.step(now)
        self.last_v = v
        self._feed_modbus(v)
        self._feed_ua(v)
        self._feed_rtu(v)
        for inst, t, i, get in self._bacnet:
            val = get(v)
            self.bms.set(inst, t, i, (1 if val else 0) if t == "binary-input" else float(val))
        self._feed_solar(v)
        first = n == 0
        for idx, vl in enumerate(self.community.villas):                 # each meter reports once a period, spread over it
            if first or (n + idx) % max(1, int(self.ami_period)) == 0:
                x = v["villas"][vl.id]
                self.broker.publish(f"gc/ami/{vl.id}/elec", json.dumps({"ts": int(now * 1000), **{k: x[k] for k in ("kw", "kwh", "v", "pf", "supply")}}))
        self._feed_sparkplug(v, now, first, n)
        if first or n in (5, 15) or n % max(1, int(self.lora_period)) == 0:     # early repeats: connectors that subscribed late
            self._feed_lora(v)
        for i, z in enumerate(v["perimeter"]):
            if first or n in (5, 15) or n % 30 == 0 or self._last.get(f"pz{i}") != z:     # early repeats: late subscribers
                self.broker.publish(f"gc/perimeter/zone/{i + 1}", json.dumps(z), qos=1)
                self._last[f"pz{i}"] = dict(z)
        if first or n in (5, 15) or n % 30 == 0:
            self.broker.publish("gc/perimeter/panel", json.dumps(v["perimeter_panel"]), qos=1)
        if hasattr(self, "cams"):
            moving = v["gates"]["gate-1"]["barrier"] == "open"
            if self._last.get("motion") != moving:
                self.cams["cam-gate-1"].event("tns1:VideoSource/MotionAlarm", moving)
                self._last["motion"] = moving

    def _feed_modbus(self, v) -> None:
        for sim, sid in ((self.utility, "gc-utility-plc"), (self.lighting, "gc-lighting"), (self.meters, "gc-lv-meters")):
            s = self.systems[sid]
            units = {d["id"]: d["unit_id"] for d in s.connection["devices"]}
            for p in s.points:
                a, val = p.addr, p.get(v)
                uid = units[a["device"]]
                if a["table"] == "coil":
                    sim.set_bit(uid, "coil", a["address"], bool(val))
                elif a["encoding"] == "float32":
                    sim.set_value(uid, "holding_register", a["address"], ">f", float(val))
                else:
                    sim.set_value(uid, "holding_register", a["address"], ">I", int(round(float(val) / (p.scaling or 1))) & 0xFFFFFFFF)

    def _feed_ua(self, v) -> None:
        for p in self.systems["gc-pump-station"].points:
            val = p.get(v)
            key = p.addr["node_id"]
            if self._last.get(key) != val:
                self.ua.set(key.split(";s=")[1], bool(val) if p.dtype == "bool" else float(val))
                self._last[key] = val

    def _feed_rtu(self, v) -> None:
        for p in self.systems["gc-mv-rtu"].points:
            val = p.get(v)
            key = ("rtu", p.addr["ioa"])
            old = self._last.get(key)
            if old is None or (abs(val - old) > (0.002 * max(1.0, abs(old))) if p.dtype == "float" else val != old):
                self.rtu.set(1, p.addr["ioa"], val)
                self._last[key] = val

    def _feed_solar(self, v) -> None:
        from sunspec_sim import encode_model
        for n, (sid, name, kwp) in enumerate(C.SOLAR, start=1):
            x = v["solar"][sid]
            w = x["w"]
            a = round(w / (3 * 231) * 100)
            common = encode_model(1, {"Mn": "Opcare Solar", "Md": f"SPV-{int(kwp)}K", "Opt": "twin", "Vr": "3.2.1", "SN": f"GC-{sid.upper()}", "DA": n})
            inv = encode_model(103, {"A": a * 3, "AphA": a, "AphB": a, "AphC": a, "A_SF": -2, "PPVphAB": 4001, "PPVphBC": 3998, "PPVphCA": 4003,
                                     "PhVphA": 2311, "PhVphB": 2308, "PhVphC": 2312, "V_SF": -1, "W": w // 10, "W_SF": 1, "Hz": 5000, "Hz_SF": -2,
                                     "VA": w // 10, "VA_SF": 1, "VAr": 0, "VAr_SF": 1, "PF": 1000 if w else 0, "PF_SF": -1,
                                     "WH": int(x["wh"] // 10), "WH_SF": 1, "DCA": round(w / 650 * 10), "DCA_SF": -1, "DCV": 6500, "DCV_SF": -1,
                                     "DCW": w // 10, "DCW_SF": 1, "TmpCab": round(x["tcab"] * 10), "TmpSnk": None, "Tmp_SF": -1,
                                     "St": 4 if x["state"] == "MPPT" else 2, "Evt1": 0, "Evt2": 0})
            self.solar.set_regs(n, "holding_register", 40000, [0x5375, 0x6E53] + common + inv + [0xFFFF, 0])

    def _feed_sparkplug(self, v, now, first, n) -> None:
        from mqtt_connector import sparkplug as SP
        ts = int(now * 1000)
        metrics = (("Water/Volume", SP.DOUBLE, "water_m3"), ("Water/Flow", SP.FLOAT, "water_lpm"), ("Water/Leak", SP.BOOLEAN, "leak"),
                   ("Battery", SP.FLOAT, "battery"), ("Gas/Volume", SP.DOUBLE, "gas_m3"))
        if first or n % 600 == 0:                                   # births: once at start and every 10 minutes
            self._spseq = {}
            for z in C.ZONES:
                self.broker.publish(f"spBv1.0/gc-amr/NBIRTH/dcu-{z}", SP.encode([SP.encode_metric("bdSeq", SP.UINT64, 0)], timestamp=ts, seq=0))
                self._spseq[z] = 0
            for vl in self.community.villas:
                x = v["villas"][vl.id]
                self._spseq[vl.zone] = (self._spseq[vl.zone] + 1) % 256
                self.broker.publish(f"spBv1.0/gc-amr/DBIRTH/dcu-{vl.zone}/{vl.id}",
                                    SP.encode([SP.encode_metric(m, t, x[k], timestamp=ts) for m, t, k in metrics], timestamp=ts, seq=self._spseq[vl.zone]))
            return
        for idx, vl in enumerate(self.community.villas):
            if (n + idx) % max(1, int(self.amr_period)) == 0:
                x = v["villas"][vl.id]
                self._spseq[vl.zone] = (self._spseq[vl.zone] + 1) % 256
                self.broker.publish(f"spBv1.0/gc-amr/DDATA/dcu-{vl.zone}/{vl.id}",
                                    SP.encode([SP.encode_metric(m, t, x[k], timestamp=ts) for m, t, k in metrics], timestamp=ts, seq=self._spseq[vl.zone]))

    def _feed_lora(self, v) -> None:
        import base64
        import random
        for dev_id, name, eui, fields in self.lora:
            obj = {f: (bool(get(v)) if dt == "bool" else get(v)) for f, _, dt, get, _ in fields}
            self._fcnt = getattr(self, "_fcnt", {})
            self._fcnt[eui] = self._fcnt.get(eui, 0) + 1
            m = {"deduplicationId": f"{random.getrandbits(64):016x}", "time": time.strftime("%Y-%m-%dT%H:%M:%S.000000Z", time.gmtime()),
                 "deviceInfo": {"tenantId": "52f14cd4-c6f1-4fbd-8f87-4025e1d49242", "tenantName": "Opcare Gardens", "applicationId": LORA_APP,
                                "applicationName": "gc-sensors", "deviceProfileName": name.split(" ")[0], "deviceName": name, "devEui": eui, "tags": {}},
                 "devAddr": eui[-8:], "adr": True, "dr": 5, "fCnt": self._fcnt[eui], "fPort": 2, "confirmed": False,
                 "data": base64.b64encode(json.dumps(obj).encode()[:51]).decode(), "object": obj,
                 "rxInfo": [{"gatewayId": "0016c001ff10gc01", "uplinkId": 1, "rssi": -96, "snr": 6.5, "channel": 1, "location": {}, "context": "Y3R4",
                             "metadata": {"region_config_id": "eu868"}}],
                 "txInfo": {"frequency": 868100000, "modulation": {"lora": {"bandwidth": 125000, "spreadingFactor": 7, "codeRate": "CR_4_5"}}}}
            self.broker.publish(f"application/{LORA_APP}/device/{eui}/event/up", json.dumps(m))


LORA_APP = "8a1f0c52-2f0b-4c71-9a3e-6b0d4f1e9c21"


def _free_port() -> int:
    import socket
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    port = s.getsockname()[1]
    s.close()
    return port



class _Nothing:
    """Stand-in for a simulator when only the point table is wanted."""
    instance = 0

    def __getattr__(self, name):
        return lambda *a, **k: _Nothing()
