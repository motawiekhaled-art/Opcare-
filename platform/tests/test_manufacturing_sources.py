"""Discrete manufacturing sources through the platform: an MTConnect agent and an SHDR adapter, an IO-Link master
(ifm IoT Core and the JSON REST API) with IODDs stored as secrets, and OPC UA machines found by companion
specification (EUROMAP 77, umati, PackML, Weihenstephan) — test, browse, save and live values through the edge
agent; plus the configuration screens in a real browser (skipped without Playwright).

Run from the repository root:  python -m pytest platform/tests/test_manufacturing_sources.py -q
"""
import asyncio
import os
import pathlib
import sys
import tempfile

ROOT = pathlib.Path(__file__).resolve().parents[2]
for p in ("platform", "edge", "connectors/sdk-python", "connectors/mtconnect", "connectors/iolink", "connectors/opcua", "tools/simulators", "tools/demo"):
    sys.path.insert(0, str(ROOT / p))
os.environ["no_proxy"] = os.environ["NO_PROXY"] = ",".join(filter(None, [os.environ.get("NO_PROXY"), "127.0.0.1", "localhost"]))

import pytest  # noqa: E402
import uvicorn  # noqa: E402

from daq_platform.api import create_app  # noqa: E402
from daq_platform.bus import InMemoryBus  # noqa: E402
from daq_platform.services import Platform  # noqa: E402
from daq_platform.store import Store  # noqa: E402
from edge_agent import LocalAgent  # noqa: E402
from iolink_connector import IoLinkConnector  # noqa: E402
from iolink_master import IoTCoreMaster, JsonRestMaster, iodd  # noqa: E402
from mtconnect_agent import MTConnectAgent, ShdrAdapter  # noqa: E402
from mtconnect_connector import MTConnectConnector  # noqa: E402
from opcua_connector import OpcUaConnector  # noqa: E402
from opcua_machines import Machines  # noqa: E402
from opcua_server import OpcUaServer  # noqa: E402
from test_config_screens import TOKENS, VALIDATOR, free_port, http  # noqa: E402

TYPES = {"mtconnect": MTConnectConnector, "iolink": IoLinkConnector, "opcua": OpcUaConnector}


