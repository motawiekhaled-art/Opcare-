"""KNX IP and LonWorks sources through the platform: test, browse, save, live values and read_now through the edge
agent with the simulated KNX IP router and LON/IP router; plus the configuration screens in a real browser (skipped
without Playwright), including the import of an ETS group-address export.

Run from the repository root:  python -m pytest platform/tests/test_building_sources.py -q
"""
import asyncio
import os
import pathlib
import sys
import tempfile

ROOT = pathlib.Path(__file__).resolve().parents[2]
for p in ("platform", "edge", "connectors/sdk-python", "connectors/knx", "connectors/lon", "tools/simulators"):
    sys.path.insert(0, str(ROOT / p))
os.environ["no_proxy"] = os.environ["NO_PROXY"] = ",".join(filter(None, [os.environ.get("NO_PROXY"), "127.0.0.1", "localhost"]))

import pytest  # noqa: E402
import uvicorn  # noqa: E402

from daq_platform.api import create_app  # noqa: E402
from daq_platform.bus import InMemoryBus  # noqa: E402
from daq_platform.services import Platform  # noqa: E402
from daq_platform.store import Store  # noqa: E402
from edge_agent import LocalAgent  # noqa: E402
from knx_connector import KnxConnector  # noqa: E402
from knx_gateway import KnxGateway  # noqa: E402
from lon_connector import LonConnector  # noqa: E402
from lon_router import LonRouter  # noqa: E402
from test_config_screens import TOKENS, VALIDATOR, free_port, http  # noqa: E402

ETS_CSV = '''"Group name";"Address";"Central";"Unfiltered";"Description";"DatapointType";"Security"
"Room 101 CO2";"1/1/4";"";"";"";"DPST-9-8";"Auto"
"Outdoor brightness";"4/0/1";"";"";"";"DPST-9-4";"Auto"
"Floor name";"5/0/1";"";"";"";"DPST-16-1";"Auto"
"Spare";"6/0/9";"";"";"";"";"Auto"
'''


class Stack:
    async def __aenter__(self):
        self.knx = await KnxGateway(name="Floor 3 KNX IP router").start()
        self.lon = await LonRouter().start()
        self.bus, self.store = InMemoryBus(), Store("sqlite://:memory:")
        self.platform = Platform(self.store, self.bus, VALIDATOR, available_types={"knx", "lon"}, secrets_dir=pathlib.Path(tempfile.mkdtemp()))
        await self.platform.start()
        self.agent = LocalAgent(self.bus, {"knx": KnxConnector, "lon": LonConnector}, VALIDATOR, secrets_dir=self.platform.secrets_dir)
        await self.agent.start()
        self.demo = {"site": "hq-cairo", "devices": [
            {"type": "knx", "name": "Office floor 3 (KNX IP)", "mode": "tunnel", "host": "127.0.0.1", "port": self.knx.port, "description": "floor 3",
             "tags": [{"name": "room-101-temp", "address": {"group_address": "1/1/1", "dpt": "9.001"}, "data_type": "float", "unit": "°C"},
                      {"name": "office-lights", "address": {"group_address": "0/0/1", "dpt": "1.001"}, "data_type": "bool"}]},
            {"type": "lon", "name": "Building B (LonWorks)", "bind_port": 0, "routers": [{"id": "lip-1", "host": "127.0.0.1", "port": self.lon.port}],
             "domain": {"id": "4f", "subnet": 1, "node": 126},
             "devices": [{"id": "ahu-1", "subnet": 1, "node": 10, "name": "AHU-1 controller"}, {"id": "main-meter", "subnet": 1, "node": 20, "name": "Main meter"}],
             "description": "building B"}]}
        self.port = free_port()
        self.server = uvicorn.Server(uvicorn.Config(create_app(self.platform, TOKENS, demo_info=self.demo), host="127.0.0.1", port=self.port, log_level="error"))
        self.srv = asyncio.create_task(self.server.serve())
        while not self.server.started:
            await asyncio.sleep(0.05)
        self.base = f"http://127.0.0.1:{self.port}"
        return self

    async def __aexit__(self, *exc):
        self.server.should_exit = True
        await asyncio.gather(self.srv, return_exceptions=True)
        await self.agent.stop()
        await self.platform.stop()
        self.knx.stop()
        self.lon.stop()
        self.store.close()

    async def call(self, *a, **k):
        return await asyncio.to_thread(http, *a, **k)

    async def good_values(self, source: str, n: int, timeout: float = 20) -> dict:
        for _ in range(int(timeout * 5)):
            _, tags = await self.call("GET", f"{self.base}/api/tags?source={source}", "t-view")
            good = {t["tag_id"]: t["v"] for t in tags if t["q"] == 192}
            if len(good) >= n:
                return good
            await asyncio.sleep(0.2)
        raise AssertionError(f"{source}: {len(good)} of {n} good values: {tags}")


