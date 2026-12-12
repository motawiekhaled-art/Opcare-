"""One-command demo of the Opcare DAQ platform: simulated substation meters -> Modbus connector -> platform -> browser.

    pip install starlette uvicorn jsonschema referencing
    python tools/demo/run_demo.py            # then open the printed URL

Everything runs in one process: the Modbus simulator (real TCP), the real Modbus connector inside the real
SDK runtime, the platform services, SQLite storage and the web API/GUI. The in-memory bus stands in for
Mosquitto, and the edge agent starts a connector for every configured source. Meter 2 of the substation drops
off the network every 90 s for 20 s (--no-faults turns this off), to show quality, state and event handling.

More simulated devices are NOT configured at start: add them yourself on the Sources > New source screen
(the screen offers their addresses) to try the configuration flow:
  - "Pump Station West"            Modbus TCP PLC (Energy & Utilities or Industrial PLC > Modbus TCP)
  - "Server room switch" and "UPS"  SNMP agents, v2c community "public" or SNMPv3 (IT & Network > SNMP);
                                    the switch also sends linkDown/linkUp traps to UDP port 10162
  - "GNSS and weather station"     UDP telegrams: NMEA 0183, JSON and syslog (IoT Sensors > UDP datagrams)
  - "Water meters and solar plant"  an MQTT broker with smart water meters (JSON) and a Sparkplug B edge node
                                    with three inverters (IoT Sensors or Energy > MQTT / Sparkplug B)
"""
from __future__ import annotations

import argparse
import asyncio
import math
import pathlib
import random
import secrets
import socket
import json
import urllib.request
import webbrowser
import sys
import tempfile
import time
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

ROOT = pathlib.Path(__file__).resolve().parents[2]
for p in ("platform", "edge", "connectors/sdk-python", "connectors/modbus", "connectors/udp", "connectors/snmp", "connectors/mqtt",
          "connectors/opcua", "connectors/dnp3", "connectors/iec61850", "connectors/iec104", "connectors/bacnet", "connectors/camera",
          "connectors/sql", "connectors/rest", "connectors/file", "connectors/hl7", "connectors/astm", "connectors/sdc", "connectors/fhir",
          "connectors/knx", "connectors/lon", "connectors/enip", "connectors/profinet",
          "connectors/s7", "connectors/melsec", "connectors/fins", "connectors/coap", "connectors/lwm2m", "connectors/amqp",
          "connectors/dlms", "connectors/iec62056", "connectors/mbus", "connectors/wmbus",
          "connectors/hart", "connectors/wits0", "connectors/witsml", "connectors/etp", "connectors/opcda",
          "connectors/can", "connectors/nmea2000", "connectors/ais", "connectors/teltonika", "connectors/ocpp", "connectors/sunspec",
          "connectors/flow", "connectors/websocket", "connectors/grpc", "connectors/mtconnect", "connectors/iolink", "connectors/datex2", "connectors/transit", "connectors/surveillance", "connectors/redfish", "connectors/ipmi", "connectors/prometheus", "connectors/netconf", "connectors/srt", "connectors/lorawan", "connectors/zigbee", "connectors/ble", "connectors/matter", "connectors/gigevision", "connectors/dicom", "connectors/webrtc", "tools/simulators"):
    sys.path.insert(0, str(ROOT / p))

import uvicorn  # noqa: E402

from daq_platform.accounts import Accounts  # noqa: E402
from daq_platform.api import create_app  # noqa: E402
from daq_platform.bus import InMemoryBus  # noqa: E402
from daq_platform.services import Platform  # noqa: E402
from daq_platform.store import Store  # noqa: E402
from edge_agent import LocalAgent  # noqa: E402
from modbus_connector import ModbusConnector  # noqa: E402
from modbus_sim import ModbusSimulator  # noqa: E402
from mqtt_broker import MqttBroker  # noqa: E402
from mqtt_connector import MqttConnector  # noqa: E402
from mqtt_connector import sparkplug as SP  # noqa: E402
from snmp_connector import SnmpConnector  # noqa: E402
from snmp_connector.ber import INTEGER, OCTET_STRING, VarBind  # noqa: E402
from snmp_connector.messages import UsmUser  # noqa: E402
from snmp_sim import SnmpAgent, standard_mib, ups_mib  # noqa: E402
from udp_connector import UdpConnector  # noqa: E402
from dnp3_connector import Dnp3Connector  # noqa: E402
from iec61850_connector import Iec61850Connector  # noqa: E402
from iec61850_server import Iec61850Server  # noqa: E402
from dnp3_outstation import Dnp3Outstation  # noqa: E402
from iec104_connector import Iec104Connector  # noqa: E402
from bacnet_connector import BacnetConnector  # noqa: E402
from camera_connector import CameraConnector  # noqa: E402
from onvif_camera import OnvifCamera  # noqa: E402
from rest_api import RestApi  # noqa: E402
from rest_connector import RestConnector  # noqa: E402
from file_connector import FileConnector  # noqa: E402
from sql_connector import SqlConnector  # noqa: E402
from hl7_connector import Hl7Connector  # noqa: E402
from hl7_gateway import Hl7Gateway  # noqa: E402
from astm_connector import AstmConnector  # noqa: E402
from astm_analyzer import AstmAnalyzer  # noqa: E402
from sdc_connector import SdcConnector  # noqa: E402
from sdc_connector import soap as sdc_soap  # noqa: E402
from sdc_monitor import SdcMonitor  # noqa: E402
from fhir_connector import FhirConnector  # noqa: E402
from fhir_server import FhirServer  # noqa: E402
from knx_connector import KnxConnector  # noqa: E402
from knx_gateway import KnxGateway  # noqa: E402
from lon_connector import LonConnector  # noqa: E402
from lon_router import LonRouter  # noqa: E402
from enip_connector import EnipConnector  # noqa: E402
from logix_plc import LogixPlc  # noqa: E402
from profinet_connector import ProfinetConnector  # noqa: E402
from profinet_connector import dcp as pn_dcp  # noqa: E402
from profinet_device import ProfinetDevices  # noqa: E402
from s7_connector import S7Connector  # noqa: E402
from s7_plc import S7Plc  # noqa: E402
from melsec_connector import MelsecConnector  # noqa: E402
from melsec_plc import MelsecPlc  # noqa: E402
from fins_connector import FinsConnector  # noqa: E402
from fins_plc import FinsPlc  # noqa: E402
from coap_connector import CoapConnector  # noqa: E402
from coap_device import CoapDevice  # noqa: E402
from lwm2m_connector import Lwm2mConnector  # noqa: E402
from lwm2m_device import Lwm2mDevice  # noqa: E402
from amqp_connector import AmqpConnector  # noqa: E402
from amqp_broker import AmqpBroker  # noqa: E402
from dlms_connector import DlmsConnector  # noqa: E402
from dlms_meter import AK as DLMS_AK, EK as DLMS_EK, DlmsMeter  # noqa: E402
from iec62056_connector import Iec62056Connector  # noqa: E402
from iec62056_meter import Iec62056Line  # noqa: E402
from mbus_connector import MbusConnector  # noqa: E402
from mbus_meters import MbusSegment  # noqa: E402
from wmbus_connector import WmbusConnector  # noqa: E402
from wmbus_meters import WATER_KEY, WmbusAir  # noqa: E402
from hart_connector import HartConnector  # noqa: E402
from hart_devices import HartIpServer, SerialLoop, default_devices as hart_devices  # noqa: E402
from wits0_connector import Wits0Connector  # noqa: E402
from witsml_connector import WitsmlConnector  # noqa: E402
from etp_connector import EtpConnector  # noqa: E402
from opcda_connector import OpcdaConnector  # noqa: E402
from drilling_rig import PASSWORD as RIG_PASSWORD, USER as RIG_USER, WitsFeed, WitsmlStore  # noqa: E402
from etp_store import TIME_LOG as ETP_TIME_LOG, EtpStore  # noqa: E402
from opc_classic import HDA_PROGID as OPC_HDA_PROGID, PROGID as OPC_PROGID, Plant as OpcPlant, SimBackend as OpcSimBackend  # noqa: E402
from can_connector import CanConnector  # noqa: E402
from nmea2000_connector import Nmea2000Connector  # noqa: E402
from ais_connector import AisConnector  # noqa: E402
from teltonika_connector import TeltonikaConnector  # noqa: E402
from vehicle_bus import DBC_TEXT, VehicleBus  # noqa: E402
from marine_sim import AisFeed, NmeaNetwork  # noqa: E402
from teltonika_sim import Tracker  # noqa: E402
from ocpp_connector import OcppConnector  # noqa: E402
from sunspec_connector import SunSpecConnector  # noqa: E402
from ocpp_sim import Charger, Csms  # noqa: E402
from sunspec_sim import SunSpecDevices  # noqa: E402
from wind_turbine import LD as WTG_LD, WindTurbine  # noqa: E402
from flow_connector import FlowConnector  # noqa: E402
from websocket_connector import WebSocketConnector  # noqa: E402
from grpc_connector import GrpcConnector  # noqa: E402
from mtconnect_connector import MTConnectConnector  # noqa: E402
from iolink_connector import IoLinkConnector  # noqa: E402
from mtconnect_agent import MTConnectAgent, ShdrAdapter  # noqa: E402
from iolink_master import IoTCoreMaster, iodd as iolink_iodd  # noqa: E402
from datex2_connector import Datex2Connector  # noqa: E402
from transit_connector import TransitConnector  # noqa: E402
from surveillance_connector import SurveillanceConnector  # noqa: E402
import ntcip_devices  # noqa: E402
import traffic_centre  # noqa: E402
import transit_operator  # noqa: E402
import aircraft_sim  # noqa: E402
from redfish_connector import RedfishConnector  # noqa: E402
from ipmi_connector import IpmiConnector  # noqa: E402
from prometheus_connector import PrometheusConnector  # noqa: E402
from netconf_connector import NetconfConnector  # noqa: E402
from redfish_bmc import RedfishBmc  # noqa: E402
from ipmi_bmc import IpmiBmc  # noqa: E402
import metrics_exporter  # noqa: E402
from netconf_device import NetconfDevice  # noqa: E402
from srt_connector import SrtConnector  # noqa: E402
from lorawan_connector import LoRaWanConnector  # noqa: E402
from zigbee_connector import ZigbeeConnector  # noqa: E402
from ble_connector import BleConnector  # noqa: E402
from matter_connector import MatterConnector  # noqa: E402
from gigevision_connector import GigEVisionConnector  # noqa: E402
from dicom_connector import DicomConnector  # noqa: E402
from webrtc_connector import WebRtcConnector  # noqa: E402
from srt_source import SrtSource  # noqa: E402
from gige_camera import GigeCamera  # noqa: E402
from dicom_node import Pacs, send_images  # noqa: E402
from whep_server import WhepServer  # noqa: E402
import ble_network  # noqa: E402
import lorawan_network  # noqa: E402
import matter_fabric  # noqa: E402
import zigbee_network  # noqa: E402
from opcua_machines import Machines as UaMachines  # noqa: E402
from flow_exporter import FlowExporter  # noqa: E402
from ws_feed import WsFeed  # noqa: E402
from gnmi_target import GnmiTarget  # noqa: E402
from grpc_service import PlantService  # noqa: E402
from file_servers import S3Server  # noqa: E402

OPC_BRIDGE_EDGE = "opc-host-01"

COAP_PSK = "6f70636172652d707368617265642d6b"
LWM2M_PSK = "6f70636172652d6c776d326d2d6b6579"


async def keep_registered(make) -> None:
    """A simulated LwM2M device that registers again (new DTLS handshake) whenever the server forgets it or restarts."""
    while True:
        dev = make()
        try:
            await dev.start()
            await asyncio.gather(dev.tasks[0])
        except asyncio.CancelledError:
            await dev.stop(deregister=False)
            raise
        except Exception:                                            # noqa: BLE001 — no server yet, or it went away
            pass
        await dev.stop(deregister=False)
        await asyncio.sleep(5)


async def amqp_feed(broker: AmqpBroker) -> None:
    """Plant messages: line 1 and chiller on the 'plant' topic exchange (0-9-1), meter readings in the 'meters' queue (1.0)."""
    t0 = time.time()
    while True:
        t = time.time() - t0
        broker.publish("plant", "line1.filler.status", json.dumps({"speed": round(118 + 6 * math.sin(t / 60), 1), "running": int(t / 120) % 5 != 4,
                                                                    "bottles": int(t * 2), "ts": datetime.now(timezone.utc).isoformat()}))
        broker.publish("plant", "utilities.chiller.meter", json.dumps({"kw": round(84 + 9 * math.sin(t / 90), 1), "kwh": round(152000 + t * 0.024, 1)}),
                       {"headers": {"meter": "chiller-1"}})
        broker.publish("plant", "utilities.boiler.temp", f"{78 + 2 * math.sin(t / 45):.1f}")
        if len(broker.queues["meters"].messages) < 200:
            broker.enqueue("meters", json.dumps({"meter": "bldg-b", "kwh": round(48000 + t * 0.011, 2), "pf": 0.94}), {"headers": {"meter": "bldg-b"}})
        await asyncio.sleep(2)

KNX_DEMO_TAGS = [
    {"name": "room-101-temp", "address": {"group_address": "1/1/1", "dpt": "9.001"}, "data_type": "float", "unit": "°C"},
    {"name": "room-101-setpoint", "address": {"group_address": "1/1/2", "dpt": "9.001"}, "data_type": "float", "unit": "°C"},
    {"name": "office-lights", "address": {"group_address": "0/0/1", "dpt": "1.001"}, "data_type": "bool"},
    {"name": "blinds-position", "address": {"group_address": "2/1/1", "dpt": "5.001"}, "data_type": "float", "unit": "%"},
    {"name": "floor-power", "address": {"group_address": "3/0/2", "dpt": "14.056"}, "data_type": "float", "unit": "W"},
    {"name": "floor-energy", "address": {"group_address": "3/0/1", "dpt": "13.013", "read": "poll"}, "data_type": "int", "unit": "kWh"}]
from bacnet_device import BacnetSite  # noqa: E402
from iec104_station import Iec104Station  # noqa: E402
from opcua_connector import OpcUaConnector  # noqa: E402
from opcua_server import OpcUaServer  # noqa: E402
from opcare_connector_sdk import SchemaValidator  # noqa: E402
from opcare_connector_sdk.testing import find_schemas  # noqa: E402

SITE, SOURCE = "ss-giza-220kv", "modbus-mcc-01"
DEMO_ADMIN_PASSWORD = "Opcare@2026"


PUMP_TAGS = [   # what the "Pump Station West" simulator offers; shown on the configuration screen
    {"name": "flow", "address": {"table": "holding_register", "address": 0, "encoding": "float32"}, "data_type": "float", "unit": "m3/h"},
    {"name": "discharge-pressure", "address": {"table": "holding_register", "address": 2, "encoding": "float32"}, "data_type": "float", "unit": "bar"},
    {"name": "reservoir-level", "address": {"table": "holding_register", "address": 4, "encoding": "uint16"}, "data_type": "float", "unit": "m",
     "scaling": {"gain": 0.01, "offset": 0}},
    {"name": "water-temp", "address": {"table": "holding_register", "address": 5, "encoding": "int16"}, "data_type": "float", "unit": "degC",
     "scaling": {"gain": 0.1, "offset": 0}},
    {"name": "pump-1-running", "address": {"table": "coil", "address": 0, "encoding": "bool"}, "data_type": "bool"},
    {"name": "pump-2-running", "address": {"table": "coil", "address": 1, "encoding": "bool"}, "data_type": "bool"},
    {"name": "run-hours", "address": {"table": "holding_register", "address": 10, "encoding": "uint32"}, "data_type": "int", "unit": "h"},
]


