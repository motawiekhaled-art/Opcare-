"""Asset templates (roadmap step 1.2): the built-in industry packs, the auto-binding matcher, and the step's test — one
template binds every tag of a pump whether it comes over Modbus, OPC UA or MQTT, each named in its own style — then
conformance, typed attributes, custom templates and roles, and the screens in a real browser.

Run from the repository root:  python -m pytest platform/tests/test_templates.py -q
"""
import asyncio
import json
import math
import pathlib
import sys
import time

ROOT = pathlib.Path(__file__).resolve().parents[2]
for p in ("platform", "edge", "connectors/sdk-python", "connectors/modbus", "connectors/opcua", "connectors/mqtt", "tools/simulators", "tools/demo"):
    sys.path.insert(0, str(ROOT / p))

import pytest  # noqa: E402
import uvicorn  # noqa: E402

from daq_platform.accounts import Accounts  # noqa: E402
from daq_platform.api import create_app  # noqa: E402
from daq_platform.bus import InMemoryBus  # noqa: E402
from daq_platform.services import Platform  # noqa: E402
from daq_platform.store import Store  # noqa: E402
from daq_platform.templates import TemplateService, address_names, load_packs, propose, words  # noqa: E402
from edge_agent import LocalAgent  # noqa: E402
from modbus_connector import ModbusConnector  # noqa: E402
from modbus_sim import ModbusSimulator  # noqa: E402
from mqtt_broker import MqttBroker  # noqa: E402
from mqtt_connector import MqttConnector  # noqa: E402
from opcua_connector import OpcUaConnector  # noqa: E402
from opcua_server import OpcUaServer  # noqa: E402
from test_config_screens import VALIDATOR, free_port, http  # noqa: E402

NS = "urn:opcare:sim:pumps"
ADMIN_PW = "Templates-admin-2026"
TOKENS = {"t-view": {"user": "viewer", "role": "viewer"}, "t-eng": {"user": "eng", "role": "engineer"}, "t-admin": {"user": "boss", "role": "admin"}}

# Pump P-101 on a Modbus PLC: descriptive tag ids, no names in the addresses
MODBUS_PUMP = [("running", "coil", 0, "bool", None), ("fault", "coil", 1, "bool", None),
               ("flow", "holding_register", 0, "float", "m3/h"), ("discharge-pressure", "holding_register", 2, "float", "bar"),
               ("suction-pressure", "holding_register", 4, "float", "bar"), ("motor-current", "holding_register", 6, "float", "A"),
               ("power", "holding_register", 8, "float", "kW"), ("speed", "holding_register", 10, "float", "rpm"),
               ("bearing-temp", "holding_register", 12, "float", "°C"), ("vibration", "holding_register", 14, "float", "mm/s"),
               ("run-hours", "holding_register", 16, "float", "h"), ("energy", "holding_register", 18, "float", "kWh")]
# Pump P-102 on an OPC UA server: instrument-code tag ids, the meaning is in the browse names
OPCUA_PUMP = [("rs-102", "RunStatus", True, "bool", None), ("xa-102", "PumpTrip", False, "bool", None),
              ("fit-102", "FlowRate", 182.5, "float", "m3/h"), ("pit-102b", "OutletPressure", 4.4, "float", "bar"),
              ("pit-102a", "InletPressure", 120.0, "float", "kPa"), ("it-102", "MotorCurrent", 210.0, "float", "A"),
              ("jt-102", "ActivePower", 118.0, "float", "kW"), ("st-102", "VfdOutputFrequency", 48.2, "float", "Hz"),
              ("tt-102", "BearingTemp", 61.0, "float", "degC"), ("vt-102", "VibrationVelocity", 2.1, "float", "mm/s"),
              ("hours-102", "OperatingHours", 20412.0, "float", "h"), ("kwh-102", "EnergyTotal", 1.25e6, "float", "kWh")]
