"""The rig with the platform in one process: the four devices of rig.py, the edge agent with the read-only and the
control connectors, the platform and its HTTP API, set up as a site would be for the command service (step 5.2).

    async with RigPilot() as p:      # p.base, p.platform, p.rig, p.call(token, method, path, body)
        ...

People:
- op.sara (operator): may command the whole rig.
- eng.mona (engineer): may approve on the whole rig.
- khaled (admin): grants, and nothing else.
- control-room (viewer): no grant.
"""
from __future__ import annotations

import asyncio
import json
import pathlib
import socket
import sys
import tempfile
import urllib.error
import urllib.request

HERE = pathlib.Path(__file__).resolve().parent
ROOT = HERE.parents[1]
for p in (HERE, ROOT / "platform", ROOT / "edge"):
    if str(p) not in sys.path:
        sys.path.insert(0, str(p))

from rig import NS, Rig  # noqa: E402  (also puts the connectors on sys.path)

from daq_platform.api import create_app  # noqa: E402
from daq_platform.assets import AssetService  # noqa: E402
from daq_platform.bus import InMemoryBus  # noqa: E402
from daq_platform.services import Platform  # noqa: E402
from daq_platform.store import Store  # noqa: E402
from dnp3_connector import Dnp3Connector  # noqa: E402
from dnp3_control import Dnp3ControlConnector  # noqa: E402
from edge_agent import LocalAgent  # noqa: E402
from iec104_connector import Iec104Connector  # noqa: E402
from iec104_control import Iec104ControlConnector  # noqa: E402
from modbus_connector import ModbusConnector  # noqa: E402
from modbus_control import ModbusControlConnector  # noqa: E402
from opcare_connector_sdk import SchemaValidator  # noqa: E402
from opcare_connector_sdk.testing import find_schemas  # noqa: E402
from opcua_connector import OpcUaConnector  # noqa: E402
from opcua_control import OpcUaControlConnector  # noqa: E402

TOKENS = {"t-op": {"user": "op.sara", "role": "operator"}, "t-eng": {"user": "eng.mona", "role": "engineer"},
          "t-admin": {"user": "khaled", "role": "admin"}, "t-view": {"user": "control-room", "role": "viewer"}}
SITE = "rig"
T = {"cb": "rig.f1.cb1", "es": "rig.f1.es1", "amps": "rig.f1.amps", "sf6": "rig.f1.cb1-sf6", "pump": "rig.ps.p1-run", "speed": "rig.ps.p1-speed",
     "level": "rig.ps.tank-level", "rec": "rig.r1.closed", "local": "rig.r1.local", "sp": "rig.ch1.setpoint", "lwt": "rig.ch1.leaving-temp"}


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def sources(rig: Rig) -> list[dict]:
    base = {"spec": "1.0", "revision": 1, "site": SITE, "enabled": True}
    return [
        {**base, "source_id": "rig-rtu", "type": "iec104", "name": "Feeder F1 RTU (IEC 104)",
         "connection": {"hosts": [{"host": "127.0.0.1", "port": rig.rtu.port}], "common_addresses": [1], "t0_s": 2, "t1_s": 3, "t2_s": 1, "t3_s": 5},
         "acquisition": {"batch_max_ms": 100, "gi_on_connect": True, "gi_period_s": 0},
         "points": [{"tag_id": T["cb"], "address": {"ca": 1, "ioa": 2001, "type": "M_DP_NA_1"}, "data_type": "enum"},
                    {"tag_id": T["es"], "address": {"ca": 1, "ioa": 2002, "type": "M_SP_NA_1"}, "data_type": "bool"},
                    {"tag_id": T["amps"], "address": {"ca": 1, "ioa": 1001, "type": "M_ME_NC_1"}, "data_type": "float", "unit": "A"},
                    {"tag_id": T["sf6"], "address": {"ca": 1, "ioa": 1002, "type": "M_ME_NC_1"}, "data_type": "float", "unit": "bar"}]},
        {**base, "source_id": "rig-plc", "type": "modbus", "name": "Pump station PLC (Modbus TCP)",
         "connection": {"transport": "tcp", "host": "127.0.0.1", "port": rig.plc.port, "devices": [{"id": "plc", "unit_id": 1}]},
         "acquisition": {"default_scan_ms": 200, "batch_max_ms": 100, "request_timeout_ms": 500},
         "points": [{"tag_id": T["pump"], "data_type": "bool", "address": {"device": "plc", "table": "coil", "address": 0, "encoding": "bool"}},
                    {"tag_id": T["speed"], "data_type": "float", "unit": "%", "scaling": {"gain": 0.1},
                     "address": {"device": "plc", "table": "holding_register", "address": 10, "encoding": "uint16"}},
                    {"tag_id": T["level"], "data_type": "float", "unit": "%", "scaling": {"gain": 0.1},
                     "address": {"device": "plc", "table": "input_register", "address": 0, "encoding": "uint16"}}]},
        {**base, "source_id": "rig-recloser", "type": "dnp3", "name": "Recloser R-1 (DNP3)",
         "connection": {"host": "127.0.0.1", "port": rig.recloser.port, "master_address": 1, "outstation_address": 10,
                        "response_timeout_ms": 1500, "keep_alive_s": 5},
         "acquisition": {"batch_max_ms": 100, "integrity_s": 0, "integrity_on_connect": True, "integrity_period_s": 0,
                         "class_polls": {"class1_ms": 200, "class2_ms": 200, "class3_ms": 400}},
         "points": [{"tag_id": T["rec"], "address": {"group": "binary_output_status", "index": 0}, "data_type": "bool"},
                    {"tag_id": T["local"], "address": {"group": "binary_input", "index": 1}, "data_type": "bool"}]},
        {**base, "source_id": "rig-chiller", "type": "opcua", "name": "Chiller CH-1 (OPC UA)",
         "connection": {"endpoint_url": rig.chiller.url, "security_policy": "None", "security_mode": "None", "session_timeout_ms": 60000},
         "acquisition": {"batch_max_ms": 100, "integrity_s": 0, "request_timeout_ms": 2000, "publishing_interval_ms": 100},
         "points": [{"tag_id": T["sp"], "address": {"node_id": f"nsu={NS};s=CH1.Setpoint"}, "data_type": "float", "unit": "°C"},
                    {"tag_id": T["lwt"], "address": {"node_id": f"nsu={NS};s=CH1.LeavingTemp"}, "data_type": "float", "unit": "°C"}]},
    ]