class Stack:
    async def __aenter__(self):
        self.agent_sim = await MTConnectAgent(period_s=0.2).start()
        self.adapter = await ShdrAdapter(period_s=0.2, heartbeat_ms=2000).start()
        self.iotcore = await IoTCoreMaster(username="opcare", password="IoLink@2026").start()
        self.jsonapi = await JsonRestMaster().start()
        self.hall = OpcUaServer("urn:opcare:test:hall", path="/hall")
        self.machines = Machines(self.hall)
        await self.hall.start()
        self.machines.tick()
        self.tick = asyncio.create_task(self._tick())
        self.bus, self.store = InMemoryBus(), Store("sqlite://:memory:")
        self.platform = Platform(self.store, self.bus, VALIDATOR, available_types=set(TYPES), secrets_dir=pathlib.Path(tempfile.mkdtemp()))
        await self.platform.start()
        self.agent = LocalAgent(self.bus, TYPES, VALIDATOR, secrets_dir=self.platform.secrets_dir)
        await self.agent.start()
        self.demo = {"site": "plant-a", "devices": [
            {"type": "mtconnect", "name": "VMC 07 (MTConnect agent)", "description": f"{self.agent_sim.url}",
             "connection": {"url": self.agent_sim.url, "device": "VMC-3Axis", "interval_ms": 200},
             "tags": [{"name": "vmc07-execution", "address": {"device": "VMC-3Axis", "data_item": "execution"}, "data_type": "string"}]},
            {"type": "iolink", "name": "Line 3 IO-Link master", "description": f"ifm IoT Core {self.iotcore.url}",
             "connection": {"api": "iotcore", "url": self.iotcore.url, "auth": "basic", "username": "opcare",
                            "devices": [{"id": "tank-level", "port": 1, "name": "Tank 1 level sensor"}, {"id": "air-pressure", "port": 3}]},
             "secrets": {"password": "IoLink@2026", "iodd-0": iodd(1)}, "acquisition": {"default_scan_ms": 500},
             "tags": [{"name": "tank-distance", "address": {"device": "tank-level", "item": "Distance"}, "data_type": "float", "unit": "mm"}]},
            {"type": "opcua", "name": "Machine hall", "endpoint_url": self.hall.url, "security_policy": "None", "security_mode": "None",
             "description": "EUROMAP 77, umati, PackML and Weihenstephan machines"}]}
        self.port = free_port()
        self.server = uvicorn.Server(uvicorn.Config(create_app(self.platform, TOKENS, demo_info=self.demo), host="127.0.0.1", port=self.port, log_level="error"))
        self.srv = asyncio.create_task(self.server.serve())
        while not self.server.started:
            await asyncio.sleep(0.05)
        self.base = f"http://127.0.0.1:{self.port}"
        return self

    async def _tick(self):
        while True:
            self.machines.tick()
            await asyncio.sleep(0.5)

    async def __aexit__(self, *exc):
        self.server.should_exit = True
        await asyncio.gather(self.srv, return_exceptions=True)
        await self.agent.stop()
        await self.platform.stop()
        self.tick.cancel()
        for x in (self.agent_sim, self.adapter, self.iotcore, self.jsonapi):
            x.stop()
        await self.hall.stop()
        self.store.close()

    async def call(self, *a, **k):
        return await asyncio.to_thread(http, *a, **k)

    async def secret(self, name, value):
        assert (await self.call("PUT", f"{self.base}/api/secrets/{name}", "t-eng", {"value": value}))[0] in (200, 204)

    async def good_values(self, source: str, n: int, timeout: float = 30) -> dict:
        good, tags = {}, []
        for _ in range(int(timeout * 5)):
            _, tags = await self.call("GET", f"{self.base}/api/tags?source={source}", "t-view")
            good = {t["tag_id"]: t["v"] for t in tags if t["q"] == 192}
            if len(good) >= n:
                return good
            await asyncio.sleep(0.2)
        raise AssertionError(f"{source}: {len(good)} of {n} good values: {tags}")


def base(type_, sid, connection, points, scan=500, **acq):
    return {"site": "plant-a", "source_id": sid, "name": sid, "type": type_, "enabled": True, "connection": connection,
            "acquisition": {"batch_max_ms": 200, "integrity_s": 0, "default_scan_ms": scan, "request_timeout_ms": 3000, **acq},
            "points": [{"tag_id": f"plant-a.{sid}.{n}", "address": a, "data_type": dt} for n, a, dt in points]}