# Pump P-103 behind an MQTT gateway: neutral channel tag ids, the meaning is in the JSON keys
MQTT_PUMP = [("ch01", "isRunning", "bool", None), ("ch02", "faultActive", "bool", None), ("ch03", "flow_rate", "float", "l/s"),
             ("ch04", "disch_press", "float", "psi"), ("ch05", "suct_press", "float", "psi"), ("ch06", "amps", "float", "A"),
             ("ch07", "kw", "float", "kW"), ("ch08", "rpm", "float", "rpm"), ("ch09", "bearing_temperature", "float", "°F"),
             ("ch10", "vib", "float", "in/s"), ("ch11", "runhours", "float", "h"), ("ch12", "kwh_total", "float", "kWh")]


def T(tid, dt="float", unit=None, names=()):
    return {"tag_id": tid, "data_type": dt, "unit": unit, "name": None, "names": list(names)}


# ===================================================================== the packs and the matcher
def test_packs_are_valid_and_cover_the_five_equipment_types():
    packs = load_packs()
    assert {"centrifugal-pump", "water-chiller", "power-meter", "air-compressor", "power-transformer"} <= set(packs)
    for t in packs.values():
        assert t["builtin"] and t["kind"] == "equipment" and t["industry"] and t["description"]
        assert any(r.get("required") for r in t["roles"]) and t["attributes"]
        assert all(r["match"] for r in t["roles"])
        # every role finds a tag named after its own label, and only that role takes it
        tags = [T(f"x.e1.{'-'.join(words(r['label']))}", {"bool": "bool", "string": "string"}.get(r["data_type"], "float")) for r in t["roles"]]
        got = propose(t, tags, "x.e1.")
        assert not got["missing_required"] and not got["unmatched_tags"], (t["template_id"], got["unmatched_tags"], got["missing_required"])


def test_matcher_reads_names_types_units_and_reports_ties():
    packs = load_packs()
    pump, meter, chiller, tr = packs["centrifugal-pump"], packs["power-meter"], packs["water-chiller"], packs["power-transformer"]
    assert words("VfdOutputFrequency") == ["vfd", "output", "frequency"]
    assert address_names({"node_id": f"nsu={NS};s=P102.FlowRate"}) == ["FlowRate"]
    assert address_names({"node_id": "ns=2;i=1234"}) == [] and address_names({"device": "plc", "table": "coil", "address": 0}) == []
    # compound and abbreviated names
    r = propose(pump, [T("a.b.isrunning", "bool"), T("a.b.dischpress", unit="bar"), T("a.b.flowrate", unit="l/s")], "a.b.")
    assert {b["role"]: b["tag_id"] for b in r["bindings"]} == {"running": "a.b.isrunning", "discharge_pressure": "a.b.dischpress", "flow": "a.b.flowrate"}
    # the data type and the unit must suit the role
    r = propose(pump, [T("a.b.running", "float"), T("a.b.flow", unit="bar")], "a.b.")
    assert r["bindings"] == [] and {x["role"] for x in r["rejected"]} == {"running", "flow"} and r["missing_required"] == ["running", "flow", "discharge_pressure"]
    # longer phrases win: running hours is not "running"
    r = propose(pump, [T("a.b.running", "bool"), T("a.b.running-hours", unit="h")], "a.b.")
    assert {b["role"]: b["tag_id"] for b in r["bindings"]} == {"running": "a.b.running", "run_hours": "a.b.running-hours"}
    # the demo substation's naming
    names = ["p-total", "q-total", "voltage-l1", "current-l1", "frequency", "pf", "energy-import"]
    r = propose(meter, [T(f"ss.m.{n}") for n in names] + [T("ss.m.breaker-closed", "bool")], "ss.m.")
    assert len(r["bindings"]) == 7 and r["unmatched_tags"] == ["ss.m.breaker-closed"] and not r["missing_required"]
    r = propose(chiller, [T("b.ch1.chws-temp", unit="°C"), T("b.ch1.chwr-temp", unit="°C"), T("b.ch1.chw-sp", unit="°C"), T("b.ch1.run", "bool")], "b.ch1.")
    assert {b["role"] for b in r["bindings"]} == {"chw_supply_temperature", "chw_return_temperature", "setpoint", "running"}
    r = propose(tr, [T("t.oil-temp"), T("t.winding-temp"), T("t.oil-temp-alarm", "bool"), T("t.buchholz-trip", "bool")])
    assert {b["role"] for b in r["bindings"]} == {"oil_temperature", "winding_temperature", "oil_temperature_alarm", "buchholz_trip"}
    # two pumps under one prefix: a tie, reported
    r = propose(pump, [T("ps.pump.p1-running", "bool"), T("ps.pump.p2-running", "bool")], "ps.pump.")
    assert r["ambiguous"] == ["running"] and r["bindings"][0]["alternatives"] == ["ps.pump.p2-running"]