def knx_cfg(port):
    return {"site": "hq-cairo", "source_id": "floor3", "name": "Floor 3 KNX", "type": "knx", "enabled": True,
            "connection": {"mode": "tunnel", "host": "127.0.0.1", "port": port},
            "acquisition": {"batch_max_ms": 200, "integrity_s": 0, "request_timeout_ms": 1500},
            "points": [{"tag_id": "hq-cairo.floor3.temp", "address": {"group_address": "1/1/1", "dpt": "9.001"}, "data_type": "float"},
                       {"tag_id": "hq-cairo.floor3.name", "address": {"group_address": "5/0/1", "dpt": "16.001"}, "data_type": "string"}]}


def lon_cfg(port):
    return {"site": "hq-cairo", "source_id": "bldg-b", "name": "Building B", "type": "lon", "enabled": True,
            "connection": {"bind_port": 0, "routers": [{"host": "127.0.0.1", "port": port}], "domain": {"id": "4f", "subnet": 1, "node": 126},
                           "devices": [{"id": "ahu", "subnet": 1, "node": 10}, {"id": "light", "neuron_id": "04a1b2c3d4e5"}], "response_timeout_ms": 500},
            "acquisition": {"batch_max_ms": 200, "integrity_s": 0, "default_scan_ms": 1000},
            "points": [{"tag_id": "hq-cairo.bldg-b.supply", "address": {"device": "ahu", "index": 0, "type": "SNVT_temp_p"}, "data_type": "float"},
                       {"tag_id": "hq-cairo.bldg-b.lamp-on", "address": {"device": "light", "index": 0, "type": "SNVT_switch", "field": "on"}, "data_type": "bool"}]}


def test_knx_and_lon_sources_through_the_platform():
    async def run():
        async with Stack() as s:
            _, cat = await s.call("GET", f"{s.base}/api/catalog", "t-view")
            assert cat["available"] == ["knx", "lon"]
            bms = {p["name"]: p for p in next(t for t in cat["types"] if t["id"] == "bms")["protocols"]}
            assert bms["KNX IP (routing)"]["preset"] == {"mode": "routing"} and bms["LonWorks over IP (IP-852)"]["status"] == "available"
            st, res = await s.call("POST", f"{s.base}/api/sources-test", "t-eng", knx_cfg(s.knx.port))
            assert st == 200 and res["result"]["devices"][0]["info"]["name"] == "Floor 3 KNX IP router", res
            st, res = await s.call("POST", f"{s.base}/api/sources-browse", "t-eng", {"config": knx_cfg(s.knx.port), "listen_s": 6})
            heard = {i["name"]: i for i in res["result"]["items"]}
            assert st == 200 and heard["1/1/1"]["address"]["dpt"] == "9.001", heard.keys()
            assert (await s.call("POST", f"{s.base}/api/sources", "t-eng", knx_cfg(s.knx.port)))[0] == 201
            good = await s.good_values("floor3", 2)
            assert 19 < good["hq-cairo.floor3.temp"] < 24 and good["hq-cairo.floor3.name"] == "Floor 3 East"
            st, res = await s.call("POST", f"{s.base}/api/sources/floor3/admin/read_now", "t-eng",
                                   {"addresses": [{"address": {"group_address": "1/1/2", "dpt": "9.001"}, "data_type": "float"}]})
            assert st == 200 and res["result"]["values"][0]["v"] == 22.0, res

            st, res = await s.call("POST", f"{s.base}/api/sources-test", "t-eng", lon_cfg(s.lon.port))
            assert st == 200 and all(d["ok"] for d in res["result"]["devices"]), res
            st, res = await s.call("POST", f"{s.base}/api/sources-browse", "t-eng", {"config": lon_cfg(s.lon.port), "path": "ahu"})
            assert st == 200 and len(res["result"]["items"]) == 6
            assert (await s.call("POST", f"{s.base}/api/sources", "t-eng", lon_cfg(s.lon.port)))[0] == 201
            good = await s.good_values("bldg-b", 2)
            assert 15 < good["hq-cairo.bldg-b.supply"] < 18 and isinstance(good["hq-cairo.bldg-b.lamp-on"], bool)
            assert {c for _, c in s.lon.received} == {0x73, 0x51}
            assert {a for srv, a in s.knx.received if srv == "TUNNELLING_REQUEST"} == {0}
    asyncio.run(run())


