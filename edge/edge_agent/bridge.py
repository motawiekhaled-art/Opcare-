"""Opcare edge agent for a real site, connected to the site's MQTT broker: with `--main` the site's main edge node
(it runs every source without an `edge_id` and answers "Test connection" for unsaved sources), otherwise a second
edge node such as the OPC Classic bridge on the Windows computer of an OPC DA / HDA server (COM/DCOM only works there).

    python -m edge_agent.bridge --main --broker mqtt://127.0.0.1:1883 --site plant-1 --edge-id edge-01 \
        --username edge --password-file /run/secrets/mqtt_password --connectors all      # main edge node (deploy/)

It connects to the site's MQTT broker (the main edge node's, over TLS), runs the sources whose configuration names
its edge id (spec 6 rule 9) with the connectors installed here, and answers "Test connection" and "Browse" for them
on its own admin component `agent-{edge_id}`. Each connector gets its own MQTT session (spec 3 and 4), with the
bridge's broker account.

    python -m edge_agent.bridge --broker mqtts://edge-01.site.local:8883 --site ss-cairo --edge-id opc-host-01 \
        --username bridge-opc-host-01 --password-file C:\\ProgramData\\Opcare\\bridge\\mqtt_password \
        --ca-file C:\\ProgramData\\Opcare\\bridge\\site-ca.pem --data-dir C:\\ProgramData\\Opcare\\bridge\\data

On Windows, edge_agent.winservice installs the same thing as the service "OpcareBridge".
"""
from __future__ import annotations

import argparse
import asyncio
import importlib
import itertools
import logging
import pathlib
import signal
import threading
from typing import Callable
from urllib.parse import urlparse

from opcare_connector_sdk import Env, JsonLog, Runtime, SchemaValidator
from opcare_connector_sdk.testing import find_schemas

from .agent import LocalAgent

log = logging.getLogger("daq.bridge")
# every connector type and its class (module:class); `--connectors all` loads those that import on this computer
CONNECTORS = {
    "ais": "ais_connector:AisConnector",
    "amqp": "amqp_connector:AmqpConnector",
    "astm": "astm_connector:AstmConnector",
    "bacnet": "bacnet_connector:BacnetConnector",
    "ble": "ble_connector:BleConnector",
    "camera": "camera_connector:CameraConnector",
    "can": "can_connector:CanConnector",
    "coap": "coap_connector:CoapConnector",
    "datex2": "datex2_connector:Datex2Connector",
    "dicom": "dicom_connector:DicomConnector",
    "dlms": "dlms_connector:DlmsConnector",
    "dnp3": "dnp3_connector:Dnp3Connector",
    "enip": "enip_connector:EnipConnector",
    "etp": "etp_connector:EtpConnector",
    "fhir": "fhir_connector:FhirConnector",
    "file": "file_connector:FileConnector",
    "fins": "fins_connector:FinsConnector",
    "flow": "flow_connector:FlowConnector",
    "gigevision": "gigevision_connector:GigEVisionConnector",
    "grpc": "grpc_connector:GrpcConnector",
    "hart": "hart_connector:HartConnector",
    "hl7": "hl7_connector:Hl7Connector",
    "iec104": "iec104_connector:Iec104Connector",
    "iec61850": "iec61850_connector:Iec61850Connector",
    "iec62056": "iec62056_connector:Iec62056Connector",
    "iolink": "iolink_connector:IoLinkConnector",
    "ipmi": "ipmi_connector:IpmiConnector",
    "knx": "knx_connector:KnxConnector",
    "lon": "lon_connector:LonConnector",
    "lorawan": "lorawan_connector:LoRaWanConnector",
    "lwm2m": "lwm2m_connector:Lwm2mConnector",
    "matter": "matter_connector:MatterConnector",
    "mbus": "mbus_connector:MbusConnector",
    "melsec": "melsec_connector:MelsecConnector",
    "modbus": "modbus_connector:ModbusConnector",
    "mqtt": "mqtt_connector:MqttConnector",
    "mtconnect": "mtconnect_connector:MTConnectConnector",
    "netconf": "netconf_connector:NetconfConnector",
    "nmea2000": "nmea2000_connector:Nmea2000Connector",
    "ocpp": "ocpp_connector:OcppConnector",
    "opcda": "opcda_connector:OpcdaConnector",
    "opcua": "opcua_connector:OpcUaConnector",
    "profinet": "profinet_connector:ProfinetConnector",
    "prometheus": "prometheus_connector:PrometheusConnector",
    "redfish": "redfish_connector:RedfishConnector",
    "rest": "rest_connector:RestConnector",
    "s7": "s7_connector:S7Connector",
    "sdc": "sdc_connector:SdcConnector",
    "snmp": "snmp_connector:SnmpConnector",
    "sql": "sql_connector:SqlConnector",
    "srt": "srt_connector:SrtConnector",
    "sunspec": "sunspec_connector:SunSpecConnector",
    "surveillance": "surveillance_connector:SurveillanceConnector",
    "teltonika": "teltonika_connector:TeltonikaConnector",
    "transit": "transit_connector:TransitConnector",
    "udp": "udp_connector:UdpConnector",
    "webrtc": "webrtc_connector:WebRtcConnector",
    "websocket": "websocket_connector:WebSocketConnector",
    "wits0": "wits0_connector:Wits0Connector",
    "witsml": "witsml_connector:WitsmlConnector",
    "wmbus": "wmbus_connector:WmbusConnector",
    "zigbee": "zigbee_connector:ZigbeeConnector",
}