def test_custom_templates_are_validated():
    errors = []
    TemplateService.clean({"template_id": "X", "name": "", "kind": "planet", "roles": [{"role": "Flow", "data_type": "liquid", "match": "flow"}],
                           "attributes": [{"name": "Type", "type": "choice"}, {"name": "Type", "type": "colour"}]}, errors)
    text = " | ".join(errors)
    for part in ("template_id", "name:", "kind:", "roles/0/role", "roles/0/data_type", "roles/0/match", "choices", "given twice", "attributes/1/type"):
        assert part in text, (part, errors)


# ===================================================================== the step 1.2 test over three protocols
class Stack:
    def __init__(self, db: str = "sqlite://:memory:"):
        self.db = db

    async def __aenter__(self):
        self.sim = ModbusSimulator()
        self.sim_port = await self.sim.start()
        self.ua = OpcUaServer(namespace=NS)
        for _, name, value, _, _ in OPCUA_PUMP:
            self.ua.add_variable(f"P102.{name}", value, folder="P102")
        await self.ua.start()
        self.broker = MqttBroker()
        self.mqtt_port = await self.broker.start()
        self.drive = asyncio.create_task(self._drive())
        self.bus, self.store = InMemoryBus(), Store(self.db)
        types = {"modbus": ModbusConnector, "opcua": OpcUaConnector, "mqtt": MqttConnector}
        self.platform = Platform(self.store, self.bus, VALIDATOR, available_types=set(types))
        await self.platform.start()
        self.agent = LocalAgent(self.bus, types, VALIDATOR)
        await self.agent.start()
        self.accounts = Accounts(self.store)
        await self.accounts.ensure_admin("admin", ADMIN_PW, "Khaled")
        self.port = free_port()
        app = create_app(self.platform, TOKENS, accounts=self.accounts)
        self.server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=self.port, log_level="error"))
        self.srv = asyncio.create_task(self.server.serve())
        while not self.server.started:
            await asyncio.sleep(0.05)
        self.base = f"http://127.0.0.1:{self.port}"
        return self

    async def _drive(self):
        t0 = time.time()
        while True:
            t = time.time() - t0
            self.sim.set_bit(1, "coil", 0, True)
            self.sim.set_bit(1, "coil", 1, False)
            for i, v in enumerate((165 + 5 * math.sin(t), 4.2, 0.4, 215.0, 120.0, 1480.0, 58.0, 2.3, 18240.0, 912345.0)):
                self.sim.set_value(1, "holding_register", 2 * i, ">f", v)
            self.ua.set("P102.FlowRate", 182.5 + math.sin(t))
            self.broker.publish("ps-west/p103/telemetry", json.dumps({
                "isRunning": True, "faultActive": False, "flow_rate": 48.0 + math.sin(t), "disch_press": 62.0, "suct_press": 5.5, "amps": 190.0,
                "kw": 105.0, "rpm": 1475.0, "bearing_temperature": 140.0, "vib": 0.09, "runhours": 9120.0, "kwh_total": 455000.0}))
            await asyncio.sleep(0.5)

    async def __aexit__(self, *exc):
        self.drive.cancel()
        self.server.should_exit = True
        await asyncio.gather(self.srv, self.drive, return_exceptions=True)
        await self.agent.stop()
        await self.platform.stop()
        await self.sim.stop()
        await self.ua.stop()
        await self.broker.stop()
        self.store.close()

    async def call(self, method, path, token="t-eng", body=None):
        return await asyncio.to_thread(http, method, self.base + path, token, body)

    async def sources(self):
        acq = {"batch_max_ms": 200, "integrity_s": 0, "request_timeout_ms": 3000}
        mb = {"site": "ps-west", "source_id": "pump-101", "name": "P-101 PLC", "type": "modbus", "enabled": True,
              "connection": {"transport": "tcp", "host": "127.0.0.1", "port": self.sim_port, "devices": [{"id": "plc", "unit_id": 1}]},
              "acquisition": {**acq, "default_scan_ms": 500},
              "points": [{"tag_id": f"ps-west.p101.{n}", "data_type": dt, **({"unit": u} if u else {}),
                          "address": {"device": "plc", "table": tb, "address": a, **({"encoding": "float32"} if dt == "float" else {"encoding": "bool"})}}
                         for n, tb, a, dt, u in MODBUS_PUMP]}
        ua = {"site": "ps-west", "source_id": "pump-102", "name": "P-102 OPC UA", "type": "opcua", "enabled": True,
              "connection": {"endpoint_url": self.ua.url, "security_policy": "None", "security_mode": "None"},
              "acquisition": {**acq, "default_scan_ms": 500, "publishing_interval_ms": 200},
              "points": [{"tag_id": f"ps-west.p102.{tid}", "address": {"node_id": f"nsu={NS};s=P102.{name}"}, "data_type": dt, **({"unit": u} if u else {})}
                         for tid, name, _, dt, u in OPCUA_PUMP]}
        mq = {"site": "ps-west", "source_id": "pump-103", "name": "P-103 gateway", "type": "mqtt", "enabled": True,
              "connection": {"broker_url": f"mqtt://127.0.0.1:{self.mqtt_port}", "protocol_version": "5", "keepalive_s": 10,
                             "subscriptions": [{"topic_filter": "ps-west/p103/#", "qos": 0}]},
              "acquisition": acq,
              "points": [{"tag_id": f"ps-west.p103.{tid}", "address": {"topic": "ps-west/p103/telemetry", "format": "json", "value_pointer": f"/{key}"},
                          "data_type": dt, **({"unit": u} if u else {})} for tid, key, dt, u in MQTT_PUMP]}
        for cfg in (mb, ua, mq):
            st, r = await self.call("POST", "/api/sources", body=cfg)
            assert st == 201, r
        for _ in range(150):
            st, tags = await self.call("GET", "/api/tags", token="t-view")
            good = [t for t in tags if t["tag_id"].startswith("ps-west.p10") and t["q"] == 192]
            if len(good) == 36:
                return
            await asyncio.sleep(0.2)
        raise AssertionError(f"only {len(good)} of 36 tags Good: {sorted(t['tag_id'] for t in tags if t['q'] != 192)}")

    async def plant(self):
        for doc in ({"asset_id": "ps-west", "kind": "site", "name": "Pump Station West"},
                    {"asset_id": "ps-west-house", "kind": "area", "name": "Pump house", "parent_id": "ps-west"},
                    {"asset_id": "ps-west-line-1", "kind": "unit", "name": "Line 1", "parent_id": "ps-west-house"}):
            st, r = await self.call("POST", "/api/assets", body=doc)
            assert st == 201, r