ASSETS = [{"asset_id": "rig", "kind": "site", "name": "Control test rig", "name_ar": "منصة اختبار التحكم"},
          {"asset_id": "rig-f1", "kind": "area", "name": "Feeder F1", "name_ar": "المغذي 1", "parent_id": "rig"},
          {"asset_id": "rig-cb1", "kind": "equipment", "name": "Breaker CB-1", "name_ar": "القاطع CB-1", "parent_id": "rig-f1",
           "tags": [{"role": "sf6", "tag_id": T["sf6"]}]},
          {"asset_id": "rig-ps", "kind": "area", "name": "Pump station", "name_ar": "محطة الضخ", "parent_id": "rig"},
          {"asset_id": "rig-p1", "kind": "equipment", "name": "Pump P-1", "name_ar": "المضخة P-1", "parent_id": "rig-ps"},
          {"asset_id": "rig-r1", "kind": "equipment", "name": "Recloser R-1", "name_ar": "معيد الغلق R-1", "parent_id": "rig-f1"},
          {"asset_id": "rig-plant", "kind": "area", "name": "Chiller plant", "name_ar": "محطة التبريد", "parent_id": "rig"},
          {"asset_id": "rig-ch1", "kind": "equipment", "name": "Chiller CH-1", "name_ar": "المبرد CH-1", "parent_id": "rig-plant"}]

CONTROL = {
    "rig-rtu": [{"tag_id": T["cb"], "label": "CB-1 breaker", "mode": "sbo", "command": {"ioa": 2501, "type": "C_DC_NA_1"}, "critical": True,
                 "asset_id": "rig-cb1", "interlocks": [{"kind": "value", "tag_id": T["es"], "op": "==", "value": False, "max_age_s": 8,
                                                         "text": "Earth switch ES-1 open"}, {"kind": "alarm"}]}],
    "rig-plc": [{"tag_id": T["pump"], "label": "P-1 run", "asset_id": "rig-p1",
                 "interlocks": [{"kind": "value", "tag_id": T["level"], "op": ">=", "value": 10, "max_age_s": 30, "text": "Tank above 10 %"}]},
                {"tag_id": T["speed"], "label": "P-1 speed", "asset_id": "rig-p1", "min": 20, "max": 100}],
    "rig-recloser": [{"tag_id": T["rec"], "label": "R-1 recloser", "mode": "sbo", "command": {"group": 12, "index": 0, "trip_close": True},
                      "pulse_ms": 500, "critical": True, "asset_id": "rig-r1"}],
    "rig-chiller": [{"tag_id": T["sp"], "label": "CH-1 set-point", "asset_id": "rig-ch1", "min": 5, "max": 12}],
}
ALARM = {"rule_id": "cb1-sf6-low", "name": "CB-1 SF6 pressure low", "name_ar": "انخفاض ضغط غاز SF6 في القاطع CB-1",
         "target": {"tag": T["sf6"]}, "condition": {"type": "low", "limit": 5.0, "deadband": 0.2}, "priority": "high"}