def test_manufacturing_sources_through_the_platform():
    async def run():
        async with Stack() as s:
            _, cat = await s.call("GET", f"{s.base}/api/catalog", "t-view")
            mfg = next(t for t in cat["types"] if t["id"] == "mfg")
            assert all(p["status"] == "available" for p in mfg["protocols"]), mfg["protocols"]
            assert {p["preset"].get("profile") for p in mfg["protocols"] if p["connector"] == "opcua"} == {"euromap77", "machine_tool", "packml", "weihenstephan", "machinery", None}

            # MTConnect agent: test, browse a component, values from the sample stream
            mt = base("mtconnect", "vmc07", {"url": s.agent_sim.url, "device": "VMC-3Axis", "interval_ms": 200},
                      [("execution", {"device": "VMC-3Axis", "data_item": "execution"}, "string"),
                       ("spindle", {"device": "VMC-3Axis", "data_item": "Srpm"}, "float"),
                       ("parts", {"device": "VMC-3Axis", "data_item": "PartCount"}, "int"),
                       ("tool", {"device": "VMC-3Axis", "data_item": "macros", "entry": "TOOL"}, "string")])
            st, res = await s.call("POST", f"{s.base}/api/sources-test", "t-eng", mt)
            assert st == 200 and res["result"]["devices"][0]["ok"], res
            st, res = await s.call("POST", f"{s.base}/api/sources-browse", "t-eng", {"config": mt, "path": ""})
            assert {i["name"] for i in res["result"]["items"]} == {"VMC-3Axis"}, res
            assert (await s.call("POST", f"{s.base}/api/sources", "t-eng", mt))[0] == 201
            good = await s.good_values("vmc07", 4)
            assert good["plant-a.vmc07.execution"] in ("ACTIVE", "READY", "STOPPED") and good["plant-a.vmc07.tool"] == "T12"
            assert {m for m, _ in s.agent_sim.requests} == {"GET"} and not s.agent_sim.writes

            # SHDR adapter: only * PING is ever sent
            sh = base("mtconnect", "lathe2", {"mode": "adapter", "host": "127.0.0.1", "port": s.adapter.port, "heartbeat_ms": 2000},
                      [("x", {"key": "Xact"}, "float"), ("spindle-temp", {"key": "Stemp_cond", "kind": "condition"}, "string")])
            assert (await s.call("POST", f"{s.base}/api/sources", "t-eng", sh))[0] == 201
            good = await s.good_values("lathe2", 2)
            assert good["plant-a.lathe2.spindle-temp"] in ("NORMAL", "WARNING")
            assert s.adapter.received and set(s.adapter.received) <= {"* PING"}, s.adapter.received

            # IO-Link on IoT Core with an IODD stored as a secret (bigger than a password), and by bits without one
            await s.secret("io-pass", "IoLink@2026")
            await s.secret("iodd-dt35", iodd(1))
            io = base("iolink", "line3", {"api": "iotcore", "url": s.iotcore.url, "auth": "basic", "username": "opcare", "password_ref": "io-pass",
                                          "devices": [{"id": "tank-level", "port": 1, "iodd_ref": "iodd-dt35"}, {"id": "air", "port": 3}]},
                      [("distance", {"device": "tank-level", "item": "Distance"}, "float"),
                       ("serial", {"device": "tank-level", "index": 21}, "string"),
                       ("pressure", {"device": "air", "bit_offset": 0, "bit_length": 32, "type": "float32"}, "float")])
            st, res = await s.call("POST", f"{s.base}/api/sources-test", "t-eng", io)
            assert st == 200 and all(d["ok"] for d in res["result"]["devices"]), res
            wrong = {**io, "connection": {**io["connection"], "devices": [{"id": "tank-level", "port": 2, "iodd_ref": "iodd-dt35"}]}, "points": io["points"][:1]}
            st, res = await s.call("POST", f"{s.base}/api/sources-test", "t-eng", wrong)
            assert not res["result"]["devices"][0]["ok"], res                         # the IODD does not match the device on port 2
            st, res = await s.call("POST", f"{s.base}/api/sources-browse", "t-eng", {"config": io, "path": ""})
            assert any(i.get("device_entry", {}).get("port") == 2 for i in res["result"]["items"]), res
            assert (await s.call("POST", f"{s.base}/api/sources", "t-eng", io))[0] == 201
            good = await s.good_values("line3", 3)
            assert 300 <= good["plant-a.line3.distance"] <= 720 and good["plant-a.line3.serial"] == "DT35-000417" and 5.8 < good["plant-a.line3.pressure"] < 6.6
            assert not s.iotcore.writes and {m for m, _, _ in s.iotcore.requests} == {"POST"}

            # the JSON REST API: GET only
            js = base("iolink", "line4", {"url": s.jsonapi.url, "devices": [{"id": "oven", "port": 2}]},
                      [("status", {"device": "oven", "status": True}, "string")])
            assert (await s.call("POST", f"{s.base}/api/sources", "t-eng", js))[0] == 201
            assert (await s.good_values("line4", 1))["plant-a.line4.status"] == "DEVICE_ONLINE"
            assert {m for m, _, _ in s.jsonapi.requests} == {"GET"} and not s.jsonapi.writes

            # OPC UA machines by companion specification
            ua = base("opcua", "hall", {"endpoint_url": s.hall.url, "security_policy": "None", "security_mode": "None"}, [])
            st, res = await s.call("POST", f"{s.base}/api/sources-browse", "t-eng", {"config": ua, "path": "profiles:"})
            machines = {i["path"]: i["info"]["machines"] for i in res["result"]["items"]}
            assert machines["profile:euromap77"] == "IMM-07" and machines["profile:machine_tool"] == "DMU-50", machines
            st, res = await s.call("POST", f"{s.base}/api/sources-browse", "t-eng", {"config": ua, "path": "profile:packml"})
            filler = res["result"]["items"][0]["path"]
            st, res = await s.call("POST", f"{s.base}/api/sources-browse", "t-eng", {"config": ua, "path": filler})
            keys = {i["name"]: i for i in res["result"]["items"]}
            assert "Admin/ProdProcessedCount" in keys and keys["Status/MachSpeed"]["info"]["sample"] == "600.0", keys
            ua["points"] = [{"tag_id": "plant-a.hall.filler-processed", "address": keys["Admin/ProdProcessedCount"]["address"], "data_type": "int"}]
            assert (await s.call("POST", f"{s.base}/api/sources", "t-eng", ua))[0] == 201
            assert (await s.good_values("hall", 1))["plant-a.hall.filler-processed"] >= 0
    asyncio.run(run())