def test_one_template_binds_all_tags_on_modbus_opcua_and_mqtt():
    async def run():
        async with Stack() as s:
            await s.sources()
            await s.plant()
            st, lst = await s.call("GET", "/api/templates", token="t-view")
            assert st == 200 and {"Water & pumping", "HVAC & buildings", "Energy & electrical", "Industrial utilities"} <= set(lst["industries"])
            pump = next(t for t in lst["templates"] if t["template_id"] == "centrifugal-pump")
            assert pump["builtin"] and pump["roles"] == 12 and pump["used_by"] == 0
            # dry run first: nothing is written
            st, r = await s.call("POST", "/api/assets", body={"asset_id": "p-101", "kind": "equipment", "name": "Pump P-101",
                                                              "parent_id": "ps-west-line-1", "template": "centrifugal-pump"})
            assert st == 201 and r["conformance"]["bound"] == 0 and r["conformance"]["problems"] == 4   # 3 required roles + Rated power
            assert r["attrs"] == {} and r["template_info"]["name"] == "Centrifugal pump"
            st, r = await s.call("POST", "/api/assets/p-101/auto-bind", token="t-view", body={"prefix": "ps-west.p101."})
            assert st == 200 and len(r["proposal"]["bindings"]) == 12 and "asset" not in r
            st, _ = await s.call("POST", "/api/assets/p-101/auto-bind", token="t-view", body={"prefix": "ps-west.p101.", "apply": True})
            assert st == 403
            st, r = await s.call("POST", "/api/assets/p-101/auto-bind", body={"prefix": "ps-west.p101.", "apply": True})
            assert st == 200 and r["asset"]["conformance"]["bound"] == 12
            # the other two pumps in one call, by source, all or nothing
            st, r = await s.call("POST", "/api/templates/centrifugal-pump/instantiate", body={
                "parent_id": "ps-west-line-1", "require_complete": True,
                "items": [{"name": "Pump P-102", "source_id": "pump-102", "attrs": {"Rated power": "132", "Drive": "VFD"}},
                          {"name": "Pump P-103", "source_id": "pump-103", "attrs": {"Rated power": 110}}]})
            assert st == 201, r
            assert [(c["asset_id"], c["bound"], c["missing_required"], c["ambiguous"]) for c in r["created"]] == [
                ("pump-p-102", 12, [], []), ("pump-p-103", 12, [], [])]
            expected = {"p-101": {f"ps-west.p101.{n}" for n, *_ in MODBUS_PUMP}, "pump-p-102": {f"ps-west.p102.{t}" for t, *_ in OPCUA_PUMP},
                        "pump-p-103": {f"ps-west.p103.{t}" for t, *_ in MQTT_PUMP}}
            roles_by_asset = {}
            for aid, tags in expected.items():
                st, d = await s.call("GET", f"/api/assets/{aid}", token="t-view")
                assert {b["tag_id"] for b in d["tag_bindings"]} == tags, aid                        # every tag of the pump bound
                assert all(r["status"] == "bound" for r in d["conformance"]["roles"]), d["conformance"]
                assert all(b["q"] == 192 for b in d["tag_bindings"]), aid                          # live values on every role
                roles_by_asset[aid] = {b["role"]: b["tag_id"].rsplit(".", 1)[1] for b in d["tag_bindings"]}
            assert roles_by_asset["pump-p-102"]["flow"] == "fit-102" and roles_by_asset["pump-p-102"]["suction_pressure"] == "pit-102a"
            assert roles_by_asset["pump-p-103"]["discharge_pressure"] == "ch04" and roles_by_asset["pump-p-103"]["running"] == "ch01"
            # typed attributes: "132" became a number; the required attribute is the last gap of P-101
            st, d = await s.call("GET", "/api/assets/pump-p-102", token="t-view")
            assert d["attrs"] == {"Rated power": 132, "Drive": "VFD"} and d["conformance"]["complete"]
            st, d = await s.call("GET", "/api/assets/p-101", token="t-view")
            assert not d["conformance"]["complete"] and d["conformance"]["missing_attributes"] == ["Rated power"]
            st, r = await s.call("PUT", "/api/assets/p-101", body={"attrs": {"Rated power": "90", "Drive": "Turbo", "Commissioned": "last year"}})
            assert st == 422 and "Turbo" in r["error"]["message"] and any("YYYY-MM-DD" in x for x in r["error"]["details"])
            st, r = await s.call("PUT", "/api/assets/p-101", body={"attrs": {"Rated power": "90", "Commissioned": "2019-05-01"}})
            assert st == 200 and r["conformance"]["complete"] and r["attrs"]["Rated power"] == 90
            # tags already bound are not offered again; instantiate is all or nothing
            st, r = await s.call("POST", "/api/assets", body={"asset_id": "p-104", "kind": "equipment", "name": "Pump P-104",
                                                              "parent_id": "ps-west-line-1", "template": "centrifugal-pump"})
            st, r = await s.call("POST", "/api/assets/p-104/auto-bind", token="t-view", body={"prefix": "ps-west.p10"})
            assert r["proposal"]["bindings"] == [] and len(r["proposal"]["bound_elsewhere"]) == 36
            st, r = await s.call("POST", "/api/templates/centrifugal-pump/instantiate", body={
                "parent_id": "ps-west-line-1", "require_complete": True, "items": [{"name": "Pump P-105", "prefix": "ps-west.nothing."}]})
            assert st == 422 and "running" in r["error"]["message"]
            st, tree = await s.call("GET", "/api/assets", token="t-view")
            assert "pump-p-105" not in {a["asset_id"] for a in tree["assets"]}
            st, r = await s.call("POST", "/api/assets/ps-west/auto-bind", token="t-view", body={"prefix": "ps-west."})
            assert st == 422 and "no template" in r["error"]["message"]
            # a template for equipment does not fit an area
            st, r = await s.call("PUT", "/api/assets/ps-west-house", body={"template": "centrifugal-pump"})
            assert st == 422 and "for a equipment" in r["error"]["message"]
            st, d = await s.call("GET", "/api/templates/centrifugal-pump", token="t-view")
            assert d["used_by"] == 4

            # custom templates: copy a built-in, add a role, version, in use, delete
            st, r = await s.call("PUT", "/api/templates/centrifugal-pump", body={"name": "x"})
            assert st == 409 and r["error"]["code"] == "BUILTIN"
            st, _ = await s.call("POST", "/api/templates", token="t-view", body={"copy_of": "centrifugal-pump"})
            assert st == 403
            st, c = await s.call("POST", "/api/templates", body={"copy_of": "centrifugal-pump", "industry": "Water & pumping"})
            assert st == 201 and c["template_id"] == "centrifugal-pump-custom" and c["name"] == "Centrifugal pump (custom)" and not c["builtin"]
            roles = c["roles"] + [{"role": "seal_leak", "label": "Seal leak", "data_type": "bool", "required": True, "match": ["seal leak", "leak"]}]
            st, c = await s.call("PUT", "/api/templates/centrifugal-pump-custom", body={"roles": roles})
            assert st == 200 and c["version"] == 2 and len(c["roles"]) == 13
            st, d = await s.call("PUT", "/api/assets/p-101", body={"template": "centrifugal-pump-custom"})
            assert st == 200 and not d["conformance"]["complete"]
            assert [r["role"] for r in d["conformance"]["roles"] if r["status"] == "missing"] == ["seal_leak"]
            st, r = await s.call("DELETE", "/api/templates/centrifugal-pump-custom", token="t-admin")
            assert st == 409 and r["error"]["code"] == "IN_USE"
            st, _ = await s.call("PUT", "/api/assets/p-101", body={"template": "centrifugal-pump"})
            st, _ = await s.call("DELETE", "/api/templates/centrifugal-pump-custom", token="t-eng")
            assert st == 403
            st, _ = await s.call("DELETE", "/api/templates/centrifugal-pump-custom", token="t-admin")
            assert st == 200
            st, audit = await s.call("GET", "/api/audit", token="t-admin")
            assert {"templates.create", "templates.update", "templates.delete"} <= {a["action"] for a in audit}
    asyncio.run(run())