async def drive_pump_station(sim: ModbusSimulator) -> None:
    hours, t0 = 18_240, time.time()
    while True:
        t = time.time() - t0
        p2 = (t // 120) % 2 == 1                        # second pump joins every other two minutes
        flow = (310 if p2 else 165) + 12 * math.sin(t / 15) + random.uniform(-2, 2)
        sim.set_value(1, "holding_register", 0, ">f", flow)
        sim.set_value(1, "holding_register", 2, ">f", 4.2 + (0.6 if p2 else 0) + random.uniform(-0.05, 0.05))
        sim.set_regs(1, "holding_register", 4, [round((6.5 - 0.8 * math.sin(t / 300)) * 100), round((24 + math.sin(t / 200)) * 10)])
        sim.set_bit(1, "coil", 0, True)
        sim.set_bit(1, "coil", 1, p2)
        hours += 1 if random.random() < 0.01 else 0
        sim.set_value(1, "holding_register", 10, ">I", hours)
        await asyncio.sleep(1)


SNMP_V3_DEMO = {"username": "opcare-ro", "auth_protocol": "SHA-256", "auth_password": "opcare-auth-2026",
                "priv_password": "opcare-priv-2026"}
TRAP_PORT = 10162


async def drive_switch_traps(switch: SnmpAgent) -> None:
    """Port 4 of the demo switch flaps every 45 s: ifOperStatus changes and a linkDown/linkUp trap is sent."""
    up = True
    while True:
        await asyncio.sleep(45)
        up = not up
        switch.set("1.3.6.1.2.1.2.2.1.8.4", INTEGER, 1 if up else 2)
        try:
            switch.send_trap("127.0.0.1", TRAP_PORT, "1.3.6.1.6.3.1.1.5.4" if up else "1.3.6.1.6.3.1.1.5.3",
                             [VarBind("1.3.6.1.2.1.2.2.1.1.4", INTEGER, 4),
                              VarBind("1.3.6.1.2.1.2.2.1.2.4", OCTET_STRING, b"GigabitEthernet1/0/4")])
        except OSError:
            pass


async def drive_udp_station(port: int) -> None:
    """GNSS receiver + weather station pushing NMEA 0183 and JSON every second, and a firewall syslog now and then."""
    def nmea(body: str) -> str:
        c = 0
        for ch in body:
            c ^= ord(ch)
        return f"${body}*{c:02X}\r\n"
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    sock.bind(("127.0.0.1", 0))
    t0, n = time.time(), 0
    try:
        while True:
            t = time.time() - t0
            utc = time.strftime("%H%M%S", time.gmtime())
            lat = 2959.8100 + 0.05 * math.sin(t / 60)            # Maadi, Cairo: 29°59.81' N 31°15.42' E
            lon = 3115.4200 + 0.05 * math.cos(t / 60)
            knots = max(0.0, 4 + 3 * math.sin(t / 20) + random.uniform(-0.2, 0.2))
            msgs = [nmea(f"GPRMC,{utc}.00,A,{lat:.4f},N,{lon:09.4f},E,{knots:.1f},{(t * 3) % 360:.1f},"
                         f"{time.strftime('%d%m%y', time.gmtime())},,,A")
                    + nmea(f"GPGGA,{utc}.00,{lat:.4f},N,{lon:09.4f},E,1,{9 + int(t / 30) % 3},0.9,{38 + math.sin(t / 50):.1f},M,15.0,M,,"),
                    json.dumps({"id": "ws-1", "ts": int(time.time() * 1000), "temp": round(27 + 3 * math.sin(t / 300), 2),
                                "humidity": round(40 + 10 * math.sin(t / 200), 1),
                                "wind": {"speed": round(max(0.0, 5 + 2 * math.sin(t / 15) + random.uniform(-0.5, 0.5)), 2),
                                         "dir": round((200 + 40 * math.sin(t / 90)) % 360)}})]
            if n % 30 == 15:
                msgs.append(f"<12>{time.strftime('%b %d %H:%M:%S')} fw-1 kernel: blocked port scan from 10.9.8.{n % 200}")
            for m in msgs:
                try:
                    sock.sendto(m.encode(), ("127.0.0.1", port))
                except OSError:                           # nobody listening yet (Windows may report it)
                    pass
            n += 1
            await asyncio.sleep(1)
    finally:
        sock.close()


class SolarEdgeNode:
    """Sparkplug B edge node 'solar/gw1' with inverters inv-1..inv-3; inv-3 drops off for 20 s every 2 minutes."""
    METRICS = {"Plant/Power": (1, SP.FLOAT), "Plant/Energy": (2, SP.DOUBLE), "Plant/Irradiance": (3, SP.FLOAT)}
    INV = {"Power": (0, SP.FLOAT), "Temperature": (1, SP.FLOAT), "Running": (2, SP.BOOLEAN), "Faults": (3, SP.INT32)}

    def __init__(self, broker: MqttBroker):
        self.b, self.seq, self.t0, self.energy, self.inv3_up = broker, 0, time.time(), 18_420.0, True

    def _seq(self) -> int:
        self.seq = (self.seq + 1) % 256
        return self.seq

    def values(self):
        t = time.time() - self.t0
        sun = max(0.0, math.sin(t / 600)) * 0.3 + 0.7
        inv = {i: 280 * sun * (1 + 0.03 * math.sin(t / 30 + i)) + random.uniform(-3, 3) for i in (1, 2, 3)}
        if not self.inv3_up:
            inv[3] = 0.0
        return t, sun, inv

    def births(self) -> None:
        t, sun, inv = self.values()
        now = int(time.time() * 1000)
        self.b.publish("spBv1.0/solar/NBIRTH/gw1", SP.encode([
            SP.encode_metric("bdSeq", SP.UINT64, 0),
            SP.encode_metric("Plant/Power", SP.FLOAT, sum(inv.values()), alias=1),
            SP.encode_metric("Plant/Energy", SP.DOUBLE, self.energy, alias=2),
            SP.encode_metric("Plant/Irradiance", SP.FLOAT, 950 * sun, alias=3)], timestamp=now, seq=0))
        self.seq = 0
        for i in (1, 2, 3):
            if i == 3 and not self.inv3_up:
                continue
            self.b.publish(f"spBv1.0/solar/DBIRTH/gw1/inv-{i}", SP.encode([
                SP.encode_metric("Power", SP.FLOAT, inv[i], alias=10 * i), SP.encode_metric("Temperature", SP.FLOAT, 38 + i, alias=10 * i + 1),
                SP.encode_metric("Running", SP.BOOLEAN, True, alias=10 * i + 2), SP.encode_metric("Faults", SP.INT32, 0, alias=10 * i + 3)],
                timestamp=now, seq=self._seq()))

    async def run(self) -> None:
        self.births()
        while True:
            await asyncio.sleep(2)
            t, sun, inv = self.values()
            now = int(time.time() * 1000)
            self.energy += sum(inv.values()) * 2 / 3600
            up = not (100 <= t % 120 < 120)
            if up != self.inv3_up:
                self.inv3_up = up
                if up:
                    self.births()
                else:
                    self.b.publish("spBv1.0/solar/DDEATH/gw1/inv-3", SP.encode([], timestamp=now, seq=self._seq()))
            self.b.publish("spBv1.0/solar/NDATA/gw1", SP.encode([
                SP.encode_metric(None, SP.FLOAT, sum(inv.values()), alias=1), SP.encode_metric(None, SP.DOUBLE, round(self.energy, 3), alias=2),
                SP.encode_metric(None, SP.FLOAT, round(950 * sun, 1), alias=3)], timestamp=now, seq=self._seq()))
            for i in (1, 2, 3):
                if i == 3 and not self.inv3_up:
                    continue
                self.b.publish(f"spBv1.0/solar/DDATA/gw1/inv-{i}", SP.encode([
                    SP.encode_metric(None, SP.FLOAT, round(inv[i], 2), alias=10 * i),
                    SP.encode_metric(None, SP.FLOAT, round(38 + i + 6 * sun + random.uniform(-0.3, 0.3), 1), alias=10 * i + 1)],
                    timestamp=now, seq=self._seq()))


WL_NWK, WL_APP = "2b7e151628aed2a6abf7158809cf4f3c", "000102030405060708090a0b0c0d0e0f"
WL_BINDKEY = "231d39c1d7cc1ab1aee224cd096db932"


class Wireless:
    """The farm's wireless IoT: LoRaWAN devices (ChirpStack feed and two packet-forwarder gateways), a Zigbee2MQTT bridge and a
    Phoscon gateway, BLE tags heard by a Ruuvi Gateway and a Theengs gateway (all on the demo broker), and a Matter Server with
    a Thread border router."""

    async def start(self, broker: MqttBroker) -> "Wireless":
        self.broker = broker
        self.cs = lorawan_network.ChirpStackFeed(broker)
        self.lora = [lorawan_network.LoraDevice("cold-room-1", "70b3d57ed0050a01", "26011f01", WL_NWK, WL_APP, base_temp=4.0),
                     lorawan_network.LoraDevice("tank-2", "70b3d57ed0050a02", "26011f02", WL_NWK, WL_APP, base_temp=28.0, rssi=-112, snr=-4.5, sf=11),
                     lorawan_network.LoraDevice("greenhouse", "70b3d57ed0050a03", "26011f03", WL_NWK, WL_APP, base_temp=24.0, rssi=-104, sf=10)]
        self.udp_port = pick_udp_port("127.0.0.1", 11700)
        self.z2m = zigbee_network.Z2mBridge(broker)
        self.z2m.announce()
        self.deconz = await zigbee_network.DeconzGateway().start("127.0.0.1", pick_port("127.0.0.1", 18090))
        self.tags = ble_network.fleet()
        self.ruuvi_gw, self.theengs = ble_network.RuuviGateway(broker), ble_network.TheengsGateway(broker)
        self.matter = await matter_fabric.MatterServer().start("127.0.0.1", pick_port("127.0.0.1", 15580))
        self.otbr = await matter_fabric.Otbr().start("127.0.0.1", pick_port("127.0.0.1", 18081))
        self.fwd = await lorawan_network.PacketForwarder(("127.0.0.1", self.udp_port), "0016c001ff10a235").start()
        self.task = asyncio.create_task(self.run())
        return self

    async def run(self) -> None:
        n = 0
        while True:
            n += 1
            if n % 10 == 1:
                for d in self.lora:
                    self.cs.uplink(d, skip=1 if random.random() < 0.03 else 0)
                    self.fwd.uplink(d)
                self.cs.status(self.lora[0], battery=87.0)
                self.fwd.stat()
            if n % 5 == 0:
                self.z2m.report()
            self.ruuvi_gw.hear(self.tags["fridge"], rssi=-80 + random.randint(-3, 3))
            self.theengs.hear(self.tags["fridge"], rssi=-63 + random.randint(-3, 3))
            self.ruuvi_gw.hear(self.tags["ruuvi"])
            self.theengs.hear(self.tags["pallet"], rssi=-66 + random.randint(-4, 4))
            self.ruuvi_gw.hear(self.tags["eddy"])
            if n % 3 == 0:
                self.tags["door"].door_open = random.random() < 0.15
                self.ruuvi_gw.hear(self.tags["door"])
            if n % 15 == 0:
                t = time.monotonic()
                await self.matter.update(11, "1/1026/0", round(2150 + 120 * math.sin(t / 60)))
                await self.matter.update(12, "1/144/8", round(745000 + 30000 * math.sin(t / 15)))
                await self.matter.update(14, "3/1026/0", round(-1820 + 30 * math.sin(t / 80)))
            await asyncio.sleep(1)

    async def stop(self) -> None:
        self.task.cancel()
        self.fwd.close()
        self.deconz.stop()
        self.matter.stop()
        self.otbr.stop()


def pick_udp_port(host: str, preferred: int) -> int:
    import socket as _s
    for port in (preferred, 0):
        s = _s.socket(_s.AF_INET, _s.SOCK_DGRAM)
        try:
            s.bind((host, port))
            return s.getsockname()[1]
        except OSError:
            continue
        finally:
            s.close()
    return preferred


async def drive_water_meters(broker: MqttBroker) -> None:
    """Smart water meters publishing JSON every 2 s on meters/<id>/telemetry (QoS 1), status retained."""
    totals = {101: 15_230.0, 102: 8_901.5, 103: 22_014.2, 104: 3_405.9}
    for m in totals:
        broker.publish(f"meters/{m}/status", "online", retain=True)
    t0 = time.time()
    while True:
        t = time.time() - t0
        for m in totals:
            flow = max(0.0, (6 + m % 7) * (1 + 0.4 * math.sin(t / 45 + m)) + random.uniform(-0.2, 0.2))
            totals[m] += flow * 2 / 3600
            broker.publish(f"meters/{m}/telemetry", json.dumps({
                "id": m, "ts": int(time.time() * 1000), "flow": round(flow, 2), "total": round(totals[m], 3),
                "pressure": round(3.1 + 0.2 * math.sin(t / 60 + m), 2), "battery": 92 - m % 5, "valve": "open"}), qos=1)
        await asyncio.sleep(2)


def free_udp(host: str, wanted: int) -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
        try:
            s.bind((host, wanted))
            return wanted
        except OSError:
            s.bind((host, 0))
            return s.getsockname()[1]


OPCUA_DEMO = {"username": "operator", "password": "OpcUa@2026"}
WS_DEMO_TOKEN, GNMI_DEMO_PASSWORD, GRPC_DEMO_TOKEN = "feed-2026", "Gnmi@2026", "mes-2026"
IOLINK_DEMO_PASSWORD = "IoLink@2026"
TRANSIT_DEMO_KEY = "bus-2026"
FEEDER_RTU = {"analog_input": [("Ia", 182.0), ("Ib", 179.5), ("Ic", 184.2), ("Vab", 11.02), ("Vbc", 11.05), ("Vca", 10.98),
                               ("P", 3.21), ("Q", 0.94), ("PF", 0.96), ("Freq", 50.0)],
              "binary_input": ["Trip", "EarthFault", "SF6Low", "LocalMode"],
              "double_bit_binary_input": ["CB", "Isolator"],
              "counter": [("kWhImport", 8_412_650), ("CBOperations", 1_284)]}


RELAY_SCL = ROOT / "tools" / "simulators" / "scl" / "feeder_relay.icd"


def feeder_relay(port: int) -> Iec61850Server:
    """Feeder 21 protection relay (IEC 61850 IED FDR21): measurements, breaker, overcurrent protection, two reports."""
    srv = Iec61850Server(RELAY_SCL, port=port)
    for name, v in (("TotW", 3.2), ("TotVAr", 0.9), ("Hz", 50.0)):
        srv.set(f"FDR21LD0/MMXU1.{name}.mag.f", "MX", v)
    for ph, v in (("phsA", 182.0), ("phsB", 179.6), ("phsC", 184.1)):
        srv.set(f"FDR21LD0/MMXU1.A.{ph}.cVal.mag.f", "MX", v)
        srv.set(f"FDR21LD0/MMXU1.PhV.{ph}.cVal.mag.f", "MX", 6.35)
    srv.set("FDR21LD0/XCBR1.Pos.stVal", "ST", [True, False])                  # closed (on)
    srv.set("FDR21LD0/XCBR1.OpCnt.stVal", "ST", 842)
    return srv


async def drive_relay(srv: Iec61850Server) -> None:
    """Load follows a curve; every 4 minutes an overcurrent pick-up, trip and breaker open, reclosed 15 s later."""
    t0, ops = time.time(), 842
    while True:
        await asyncio.sleep(1)
        t = time.time() - t0
        ph = t % 240
        fault, tripped = 150 <= ph < 152, 151 <= ph < 166
        load = 0.0 if tripped else 1 + 0.1 * math.sin(t / 80)
        srv.set("FDR21LD0/PTOC1.Str.general", "ST", fault)
        srv.set("FDR21LD0/PTOC1.Op.general", "ST", 151 <= ph < 152)
        pos = srv.get("FDR21LD0/XCBR1.Pos.stVal", "ST").bits
        if tripped and pos == [True, False]:
            srv.set("FDR21LD0/XCBR1.Pos.stVal", "ST", [False, True])
            ops += 1
            srv.set("FDR21LD0/XCBR1.OpCnt.stVal", "ST", ops)
        elif not tripped and pos == [False, True]:
            srv.set("FDR21LD0/XCBR1.Pos.stVal", "ST", [True, False])
            ops += 1
            srv.set("FDR21LD0/XCBR1.OpCnt.stVal", "ST", ops)
        srv.set("FDR21LD0/MMXU1.TotW.mag.f", "MX", round(3.2 * load + random.uniform(-0.01, 0.01), 3))
        srv.set("FDR21LD0/MMXU1.TotVAr.mag.f", "MX", round(0.9 * load + random.uniform(-0.01, 0.01), 3))
        srv.set("FDR21LD0/MMXU1.Hz.mag.f", "MX", round(50 + random.uniform(-0.02, 0.02), 3))
        for phs, base in (("phsA", 182.0), ("phsB", 179.6), ("phsC", 184.1)):
            amps = (base * 9 if fault else base * load) + random.uniform(-0.5, 0.5)
            srv.set(f"FDR21LD0/MMXU1.A.{phs}.cVal.mag.f", "MX", round(max(amps, 0.0), 1))
            srv.set(f"FDR21LD0/MMXU1.PhV.{phs}.cVal.mag.f", "MX", round(6.35 + random.uniform(-0.02, 0.02) + (-0.8 if fault else 0), 3))


GATEWAY_104 = [  # (ioa, type, value, name) of the substation gateway, common address 1
    (1001, "M_ME_NC_1", 66.1, "66 kV busbar voltage L1-L2 (kV)"), (1002, "M_ME_NC_1", 66.3, "66 kV busbar voltage L2-L3 (kV)"),
    (1003, "M_ME_NC_1", 65.9, "66 kV busbar voltage L3-L1 (kV)"), (1011, "M_ME_NC_1", 18.4, "Transformer T1 active power (MW)"),
    (1012, "M_ME_NC_1", 5.6, "Transformer T1 reactive power (MVAr)"), (1013, "M_ME_NC_1", 50.0, "Frequency (Hz)"),
    (1021, "M_ME_NB_1", 612, "Transformer T1 oil temperature (0.1 °C)"), (2001, "M_DP_NA_1", 2, "Incomer breaker Q0"),
    (2002, "M_DP_NA_1", 2, "Bus coupler breaker"), (2101, "M_SP_NA_1", False, "Buchholz alarm"),
    (2102, "M_SP_NA_1", False, "Overcurrent trip"), (2103, "M_SP_NA_1", False, "SF6 low pressure"),
    (2201, "M_ST_NA_1", 9, "Transformer T1 tap position"), (3001, "M_IT_NA_1", 1_284_400, "Transformer T1 energy import (kWh)")]


REST_DEMO_KEY = "opcare-demo-key"


def demo_rest_api(port: int) -> RestApi:
    """Plant portal REST API (API key in the X-API-Key header): tanks, pumps and the site meter as JSON, the lab's
    tag list as CSV with decimal commas, and an alarm list."""
    return RestApi(port=port, auth="api_key", api_key=REST_DEMO_KEY)


async def drive_rest_api(api: RestApi) -> None:
    t0 = time.time()
    while True:
        await asyncio.sleep(5)
        k = time.time() - t0
        now = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%f")[:-3] + "Z"

        def step(s):
            s["tanks"][0].update(level_m=round(3.2 + 0.6 * math.sin(k / 120), 3), temp_c=round(21.5 + math.sin(k / 300), 2), updated=now)
            s["tanks"][1].update(level_m=round(1.8 + 0.4 * math.cos(k / 150), 3), updated=now)
            running = int(k // 240) % 2 == 0
            s["pumps"]["P102"].update(running=running, speed_rpm=1450 if running else 0)
            s["meter"].update(energy_kwh=round(s["meter"]["energy_kwh"] + 0.06, 2), power_kw=round(42 + 6 * math.sin(k / 60), 2),
                              ts=int(time.time() * 1000))
        api.set(step)
        with api.lock:
            api.tags = [("FIC101.PV", f"{42.5 + 3 * math.sin(k / 90):.2f}".replace(".", ","), "good", now),
                        ("TIC102.PV", f"{81.25 + math.sin(k / 200):.2f}".replace(".", ","), "good", now),
                        ("PIC103.PV", f"{6.1 + 0.2 * math.cos(k / 70):.2f}".replace(".", ","), "bad" if int(k // 300) % 3 == 2 else "good", now)]
            if int(k) % 180 < 5:
                api.alarms = (api.alarms + [{"id": len(api.alarms) + 1, "ts": now, "tag": "TIC102", "text": "High temperature", "priority": 2}])[-20:]


LAB_HEADER = "Laboratory results export\r\nsite;Cairo water plant\r\nsample;parameter;result;unit;time\r\n"


def write_lab_export(folder: pathlib.Path, n: int) -> None:
    when = datetime.now(ZoneInfo("Africa/Cairo"))                     # the LIMS writes Cairo local time
    stamp = when.strftime("%d.%m.%Y %H:%M:%S")
    rows = [(f"S-{n}", "pH", 7.1 + 0.05 * (n % 7), "-"), (f"S-{n}", "turbidity", 0.6 + 0.07 * (n % 5), "NTU"),
            (f"S-{n}", "chlorine", 0.45 + 0.03 * (n % 4), "mg/l")]
    text = LAB_HEADER + "".join(f"{s};{p};{f'{v:.2f}'.replace('.', ',')};{u};{stamp}\r\n" for s, p, v, u in rows)   # decimal commas
    tmp = folder / "lims" / f".results_{when:%Y%m%d_%H%M%S}.tmp"
    tmp.write_bytes(text.encode("utf-8-sig"))
    tmp.replace(folder / "lims" / f"results_{when:%Y%m%d_%H%M%S}.csv")    # appears complete


def demo_exports(folder: pathlib.Path) -> pathlib.Path:
    """A folder that a LIMS and a data logger export to: a new lab results file every 5 minutes, a logger file that
    grows every 10 s and rotates every 30 minutes, and a weather-station JSON file rewritten every minute."""
    for sub in ("lims", "logger"):
        (folder / sub).mkdir(parents=True, exist_ok=True)
    if not any((folder / "lims").glob("results_*.csv")):
        write_lab_export(folder, 1)
    return folder


async def drive_exports(folder: pathlib.Path) -> None:
    n, t0 = 1, time.time()
    log = folder / "logger" / "plc.log"
    while True:
        k = time.time() - t0
        if not log.exists() or int(k) % 1800 < 10 and log.stat().st_size > 2000:
            with open(log, "w", newline="") as f:
                f.write("ts,tag,value\n")
        with open(log, "a", newline="") as f:
            ts = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%f")[:-3] + "Z"
            f.write(f"{ts},FIC101,{40 + 4 * math.sin(k / 50):.2f}\n{ts},LIT201,{62 + 10 * math.cos(k / 400):.1f}\n")
        if int(k) % 60 < 10:
            (folder / "weather.json").write_text(json.dumps({"station": "WS-1 roof", "time": ts, "obs": [
                {"name": "temp", "value": round(24 + 5 * math.sin(k / 900), 1), "unit": "degC"},
                {"name": "humidity", "value": round(45 + 10 * math.cos(k / 700), 1), "unit": "%"},
                {"name": "wind", "value": round(3 + 2 * abs(math.sin(k / 300)), 1), "unit": "m/s"}]}))
        if int(k) % 300 < 10 and k > 10:
            n += 1
            write_lab_export(folder, n)
        await asyncio.sleep(10)


def demo_cameras(http_port: int, rtsp_port: int, discovery_port: int, rtsp2_port: int) -> tuple[OnvifCamera, OnvifCamera]:
    """Gate 1 camera (ONVIF, 1080p H.264, motion and gate-input events) and Loading bay camera (RTSP only, 720p)."""
    gate = OnvifCamera(http_port=http_port, rtsp_port=rtsp_port, discovery_port=discovery_port, name="Gate 1 camera",
                       manufacturer="Opcare", model="SIM-CAM 4K", username="viewer", password="viewer", fps=25, bitrate_kbps=2048)
    bay = OnvifCamera(rtsp_port=rtsp2_port, name="Loading bay camera", model="SIM-CAM 2MP", username="viewer", password="viewer",
                      width=1280, height=720, fps=15, bitrate_kbps=1024, events=False, path="/bay")
    return gate, bay


async def drive_cameras(gate: OnvifCamera, bay: OnvifCamera) -> None:
    """Motion at the gate every 90 s for 12 s; the gate input (barrier open) every 4 min for 30 s; the loading bay
    stream drops for 40 s every 8 minutes."""
    t0 = time.time()
    while True:
        await asyncio.sleep(1)
        t = time.time() - t0
        motion = t % 90 < 12
        if motion != gate.state["tns1:VideoSource/MotionAlarm"]:
            gate.event("tns1:VideoSource/MotionAlarm", motion)
            gate.event("tns1:RuleEngine/CellMotionDetector/Motion", motion)
        barrier = t % 240 > 210
        if barrier != gate.state["tns1:Device/Trigger/DigitalInput"]:
            gate.event("tns1:Device/Trigger/DigitalInput", barrier)
        bay.stream_up = not (t % 480 > 440)


def building_bms(port: int) -> BacnetSite:
    """Building A BMS: an AHU controller on BACnet/IP (device 1001) that is also the router to an MS/TP trunk
    (network 5) with two VAV boxes (MAC 12 and 13, devices 3012 and 3013), and a chiller plant controller."""
    site = BacnetSite(port=port, network=5)
    ahu = site.add_device(1001, "AHU-1 controller", model="Opcare demo AHU controller")
    ahu.add("analog-input", 1, "Supply air temperature", 14.2, units=62, cov_increment=0.2, description="AHU-1 supply air")
    ahu.add("analog-input", 2, "Return air temperature", 23.8, units=62, cov_increment=0.2)
    ahu.add("analog-input", 3, "Outside air temperature", 31.5, units=62, cov_increment=0.5)
    ahu.add("analog-value", 1, "Supply air setpoint", 14.0, units=62)
    ahu.add("analog-output", 1, "Chilled water valve", 42.0, units=98, cov_increment=1.0)
    ahu.add("analog-output", 2, "Supply fan speed", 75.0, units=98, cov_increment=1.0)
    ahu.add("binary-input", 1, "Supply fan status", 1, texts=("Running", "Stopped"))
    ahu.add("binary-input", 2, "Filter dirty alarm", 0, texts=("Dirty", "Clean"))
    ahu.add("multi-state-value", 1, "Operating mode", 2, states=["Off", "Occupied", "Unoccupied", "Night purge"])
    ahu.add("analog-value", 10, "Chiller plant power", 182.0, units=48, cov_increment=2.0, description="Chillers 1+2")
    for mac, inst, zone in ((12, 3012, 23.4), (13, 3013, 22.9)):
        vav = site.add_device(inst, f"VAV 3-{mac}", routed_mac=mac, model="Opcare demo VAV controller", max_apdu=480)
        vav.add("analog-input", 0, "Zone temperature", zone, units=62, cov_increment=0.2)
        vav.add("analog-value", 0, "Zone setpoint", 23.0, units=62)
        vav.add("analog-output", 0, "Damper position", 40.0, units=98, cov_increment=2.0)
        vav.add("analog-input", 1, "Airflow", 310.0, units=87, cov_increment=5.0)
    return site


async def drive_bms(site: BacnetSite) -> None:
    """Daily-like curve compressed into 10 minutes; the filter alarm comes every 7 minutes for 1 minute; every 9 minutes
    an operator overrides the fan speed for 40 s (status flag overridden)."""
    t0 = time.time()
    while True:
        await asyncio.sleep(2)
        t = time.time() - t0
        load = 0.5 + 0.5 * math.sin(t / 600 * 2 * math.pi)
        site.set(1001, "analog-input", 3, round(29 + 6 * load + random.uniform(-0.1, 0.1), 1))
        site.set(1001, "analog-output", 1, round(25 + 55 * load, 0))
        site.set(1001, "analog-input", 1, round(14 + random.uniform(-0.3, 0.3) + 0.8 * (1 - load), 1))
        site.set(1001, "analog-input", 2, round(23 + 1.5 * load + random.uniform(-0.1, 0.1), 1))
        site.set(1001, "analog-value", 10, round(120 + 140 * load + random.uniform(-2, 2), 0))
        site.set(1001, "binary-input", 2, 1 if t % 420 > 360 else 0, status=(t % 420 > 360, False, False, False))
        overridden = t % 540 > 500
        site.set(1001, "analog-output", 2, 100.0 if overridden else round(60 + 30 * load, 0), status=(False, False, overridden, False))
        for inst, base in ((3012, 23.4), (3013, 22.9)):
            site.set(inst, "analog-input", 0, round(base + 0.8 * load + random.uniform(-0.1, 0.1), 1))
            site.set(inst, "analog-output", 0, round(30 + 50 * load, 0))
            site.set(inst, "analog-input", 1, round(200 + 250 * load, 0))


def substation_gateway(port: int) -> Iec104Station:
    """A 66/11 kV substation gateway (IEC 104 station, common address 1): busbar, transformer, breakers, alarms, tap."""
    st = Iec104Station(cas=(1,), port=port)
    for ioa, typ, v, _ in GATEWAY_104:
        st.add(1, ioa, typ, v)
    return st


async def drive_gateway(st: Iec104Station) -> None:
    """Load follows a slow curve; the tap changer moves every 2 min; every 5 min an overcurrent trip opens the incomer
    breaker, which recloses 20 s later. Measurements are sent spontaneously when they change by more than a deadband."""
    t0, kwh = time.time(), 1_284_400
    sent: dict[int, float] = {}

    def send(ioa: int, v: float, band: float) -> None:
        if abs(v - sent.get(ioa, -1e9)) >= band:
            sent[ioa] = v
            st.set(1, ioa, v)
    while True:
        await asyncio.sleep(1)
        t = time.time() - t0
        tripped = 200 <= t % 300 < 220
        if tripped != (st.get(1, 2001) == 1):
            st.set(1, 2102, tripped)                              # overcurrent trip
            st.set(1, 2001, 1 if tripped else 2)                  # incomer open / reclosed
        tap = 9 + int(t // 120) % 3 - 1
        if tap != st.get(1, 2201):
            st.set(1, 2201, tap)
        load = 0 if tripped else 1 + 0.1 * math.sin(t / 120)
        for i, base in enumerate((66.1, 66.3, 65.9)):
            send(1001 + i, round(base + (tap - 9) * 0.6 + random.uniform(-0.05, 0.05), 2), 0.1)
        send(1011, round(18.4 * load + random.uniform(-0.05, 0.05), 2), 0.1)
        send(1012, round(5.6 * load + random.uniform(-0.02, 0.02), 2), 0.05)
        send(1013, round(50 + random.uniform(-0.02, 0.02), 3), 0.01)
        send(1021, round(612 + 30 * math.sin(t / 600)), 2)
        kwh += int(18.4 * load * 1000 / 3600)
        st.db[(1, 3001)].value = kwh                              # read by counter interrogation


def feeder_rtu(port: int) -> Dnp3Outstation:
    """An 11 kV feeder RTU (DNP3 outstation 10): currents, voltages, power, breaker and isolator, alarms, counters."""
    o = Dnp3Outstation(address=10, master=1, port=port)
    for i, (_, v) in enumerate(FEEDER_RTU["analog_input"]):
        o.add("analog_input", i, v, deadband=0.0)
    for i, _ in enumerate(FEEDER_RTU["binary_input"]):
        o.add("binary_input", i, False)
    for i, _ in enumerate(FEEDER_RTU["double_bit_binary_input"]):
        o.add("double_bit_binary_input", i, 2)                      # 2 = closed / on
    for i, (_, v) in enumerate(FEEDER_RTU["counter"]):
        o.add("counter", i, v)
    return o


async def drive_feeder(o: Dnp3Outstation) -> None:
    """Load follows a slow curve; every 3 minutes an earth fault trips the breaker, which recloses 20 s later."""
    t0, kwh, ops = time.time(), 8_412_650, 1_284
    while True:
        await asyncio.sleep(1)
        t = time.time() - t0
        tripped = 100 <= t % 180 < 120
        if tripped and o.db["double_bit_binary_input"][0].value == 2:
            o.set("binary_input", 1, True)                         # earth fault
            o.set("binary_input", 0, True)                         # protection trip
            o.set("double_bit_binary_input", 0, 1)                 # breaker open
            ops += 1
            o.set("counter", 1, ops)
        elif not tripped and o.db["double_bit_binary_input"][0].value == 1:
            o.set("binary_input", 1, False)
            o.set("binary_input", 0, False)
            o.set("double_bit_binary_input", 0, 2)                 # reclosed
            ops += 1
            o.set("counter", 1, ops)
        load = 0 if tripped else 1 + 0.12 * math.sin(t / 90)
        for i, base in enumerate((182.0, 179.5, 184.2)):
            o.set("analog_input", i, round(base * load + random.uniform(-0.8, 0.8), 1))
        for i, base in enumerate((11.02, 11.05, 10.98)):
            o.set("analog_input", 3 + i, round(base + random.uniform(-0.03, 0.03) + (0.12 if tripped else 0), 3))
        p = round(3.21 * load + random.uniform(-0.02, 0.02), 3)
        o.set("analog_input", 6, p)
        o.set("analog_input", 7, round(0.94 * load + random.uniform(-0.01, 0.01), 3))
        o.set("analog_input", 8, round(0.96 + random.uniform(-0.005, 0.005), 3) if load else 0.0)
        o.set("analog_input", 9, round(50 + random.uniform(-0.03, 0.03), 3))
        kwh += int(p * 1000 / 3600)
        o.set("counter", 0, kwh)


def bottling_line_server(port: int) -> OpcUaServer:
    """A bottling line PLC with an OPC UA server (as on an S7-1500 or through Kepware)."""
    srv = OpcUaServer("urn:opcare:demo:bottling-line", port=port, path="/line1",
                      policies=[("None", "None"), ("Basic256Sha256", "SignAndEncrypt"), ("Aes256_Sha256_RsaPss", "SignAndEncrypt")],
                      users={OPCUA_DEMO["username"]: OPCUA_DEMO["password"]}, anonymous=False,
                      product="Opcare demo · Bottling line 1 PLC")
    for ident, value, folder, name in (
            ("Line1.Filler.Speed", 18000.0, "Line1/Filler", "Speed"), ("Line1.Filler.Running", True, "Line1/Filler", "Running"),
            ("Line1.Filler.BottleCount", 1_250_400, "Line1/Filler", "BottleCount"),
            ("Line1.Filler.Mode", "AUTO", "Line1/Filler", "Mode"),
            ("Line1.Capper.Torque", 2.35, "Line1/Capper", "Torque"), ("Line1.Capper.RejectCount", 312, "Line1/Capper", "RejectCount"),
            ("Line1.Oven.Temperature", 182.0, "Line1/ShrinkOven", "Temperature"),
            ("Line1.Oven.Setpoint", 185.0, "Line1/ShrinkOven", "Setpoint"),
            ("Line1.Energy.ActivePower", 96.4, "Line1/Energy", "ActivePower"),
            ("Line1.Energy.TotalEnergy", 412_903.6, "Line1/Energy", "TotalEnergy")):
        srv.add_variable(ident, value, folder=folder, name=name)
    # the oven and the line's power are historized (OPC UA Historical Access): six hours of one-minute values
    now = datetime.now(timezone.utc)
    srv.historize("Line1.Oven.Temperature", [(now - timedelta(minutes=m), round(182 + 2.5 * math.sin(m / 17), 2)) for m in range(360, 0, -1)])
    srv.historize("Line1.Energy.ActivePower", [(now - timedelta(minutes=m), round(96 + 8 * math.sin(m / 23), 2)) for m in range(360, 0, -1)])
    return srv


async def drive_bottling_line(srv: OpcUaServer) -> None:
    """Changes the line's values every second; a short stop every few minutes."""
    count, rejects, energy, t0 = 1_250_400, 312, 412_903.6, time.time()
    while True:
        await asyncio.sleep(1)
        t = time.time() - t0
        running = (t % 300) > 20
        speed = (18000 + 600 * math.sin(t / 50) + random.uniform(-80, 80)) if running else 0.0
        count += int(speed / 3600)
        if running and random.random() < 0.08:
            rejects += 1
        power = (96 + 6 * math.sin(t / 40) + random.uniform(-1, 1)) if running else 18.5
        energy += power / 3600
        srv.set("Line1.Filler.Speed", round(speed, 1))
        srv.set("Line1.Filler.Running", running)
        srv.set("Line1.Filler.BottleCount", count)
        srv.set("Line1.Filler.Mode", "AUTO" if running else "STOPPED")
        srv.set("Line1.Capper.Torque", round(2.35 + random.uniform(-0.05, 0.05), 3) if running else 0.0)
        srv.set("Line1.Capper.RejectCount", rejects)
        srv.set("Line1.Oven.Temperature", round(182 + 2.5 * math.sin(t / 70) + random.uniform(-0.3, 0.3), 2))
        srv.set("Line1.Energy.ActivePower", round(power, 2))
        srv.set("Line1.Energy.TotalEnergy", round(energy, 2))


def pick_udp_port(host: str, wanted: int) -> int:
    """Use the wanted UDP port, or a free one if something else already uses it."""
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
        try:
            s.bind((host, wanted))
            return wanted
        except OSError:
            s.bind((host, 0))
            print(f"  UDP port {wanted} is busy; using {s.getsockname()[1]} instead.")
            return s.getsockname()[1]


def pick_port(host: str, wanted: int) -> int:
    """Use the wanted port, or a free one if something else already uses it."""
    with socket.socket() as s:
        try:
            s.bind((host, wanted))
            return wanted
        except OSError:
            s.bind((host, 0))
            print(f"  Port {wanted} is busy; using {s.getsockname()[1]} instead.")
            return s.getsockname()[1]


def demo_config(port: int) -> dict:
    hr = lambda dev, addr, enc, **kw: {"device": dev, "table": "holding_register", "address": addr,  # noqa: E731
                                       "encoding": enc, **kw}
    pts = [
        ("ss-giza.mcc01.incomer.p-total", "float", "kW", hr("incomer", 0, "float32"), None),
        ("ss-giza.mcc01.incomer.q-total", "float", "kvar", hr("incomer", 2, "float32"), None),
        ("ss-giza.mcc01.incomer.voltage-l1", "float", "V", hr("incomer", 4, "uint16"), 0.1),
        ("ss-giza.mcc01.incomer.current-l1", "float", "A", hr("incomer", 5, "uint16"), 0.1),
        ("ss-giza.mcc01.incomer.frequency", "float", "Hz", hr("incomer", 6, "uint16"), 0.01),
        ("ss-giza.mcc01.incomer.pf", "float", None, hr("incomer", 7, "int16"), 0.001),
        ("ss-giza.mcc01.incomer.energy-import", "int", "kWh", hr("incomer", 10, "uint32"), None),
        ("ss-giza.mcc01.incomer.overcurrent-alarm", "bool", None, hr("incomer", 12, "bit", bit=0), None),
        ("ss-giza.mcc01.incomer.breaker-closed", "bool", None,
         {"device": "incomer", "table": "coil", "address": 0, "encoding": "bool"}, None),
        ("ss-giza.mcc01.feeder-2.p-total", "float", "kW", hr("feeder-2", 0, "float32"), None),
        ("ss-giza.mcc01.feeder-2.current-l1", "float", "A", hr("feeder-2", 5, "uint16"), 0.1),
        ("ss-giza.mcc01.tr1.oil-temp", "float", "degC",
         {"device": "tr1-relay", "table": "input_register", "address": 100, "encoding": "int16"}, 0.1),
        ("ss-giza.mcc01.tr1.winding-temp", "float", "degC",
         {"device": "tr1-relay", "table": "input_register", "address": 101, "encoding": "int16"}, 0.1),
    ]
    points = []
    for tag, dt, unit, addr, gain in pts:
        p = {"tag_id": tag, "data_type": dt, "address": addr}
        if unit:
            p["unit"] = unit
        if gain:
            p["scaling"] = {"gain": gain, "offset": 0}
        if dt == "float":
            p["deadband"] = {"mode": "abs", "value": 0.05}
        points.append(p)
    return {"site": SITE, "source_id": SOURCE, "type": "modbus", "name": "MCC-01 energy meters",
            "connection": {"transport": "tcp", "host": "127.0.0.1", "port": port,
                           "devices": [{"id": "incomer", "unit_id": 1, "name": "Incomer meter"},
                                       {"id": "feeder-2", "unit_id": 2, "name": "Feeder 2 meter"},
                                       {"id": "tr1-relay", "unit_id": 3, "name": "Transformer 1 relay"}]},
            "acquisition": {"default_scan_ms": 1000, "batch_max_values": 500, "batch_max_ms": 500,
                            "integrity_s": 300, "request_timeout_ms": 800},
            "points": points}


async def drive_simulator(sim: ModbusSimulator, faults: bool) -> None:
    """Plausible, slowly changing substation values."""
    energy, t0 = 1_250_000, time.time()
    while True:
        t = time.time() - t0
        p = 420 + 60 * math.sin(t / 40) + random.uniform(-4, 4)
        q = 0.32 * p + random.uniform(-2, 2)
        v = 231.0 + 1.5 * math.sin(t / 25) + random.uniform(-0.3, 0.3)
        i = p * 1000 / (3 * v * 0.95)
        energy += int(p / 3600) or 1
        sim.set_value(1, "holding_register", 0, ">f", p)
        sim.set_value(1, "holding_register", 2, ">f", q)
        sim.set_regs(1, "holding_register", 4, [round(v * 10), round(i * 10), round((50 + random.uniform(-0.03, 0.03)) * 100),
                                                round(0.95 * 1000) + random.randint(-5, 5) & 0xFFFF])
        sim.set_value(1, "holding_register", 10, ">I", energy)
        sim.set_regs(1, "holding_register", 12, [1 if i > 700 else 0])
        sim.set_bit(1, "coil", 0, True)
        p2 = 180 + 25 * math.sin(t / 30 + 1)
        sim.set_value(2, "holding_register", 0, ">f", p2)
        sim.set_regs(2, "holding_register", 5, [round(p2 * 1000 / (3 * v * 0.93) * 10)])
        sim.set_value(3, "input_register", 100, ">h", round((62 + 4 * math.sin(t / 120)) * 10))
        sim.set_value(3, "input_register", 101, ">h", round((71 + 5 * math.sin(t / 110)) * 10))
        if faults:
            phase = t % 90
            if 60 <= phase < 80:
                sim.offline.add(2)
            else:
                sim.offline.discard(2)
        await asyncio.sleep(1)


def _read_api(url: str, token: str):
    req = urllib.request.Request(url, headers={"Authorization": f"Bearer {token}"})
    with urllib.request.urlopen(req, timeout=5) as r:
        return json.load(r)


async def self_test(base: str, token: str, seconds: int) -> bool:
    """Pass when every configured tag has a Good value and the source is running."""
    loop = asyncio.get_running_loop()
    end = loop.time() + seconds
    while loop.time() < end:
        await asyncio.sleep(1)
        try:
            tags = await asyncio.to_thread(_read_api, f"{base}/api/tags", token)
            sources = await asyncio.to_thread(_read_api, f"{base}/api/sources", token)
        except OSError:
            continue
        good = [t for t in tags if t["q"] == 192]
        mcc = [s for s in sources if s["source_id"] == SOURCE]
        if tags and len(good) == len(tags) and mcc and mcc[0]["state"] == "running":
            print(f"  SELF-TEST PASS: {len(good)} live values with good quality, source running", flush=True)
            return True
    print(f"  SELF-TEST FAIL: no complete set of good values within {seconds} s", flush=True)
    return False


async def main() -> int:
    ap = argparse.ArgumentParser(description="Opcare DAQ one-process demo")
    ap.add_argument("--port", type=int, default=8080)
    ap.add_argument("--host", default="127.0.0.1")
    ap.add_argument("--db", default=None, help="SQLite file (default: a temporary file)")
    ap.add_argument("--token", default=None, help="admin token (default: random)")
    ap.add_argument("--no-faults", action="store_true", help="do not take meter 2 offline periodically")
    ap.add_argument("--open", action="store_true", help="open the web browser when the demo is ready")
    ap.add_argument("--login-hint", action="store_true",
                    help="show the demo user name and password on the sign-in screen (demo links such as GitHub Codespaces)")
    ap.add_argument("--admin-user", default="admin", help="first admin user created when the database has no users")
    ap.add_argument("--admin-password", default=DEMO_ADMIN_PASSWORD, help="its password (change it after signing in)")
    ap.add_argument("--self-test", type=int, metavar="SECONDS", default=0,
                    help="check that live values arrive through the API, then exit (0 = pass); used by CI")
    args = ap.parse_args()
    args.port = pick_port(args.host, args.port)

    tmp = pathlib.Path(tempfile.mkdtemp(prefix="opcare-demo-"))
    token = args.token or secrets.token_urlsafe(18)
    tokens = {token: {"user": "khaled", "role": "admin"}, "viewer-demo": {"user": "control-room", "role": "viewer"}}

    sim = ModbusSimulator(strict=True)
    sim_port = await sim.start()
    sim_task = asyncio.create_task(drive_simulator(sim, not args.no_faults))
    await asyncio.sleep(0.2)

    pump = ModbusSimulator(strict=True)
    pump_port = await pump.start()
    pump_task = asyncio.create_task(drive_pump_station(pump))
    switch = SnmpAgent("public", users=[UsmUser(SNMP_V3_DEMO["username"], "authPriv", "SHA-256", SNMP_V3_DEMO["auth_password"],
                                                "AES", SNMP_V3_DEMO["priv_password"])])
    standard_mib(switch, "server-room-sw", "Opcare demo switch, 8 x 1 GbE", interfaces=8,
                 traffic=lambda i: int(125000 * (i * 7 % 10 + 1)))
    ups = SnmpAgent("public", users=list(switch.users.values()))
    standard_mib(ups, "ups-1", "Opcare demo UPS 10 kVA", interfaces=1)
    ups_mib(ups)
    switch_port, ups_port = await switch.start(), await ups.start()
    trap_task = asyncio.create_task(drive_switch_traps(switch))
    broker = MqttBroker()
    broker_port = await broker.start("127.0.0.1", pick_port("127.0.0.1", 18830))
    solar = SolarEdgeNode(broker)
    broker.on_subscribe = lambda f: solar.births() if f.startswith(("spBv1.0", "#")) else None   # as on reconnect of a host
    mqtt_tasks = [asyncio.create_task(solar.run()), asyncio.create_task(drive_water_meters(broker))]
    relay = feeder_relay(pick_port("127.0.0.1", 10102))
    await relay.start()
    relay_task = asyncio.create_task(drive_relay(relay))
    gate_cam, bay_cam = demo_cameras(pick_port("127.0.0.1", 18080), pick_port("127.0.0.1", 18554),
                                     pick_udp_port("127.0.0.1", 13702), pick_port("127.0.0.1", 18555))
    await gate_cam.start()
    await bay_cam.start()
    cams_task = asyncio.create_task(drive_cameras(gate_cam, bay_cam))
    bms = building_bms(pick_udp_port("127.0.0.1", 47808))
    await bms.start()
    bms_task = asyncio.create_task(drive_bms(bms))
    gateway = substation_gateway(pick_port("127.0.0.1", 12404))
    await gateway.start()
    gateway_task = asyncio.create_task(drive_gateway(gateway))
    rtu = feeder_rtu(pick_port("127.0.0.1", 20010))
    await rtu.start()
    rtu_task = asyncio.create_task(drive_feeder(rtu))
    opcua = bottling_line_server(pick_port("127.0.0.1", 48410))
    await opcua.start()
    opcua_task = asyncio.create_task(drive_bottling_line(opcua))
    rest = demo_rest_api(pick_port("127.0.0.1", 18088)).start()
    rest_task = asyncio.create_task(drive_rest_api(rest))
    exports = demo_exports(tmp / "exports")
    exports_task = asyncio.create_task(drive_exports(exports))
    udp_port = free_udp("127.0.0.1", 5514)
    udp_task = asyncio.create_task(drive_udp_station(udp_port))
    # medical: the monitor gateway and the analyzer push to the ports a new source listens on (they retry until then)
    hl7_port, astm_port = pick_port("127.0.0.1", 12575), pick_port("127.0.0.1", 15001)
    hl7_gw = Hl7Gateway(period_s=5)
    analyzer = AstmAnalyzer(period_s=30)
    med_tasks = [asyncio.create_task(hl7_gw.push_to("127.0.0.1", hl7_port)), asyncio.create_task(analyzer.send_to_host("127.0.0.1", astm_port))]
    sdc_mon = await SdcMonitor(port=pick_port("127.0.0.1", 16464), discovery_port=pick_udp_port("127.0.0.1", 13703), name="ICU Bed 1 monitor").start()
    sdc_soap.DISCOVERY = ("127.0.0.1", sdc_mon.discovery_port)          # the demo network: unicast discovery to the simulated monitor
    fhir = FhirServer(port=pick_port("127.0.0.1", 18089), auth="bearer", period_s=30).start()
    knx_gw = await KnxGateway(port=pick_udp_port("127.0.0.1", 13671), name="Floor 3 KNX IP router").start()
    lon_router = await LonRouter(port=pick_udp_port("127.0.0.1", 11628)).start()
    # PLCs: a ControlLogix (slot 0) and an SLC 5/05 on EtherNet/IP; PROFINET devices on an in-memory Ethernet segment
    clx = await LogixPlc(port=pick_port("127.0.0.1", 14818), slot=0, name="OPCARE_TANK_FARM").start()
    slc = await LogixPlc(port=pick_port("127.0.0.1", 14819), personality="slc", slot=None).start()
    pn_segment = pn_dcp.Segment()
    pn_dcp.open_link = lambda interface: pn_segment.join()            # the demo network: no raw sockets needed
    pn_devices = await ProfinetDevices(rpc_port=pick_udp_port("127.0.0.1", 14964)).start()
    pn_devices.attach(pn_segment.join())
    s7_cpu = await S7Plc(port=pick_port("127.0.0.1", 10102)).start()
    mc_cpu = await MelsecPlc(port=pick_port("127.0.0.1", 15007)).start()
    fins_cpu = await FinsPlc(port=pick_port("127.0.0.1", 19600)).start()
    # IoT messaging: a CoAP gateway (UDP and DTLS), LwM2M devices that register with the LwM2M source, an AMQP broker
    coap_dev = await CoapDevice(port=pick_udp_port("127.0.0.1", 15683), dtls_port=pick_udp_port("127.0.0.1", 15684)).start()
    lw_port, lw_dport = pick_udp_port("127.0.0.1", 25683), pick_udp_port("127.0.0.1", 25684)
    lwm2m_tasks = [asyncio.create_task(keep_registered(lambda: Lwm2mDevice(("127.0.0.1", lw_dport), psk=(b"wm-004117", bytes.fromhex(LWM2M_PSK)), lifetime=120))),
                   asyncio.create_task(keep_registered(lambda: Lwm2mDevice(("127.0.0.1", lw_port), endpoint="urn:dev:tracker-07", version="1.0", lifetime=120)))]
    mq = AmqpBroker(users={"daq": "daq-demo"})
    await mq.start(pick_port("127.0.0.1", 15672), pick_port("127.0.0.1", 15673))
    mq.declare_exchange("plant", "topic")
    mq.declare_queue("meters")
    amqp_task = asyncio.create_task(amqp_feed(mq))
    # utility metering: a DLMS smart meter (wrapper and HDLC ports), two IEC 62056-21 meters behind a gateway, a wired M-Bus
    # segment with four meters, and wireless M-Bus meters heard by a raw receiver
    dlms_meter = await DlmsMeter().start(pick_port("127.0.0.1", 14059), pick_port("127.0.0.1", 14060))
    iec_line = await Iec62056Line().start(pick_port("127.0.0.1", 16210))
    mbus_seg = await MbusSegment().start(pick_port("127.0.0.1", 10001))
    wm_air = await WmbusAir(interval_s=5).start()
    # oil & gas / process: a HART multiplexer and an H2S detector on HART-IP, a FSK loop, the rig's WITS0 feed, a WITSML
    # store, an ETP 1.2 store, and an OPC DA / HDA server read by the OPC Classic bridge (simulated: no Windows here)
    h_mux, h_gas, h_loop = hart_devices()
    hart_mux = await HartIpServer([h_mux]).start(pick_port("127.0.0.1", 15094))
    hart_gas = await HartIpServer([h_gas]).start(pick_port("127.0.0.1", 15095))
    hart_loop = await SerialLoop(h_loop, echo=True).start(pick_port("127.0.0.1", 15096))
    wits_feed = await WitsFeed(interval_s=2.0).start(pick_port("127.0.0.1", 15001))
    witsml_store = WitsmlStore(history_h=48).start(pick_port("127.0.0.1", 18080))
    etp_store = await EtpStore(step_s=2.0).start(pick_port("127.0.0.1", 18443))
    opc_plant = OpcPlant()
    # vehicles, marine and fleet: a genset CAN bus behind a CAN-to-Ethernet gateway, a supply vessel's NMEA 2000 network
    # behind a YDWG, an AIS receiver feed, and two trackers that connect to the Teltonika source once it is created
    can_bus = await VehicleBus(period_s=0.1).start(pick_port("127.0.0.1", 14001), pick_port("127.0.0.1", 14002), pick_port("127.0.0.1", 14003))
    n2k_net = await NmeaNetwork(period_s=0.25).start(pick_port("127.0.0.1", 11457), pick_port("127.0.0.1", 15001 + 10))
    ais_feed = await AisFeed(interval_s=2.0).start(pick_port("127.0.0.1", 15631))
    tel_port = pick_port("127.0.0.1", 15027)
    trackers = [Tracker("356307042441013", 0x8E, "ring-road", period_s=5).start("127.0.0.1", tel_port),
                Tracker("356307042441021", 0x08, "suez-road", period_s=5).start("127.0.0.1", tel_port)]
    # energy transition: a CSMS with two chargers that connect through the OCPP proxy once its source exists,
    # a SunSpec inverter / battery / meter, and a wind turbine with IEC 61400-25 over MMS
    csms = await Csms(passwords={"CP-DC-1": "dc-secret"}).start("127.0.0.1", pick_port("127.0.0.1", 19100))
    ocpp_port = pick_port("127.0.0.1", 19000)
    chargers = [Charger("CP-AC-1", "1.6", period_s=5, session_every=24, session_len=12).start(f"ws://127.0.0.1:{ocpp_port}/ocpp"),
                Charger("CP-DC-1", "2.0.1", connectors=1, period_s=5, password="dc-secret", model="DC50-Sim", power_kw=50,
                        session_every=18, session_len=10).start(f"ws://127.0.0.1:{ocpp_port}/ocpp")]
    solar = await SunSpecDevices(day_s=1800, period_s=2).start("127.0.0.1", pick_port("127.0.0.1", 15502))
    turbine = await WindTurbine(period_s=1, port=pick_port("127.0.0.1", 10102)).start()
    # IT, network and cloud: flow exporters (IPFIX, sFlow, and a NetFlow v9 router that is not configured) sending to the
    # collector's ports, a WebSocket feed, a gNMI switch, a plant gRPC service with reflection, and S3 storage over the exports
    flow_port, sflow_port = pick_udp_port("127.0.0.1", 12055), pick_udp_port("127.0.0.1", 16343)
    exporters = [FlowExporter("ipfix", ("127.0.0.1", flow_port), period_s=5, domain=7, sampling=4).start(),
                 FlowExporter("sflow5", ("127.0.0.1", sflow_port), period_s=5, agent="10.10.0.2", sampling=128).start(),
                 FlowExporter("netflow9", ("127.0.0.1", flow_port), period_s=10, domain=99).start()]
    feed = await WsFeed(token=WS_DEMO_TOKEN, period_s=2).start("127.0.0.1", pick_port("127.0.0.1", 18765))
    switch = await GnmiTarget(username="opcare-ro", password=GNMI_DEMO_PASSWORD).start("127.0.0.1", pick_port("127.0.0.1", 19339))
    mes = await PlantService(token=GRPC_DEMO_TOKEN).start("127.0.0.1", pick_port("127.0.0.1", 15051))
    s3 = S3Server(str(exports), bucket="plant-exports", port=pick_port("127.0.0.1", 19000 + 9)).start()
    # discrete manufacturing: an MTConnect agent (VMC) and an SHDR adapter (lathe), an ifm-style IO-Link master with three
    # sensors, and a machine hall OPC UA server with machines that follow EUROMAP 77, umati, PackML and Weihenstephan
    vmc = await MTConnectAgent(period_s=0.5).start("127.0.0.1", pick_port("127.0.0.1", 15000))
    lathe = await ShdrAdapter(period_s=0.5, heartbeat_ms=10000).start("127.0.0.1", pick_port("127.0.0.1", 17878))
    iol = await IoTCoreMaster(username="opcare", password=IOLINK_DEMO_PASSWORD).start("127.0.0.1", pick_port("127.0.0.1", 18081))
    hall = OpcUaServer("urn:opcare:demo:machine-hall", port=pick_port("127.0.0.1", 48420), path="/hall", product="Opcare demo · Machine hall")
    hall_machines = UaMachines(hall)
    await hall.start()

    async def drive_hall():
        while True:
            hall_machines.tick()
            await asyncio.sleep(1)
    hall_task = asyncio.create_task(drive_hall())
    # transport & infrastructure: NTCIP field devices on a corridor, a DATEX II traffic centre, a bus operator's real-time
    # feeds and aircraft around Cairo airport (an ADS-B receiver's Beast output and ASTERIX datagrams)
    ntcip = {}
    for did, make in (("int-12", ntcip_devices.signal_controller), ("vms-7", ntcip_devices.message_sign),
                      ("rwis-3", ntcip_devices.weather_station), ("det-21", ntcip_devices.detector)):
        ag = SnmpAgent("public")
        make(ag)
        await ag.start("127.0.0.1", pick_port("127.0.0.1", 16100 + len(ntcip)))
        ntcip[did] = ag
    tmc = await traffic_centre.feeds().start("127.0.0.1", pick_port("127.0.0.1", 18090))
    buses = await transit_operator.feeds(api_key=("x-api-key", TRANSIT_DEMO_KEY)).start("127.0.0.1", pick_port("127.0.0.1", 18091))
    asterix_port = pick_port("127.0.0.1", 18600)
    # data centre row C: two server BMCs (Redfish over HTTPS, one with the Sensors collection), a storage head over IPMI,
    # a Prometheus exporter for the row (node, UPS, cooling, PDU) and an edge router over NETCONF
    bmc7 = await RedfishBmc("srv-c07", style="legacy", fan_fails_after=300).start("127.0.0.1", pick_port("127.0.0.1", 18443), tls=True)
    bmc8 = await RedfishBmc("srv-c08", style="sensors", serial="OPC7R4008").start("127.0.0.1", pick_port("127.0.0.1", 18444), tls=True)
    ipmi_bmc = await IpmiBmc(fan_fails_after=420).start("127.0.0.1", pick_port("127.0.0.1", 16230))
    row_b = await metrics_exporter.exporter().start("127.0.0.1", pick_port("127.0.0.1", 19100))
    try:
        edge_rtr = await NetconfDevice(flap_every=240).start("127.0.0.1", pick_port("127.0.0.1", 18300))
    except ImportError:                                         # asyncssh missing (an old demo environment): no NETCONF router
        edge_rtr = None
    # video & imaging: studio A's SRT encoder (encrypted) and an OB van that calls the edge node, line 3's GigE Vision camera
    # streaming to the multicast group its inspection PC set up, the radiology PACS / RIS with a CT scanner sending copies to
    # the DICOM receiver, and the port's WHEP media server
    studio_a = await SrtSource("127.0.0.1", pick_port("127.0.0.1", 19000), passphrase="Studio-A-2026", key_length=32, width=1920, height=1080,
                               fps=25, kbps=4000).start()
    ob_port = pick_port("127.0.0.1", 19001)
    ob_van = await SrtSource(mode="caller", peer=("127.0.0.1", ob_port), width=1280, height=720, fps=50, kbps=2500, loss=0.005,
                             stream_id="#!::r=live/ob-van").start()
    cam3 = await GigeCamera("127.0.0.1", pick_port("127.0.0.1", 13956), width=640, height=480, fps=15).start()
    gv_port = pick_port("127.0.0.1", 50011)
    cam3.start_streaming(("127.0.0.1", gv_port), controller_ip="10.0.50.2")     # to the edge node itself (loopback has no multicast everywhere)
    pacs = await Pacs("127.0.0.1", pick_port("127.0.0.1", 11104), "PACS_MAIN").start()
    dicom_rx = pick_port("127.0.0.1", 11112)

    async def ct_scanner() -> None:                             # a CT scanner that sends a copy of each study to the receiver
        while True:
            await asyncio.sleep(30)
            try:
                await send_images("127.0.0.1", dicom_rx, "CT01", "OPCARE_RX", count=random.randint(4, 16), modality="CT", station="CT01")
            except Exception:                                   # noqa: BLE001 - the receiver is not configured (yet)
                pass
    ct_task = asyncio.create_task(ct_scanner())
    media = await WhepServer("127.0.0.1", pick_port("127.0.0.1", 18889), token="whep-2026").start()
    media.add_stream("gate1", 1280, 720, 25, 1500, loss=0.003)
    media.add_stream("quay3", 640, 360, 15, 600)
    wl = await Wireless().start(broker)
    sky = await aircraft_sim.Sky().start(beast=pick_port("127.0.0.1", 30005), avr=None, sbs=pick_port("127.0.0.1", 30003),
                                         asterix=("127.0.0.1", asterix_port), period_s=1.0)

    demo_info = {"site": "ps-west", "devices": [
        {"name": "Pump Station West", "device_id": "pump-plc", "host": "127.0.0.1", "port": pump_port, "unit_id": 1,
         "tags": PUMP_TAGS},
        {"type": "snmp", "name": "Server room switch and UPS", "community": "public", "v3": SNMP_V3_DEMO, "trap_port": TRAP_PORT,
         "devices": [{"id": "server-room-sw", "host": "127.0.0.1", "port": switch_port, "name": "Server room switch"},
                     {"id": "ups-1", "host": "127.0.0.1", "port": ups_port, "name": "UPS 10 kVA"}]},
        {"type": "mqtt", "name": "Water meters and solar plant (MQTT broker)", "broker_url": f"mqtt://127.0.0.1:{broker_port}",
         "subscriptions": [{"topic_filter": "meters/+/telemetry", "qos": 1}, {"topic_filter": "spBv1.0/solar/#", "qos": 0}]},
        {"type": "iec61850", "name": "Feeder 21 relay", "host": "127.0.0.1", "port": relay.port, "ied_name": "FDR21",
         "description": "protection relay: measurements, breaker, overcurrent; trips every 4 min; 2 reports"},
        {"type": "camera", "name": "Gate 1 camera", "host": "127.0.0.1", "onvif": True, "onvif_port": gate_cam.http_port,
         "username": "viewer", "password": "viewer", "probe_address": f"127.0.0.1:{gate_cam.discovery_port}",
         "description": "1080p H.264; motion every 90 s, barrier input every 4 min"},
        {"type": "camera", "name": "Loading bay camera", "host": "127.0.0.1", "onvif": False, "rtsp_url": bay_cam.rtsp_url,
         "username": "viewer", "password": "viewer", "description": "RTSP only, 720p; the stream drops for 40 s every 8 min"},
        {"type": "bacnet", "name": "Building A BMS", "devices": [
            {"id": "ahu-1", "host": "127.0.0.1", "port": bms.port, "name": "AHU-1 controller"},
            {"id": "vav-3-12", "host": "127.0.0.1", "port": bms.port, "network": 5, "mac": "0c", "device_instance": 3012, "name": "VAV 3-12"},
            {"id": "vav-3-13", "host": "127.0.0.1", "port": bms.port, "network": 5, "mac": "0d", "device_instance": 3013, "name": "VAV 3-13"}],
         "description": "AHU, chiller plant power and two MS/TP VAV boxes behind the router; filter alarm every 7 min, fan override every 9 min"},
        {"type": "iec104", "name": "Substation 66/11 kV gateway", "host": "127.0.0.1", "port": gateway.port,
         "common_addresses": [1], "device_time_zone": "UTC",
         "description": "busbar, transformer, breakers, alarms, tap changer, energy counter; trips every 5 min"},
        {"type": "dnp3", "name": "Feeder 3 RTU", "host": "127.0.0.1", "port": rtu.port, "outstation_address": 10,
         "master_address": 1, "description": "11 kV feeder: currents, voltages, power, breaker, alarms, counters; trips every 3 min"},
        {"type": "opcua", "name": "Bottling line 1 PLC", "endpoint_url": opcua.url,
         "security_policy": "Basic256Sha256", "security_mode": "SignAndEncrypt", "thumbprint": opcua.thumbprint, **OPCUA_DEMO},
        {"type": "rest", "name": "Tank farm portal (REST API)", "base_url": f"http://127.0.0.1:{rest.port}", "auth": "api_key",
         "connection": {"api_key_name": "X-API-Key", "api_key_in": "header"}, "secrets": {"api-key": REST_DEMO_KEY},
         "requests": [{"id": "plant", "path": "/api/v1/plant", "scan_ms": 10000},
                      {"id": "tags", "path": "/api/v1/tags.csv", "format": "csv", "decimal": ",", "scan_ms": 10000}],
         "description": f"API key {REST_DEMO_KEY}; tanks, pumps and meter as JSON, lab tags as CSV, alarms at /api/v1/alarms"},
        {"type": "file", "name": "Lab and logger exports (folder)", "kind": "local", "root": str(exports), "time_zone": "Africa/Cairo",
         "files": [{"id": "lab", "pattern": "lims/results_*.csv", "delimiter": ";", "decimal": ",", "skip_rows": 2, "encoding": "utf-8-sig",
                    "key_column": "parameter", "value_column": "result", "time_column": "time", "time_format": "%d.%m.%Y %H:%M:%S", "scan_ms": 30000},
                   {"id": "logger", "pattern": "logger/*.log", "mode": "new_rows", "key_column": "tag", "value_column": "value",
                    "time_column": "ts", "scan_ms": 10000},
                   {"id": "weather", "pattern": "weather.json", "format": "json", "time_column": "/time", "scan_ms": 30000}],
         "description": "new lab results file (Cairo time, decimal commas) every 5 min; logger rows every 10 s; weather JSON"},
        {"type": "hl7", "name": "ICU monitor gateway (HL7 v2)", "bind_port": hl7_port, "bind_host": "127.0.0.1",
         "senders": [{"id": "icu-gateway", "host": "127.0.0.1", "name": "ICU monitor gateway"}], "time_zone": "Africa/Cairo",
         "description": "ICU beds 1 and 2: heart rate, SpO2, NIBP, respiration every 5 s (ORU^R01) and alarms (ORU^R40); save, then Browse"},
        {"type": "astm", "name": "Chemistry analyzer (ASTM)", "bind_port": astm_port, "bind_host": "127.0.0.1",
         "senders": [{"id": "cobas", "host": "127.0.0.1", "name": "cobas c 311"}], "time_zone": "Africa/Cairo",
         "description": "glucose, creatinine, ALT, potassium and sodium results every 30 s (E1381 frames); save, then Browse"},
        {"type": "sdc", "name": "ICU Bed 1 monitor (SDC)", "devices": [{"id": "bed1-monitor", "epr": sdc_mon.epr, "name": "ICU Bed 1 monitor"}],
         "description": "found by WS-Discovery; heart rate, SpO2, pulse, NIBP and two alert conditions from its MDIB"},
        {"type": "fhir", "name": "Hospital FHIR server (vitals)", "base_url": fhir.base_url, "auth": "bearer", "secrets": {"token": "tok-fhir"},
         "searches": [{"id": "icu-vitals", "params": {"category": "vital-signs", "device": "Device/monitor-1"}, "mode": "latest", "scan_ms": 30000}],
         "description": "token tok-fhir; vital-signs Observations for two ICU monitors, new set every 30 s (patients pseudonymised)"},
        {"type": "knx", "name": "Office floor 3 (KNX IP)", "mode": "tunnel", "host": "127.0.0.1", "port": knx_gw.port, "tags": KNX_DEMO_TAGS,
         "description": "room temperature and set point, lights, dimmer, blinds, HVAC mode, CO2, energy, weather; 4 tunnels"},
        {"type": "lon", "name": "Building B (LonWorks)", "bind_port": 0, "routers": [{"id": "lip-1", "host": "127.0.0.1", "port": lon_router.port, "name": "LON/IP router"}],
         "domain": {"id": "4f", "subnet": 1, "node": 126},
         "devices": [{"id": "ahu-1", "subnet": 1, "node": 10, "name": "AHU-1 controller"}, {"id": "main-meter", "subnet": 1, "node": 20, "name": "Main meter"},
                     {"id": "light-3-12", "neuron_id": "04a1b2c3d4e5", "name": "Office light 3.12"}],
         "description": "AHU (SNVT_temp_p, SNVT_switch, HVAC mode), meter (power, energy, voltage), light by Neuron ID; browse lists their variables"},
        {"type": "enip", "name": "Tank farm PLCs (EtherNet/IP)",
         "devices": [{"id": "clx", "host": "127.0.0.1", "port": clx.port, "slot": 0, "kind": "logix", "name": "ControlLogix tank farm"},
                     {"id": "slc", "host": "127.0.0.1", "port": slc.port, "kind": "pccc", "name": "SLC 5/05 wellhead"},
                     {"id": "drive", "host": "127.0.0.1", "port": clx.port, "slot": 0, "kind": "cip", "name": "Identity object (CIP)"}],
         "description": "ControlLogix in slot 0 (tank level, pressure, pumps as structures, programs) and an SLC (N7, F8, B3, T4, ST10); browse lists the tags"},
        {"type": "profinet", "name": "Tank farm PROFINET devices", "interface": "pn0", "rpc_port": pn_devices.rpc_port,
         "devices": [{"id": "io1", "name_of_station": "et200sp-tank1", "name": "Tank 1 remote I/O"}],
         "description": "ET 200SP (channel line break 1 min in 3), SINAMICS G120 (maintenance warning) and an unnamed device; browse finds them"},
        {"type": "s7", "name": "Tank farm S7-300 (Siemens S7)",
         "devices": [{"id": "cpu315", "host": "127.0.0.1", "port": s7_cpu.port, "cpu": "s7-300", "name": "CPU 315-2 PN/DP"}],
         "tags": [{"name": "tank-level", "address": {"address": "DB1.DBD0", "type": "REAL"}, "data_type": "float", "unit": "m"},
                  {"name": "pump-running", "address": {"address": "DB1.DBX18.0"}, "data_type": "bool"},
                  {"name": "cpu-state", "address": {"status": "cpu_state"}, "data_type": "string"}],
         "description": "DB1 process data, DB2 energy, an optimized DB3 (refused), markers, I/O, timer T5, counter C3; browse lists the DBs"},
        {"type": "melsec", "name": "Press line 3 (MELSEC Q)", "devices": [{"id": "q03", "host": "127.0.0.1", "port": mc_cpu.port, "transport": "tcp", "name": "Q03UDVCPU"}],
         "tags": [{"name": "press-level", "address": {"address": "D100", "type": "REAL"}, "data_type": "float"},
                  {"name": "press-running", "address": {"address": "M0"}, "data_type": "bool"}],
         "description": "D100 REAL, D102 speed, D104 DINT, D110 text, M / X / Y bits, W, R, TN5, CN3, SD203 status; TCP and UDP on the same port"},
        {"type": "fins", "name": "Bottling line (Omron CJ2M)", "devices": [{"id": "cj2m", "host": "127.0.0.1", "port": fins_cpu.port, "transport": "udp", "dest_node": 10, "name": "CJ2M-CPU33"}],
         "tags": [{"name": "filler-level", "address": {"address": "D100", "type": "REAL"}, "data_type": "float"},
                  {"name": "run-mode", "address": {"status": "run_mode"}, "data_type": "string"}],
         "description": "D100 REAL, D102 speed, D104 DINT bottles, D110 text, D120 BCD, CIO bits, W, H, A262 cycle time, EM bank 0"},
        {"type": "coap", "name": "Pump room CoAP gateway", "devices": [{"id": "gw", "host": "127.0.0.1", "port": coap_dev.dtls_port, "security": "psk",
                                                                        "psk_identity": "pump-room-gw", "psk": COAP_PSK, "name": "Pump room gateway"}],
         "tags": [{"name": "pump-room-temp", "address": {"path": "/sensors/temp", "observe": True}, "data_type": "float", "unit": "°C"},
                  {"name": "pump-power", "address": {"path": "/meter/energy", "pointer": "power"}, "data_type": "float", "unit": "W"}],
         "description": f"DTLS PSK (key {COAP_PSK}); temperature and energy observable, humidity, SenML meter, CBOR, block-wise log; plain UDP on {coap_dev.port}"},
        {"type": "lwm2m", "name": "NB-IoT devices (LwM2M server)", "port": lw_port, "dtls_port": lw_dport,
         "devices": [{"id": "wm-004117", "endpoint": "urn:imei:356938035643809", "security": "psk", "psk_identity": "wm-004117", "psk": LWM2M_PSK, "name": "Water meter, building B"},
                     {"id": "tracker-07", "endpoint": "urn:dev:tracker-07", "security": "none", "name": "Tanker tracker"}],
         "tags": [{"name": "meter-temp", "address": {"path": "/3303/0/5700"}, "data_type": "float", "unit": "°C"},
                  {"name": "meter-battery", "address": {"path": "/3/0/9", "observe": False}, "data_type": "int", "unit": "%"},
                  {"name": "meter-rssi", "address": {"path": "/4/0/2"}, "data_type": "int", "unit": "dBm"}],
         "description": "a water meter over DTLS and a tracker over plain CoAP keep registering; save the source, then browse their objects"},
        {"type": "amqp", "name": "Plant RabbitMQ (AMQP 0-9-1)", "version": "0-9-1", "host": "127.0.0.1", "port": mq.port, "username": "daq", "password": "daq-demo",
         "sources": [{"exchange": "plant", "binding_keys": ["line1.#", "utilities.#"]}],
         "tags": [{"name": "filler-speed", "address": {"format": "json", "routing_key": "line1.filler.status", "value_pointer": "/speed", "timestamp_pointer": "/ts",
                                                       "timestamp_format": "rfc3339"}, "data_type": "float", "unit": "bpm"},
                  {"name": "chiller-kw", "address": {"format": "json", "routing_key": "utilities.*.meter", "headers": {"meter": "chiller-1"}, "value_pointer": "/kw"},
                   "data_type": "float", "unit": "kW"}],
         "description": "user daq / daq-demo; exchange 'plant': filler status, chiller meter (header meter=chiller-1), boiler temperature every 2 s"},
        {"type": "amqp", "name": "Building meters (AMQP 1.0)", "version": "1.0", "host": "127.0.0.1", "port": mq.port10, "username": "daq", "password": "daq-demo",
         "sources": [{"address": "meters"}],
         "tags": [{"name": "bldg-b-kwh", "address": {"format": "json", "headers": {"meter": "bldg-b"}, "value_pointer": "/kwh"}, "data_type": "float", "unit": "kWh"}],
         "description": "user daq / daq-demo; queue 'meters' over AMQP 1.0 (as Event Hubs or Service Bus would send them)"},
        {"type": "dlms", "name": "Feeder 3 smart meter (DLMS, HLS-GMAC)", "description": f"TCP wrapper 127.0.0.1:{dlms_meter.wrapper_port} · management client, HLS-GMAC keys filled in · 15-minute load profile",
         "connection": {"devices": [{"id": "feeder-3", "name": "Feeder 3 meter", "host": "127.0.0.1", "port": dlms_meter.wrapper_port, "client_sap": 1, "auth": "high_gmac",
                                     "system_title": "4F50434152450001", "invocation_counter_obis": "0.0.43.1.1.255", "time_zone": "Africa/Cairo", "profile_backfill_h": 24}]},
         "secrets": {"ek-feeder-3": DLMS_EK.hex(), "ak-feeder-3": DLMS_AK.hex()},
         "tags": [{"name": "energy-import", "address": {"obis": "1.0.1.8.0.255"}, "data_type": "float", "unit": "Wh"},
                  {"name": "profile-energy", "address": {"obis": "1.0.99.1.0.255", "class_id": 7, "column": "1.0.1.8.0.255"}, "data_type": "float", "unit": "Wh"}]},
        {"type": "dlms", "name": "Incomer meter on RS-485 (DLMS over HDLC)", "description": f"HDLC through a gateway 127.0.0.1:{dlms_meter.hdlc_port} · physical address 17 · reader client, password 12345678",
         "connection": {"devices": [{"id": "incomer", "name": "Incomer meter", "host": "127.0.0.1", "port": dlms_meter.hdlc_port, "framing": "hdlc", "server_physical": 17,
                                     "client_sap": 32, "auth": "low"}]},
         "secrets": {"pw-incomer": "12345678"}},
        {"type": "iec62056", "name": "Older meters (IEC 62056-21)", "description": f"serial gateway 127.0.0.1:{iec_line.port} · meters 418 and 4711",
         "connection": {"devices": [{"id": "incomer", "name": "Incomer", "host": "127.0.0.1", "port": iec_line.port, "address": "418"},
                                    {"id": "aux", "name": "Auxiliary", "host": "127.0.0.1", "port": iec_line.port, "address": "4711"}]},
         "tags": [{"name": "incomer-energy", "address": {"code": "1.8.0"}, "data_type": "float", "unit": "kWh"}]},
        {"type": "mbus", "name": "Plant room M-Bus", "description": f"M-Bus gateway 127.0.0.1:{mbus_seg.port} · heat meter at address 2; search the bus for the others",
         "connection": {"host": "127.0.0.1", "port": mbus_seg.port, "answer_timeout_ms": 300, "devices": [{"id": "heat", "name": "Chiller heat meter", "primary_address": 2}]},
         "tags": [{"name": "heat-energy", "address": {"quantity": "energy"}, "data_type": "float", "unit": "kWh"}]},
        {"type": "wmbus", "name": "Building B radio meters", "description": f"gateway 127.0.0.1:{wm_air.ports['raw']} (raw telegrams) · water meter 12345678 with its key; three more meters on the air",
         "connection": {"receiver": "raw", "host": "127.0.0.1", "port": wm_air.ports["raw"], "devices": [{"id": "water", "name": "Building B water", "meter_id": "12345678"}]},
         "secrets": {"key-water": WATER_KEY.hex()},
         "tags": [{"name": "water-volume", "address": {"quantity": "volume"}, "data_type": "float", "unit": "m³"}]},
        {"type": "hart", "name": "Wellpad 7 HART instruments", "description": f"HART-IP multiplexer 127.0.0.1:{hart_mux.port} (PT-101, TT-102, FT-103 behind it) · H2S detector 127.0.0.1:{hart_gas.port} · FSK loop 127.0.0.1:{hart_loop.port}",
         "connection": {"devices": [{"id": "mux", "name": "Wellpad multiplexer", "host": "127.0.0.1", "port": hart_mux.port, "protocol": "tcp"},
                                    {"id": "pt-101", "name": "PT-101 Wellhead pressure", "via": "mux", "unique_id": "21A000A101"},
                                    {"id": "gas", "name": "AT-201 H2S detector", "host": "127.0.0.1", "port": hart_gas.port},
                                    {"id": "lt-301", "name": "LT-301 Crude tank level", "transport": "serial", "serial": {"device": f"socket://127.0.0.1:{hart_loop.port}"}, "polling_address": 1}]},
         "tags": [{"name": "wellhead-pressure", "address": {"device": "pt-101", "variable": "pv"}, "data_type": "float", "unit": "kPa"}]},
        {"type": "wits0", "name": "Rig 7 WITS0 feed", "description": f"EDR on TCP 127.0.0.1:{wits_feed.port} · well ZOHR-7, a block every 2 s",
         "connection": {"mode": "client", "host": "127.0.0.1", "port": wits_feed.port},
         "tags": [{"name": "bit-depth", "address": {"item": "0108"}, "data_type": "float", "unit": "m"}, {"name": "hookload", "address": {"item": "0114"}, "data_type": "float", "unit": "kN"}]},
        {"type": "witsml", "name": "Rig 7 WITSML store", "description": f"{witsml_store.url} · user {RIG_USER} · well ZOHR-7, 48 h time log and a depth log",
         "connection": {"url": witsml_store.url, "username": RIG_USER, "devices": [{"id": "surface", "name": "Surface time log", "uid_well": "w-zohr-7", "uid_wellbore": "wb-zohr-7-st0", "uid_log": "log-time", "backfill_h": 2}]},
         "secrets": {"password": RIG_PASSWORD},
         "tags": [{"name": "hookload", "address": {"mnemonic": "HKLD"}, "data_type": "float", "unit": "kN"}]},
        {"type": "etp", "name": "Rig 7 ETP 1.2 store", "description": f"{etp_store.url} · user {RIG_USER} · surface time log and depth log channels",
         "connection": {"url": etp_store.url, "username": RIG_USER, "devices": [{"id": "surface", "name": "Surface time log", "uri": ETP_TIME_LOG, "backfill_h": 1}]},
         "secrets": {"password": RIG_PASSWORD},
         "tags": [{"name": "rpm", "address": {"mnemonic": "RPM"}, "data_type": "float", "unit": "rpm"}]},
        {"type": "opcda", "name": "Gas plant DCS (OPC DA / HDA)", "description": f"OPC servers {OPC_PROGID} and {OPC_HDA_PROGID} on the bridge '{OPC_BRIDGE_EDGE}' (simulated)",
         "edge_id": OPC_BRIDGE_EDGE, "connection": {"server_progid": OPC_PROGID, "hda_progid": OPC_HDA_PROGID, "hda_backfill_h": 1},
         "tags": [{"name": "separator-pressure", "address": {"item_id": "Plant.Separator.PT101.PV"}, "data_type": "float", "unit": "bar"}]},
        {"type": "can", "name": "Genset 1 CAN bus", "description": f"CAN-to-Ethernet gateway 127.0.0.1:{can_bus.ports['canet']} · J1939 engine (address 0), CANopen I/O node 5, body controller (import its DBC file)",
         "connection": {"adapter": "canet", "transport": "tcp", "host": "127.0.0.1", "port": can_bus.ports["canet"],
                        "request_pgns": [{"pgn": 65253, "device": "engine", "interval_s": 30}],
                        "devices": [{"id": "engine", "name": "Genset 1 engine", "kind": "j1939", "source_address": 0},
                                    {"id": "io", "name": "CANopen I/O node", "kind": "canopen", "node_id": 5}, {"id": "body", "name": "Body controller", "kind": "frames"}]},
         "dbc": DBC_TEXT,
         "tags": [{"name": "engine-speed", "address": {"device": "engine", "spn": 190}, "data_type": "float", "unit": "rpm"},
                  {"name": "generator-power", "address": {"device": "engine", "spn": 2452}, "data_type": "float", "unit": "W"},
                  {"name": "active-faults", "address": {"device": "engine", "dm1": "active_count"}, "data_type": "int"}]},
        {"type": "nmea2000", "name": "MV Opcare Pioneer NMEA 2000", "description": f"YDWG-02 RAW 127.0.0.1:{n2k_net.ports['ydraw']} · twin engines, tanks, batteries, GNSS, depth, wind",
         "connection": {"adapter": "ydraw", "transport": "tcp", "host": "127.0.0.1", "port": n2k_net.ports["ydraw"], "allow_requests": True},
         "tags": [{"name": "latitude", "address": {"pgn": 129025, "field": "latitude"}, "data_type": "float", "unit": "°"},
                  {"name": "port-engine-rpm", "address": {"pgn": 127488, "field": "speed", "instance": 0}, "data_type": "float", "unit": "rpm"}]},
        {"type": "ais", "name": "Port Said AIS receiver", "description": f"AIS feed 127.0.0.1:{ais_feed.port} · five vessels, a base station and a buoy",
         "connection": {"mode": "client", "host": "127.0.0.1", "port": ais_feed.port, "devices": [{"id": "receiver", "kind": "receiver"},
                                                                                                  {"id": "pioneer", "name": "MT Opcare Pioneer", "mmsi": 622123456}]},
         "tags": [{"name": "vessels-in-range", "address": {"device": "receiver", "field": "vessels"}, "data_type": "int"},
                  {"name": "pioneer-latitude", "address": {"device": "pioneer", "field": "latitude"}, "data_type": "float", "unit": "°"}]},
        {"type": "teltonika", "name": "Cairo delivery fleet", "description": f"trackers connect to TCP {tel_port} · truck 07 (IMEI 356307042441013) and van 12 (356307042441021)",
         "connection": {"bind_address": "127.0.0.1", "bind_port": tel_port, "devices": [{"id": "truck-07", "name": "Truck 07", "imei": "356307042441013"},
                                                                                         {"id": "van-12", "name": "Van 12", "imei": "356307042441021"}]},
         "tags": [{"name": "truck-07-speed", "address": {"device": "truck-07", "field": "speed"}, "data_type": "int", "unit": "km/h"},
                  {"name": "truck-07-volts", "address": {"device": "truck-07", "io": 66}, "data_type": "float", "unit": "V"}]},
        {"type": "ocpp", "name": "Car park EV chargers", "description": f"chargers connect to ws://127.0.0.1:{ocpp_port}/ocpp/<id> · forwarded to the CSMS {csms.url} · AC 1.6J and DC 2.0.1 (Basic auth)",
         "connection": {"bind_address": "127.0.0.1", "bind_port": ocpp_port, "path_prefix": "/ocpp", "upstream": {"url": csms.url},
                        "devices": [{"id": "ac-1", "name": "Car park AC 1", "charge_point_id": "CP-AC-1"}, {"id": "dc-1", "name": "Fast charger DC 1", "charge_point_id": "CP-DC-1"}]},
         "tags": [{"name": "ac-1-energy", "address": {"device": "ac-1", "connector": 1, "measurand": "Energy.Active.Import.Register"}, "data_type": "float", "unit": "Wh"},
                  {"name": "ac-1-status", "address": {"device": "ac-1", "connector": 1, "field": "status"}, "data_type": "string"},
                  {"name": "dc-1-power", "address": {"device": "dc-1", "connector": 1, "measurand": "Power.Active.Import"}, "data_type": "float", "unit": "W"}]},
        {"type": "sunspec", "name": "Rooftop solar and battery", "description": f"SunSpec over Modbus TCP 127.0.0.1:{solar.port} · inverter (unit 1), battery and meter (unit 2), small inverter (unit 3, map at 0)",
         "connection": {"transport": "tcp", "host": "127.0.0.1", "port": solar.port,
                        "devices": [{"id": "inverter", "name": "50 kW inverter", "unit_id": 1}, {"id": "battery", "name": "Battery and grid meter", "unit_id": 2}]},
         "tags": [{"name": "pv-power", "address": {"device": "inverter", "model": 103, "point": "W"}, "data_type": "float", "unit": "W"},
                  {"name": "pv-energy", "address": {"device": "inverter", "model": 103, "point": "WH"}, "data_type": "float", "unit": "Wh"},
                  {"name": "battery-soc", "address": {"device": "battery", "model": 802, "point": "SoC"}, "data_type": "float", "unit": "%"}]},
        {"type": "flow", "name": "Core router and plant switches (flows)", "description": f"IPFIX from the core router (domain 7, 1:4 sampling) to UDP {flow_port}; sFlow from the plant switches (agent 10.10.0.2) to UDP {sflow_port}; a NetFlow v9 router (domain 99) is not configured yet",
         "connection": {"bind_address": "127.0.0.1", "bind_port": flow_port, "sflow_port": sflow_port, "window_s": 60,
                        "devices": [{"id": "core-router", "name": "Core router", "host": "127.0.0.1", "source_id": 7},
                                    {"id": "plant-switches", "name": "Plant switches", "host": "127.0.0.1", "source_id": "10.10.0.2"}]},
         "acquisition": {"default_scan_ms": 10000},
         "tags": [{"name": "wan-bps", "address": {"device": "core-router", "metric": "bits_per_s"}, "data_type": "float", "unit": "bit/s"},
                  {"name": "enip-bps", "address": {"device": "core-router", "metric": "bits_per_s", "filter": {"protocol": "tcp", "port": 44818}}, "data_type": "float", "unit": "bit/s"},
                  {"name": "top-talkers", "address": {"device": "core-router", "metric": "top_sources"}, "data_type": "string"},
                  {"name": "switch-port5-in", "address": {"device": "plant-switches", "interface": 5, "counter": "in_bps"}, "data_type": "float", "unit": "bit/s"}]},
        {"type": "websocket", "name": "Plant data platform (WebSocket feed)", "description": f"{feed.url} · bearer token {WS_DEMO_TOKEN} · telemetry, batch and weather messages after a subscribe message",
         "connection": {"url": feed.url, "auth": "bearer", "subscribe": ['{"action": "subscribe", "channels": ["plant", "weather"], "auth": "${token}"}']},
         "secrets": {"token": WS_DEMO_TOKEN},
         "tags": [{"name": "feed-flow", "address": {"pointer": "/values/flow", "time_pointer": "/ts", "match": [{"pointer": "/type", "equals": "telemetry"}]}, "data_type": "float", "unit": "m3/h"},
                  {"name": "feed-pump", "address": {"pointer": "/values/pump_running", "match": [{"pointer": "/type", "equals": "telemetry"}]}, "data_type": "bool"},
                  {"name": "roof-temp", "address": {"pointer": "/data/temp_c", "time_pointer": "/time", "match": [{"pointer": "/type", "equals": "weather"}]}, "data_type": "float", "unit": "°C"}]},
        {"type": "grpc", "name": "Leaf switch (gNMI)", "description": f"gNMI 127.0.0.1:{switch.port} (cleartext) · user opcare-ro / {GNMI_DEMO_PASSWORD} · OpenConfig interfaces, CPU, PSU",
         "connection": {"mode": "gnmi", "host": "127.0.0.1", "port": switch.port, "auth": "password", "username": "opcare-ro"},
         "secrets": {"password": GNMI_DEMO_PASSWORD}, "acquisition": {"default_scan_ms": 5000},
         "tags": [{"name": "eth1-in-bps", "address": {"path": "/interfaces/interface[name=Ethernet1]/state/counters/in-octets", "rate": True, "rate_factor": 8}, "data_type": "float", "unit": "bit/s"},
                  {"name": "eth4-status", "address": {"path": "/interfaces/interface[name=Ethernet4]/state/oper-status", "mode": "on_change"}, "data_type": "string"},
                  {"name": "switch-cpu", "address": {"path": "/system/cpus/cpu[index=0]/state/total/instant"}, "data_type": "float", "unit": "%"}]},
        {"type": "grpc", "name": "MES tank service (gRPC)", "description": f"gRPC 127.0.0.1:{mes.port} (cleartext, reflection) · bearer token {GRPC_DEMO_TOKEN} · opcare.plant.v1.PlantService",
         "connection": {"mode": "generic", "host": "127.0.0.1", "port": mes.port, "auth": "bearer"},
         "secrets": {"token": GRPC_DEMO_TOKEN}, "acquisition": {"default_scan_ms": 5000},
         "tags": [{"name": "tk-1-level", "address": {"method": "opcare.plant.v1.PlantService/GetTank", "request": {"id": "TK-1"}, "pointer": "/level_m"}, "data_type": "float", "unit": "m"},
                  {"name": "tk-1-status", "address": {"method": "opcare.plant.v1.PlantService/GetTank", "request": {"id": "TK-1"}, "pointer": "/status"}, "data_type": "string"},
                  {"name": "tk-3-live", "address": {"method": "opcare.plant.v1.PlantService/StreamReadings", "request": {"tank_id": "TK-3", "interval_ms": 2000}, "pointer": "/level_m"}, "data_type": "float", "unit": "m"}]},
        {"type": "snmp", "name": "Main St corridor (NTCIP devices)", "community": "public",
         "description": "signal controller int-12 (NTCIP 1202), message sign vms-7 (1203), road weather station rwis-3 (1204), radar detector det-21 (1209); community public",
         "devices": [{"id": did, "host": "127.0.0.1", "port": ag.port, "name": name} for (did, ag), name in
                     zip(ntcip.items(), ["Main St / 5th Ave signal controller", "Ring road message sign 7", "Road weather station 3", "Radar detector 21"])]},
        {"type": "datex2", "name": "Ring road traffic centre (DATEX II)", "description": f"{tmc.url} · measured data v2.3 and v3, site table, travel times, situations, VMS",
         "connection": {"feeds": [{"id": "measured", "url": f"{tmc.url}/v2/measured.xml.gz"}, {"id": "sites", "url": f"{tmc.url}/v2/sites.xml"},
                                  {"id": "traveltimes", "url": f"{tmc.url}/v2/traveltimes.xml"}, {"id": "events", "url": f"{tmc.url}/v3/situations.xml"},
                                  {"id": "vms", "url": f"{tmc.url}/v2/vms.xml"}]}, "acquisition": {"default_scan_ms": 30000},
         "tags": [{"name": "ring-north-flow", "address": {"site": "RR-N-0101", "quantity": "flow"}, "data_type": "float", "unit": "veh/h"},
                  {"name": "ring-north-speed", "address": {"site": "RR-N-0101", "quantity": "speed"}, "data_type": "float", "unit": "km/h"},
                  {"name": "airport-travel-time", "address": {"feed": "traveltimes", "site": "TT-RR-N", "quantity": "travel_time"}, "data_type": "float", "unit": "s"},
                  {"name": "active-incidents", "address": {"feed": "events", "situation": "active"}, "data_type": "int"},
                  {"name": "vms-rr-n-01", "address": {"feed": "vms", "vms_unit": "VMS-RR-N-01", "field": "text"}, "data_type": "string"}]},
        {"type": "transit", "name": "City buses (GTFS Realtime + SIRI)", "description": f"{buses.url} · API key header x-api-key: {TRANSIT_DEMO_KEY} · 3 routes, 6 buses, a detour",
         "connection": {"feeds": [{"id": "gtfs", "url": f"{buses.url}/gtfs-rt/all.pb", "format": "gtfs-rt"},
                                  {"id": "tahrir", "url": f"{buses.url}/siri/service", "format": "siri", "siri_request": {"type": "sm", "requestor": "opcare", "stop": "S105"}}],
                        "auth": "header", "header_name": "x-api-key"}, "secrets": {"api-key": TRANSIT_DEMO_KEY}, "acquisition": {"default_scan_ms": 10000},
         "tags": [{"name": "route-22-mean-delay", "address": {"route": "R22", "field": "mean_delay"}, "data_type": "float", "unit": "s"},
                  {"name": "route-22-buses", "address": {"route": "R22", "field": "vehicles"}, "data_type": "int"},
                  {"name": "bus-101-delay", "address": {"vehicle": "BUS-101", "field": "delay"}, "data_type": "int", "unit": "s"},
                  {"name": "tahrir-next-bus", "address": {"feed": "tahrir", "stop": "S105", "field": "next_arrival"}, "data_type": "int", "unit": "s"},
                  {"name": "service-alerts", "address": {"alerts": "active"}, "data_type": "int"}]},
        {"type": "surveillance", "name": "Cairo airport ADS-B receiver", "description": f"Beast output 127.0.0.1:{sky.ports['beast']} · 5 flights, MSR92 squawks 7700",
         "connection": {"input": "beast", "host": "127.0.0.1", "port": sky.ports["beast"], "receiver": {"lat": aircraft_sim.AIRPORT[0], "lon": aircraft_sim.AIRPORT[1]},
                        "watch": ["QTR*"]},
         "tags": [{"name": "aircraft-in-view", "address": {"summary": "aircraft"}, "data_type": "int"},
                  {"name": "msr777-altitude", "address": {"aircraft": "010203", "field": "altitude"}, "data_type": "float", "unit": "ft"},
                  {"name": "msr777-speed", "address": {"aircraft": "010203", "field": "ground_speed"}, "data_type": "float", "unit": "kt"},
                  {"name": "emergencies", "address": {"summary": "emergencies"}, "data_type": "int"}]},
        {"type": "surveillance", "name": "Cairo ACC system tracks (ASTERIX)", "description": f"ASTERIX CAT021 / 048 / 062 to udp/{asterix_port} on this machine",
         "connection": {"input": "asterix", "bind_host": "127.0.0.1", "port": asterix_port, "radar": {"lat": aircraft_sim.RADAR[0], "lon": aircraft_sim.RADAR[1]}},
         "tags": [{"name": "uae923-altitude", "address": {"callsign": "UAE923", "field": "altitude"}, "data_type": "float", "unit": "ft"},
                  {"name": "tracks", "address": {"summary": "aircraft"}, "data_type": "int"}]},
        {"type": "redfish", "name": "Row C servers (Redfish BMCs)", "description": f"{bmc7.url} and {bmc8.url} · root / calvin · self-signed certificates · fan 3 of srv-c07 fails after 5 min",
         "connection": {"devices": [{"id": "srv-c07", "url": bmc7.url, "name": "srv-c07 (Thermal / Power)"}, {"id": "srv-c08", "url": bmc8.url, "name": "srv-c08 (Sensors)"}],
                        "username": "root", "tls": {"insecure_skip_verify": True}}, "secrets": {"password": "calvin"}, "acquisition": {"default_scan_ms": 10000},
         "tags": [{"name": "c07-cpu1-temp", "address": {"device": "srv-c07", "sensor": "CPU1 Temp"}, "data_type": "float", "unit": "°C"},
                  {"name": "c07-inlet-temp", "address": {"device": "srv-c07", "sensor": "System Board Inlet Temp"}, "data_type": "float", "unit": "°C"},
                  {"name": "c07-fan3", "address": {"device": "srv-c07", "sensor": "Fan 3"}, "data_type": "float", "unit": "rpm"},
                  {"name": "c07-health", "address": {"device": "srv-c07", "summary": "rollup_health"}, "data_type": "string"},
                  {"name": "c07-power", "address": {"device": "srv-c07", "summary": "power_watts"}, "data_type": "float", "unit": "W"},
                  {"name": "c08-cpu1-temp", "address": {"device": "srv-c08", "sensor": "CPU1Temp"}, "data_type": "float", "unit": "°C"}]},
        {"type": "ipmi", "name": "Storage head 1 (IPMI)", "description": f"udp/{ipmi_bmc.port} on this machine · admin / Ipmi@2026 · fan 3 fails after 7 min",
         "connection": {"devices": [{"id": "stor-01", "host": "127.0.0.1", "port": ipmi_bmc.port, "name": "Storage head 1"}], "username": "admin"},
         "secrets": {"password": "Ipmi@2026"}, "acquisition": {"default_scan_ms": 5000},
         "tags": [{"name": "stor-01-cpu1", "address": {"device": "stor-01", "sensor": "CPU1 Temp"}, "data_type": "float", "unit": "°C"},
                  {"name": "stor-01-fan3", "address": {"device": "stor-01", "sensor": "Fan3"}, "data_type": "float", "unit": "rpm"},
                  {"name": "stor-01-fan3-state", "address": {"device": "stor-01", "sensor": "Fan3", "field": "state"}, "data_type": "string"},
                  {"name": "stor-01-power", "address": {"device": "stor-01", "summary": "power_watts"}, "data_type": "float", "unit": "W"}]},
        {"type": "prometheus", "name": "Row B exporter (Prometheus)", "description": f"{row_b.url}/metrics · node, UPS, cooling (CRAH), PDU",
         "connection": {"targets": [{"id": "row-b", "url": f"{row_b.url}/metrics"}]}, "acquisition": {"default_scan_ms": 10000},
         "tags": [{"name": "ups-a-charge", "address": {"metric": "ups_battery_charge_percent", "labels": {"ups": "ups-a"}}, "data_type": "float", "unit": "%"},
                  {"name": "ups-a-load", "address": {"metric": "ups_load_percent", "labels": {"ups": "ups-a"}}, "data_type": "float", "unit": "%"},
                  {"name": "crah-1-supply", "address": {"metric": "crah_supply_air_temperature_celsius", "labels": {"unit": "crah-1"}}, "data_type": "float", "unit": "°C"},
                  {"name": "pdu-b07-total", "address": {"metric": "pdu_outlet_power_watts", "aggregate": "sum"}, "data_type": "float", "unit": "W"},
                  {"name": "node-cpu-busy", "address": {"metric": "node_cpu_seconds_total", "labels": {"mode": "user"}, "aggregate": "sum", "rate": True}, "data_type": "float"}]},
        *([] if edge_rtr is None else [
        {"type": "netconf", "name": "Edge router 07 (NETCONF)", "description": f"ssh 127.0.0.1:{edge_rtr.port} · netconf / Netconf@2026 · ge-0/0/2 flaps every 4 min",
         "connection": {"devices": [{"id": "edge-rtr-07", "host": "127.0.0.1", "port": edge_rtr.port, "host_key_fingerprint": edge_rtr.fingerprint}],
                        "username": "netconf", "notifications": True}, "secrets": {"password": "Netconf@2026"}, "acquisition": {"default_scan_ms": 10000},
         "tags": [{"name": "uplink-1-in", "address": {"device": "edge-rtr-07", "path": "/ietf-interfaces:interfaces/interface[name='ge-0/0/0']/statistics/in-octets", "rate": True}, "data_type": "float", "unit": "B/s"},
                  {"name": "customer-a-status", "address": {"device": "edge-rtr-07", "path": "/ietf-interfaces:interfaces/interface[name='ge-0/0/2']/oper-status"}, "data_type": "string"},
                  {"name": "optic-ge0-rx", "address": {"device": "edge-rtr-07", "path": "/opcare-optics:optics/transceiver[port='ge-0/0/0']/rx-power-dbm"}, "data_type": "float", "unit": "dBm"}]}]),
        {"type": "srt", "name": "Studio A and OB van (SRT)", "description": f"studio A encoder 127.0.0.1:{studio_a.port} (passphrase Studio-A-2026, AES-256) · the OB van calls udp/{ob_port}",
         "connection": {"streams": [{"id": "studio-a", "name": "Studio A encoder", "host": "127.0.0.1", "port": studio_a.port, "passphrase_ref": "", "key_length": 32, "latency_ms": 200},
                                    {"id": "ob-van", "name": "OB van uplink", "mode": "listener", "bind_host": "127.0.0.1", "port": ob_port, "allowed_senders": ["127.0.0.1/32"], "latency_ms": 500}]},
         "secrets": {"srt-passphrase": "Studio-A-2026"}, "acquisition": {"default_scan_ms": 5000},
         "tags": [{"name": "studio-a-bitrate", "address": {"stream": "studio-a", "metric": "bitrate_kbps"}, "data_type": "float", "unit": "kbit/s"},
                  {"name": "studio-a-rtt", "address": {"stream": "studio-a", "metric": "rtt_ms"}, "data_type": "float", "unit": "ms"},
                  {"name": "studio-a-resolution", "address": {"stream": "studio-a", "metric": "resolution"}, "data_type": "string"},
                  {"name": "ob-van-online", "address": {"stream": "ob-van", "metric": "online"}, "data_type": "bool"},
                  {"name": "ob-van-loss", "address": {"stream": "ob-van", "metric": "loss_pct"}, "data_type": "float", "unit": "%"}]},
        {"type": "gigevision", "name": "Line 3 vision camera (GigE Vision)", "description": f"127.0.0.1:{cam3.port} · controlled by the inspection PC, streaming to the edge node on udp/{gv_port}",
         "connection": {"cameras": [{"id": "cam-top", "name": "Top inspection", "host": "127.0.0.1", "port": cam3.port,
                                     "stream": {"group": "127.0.0.1", "port": gv_port}}]}, "acquisition": {"default_scan_ms": 5000},
         "tags": [{"name": "cam-top-temp", "address": {"camera": "cam-top", "feature": "DeviceTemperature"}, "data_type": "float", "unit": "°C"},
                  {"name": "cam-top-fps", "address": {"camera": "cam-top", "stream": "fps"}, "data_type": "float", "unit": "fps"},
                  {"name": "cam-top-incomplete", "address": {"camera": "cam-top", "stream": "frames_incomplete"}, "data_type": "int"},
                  {"name": "cam-top-control", "address": {"camera": "cam-top", "info": "control"}, "data_type": "string"}]},
        {"type": "dicom", "name": "Radiology (DICOM)", "description": f"PACS_MAIN @ 127.0.0.1:{pacs.port} (studies and worklist) · receiver on {dicom_rx}: CT01 sends a study every 30 s",
         "connection": {"ae_title": "OPCARE_DAQ", "nodes": [{"id": "pacs", "name": "Main PACS", "host": "127.0.0.1", "port": pacs.port, "called_ae": "PACS_MAIN"}],
                        "receiver": {"bind_host": "127.0.0.1", "port": dicom_rx, "ae_title": "OPCARE_RX", "allowed_callers": [{"host": "127.0.0.1", "ae_title": "CT01"}]}},
         "acquisition": {"default_scan_ms": 30000},
         "tags": [{"name": "pacs-online", "address": {"node": "pacs", "metric": "online"}, "data_type": "bool"},
                  {"name": "ct-studies-today", "address": {"node": "pacs", "query": {"model": "study", "match": {"StudyDate": "today", "ModalitiesInStudy": "CT"}}}, "data_type": "int"},
                  {"name": "last-study-age", "address": {"node": "pacs", "query": {"model": "study", "match": {"StudyDate": "today"}}, "result": "newest_age_min"}, "data_type": "float", "unit": "min"},
                  {"name": "ct01-worklist", "address": {"node": "pacs", "query": {"model": "worklist", "match": {"ScheduledStationAETitle": "CT01"}}}, "data_type": "int"},
                  {"name": "rx-ct-images-today", "address": {"receiver": "images_today", "modality": "CT"}, "data_type": "int"}]},
        {"type": "webrtc", "name": "Port gate cameras (WebRTC / WHEP)", "description": f"{media.url}/whep/gate1 and /whep/quay3 · bearer token whep-2026",
         "connection": {"endpoints": [{"id": "gate-1", "name": "Gate 1", "url": f"{media.url}/whep/gate1", "token_ref": ""},
                                      {"id": "quay-3", "url": f"{media.url}/whep/quay3", "token_ref": "", "audio": False}]},
         "secrets": {"token": "whep-2026"}, "acquisition": {"default_scan_ms": 10000},
         "tags": [{"name": "gate-1-online", "address": {"endpoint": "gate-1", "metric": "online"}, "data_type": "bool"},
                  {"name": "gate-1-fps", "address": {"endpoint": "gate-1", "metric": "video_fps"}, "data_type": "float", "unit": "fps"},
                  {"name": "gate-1-resolution", "address": {"endpoint": "gate-1", "metric": "resolution"}, "data_type": "string"},
                  {"name": "quay-3-bitrate", "address": {"endpoint": "quay-3", "metric": "video_bitrate_kbps"}, "data_type": "float", "unit": "kbit/s"}]},
        {"type": "lorawan", "name": "Farm sensors (ChirpStack)", "description": f"ChirpStack v4 integration on mqtt://127.0.0.1:{broker_port} · cold room, water tank and greenhouse sensors (EU868)",
         "connection": {"source": "chirpstack", "broker_url": f"mqtt://127.0.0.1:{broker_port}", "chirpstack": {"application_ids": [wl.cs.app_id]},
                        "devices": [{"id": "cold-room-1", "name": "Cold room 1", "dev_eui": "70B3D57ED0050A01"}, {"id": "tank-2", "name": "Water tank 2", "dev_eui": "70B3D57ED0050A02", "decoder": "cayenne"}]},
         "acquisition": {"default_scan_ms": 10000},
         "tags": [{"name": "cold-room-1-temperature", "address": {"device": "cold-room-1", "field": "temperatureSensor.1"}, "data_type": "float", "unit": "°C"},
                  {"name": "cold-room-1-rssi", "address": {"device": "cold-room-1", "metric": "rssi"}, "data_type": "float", "unit": "dBm"},
                  {"name": "tank-2-temperature", "address": {"device": "tank-2", "field": "temperature_1"}, "data_type": "float", "unit": "°C"},
                  {"name": "tank-2-uplink-loss", "address": {"device": "tank-2", "metric": "loss_pct"}, "data_type": "float", "unit": "%"}]},
        {"type": "lorawan", "name": "Farm gateways (packet forwarder)", "description": f"a gateway sends to UDP {wl.udp_port} from 127.0.0.1 · session keys for the cold room sensor",
         "connection": {"source": "semtech_udp", "semtech_udp": {"bind_host": "127.0.0.1", "port": wl.udp_port, "allowed_senders": ["127.0.0.1/32"]},
                        "devices": [{"id": "cold-room-1", "dev_addr": "26011F01", "decoder": "cayenne", "app_s_key_ref": "", "nwk_s_key_ref": ""}]},
         "secrets": {"appskey-cold-room-1": WL_APP, "nwkskey-cold-room-1": WL_NWK}, "acquisition": {"default_scan_ms": 10000},
         "tags": [{"name": "cold-room-1-temperature", "address": {"device": "cold-room-1", "field": "temperature_1"}, "data_type": "float", "unit": "°C"},
                  {"name": "gateway-a235-online", "address": {"gateway": "0016c001ff10a235", "metric": "online"}, "data_type": "bool"}]},
        {"type": "zigbee", "name": "Cold store Zigbee (Zigbee2MQTT)", "description": f"Zigbee2MQTT on mqtt://127.0.0.1:{broker_port} · Aqara climate and door sensors, a Tuya metering plug, a Hue bulb",
         "connection": {"source": "zigbee2mqtt", "broker_url": f"mqtt://127.0.0.1:{broker_port}", "zigbee2mqtt": {"base_topic": "zigbee2mqtt"},
                        "devices": [{"id": "climate", "name": "Cold room climate", "friendly_name": "cold-room/climate"}, {"id": "door", "name": "Cold room door", "friendly_name": "cold-room/door"},
                                    {"id": "compressor", "name": "Compressor plug", "friendly_name": "compressor-plug"}]},
         "acquisition": {"default_scan_ms": 10000},
         "tags": [{"name": "cold-room-temperature", "address": {"device": "climate", "property": "temperature"}, "data_type": "float", "unit": "°C"},
                  {"name": "cold-room-door-open", "address": {"device": "door", "property": "contact"}, "data_type": "bool"},
                  {"name": "compressor-power", "address": {"device": "compressor", "property": "power"}, "data_type": "float", "unit": "W"},
                  {"name": "zigbee-open-for-joining", "address": {"network": "permit_join"}, "data_type": "bool"}]},
        {"type": "zigbee", "name": "Cold store Zigbee (Phoscon / deCONZ)", "description": f"{wl.deconz.url} · API key {wl.deconz.key}",
         "connection": {"source": "deconz", "deconz": {"url": wl.deconz.url, "api_key_ref": ""}, "devices": [{"id": "climate", "name": "Cold room climate", "mac": "00:15:8d:00:01:a2:b3:c4"}]},
         "secrets": {"api-key": wl.deconz.key}, "acquisition": {"default_scan_ms": 10000},
         "tags": [{"name": "cold-room-humidity", "address": {"device": "climate", "property": "humidity"}, "data_type": "float", "unit": "%"}]},
        {"type": "ble", "name": "Cold chain BLE tags", "description": f"Ruuvi Gateway and a Theengs gateway on mqtt://127.0.0.1:{broker_port} · BTHome thermometer, encrypted door sensor, RuuviTag, pallet iBeacon",
         "connection": {"broker_url": f"mqtt://127.0.0.1:{broker_port}", "gateways": [{"id": "store-gw", "kind": "ruuvi_gateway", "mac": wl.ruuvi_gw.mac}, {"id": "dock-gw", "kind": "theengs"}],
                        "devices": [{"id": "fridge", "name": "Fridge thermometer", "mac": "A4:C1:38:11:22:33"}, {"id": "freezer-door", "name": "Freezer door", "mac": "3C:2E:F5:AA:BB:CC", "bindkey_ref": ""},
                                    {"id": "ruuvi", "name": "Ruuvi tag", "mac": "CB:B8:33:4C:88:4F"},
                                    {"id": "pallet-7", "name": "Pallet 7", "ibeacon": {"uuid": "e2c56db5-dffb-48d2-b060-d0f5a71096e0", "major": 100, "minor": 7}}]},
         "secrets": {"bindkey-freezer-door": WL_BINDKEY}, "acquisition": {"default_scan_ms": 10000},
         "tags": [{"name": "fridge-temperature", "address": {"device": "fridge", "field": "temperature"}, "data_type": "float", "unit": "°C"},
                  {"name": "freezer-door-open", "address": {"device": "freezer-door", "field": "door"}, "data_type": "bool"},
                  {"name": "pallet-7-zone", "address": {"device": "pallet-7", "metric": "gateway"}, "data_type": "string"}]},
        {"type": "matter", "name": "Office Matter fabric", "description": f"{wl.matter.url} (python-matter-server API) · Eve Weather, Eve Energy, Aqara door sensor, Hue bridge · OTBR {wl.otbr.url}",
         "connection": {"url": wl.matter.url, "otbr": {"url": wl.otbr.url, "poll_s": 30},
                        "devices": [{"id": "roof-weather", "name": "Roof weather", "node_id": 11}, {"id": "compressor", "name": "Compressor plug", "node_id": 12},
                                    {"id": "freezer-1", "name": "Freezer 1", "node_id": 14, "endpoint": 3}]},
         "acquisition": {"default_scan_ms": 10000},
         "tags": [{"name": "roof-temperature", "address": {"device": "roof-weather", "measurement": "temperature"}, "data_type": "float", "unit": "°C"},
                  {"name": "compressor-power", "address": {"device": "compressor", "measurement": "power"}, "data_type": "float", "unit": "W"},
                  {"name": "freezer-1-temperature", "address": {"device": "freezer-1", "measurement": "temperature"}, "data_type": "float", "unit": "°C"},
                  {"name": "thread-role", "address": {"thread": "state"}, "data_type": "string"}]},
        {"type": "mtconnect", "name": "VMC 07 (MTConnect agent)", "description": f"{vmc.url} · MTConnect 2.2 · devices VMC-3Axis and Lathe-2 · sample stream",
         "connection": {"url": vmc.url, "device": "VMC-3Axis", "interval_ms": 500},
         "tags": [{"name": "vmc07-execution", "address": {"device": "VMC-3Axis", "data_item": "execution"}, "data_type": "string"},
                  {"name": "vmc07-spindle-speed", "address": {"device": "VMC-3Axis", "data_item": "Srpm"}, "data_type": "float", "unit": "rpm"},
                  {"name": "vmc07-part-count", "address": {"device": "VMC-3Axis", "data_item": "part_count"}, "data_type": "int"},
                  {"name": "vmc07-x-position", "address": {"device": "VMC-3Axis", "data_item": "Xact"}, "data_type": "float", "unit": "mm"},
                  {"name": "vmc07-spindle-temp-alarm", "address": {"device": "VMC-3Axis", "data_item": "Stemp_cond"}, "data_type": "string"}]},
        {"type": "mtconnect", "name": "Lathe 2 (SHDR adapter)", "description": f"SHDR adapter 127.0.0.1:{lathe.port} (no agent) · * PING / PONG heartbeat",
         "connection": {"mode": "adapter", "host": "127.0.0.1", "port": lathe.port},
         "tags": [{"name": "lathe2-execution", "address": {"key": "execution"}, "data_type": "string"},
                  {"name": "lathe2-x-position", "address": {"key": "Xact"}, "data_type": "float", "unit": "mm"}]},
        {"type": "iolink", "name": "Line 3 IO-Link master", "description": f"ifm IoT Core {iol.url} · user opcare / {IOLINK_DEMO_PASSWORD} · distance (port 1, IODD), temperature (port 2, IODD), pressure (port 3)",
         "connection": {"api": "iotcore", "url": iol.url, "auth": "basic", "username": "opcare",
                        "devices": [{"id": "tank-level", "port": 1, "name": "Tank 1 level sensor"}, {"id": "oven-temp", "port": 2, "name": "Oven zone 2"},
                                    {"id": "air-pressure", "port": 3, "name": "Air supply"}]},
         "secrets": {"password": IOLINK_DEMO_PASSWORD, "iodd-0": iolink_iodd(1), "iodd-1": iolink_iodd(2)}, "acquisition": {"default_scan_ms": 1000},
         "tags": [{"name": "tank-distance", "address": {"device": "tank-level", "item": "Distance"}, "data_type": "float", "unit": "mm"},
                  {"name": "oven-temperature", "address": {"device": "oven-temp", "item": "Temperature"}, "data_type": "float", "unit": "°C"},
                  {"name": "air-pressure", "address": {"device": "air-pressure", "bit_offset": 0, "bit_length": 32, "type": "float32"}, "data_type": "float", "unit": "bar"},
                  {"name": "tank-sensor-port", "address": {"device": "tank-level", "status": True}, "data_type": "string"}]},
        {"type": "opcua", "name": "Machine hall (OPC UA companion specifications)", "endpoint_url": hall.url, "security_policy": "None", "security_mode": "None",
         "description": "EUROMAP 77 moulding machine IMM-07, umati machine tool DMU-50, PackML filler, Weihenstephan labeller: use Find machines"},
        {"type": "file", "kind": "s3", "name": "Lab and logger exports (S3 bucket)", "bucket": "plant-exports", "region": "eu-central-1", "endpoint": s3.endpoint, "root": "/",
         "access_key_id": "OPCAREKEY", "secret_access_key": "opcare-secret", "time_zone": "Africa/Cairo",
         "files": [{"id": "lab", "pattern": "lims/results_*.csv", "delimiter": ";", "decimal": ",", "skip_rows": 2, "encoding": "utf-8-sig",
                    "key_column": "parameter", "value_column": "result", "time_column": "time", "time_format": "%d.%m.%Y %H:%M:%S", "scan_ms": 30000},
                   {"id": "weather", "pattern": "weather.json", "format": "json", "time_column": "/time", "scan_ms": 30000}],
         "description": "the same exports in an S3-compatible bucket (path style, Signature V4)"},
        {"type": "iec61850", "name": "Wind turbine WTG07 (IEC 61400-25)", "host": "127.0.0.1", "port": turbine.port, "ied_name": "WTG07",
         "description": "3.6 MW turbine: WTUR, WROT, WGEN, WNAC, WMET, WALM; gusty wind, 2 reports",
         "reports": [{"rcb_ref": f"{WTG_LD}/LLN0.BR.brcbOp", "buffered": True, "trigger_options": ["dchg", "qchg", "gi"]},
                     {"rcb_ref": f"{WTG_LD}/LLN0.RP.urcbMX", "buffered": False, "trigger_options": ["dchg", "qchg", "gi"]}],
         "tags": [{"name": "wtg07-power", "address": {"object_ref": f"{WTG_LD}/WTUR1.W.mag.f", "fc": "MX"}, "data_type": "float", "unit": "kW"},
                  {"name": "wtg07-wind", "address": {"object_ref": f"{WTG_LD}/WNAC1.WdSpd.mag.f", "fc": "MX"}, "data_type": "float", "unit": "m/s"},
                  {"name": "wtg07-state", "address": {"object_ref": f"{WTG_LD}/WTUR1.TurSt.actSt", "fc": "ST"}, "data_type": "int"}]},
        {"type": "udp", "name": "GNSS and weather station", "bind_port": udp_port,
         "senders": [{"id": "station", "host": "127.0.0.1", "name": "GNSS + weather station"}]}]}

    bus = InMemoryBus()
    store = Store(f"sqlite:///{args.db or tmp / 'daq.db'}")
    validator = SchemaValidator(find_schemas())
    secrets_dir = tmp / "secrets"
    platform = Platform(store, bus, validator, available_types={"modbus", "udp", "snmp", "mqtt", "opcua", "dnp3", "iec61850", "iec104", "bacnet", "camera", "sql", "rest", "file", "hl7", "astm", "sdc", "fhir", "knx", "lon", "enip", "profinet", "s7", "melsec", "fins", "coap", "lwm2m", "amqp", "dlms", "iec62056", "mbus", "wmbus", "hart", "wits0", "witsml", "etp", "opcda", "can", "nmea2000", "ais", "teltonika", "ocpp", "sunspec", "flow", "websocket", "grpc", "mtconnect", "iolink", "datex2", "transit", "surveillance", "redfish", "ipmi", "prometheus", "netconf", "srt", "gigevision", "dicom", "webrtc", "lorawan", "zigbee", "ble", "matter"}, secrets_dir=secrets_dir)
    await platform.start()
    agent = LocalAgent(bus, {"modbus": ModbusConnector, "udp": UdpConnector, "snmp": SnmpConnector, "mqtt": MqttConnector,
                                "opcua": OpcUaConnector, "dnp3": Dnp3Connector,
                                "iec61850": Iec61850Connector, "iec104": Iec104Connector, "bacnet": BacnetConnector, "camera": CameraConnector,
                             "sql": SqlConnector, "rest": RestConnector, "file": FileConnector,
                             "hl7": Hl7Connector, "astm": AstmConnector, "sdc": SdcConnector, "fhir": FhirConnector,
                             "knx": KnxConnector, "lon": LonConnector, "enip": EnipConnector, "profinet": ProfinetConnector,
                             "s7": S7Connector, "melsec": MelsecConnector, "fins": FinsConnector,
                             "coap": CoapConnector, "lwm2m": Lwm2mConnector, "amqp": AmqpConnector,
                             "dlms": DlmsConnector, "iec62056": Iec62056Connector, "mbus": MbusConnector, "wmbus": WmbusConnector,
                             "hart": HartConnector, "wits0": Wits0Connector, "witsml": WitsmlConnector, "etp": EtpConnector,
                             "can": CanConnector, "nmea2000": Nmea2000Connector, "ais": AisConnector, "teltonika": TeltonikaConnector,
                             "ocpp": OcppConnector, "sunspec": SunSpecConnector,
                             "flow": FlowConnector, "websocket": WebSocketConnector, "grpc": GrpcConnector, "mtconnect": MTConnectConnector, "iolink": IoLinkConnector, "datex2": Datex2Connector, "transit": TransitConnector, "surveillance": SurveillanceConnector, "redfish": RedfishConnector, "ipmi": IpmiConnector, "prometheus": PrometheusConnector, "netconf": NetconfConnector, "srt": SrtConnector, "gigevision": GigEVisionConnector, "dicom": DicomConnector, "webrtc": WebRtcConnector, "lorawan": LoRaWanConnector, "zigbee": ZigbeeConnector, "ble": BleConnector, "matter": MatterConnector}, validator,
                       edge_id="edge-demo", secrets_dir=secrets_dir)
    await agent.start()
    # the OPC Classic bridge: a second edge node (spec 6 rule 9) that runs only the sources placed on it
    bridge = LocalAgent(bus, {"opcda": lambda: OpcdaConnector(backend_factory=lambda conn, guard: OpcSimBackend(conn, guard, opc_plant))}, validator,
                        edge_id=OPC_BRIDGE_EDGE, secrets_dir=secrets_dir, main=False)
    await bridge.start()

    existing = await store.run(store.get_source, SOURCE)
    cfg = demo_config(sim_port)
    if existing:
        await platform.save_source(cfg, "demo-setup", create=False, source_id=SOURCE)
    else:
        await platform.save_source(cfg, "demo-setup", create=True)

    from daq_platform.assets import AssetService
    if not await store.run(store.list_assets):            # the demo's asset model (roadmap step 1.1)
        await AssetService(store).import_(json.loads((pathlib.Path(__file__).parent / "demo_assets.json").read_text()), "demo-setup")

    accounts = Accounts(store)
    await accounts.ensure_admin(args.admin_user, args.admin_password, "Khaled (administrator)")
    hint = {"username": args.admin_user, "password": args.admin_password} if args.login_hint else None
    server = uvicorn.Server(uvicorn.Config(create_app(platform, tokens, demo_info=demo_info, login_hint=hint, accounts=accounts),
                                           host=args.host, port=args.port, log_level="warning", access_log=False))
    url = f"http://{args.host}:{args.port}/"

    async def open_when_ready():
        while not server.started:
            await asyncio.sleep(0.1)
        print(f"\n  Ready. If the browser did not open, go to:\n  {url}\n", flush=True)
        if args.self_test:
            result["ok"] = await self_test(f"http://{args.host}:{args.port}", token, args.self_test)
            server.should_exit = True
        elif args.open:
            webbrowser.open(url)

    result = {"ok": False}
    opener = asyncio.create_task(open_when_ready())
    print(f"\n  Opcare DAQ demo starting\n  Open:  http://{args.host}:{args.port}/\n"
          f"  Sign in: user '{args.admin_user}', password '{args.admin_password}' (Admin tab: add users)\n"
          f"  API:   curl -H 'Authorization: Bearer {token}' http://{args.host}:{args.port}/api/tags\n"
          f"  Stop:  Ctrl+C\n", flush=True)
    try:
        await server.serve()
    finally:
        await bridge.stop()
        await agent.stop()
        for og_sim in (hart_mux, hart_gas, hart_loop, wits_feed, witsml_store, etp_store, can_bus, n2k_net, ais_feed, *trackers, csms, *chargers):
            og_sim.stop()
        await solar.stop()
        await turbine.stop()
        for it_sim in (*exporters, feed, switch, mes):
            it_sim.stop()
        s3.stop()
        sim_task.cancel()
        pump_task.cancel()
        trap_task.cancel()
        for t in mqtt_tasks:
            t.cancel()
        await wl.stop()
        await broker.stop()
        udp_task.cancel()
        rest_task.cancel()
        exports_task.cancel()
        rest.stop()
        for t in med_tasks:
            t.cancel()
        sdc_mon.stop()
        knx_gw.stop()
        lon_router.stop()
        clx.stop()
        slc.stop()
        pn_devices.stop()
        for cpu in (s7_cpu, mc_cpu, fins_cpu):
            cpu.stop()
        coap_dev.stop()
        for t in [*lwm2m_tasks, amqp_task]:
            t.cancel()
        await mq.stop()
        for meter_sim in (dlms_meter, iec_line, mbus_seg, wm_air):
            meter_sim.stop()
        fhir.stop()
        opcua_task.cancel()
        hall_task.cancel()
        sky.stop()
        for x in (bmc7, bmc8, ipmi_bmc, row_b, edge_rtr):
            if x is not None:
                x.stop()
        ct_task.cancel()
        for x in (studio_a, ob_van, cam3, pacs, media):
            await x.stop()
        await hall.stop()
        rtu_task.cancel()
        await rtu.stop()
        gateway_task.cancel()
        await gateway.stop()
        bms_task.cancel()
        await bms.stop()
        cams_task.cancel()
        await gate_cam.stop()
        await bay_cam.stop()
        relay_task.cancel()
        await relay.stop()
        await opcua.stop()
        switch.stop()
        ups.stop()
        await sim.stop()
        await pump.stop()
        await platform.stop()
        store.close()
    return 0 if (result["ok"] or not args.self_test) else 1


if __name__ == "__main__":
    try:
        sys.exit(asyncio.run(main()))
    except KeyboardInterrupt:
        pass