def topic_matches(pattern: str, topic: str) -> bool:
    p, t = pattern.split("/"), topic.split("/")
    for i, x in enumerate(p):
        if x == "#":
            return True
        if i >= len(t) or (x != "+" and x != t[i]):
            return False
    return len(p) == len(t)


class MqttBus:
    """publish / subscribe / unsubscribe over paho-mqtt 2.x (EPL-2.0/EDL-1.0), the interface LocalAgent uses."""

    def __init__(self, url: str, client_id: str, username: str, password: str, ca_file: str | None = None):
        import paho.mqtt.client as mqtt
        self.url = urlparse(url)
        self.c = mqtt.Client(callback_api_version=mqtt.CallbackAPIVersion.VERSION2, client_id=client_id, protocol=mqtt.MQTTv5)
        self.c.username_pw_set(username, password)
        if self.url.scheme == "mqtts":
            self.c.tls_set(ca_certs=ca_file)
        self.subs: dict[int, tuple[str, Callable]] = {}
        self.ids = itertools.count(1)
        self.lock = threading.Lock()
        self.connected = threading.Event()
        self.c.on_message = self._dispatch
        self.c.on_connect = self._on_connect
        self.c.on_disconnect = lambda *a, **k: self.connected.clear()
        self.c.connect_async(self.url.hostname, self.url.port or (8883 if self.url.scheme == "mqtts" else 1883), keepalive=30)
        self.c.loop_start()

    def _on_connect(self, client, userdata, flags, reason_code, properties):
        with self.lock:
            pats = {p for p, _ in self.subs.values()}
        for p in pats:
            client.subscribe(p, 1)
        self.connected.set()
        log.info("connected to %s", self.url.hostname)

    def _dispatch(self, client, userdata, msg):
        with self.lock:
            subs = list(self.subs.values())
        for p, h in subs:
            if topic_matches(p, msg.topic):
                try:
                    h(msg.topic, msg.payload)
                except Exception:                                   # noqa: BLE001
                    log.exception("handler failed for %s", msg.topic)

    def publish(self, topic: str, payload, retain: bool = False) -> None:
        self.c.publish(topic, payload, qos=1, retain=retain)

    def subscribe(self, pattern: str, handler) -> int:
        sid = next(self.ids)
        with self.lock:
            self.subs[sid] = (pattern, handler)
        self.c.subscribe(pattern, 1)
        return sid

    def unsubscribe(self, sid: int) -> None:
        with self.lock:
            pat = self.subs.pop(sid, (None,))[0]
            still = any(p == pat for p, _ in self.subs.values())
        if pat and not still:
            self.c.unsubscribe(pat)

    def close(self) -> None:
        self.c.loop_stop()
        self.c.disconnect()


class BridgeAgent(LocalAgent):
    """LocalAgent for a non-main edge node whose connectors talk MQTT themselves (spec 3 environment)."""

    def __init__(self, bus, connectors, validator, site: str, edge_id: str, broker: str, username: str, password_file: str,
                 ca_file: str | None, data_dir: pathlib.Path, secrets_dir: pathlib.Path, log_level: str = "info", main: bool = False,
                 controls: dict | None = None):
        super().__init__(bus, connectors, validator, site, edge_id, log_level, secrets_dir, main=main, controls=controls)
        self.broker, self.username, self.password_file, self.ca_file, self.data_dir = broker, username, password_file, ca_file, data_dir

    def _start(self, key: tuple[str, str], ctype: str) -> None:
        site, source_id = key
        data = self.data_dir / source_id
        data.mkdir(parents=True, exist_ok=True)
        env = Env({"OPCARE_SITE": site, "OPCARE_EDGE_ID": self.edge_id, "OPCARE_SOURCE_ID": source_id, "OPCARE_MQTT_URL": self.broker,
                   "OPCARE_MQTT_USERNAME": self.username, "OPCARE_MQTT_PASSWORD_FILE": self.password_file,
                   "OPCARE_SECRETS_DIR": str(self.secrets), "OPCARE_DATA_DIR": str(data), "OPCARE_LOG_LEVEL": self.log_level,
                   **({"OPCARE_MQTT_CA_FILE": self.ca_file} if self.ca_file else {})})
        rt_cls, factory, validator = self._parts(key, ctype)
        rt = rt_cls(factory(), env=env, validator=validator, log=JsonLog(source_id, self.log_level))
        self.running[key] = (rt, asyncio.create_task(rt.main()))
        self.variant[key] = (ctype, rt_cls is not Runtime)
        log.info("started %s%s connector for %s/%s", ctype, " control" if rt_cls is not Runtime else "", site, source_id)