def test_templates_on_postgres():
    import os
    dsn = os.environ.get("OPCARE_TEST_PG_DSN")
    if not dsn:
        pytest.skip("set OPCARE_TEST_PG_DSN (CI runs this against PostgreSQL + TimescaleDB)")
    pytest.importorskip("psycopg")

    async def run():
        store = Store(dsn)
        try:
            await store.run(store._x, "DELETE FROM asset_templates")
            svc = TemplateService(store)
            c = await svc.create({"copy_of": "power-meter", "template_id": "pg-meter", "name": "PG meter"}, "eng")
            assert c["roles"][0]["role"] == "active_power" and not c["builtin"]
            c = await svc.update("pg-meter", {"description": "Feeder meters, PostgreSQL"}, "eng")
            assert c["version"] == 2 and c["description"] == "Feeder meters, PostgreSQL"
            assert "pg-meter" in {t["template_id"] for t in (await svc.list())["templates"]}
            await svc.delete("pg-meter", "boss")
            assert "pg-meter" not in await svc.all()
        finally:
            store.close()
    asyncio.run(run())


def test_screens_templates_in_a_browser():
    pw = pytest.importorskip("playwright.async_api")

    async def run():
        async with Stack() as s, pw.async_playwright() as p:
            await s.sources()
            await s.plant()
            browser = await p.chromium.launch()
            pg = await browser.new_page(viewport={"width": 1440, "height": 1100})
            errors = []
            pg.on("pageerror", lambda e: errors.append(str(e)))
            await pg.goto(s.base)
            await pg.fill("#login-user", "admin")
            await pg.fill("#login-pass", ADMIN_PW)
            await pg.click("#login-btn")
            await pg.wait_for_selector("#source-list")
            await pg.goto(s.base + "/#asset-ps-west-line-1")
            await pg.wait_for_selector("#a-name:has-text('Line 1')")

            # add a pump with its template: typed attributes, tags bound from a prefix as it is created
            await pg.click("#add-child")
            await pg.select_option("#f-template", "centrifugal-pump")
            await pg.wait_for_selector("#t-attrs")
            await pg.fill("#f-name", "Pump P-101")
            await pg.fill("#t-attr-0", "Grundfos")
            await pg.fill("#t-attr-3", "90")                       # Rated power (kW)
            await pg.select_option("#t-attr-7", "VFD")              # Drive
            await pg.fill("#f-prefix", "ps-west.p101.")
            await pg.click("#save-asset")
            await pg.wait_for_selector("#a-name:has-text('Pump P-101')")
            await pg.wait_for_selector("#a-complete")
            assert await pg.locator("#asset-tags tbody tr").count() == 12
            assert await pg.locator("#asset-tags .q-bad").count() == 0
            assert "12 of 12 roles bound" in await pg.locator("#a-template").inner_text()
            assert "Grundfos" in await pg.locator("#asset-detail .attrs").inner_text()

            # two more pumps from the Templates view, found by source (OPC UA and MQTT), in one go
            await pg.click("#view-templates")
            await pg.click("[data-tpl='centrifugal-pump'] a")
            await pg.wait_for_selector("#tpl-name:has-text('Centrifugal pump')")
            assert await pg.locator("#tpl-roles tbody tr").count() == 12
            await pg.click("#tpl-create")
            await pg.select_option("#inst-parent", "ps-west-line-1")
            await pg.fill("#inst-name-0", "Pump P-102")
            await pg.select_option("#inst-source-0", "pump-102")
            await pg.fill("#inst-name-1", "Pump P-103")
            await pg.select_option("#inst-source-1", "pump-103")
            await pg.check("#inst-strict")
            await pg.click("#tpl-instantiate")
            await pg.wait_for_selector("#inst-result")
            assert (await pg.locator("#inst-result").inner_text()).count("12 of 12 roles bound") == 2

            # the auto-bind dialog on an existing pump: proposal, then save
            await pg.click("#inst-result a:has-text('Pump P-103')")
            await pg.wait_for_selector("#a-name:has-text('Pump P-103')")
            await pg.click("#auto-bind")
            await pg.select_option("#ab-source", "pump-103")
            await pg.click("#ab-find")
            await pg.wait_for_selector("#ab-summary")
            assert "12 of 12 roles found" in await pg.locator("#ab-summary").inner_text()
            assert await pg.locator("#ab-discharge_pressure").input_value() == "ps-west.p103.ch04"
            await pg.click("#ab-save")
            await pg.wait_for_selector("#auto-form", state="detached")
            line = await pg.locator("#a-template").inner_text()
            assert "12 of 12 roles bound" in line and "1 gap" in line and "missing: Rated power" in line, line

            # copy the built-in pump, add a role, save: a custom template, version 2
            await pg.click("#view-templates")
            await pg.click("[data-tpl='centrifugal-pump'] a")
            await pg.wait_for_selector("#tpl-copy")
            await pg.click("#tpl-copy")
            await pg.wait_for_selector("#tpl-form")
            await pg.fill("#te-name", "Pump with seal monitor")
            await pg.click("#te-add-role")
            await pg.fill("#te-r-role-12", "seal_leak")
            await pg.fill("#te-r-label-12", "Seal leak")
            await pg.select_option("#te-r-type-12", "bool")
            await pg.check("#te-r-req-12")
            await pg.fill("#te-r-match-12", "seal leak, leak")
            await pg.click("#tpl-save")
            await pg.wait_for_selector("#tpl-name:has-text('Pump with seal monitor')")
            assert await pg.locator("#tpl-roles tbody tr").count() == 13
            assert "version 2" in await pg.locator("#tpl-detail").inner_text()
            assert "Custom" in await pg.locator("[data-tpl='centrifugal-pump-custom']").inner_text()
            await browser.close()
            assert errors == [], errors
    asyncio.run(run())