def test_screens_create_knx_and_lon_sources_in_a_browser():
    pw = pytest.importorskip("playwright.async_api")

    async def run():
        async with Stack() as s, pw.async_playwright() as p:
            browser = await p.chromium.launch()
            pg = await browser.new_page(viewport={"width": 1440, "height": 1000})
            errors = []
            pg.on("pageerror", lambda e: errors.append(str(e)))
            await pg.goto(f"{s.base}/?token=t-eng")
            await pg.wait_for_selector("#source-list")

            async def start(proto):
                await pg.goto(f"{s.base}/#new-source")
                await pg.click(".type:has-text('Building Automation')")
                await pg.click(f".proto:has-text('{proto}')")
                await pg.click("#next")

            # KNX: demo settings (two tags), test, ETS import, listen on the bus, save
            await start("KNX IP (tunnelling)")
            await pg.locator(".demo-dev:has-text('Office floor 3') button").click()
            await pg.click("#test-btn")
            await pg.wait_for_selector(".test-results .q-good", timeout=15000)
            assert "Floor 3 KNX IP router" in await pg.locator(".test-results").inner_text()
            await pg.click("#next")
            assert await pg.locator(".tags-edit tbody tr").count() == 2
            await pg.click("#ets-open")
            await pg.fill("#ets-paste", ETS_CSV)
            assert "4 group address(es) found, 3 with a datapoint type" in await pg.locator(".browse").first.inner_text()
            await pg.click("#ets-add")
            assert await pg.locator(".tags-edit tbody tr").count() == 5
            assert await pg.locator("#p-dpt-2").input_value() == "9.008" and await pg.locator("#p-tag-2").input_value() == "hq-cairo.office-floor-3-knx-ip.room-101-co2"
            await pg.click("#discover")
            await pg.wait_for_selector(".browse-list tr:has-text('3/0/2')", timeout=20000)
            await pg.locator(".browse-list tbody tr:has-text('3/0/2') button:has-text('Add')").click()
            assert await pg.locator("#p-dpt-5").input_value() == "14.000"
            await pg.select_option("#p-dpt-5", "14.056")
            await pg.click("#next")
            await pg.wait_for_selector(".ok-line", timeout=10000)
            assert "KNX IP tunnelling" in await pg.locator("dl.summary").inner_text()
            await pg.click("#save")
            await pg.wait_for_selector("#view-live:not([hidden])")
            await pg.wait_for_function("[...document.querySelectorAll('#tag-rows tr:not([hidden]) .q-good')].length >= 5", timeout=30000)

            # LonWorks: demo settings, test, browse the AHU's variables, choose SNVTs, save
            await start("LonWorks")
            await pg.locator(".demo-dev:has-text('Building B') button").click()
            await pg.click("#test-btn")
            await pg.wait_for_selector(".test-results .q-good", timeout=15000)
            assert "configured, online" in await pg.locator(".test-results").inner_text()
            await pg.click("#next")
            await pg.click("#discover")
            await pg.locator(".browse-list tr:has-text('AHU-1 controller') button:has-text('Open')").click()
            await pg.wait_for_selector(".browse-list tr:has-text('NV 5')", timeout=15000)
            await pg.locator(".browse-list tbody tr:has-text('NV 0') button:has-text('Add')").click()
            await pg.locator(".browse-list tbody tr:has-text('NV 2') button:has-text('Add')").click()
            await pg.select_option("#p-type-snvt-0", "SNVT_temp_p")
            await pg.select_option("#p-type-snvt-1", "SNVT_switch")
            await pg.select_option("#p-field-1", "on")
            assert await pg.locator("#p-type-1").input_value() == "bool"
            await pg.click("#next")
            await pg.wait_for_selector(".ok-line", timeout=10000)
            await pg.click("#save")
            await pg.wait_for_selector("#view-live:not([hidden])")
            await pg.wait_for_function("[...document.querySelectorAll('#tag-rows tr:not([hidden]) .q-good')].length >= 2", timeout=20000)
            await pg.goto(f"{s.base}/#sources")
            await pg.wait_for_selector("tr[data-source='building-b-lonworks']")
            text = await pg.locator("#sources-table").inner_text()
            assert "KNX · 127.0.0.1" in text and "LonWorks · 2 device(s)" in text
            assert errors == []
            await browser.close()
    asyncio.run(run())