CONTROL_CONNECTORS = {           # spec 12a: control connectors, run only for sources whose control document is enabled
    "modbus": "modbus_control:ModbusControlConnector",
    "opcua": "opcua_control:OpcUaControlConnector",
    "iec104": "iec104_control:Iec104ControlConnector",
    "dnp3": "dnp3_control:Dnp3ControlConnector",
}


def load_controls(names: list[str]) -> dict[str, Callable]:
    """Control connector classes for the given types that have one and whose package imports here."""
    out = {}
    for t in (CONTROL_CONNECTORS if names == ["all"] else [n for n in names if n in CONTROL_CONNECTORS]):
        mod, cls = CONTROL_CONNECTORS[t].split(":")
        try:
            out[t] = getattr(importlib.import_module(mod), cls)
        except ImportError as e:
            log.info("control connector %s not available here (%s)", t, e)
    return out


def load_connectors(names: list[str]) -> dict[str, Callable]:
    """Connector classes by type. "all": every type whose package imports here (opcda needs Windows and pywin32)."""
    out = {}
    every = names == ["all"]
    for t in (CONNECTORS if every else names):
        mod, cls = CONNECTORS[t].split(":")
        try:
            out[t] = getattr(importlib.import_module(mod), cls)
        except Exception as e:                               # noqa: BLE001 - e.g. a Linux-only socket family on Windows
            if not every:
                raise
            log.info("connector %s not available here (%s: %s)", t, type(e).__name__, e)
    return out


def parse(argv=None) -> argparse.Namespace:
    ap = argparse.ArgumentParser(prog="opcare-edge", description="Opcare edge agent (the main edge node with --main, or a second edge node)")
    ap.add_argument("--broker", required=True, help="the site broker, e.g. mqtts://edge-01:8883")
    ap.add_argument("--site", required=True)
    ap.add_argument("--edge-id", required=True, help="this node's edge id: sources with this edge_id run here")
    ap.add_argument("--username", required=True)
    ap.add_argument("--password-file", required=True)
    ap.add_argument("--ca-file", help="the site CA certificate (PEM), when the broker's certificate is not publicly trusted")
    ap.add_argument("--data-dir", default="data")
    ap.add_argument("--secrets-dir", default="secrets")
    ap.add_argument("--connectors", default="opcda", help="comma-separated connector types installed here, or all")
    ap.add_argument("--main", action="store_true", help="the site's main edge node: runs every source without an edge_id")
    ap.add_argument("--log-level", default="info")
    a = ap.parse_args(argv)
    if a.connectors and a.connectors != "all" and any(t not in CONNECTORS for t in a.connectors.split(",")):
        ap.error(f"unknown connector type; available: {', '.join(CONNECTORS)}")
    return a


async def run(a: argparse.Namespace, stop: asyncio.Event | None = None) -> None:
    pw = pathlib.Path(a.password_file).read_text().strip()
    bus = MqttBus(a.broker, f"{a.site}.bridge.{a.edge_id}", a.username, pw, a.ca_file)
    agent = BridgeAgent(bus, load_connectors(a.connectors.split(",")), SchemaValidator(find_schemas()), a.site, a.edge_id,
                        a.broker, a.username, a.password_file, a.ca_file, pathlib.Path(a.data_dir), pathlib.Path(a.secrets_dir), a.log_level, main=getattr(a, "main", False),
                        controls=load_controls(a.connectors.split(",")))
    await agent.start()
    stop = stop or asyncio.Event()
    try:
        asyncio.get_running_loop().add_signal_handler(signal.SIGTERM, stop.set)
    except (NotImplementedError, RuntimeError):
        pass
    try:
        await stop.wait()
    finally:
        await agent.stop()
        bus.close()


def main(argv=None) -> None:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    asyncio.run(run(parse(argv)))


if __name__ == "__main__":
    main()