def test_hosted_demo_templates(tmp_path):
    """The hosted demo (tools/demo/web/mock-backend.js, no server) shows the same templates, conformance and auto-binding."""
    pw = pytest.importorskip("playwright.async_api")
    import importlib.util
    spec = importlib.util.spec_from_file_location("build_web_demo", ROOT / "tools" / "demo" / "build_web_demo.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    page_file = tmp_path / "demo.html"
    page_file.write_text("<!DOCTYPE html><html><head><meta charset='utf-8'></head><body>" + mod.build() + "</body></html>", encoding="utf-8")

    async def run():
        async with pw.async_playwright() as p:
            browser = await p.chromium.launch()
            pg = await browser.new_page(viewport={"width": 1440, "height": 1000})
            errors = []
            pg.on("pageerror", lambda e: errors.append(str(e)))
            await pg.goto(page_file.as_uri())
            if await pg.locator("#login-user").is_visible():
                await pg.fill("#login-user", "admin")
                await pg.fill("#login-pass", "Opcare@2026")
                await pg.click("#login-btn")
            await pg.wait_for_selector("#source-list")
            await pg.click("#tab-assets")
            await pg.fill("#asset-search", "incomer")
            await pg.click("#asset-tree li[data-id='giza-incomer'] .node-btn")
            await pg.wait_for_selector("#a-complete", timeout=15000)
            assert "7 of 16 roles bound" in await pg.locator("#a-template").inner_text()
            # the feeder has a gap (no energy tag); auto-bind finds what its source offers
            await pg.fill("#asset-search", "feeder")
            await pg.click("#asset-tree li[data-id='giza-feeder-2'] .node-btn")
            await pg.wait_for_selector("#a-gaps")
            await pg.click("#auto-bind")
            await pg.wait_for_selector("#ab-prefix")
            await pg.fill("#ab-prefix", "ss-giza.mcc01.feeder-2.")
            await pg.click("#ab-find")
            await pg.wait_for_selector("#ab-summary")
            summary = await pg.locator("#ab-summary").inner_text()
            assert "roles found" in summary, summary
            await pg.click("#ab-save")
            await pg.wait_for_selector("#auto-form", state="detached")
            # templates view, copy a pack
            await pg.click("#view-templates")
            await pg.click("[data-tpl='power-transformer'] a")
            await pg.wait_for_selector("#tpl-name:has-text('Power transformer')")
            await pg.click("#tpl-copy")
            await pg.wait_for_selector("#tpl-form")
            await pg.click("#tpl-save")
            await pg.wait_for_selector("[data-tpl='power-transformer-custom']")
            await browser.close()
            assert errors == [], errors
    asyncio.run(run())