def test_screens_create_manufacturing_sources_in_a_browser():
    pw = pytest.importorskip("playwright.async_api")

    async def run():
        async with Stack() as s, pw.async_playwright() as p:
            browser = await p.chromium.launch()
            pg = await browser.new_page(viewport={"width": 1440, "height": 1000})
            errors = []
            pg.on("pageerror", lambda e: errors.append(str(e)))
            await pg.goto(f"{s.base}/?token=t-eng")
            await pg.wait_for_selector("#source-list")

            async def start(proto, demo):
                await pg.goto(f"{s.base}/#new-source")
                await pg.click(".type:has-text('Discrete Manufacturing')")
                await pg.click(f".proto:has-text('{proto}')")
                await pg.click("#next")
                await pg.locator(f".demo-dev:has-text('{demo}') button").click()

            async def test_ok(text=None):
                await pg.click("#test-btn")
                try:
                    await pg.wait_for_selector(".test-results .q-good", timeout=40000)
                except Exception:
                    raise AssertionError(await pg.locator(".step2").inner_text()) from None
                if text:
                    assert text in await pg.locator(".test-results").inner_text()

            async def save(n):
                await pg.click("#next")
                await pg.wait_for_selector(".ok-line", timeout=10000)
                await pg.click("#save")
                await pg.wait_for_selector("#view-live:not([hidden])")
                await pg.wait_for_function(f"[...document.querySelectorAll('#tag-rows tr:not([hidden]) .q-good')].length >= {n}", timeout=60000)

            async def browse_open(text):
                await pg.locator(f".browse-list tr:has-text('{text}') button:has-text('Open')").first.click()

            async def browse_add(text):
                row = pg.locator(f".browse-list tbody tr:has-text('{text}') button:has-text('Add')").first
                await row.wait_for(timeout=20000)
                await row.click()

            # MTConnect: browse the VMC's components down to the spindle
            await start("MTConnect agent", "VMC 07")
            await test_ok("MTConnect 2.2")
            await pg.click("#next")
            await pg.click("#discover")
            await browse_open("VMC-3Axis")
            await browse_open("Axes")
            await browse_open("Rotary")
            await browse_add("Srpm")
            await save(2)

            # IO-Link: the IODD comes with the demo settings and is stored as a secret on save; add a parameter by browse
            await start("ifm IoT Core", "Line 3 IO-Link master")
            await test_ok("IODD")
            await pg.click("#next")
            await pg.click("#discover")
            await browse_open("Tank 1 level sensor")
            await browse_add("Serial number")
            await save(2)

            # OPC UA machines: the EUROMAP 77 entry finds the moulding machine and its job counters
            await start("EUROMAP 77", "Machine hall")
            await test_ok()
            await pg.click("#next")
            await pg.click("#find-machines")
            await browse_open("IMM-07")
            await browse_add("JobGoodPartsCounter")
            assert "imm-07-jobgoodpartscounter" in await pg.locator("#p-tag-0").input_value()
            await save(1)
            await browser.close()
            assert errors == [], errors
    asyncio.run(run())