def http(base: str, token: str, method: str, path: str, body=None):
    req = urllib.request.Request(base + path, method=method, data=None if body is None else json.dumps(body).encode(),
                                 headers={"Authorization": f"Bearer {token}", "Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=60) as r:
            return r.status, json.loads(r.read() or b"null")
    except urllib.error.HTTPError as e:
        return e.code, json.loads(e.read() or b"null")


class RigPilot:
    def __init__(self, port: int | None = None, host: str = "127.0.0.1"):
        self.port, self.host = port or free_port(), host

    async def __aenter__(self):
        return await self.start()

    async def __aexit__(self, *exc):
        await self.stop()

    async def call(self, token, method, path, body=None):
        return await asyncio.to_thread(http, self.base, token, method, path, body)

    async def until(self, pred, what: str, timeout: float = 15) -> None:
        for _ in range(int(timeout / 0.1)):
            if pred():
                return
            await asyncio.sleep(0.1)
        raise AssertionError(f"timed out waiting for {what}")

    def latest(self, tag: str):
        v = self.store.latest_of([tag]).get(tag)
        return v[0] if v else None

    async def start(self) -> "RigPilot":
        import uvicorn
        self.rig = await Rig().start()
        validator = SchemaValidator(find_schemas())
        self.bus, self.store = InMemoryBus(), Store("sqlite://:memory:")
        self.platform = Platform(self.store, self.bus, validator, available_types={"modbus", "opcua", "iec104", "dnp3"},
                                 secrets_dir=pathlib.Path(tempfile.mkdtemp(prefix="rig-secrets-")))
        await self.platform.start()
        self.agent = LocalAgent(self.bus, {"modbus": ModbusConnector, "opcua": OpcUaConnector, "iec104": Iec104Connector, "dnp3": Dnp3Connector},
                                validator, site=SITE, secrets_dir=self.platform.secrets_dir,
                                controls={"modbus": ModbusControlConnector, "opcua": OpcUaControlConnector, "iec104": Iec104ControlConnector,
                                          "dnp3": Dnp3ControlConnector})
        await self.agent.start()
        app = create_app(self.platform, TOKENS)
        self.server = uvicorn.Server(uvicorn.Config(app, host=self.host, port=self.port, log_level="error"))
        self._srv = asyncio.create_task(self.server.serve())
        while not self.server.started:
            await asyncio.sleep(0.05)
        self.base = f"http://127.0.0.1:{self.port}"
        for cfg in sources(self.rig):
            st, r = await self.call("t-admin", "POST", "/api/sources", cfg)
            assert st in (200, 201), r
        await AssetService(self.store).import_({"assets": ASSETS}, "rig-setup")
        await self.platform.alarms.load()
        st, r = await self.call("t-admin", "POST", "/api/alarm-rules", ALARM)
        assert st in (200, 201), r
        for sid, pts in CONTROL.items():
            st, r = await self.call("t-admin", "PUT", f"/api/sources/{sid}/control", {"enabled": True, "points": pts})
            assert st == 200, r
        for user, g in (("op.sara", {"command": True, "scope": {"sites": [SITE]}}), ("eng.mona", {"approve": True, "scope": {"sites": [SITE]}})):
            st, r = await self.call("t-admin", "PUT", f"/api/control-grants/{user}", g)
            assert st == 200, r
        from opcare_control import ControlRuntime
        await self.until(lambda: all(type(self.agent.running.get((SITE, sid), (None,))[0]) is ControlRuntime
                                     and self.agent.running[(SITE, sid)][0].state == "running" and self.agent.running[(SITE, sid)][0].control
                                     for sid in CONTROL), "four control connectors running", 30)
        await self.until(lambda: len(self.store.latest_of(list(T.values()))) == len(T), "every rig value", 30)
        return self

    async def stop(self) -> None:
        self.server.should_exit = True
        await asyncio.gather(self._srv, return_exceptions=True)
        await self.agent.stop()
        await self.platform.stop()
        await self.rig.stop()
        self.store.close()
