"""BACnet sources through the platform: test, browse, save, live values (COV and polling, a VAV behind the router)
and read_now through the edge agent; plus the configuration screens in a real browser (skipped without Playwright).

Run from the repository root:  python -m pytest platform/tests/test_bacnet_source.py -q
"""
import asyncio
import pathlib
import sys
import tempfile

ROOT = pathlib.Path(__file__).resolve().parents[2]
for p in ("platform", "edge", "connectors/sdk-python", "connectors/bacnet", "tools/simulators", "tools/demo"):
    sys.path.insert(0, str(ROOT / p))

import pytest  # noqa: E402
import uvicorn  # noqa: E402

from daq_platform.api import create_app  # noqa: E402
from daq_platform.bus import InMemoryBus  # noqa: E402
from daq_platform.services import Platform  # noqa: E402
from daq_platform.store import Store  # noqa: E402
from edge_agent import LocalAgent  # noqa: E402
from bacnet_connector import BacnetConnector  # noqa: E402
from test_config_screens import TOKENS, VALIDATOR, free_port, http  # noqa: E402

ALLOWED = {"ReadProperty", "ReadPropertyMultiple", "SubscribeCOV", "SimpleACK", "SegmentACK"}


class Stack:
    """Building A BMS (BACnet device + router with two MS/TP VAVs) + agent + platform + HTTP server, like the demo."""

    async def __aenter__(self):
        import run_demo
        self.bms = run_demo.building_bms(0)
        await self.bms.start()
        self.bus, self.store = InMemoryBus(), Store("sqlite://:memory:")
        self.platform = Platform(self.store, self.bus, VALIDATOR, available_types={"bacnet"},
                                 secrets_dir=pathlib.Path(tempfile.mkdtemp()))
        await self.platform.start()
        self.agent = LocalAgent(self.bus, {"bacnet": BacnetConnector}, VALIDATOR, secrets_dir=self.platform.secrets_dir)
        await self.agent.start()
        self.demo = {"site": "hq-cairo", "devices": [{"type": "bacnet", "name": "Building A BMS", "description": "demo BMS", "devices": [
            {"id": "ahu-1", "host": "127.0.0.1", "port": self.bms.port, "name": "AHU-1 controller"},
            {"id": "vav-3-12", "host": "127.0.0.1", "port": self.bms.port, "network": 5, "mac": "0c", "device_instance": 3012}]}]}
        self.port = free_port()
        self.server = uvicorn.Server(uvicorn.Config(create_app(self.platform, TOKENS, demo_info=self.demo),
                                                    host="127.0.0.1", port=self.port, log_level="error"))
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
        await self.bms.stop()
        self.store.close()

    async def call(self, *a, **k):
        return await asyncio.to_thread(http, *a, **k)


def bms_cfg(port: int) -> dict:
    pts = [("sat", "ahu-1", "analog-input", 1, "float"), ("fan", "ahu-1", "binary-input", 1, "string"),
           ("mode", "ahu-1", "multi-state-value", 1, "string"), ("chw-valve", "ahu-1", "analog-output", 1, "float"),
           ("zone", "vav-3-12", "analog-input", 0, "float"), ("damper", "vav-3-12", "analog-output", 0, "float")]
    return {"site": "hq-cairo", "source_id": "bms-a", "name": "Building A BMS", "type": "bacnet", "enabled": True,
            "connection": {"devices": [{"id": "ahu-1", "host": "127.0.0.1", "port": port},
                                       {"id": "vav-3-12", "host": "127.0.0.1", "port": port, "network": 5, "mac": "0c",
                                        "device_instance": 3012}], "apdu_timeout_ms": 1000},
            "acquisition": {"batch_max_ms": 200, "integrity_s": 0, "default_scan_ms": 1000, "cov": True},
            "points": [{"tag_id": f"hq-cairo.bms-a.{n}", "address": {"device": d, "object_type": t, "instance": i}, "data_type": dt}
                       for n, d, t, i, dt in pts]}


def test_test_browse_save_live_values_and_read_now():
    async def run():
        async with Stack() as s:
            _, cat = await s.call("GET", f"{s.base}/api/catalog", "t-view")
            assert cat["available"] == ["bacnet"]
            status, res = await s.call("POST", f"{s.base}/api/sources-test", "t-eng", bms_cfg(s.bms.port))
            devs = res["result"]["devices"]
            assert status == 200 and all(d["ok"] for d in devs) and devs[0]["info"]["device_instance"] == 1001
            status, res = await s.call("POST", f"{s.base}/api/sources-browse", "t-eng", {"config": bms_cfg(s.bms.port), "path": "vav-3-12"})
            assert status == 200 and {i["name"] for i in res["result"]["items"]} == {"Zone temperature", "Zone setpoint", "Damper position", "Airflow"}
            assert (await s.call("POST", f"{s.base}/api/sources", "t-eng", bms_cfg(s.bms.port)))[0] == 201
            for _ in range(100):
                _, tags = await s.call("GET", f"{s.base}/api/tags", "t-view")
                good = {t["tag_id"]: t["v"] for t in tags if t["q"] == 192}
                if len(good) == 6:
                    break
                await asyncio.sleep(0.2)
            assert good["hq-cairo.bms-a.fan"] == "Running" and good["hq-cairo.bms-a.mode"] == "Occupied"
            assert good["hq-cairo.bms-a.zone"] == pytest.approx(23.4)
            s.bms.set(3012, "analog-input", 0, 26.0)                           # COV from the VAV behind the router
            for _ in range(50):
                _, tags = await s.call("GET", f"{s.base}/api/tags?source=bms-a", "t-view")
                zone = {x["tag_id"]: x for x in tags}["hq-cairo.bms-a.zone"]
                if zone["v"] == 26.0:
                    break
                await asyncio.sleep(0.1)
            else:
                raise AssertionError(f"COV change did not arrive: {zone}")
            status, res = await s.call("POST", f"{s.base}/api/sources/bms-a/admin/read_now", "t-eng",
                                       {"addresses": [{"address": {"device": "ahu-1", "object_type": "analog-value", "instance": 10},
                                                       "data_type": "float"}]})
            assert status == 200 and res["result"]["values"][0]["v"] == pytest.approx(182.0)
            assert set(s.bms.requests) <= ALLOWED, set(s.bms.requests)
    asyncio.run(run())


def test_screens_create_bacnet_source_in_a_browser():
    pw = pytest.importorskip("playwright.async_api")

    async def run():
        async with Stack() as s, pw.async_playwright() as p:
            browser = await p.chromium.launch()
            pg = await browser.new_page(viewport={"width": 1440, "height": 1000})
            errors = []
            pg.on("pageerror", lambda e: errors.append(str(e)))
            await pg.goto(f"{s.base}/?token=t-eng")
            await pg.wait_for_selector("#source-list")
            await pg.goto(f"{s.base}/#new-source")
            await pg.click(".type:has-text('Building')")
            await pg.click(".proto:has-text('BACnet/IP')")
            await pg.click("#next")
            await pg.locator(".demo-dev:has-text('Building A BMS') button").click()
            assert await pg.input_value("#d-mac-1") == "0c"
            await pg.click("#test-btn")
            await pg.wait_for_selector(".test-results .q-good", timeout=10000)
            assert "device 1001" in await pg.locator(".test-results").inner_text()
            await pg.click("#next")
            await pg.click("#discover")
            await pg.wait_for_selector(".browse-list tr", timeout=10000)
            await pg.locator(".browse-list tr:has-text('vav-3-12') button:has-text('Open')").click()
            await pg.wait_for_selector("#add-all", timeout=10000)
            await pg.click("#add-all")                                            # the four VAV values
            await pg.locator(".crumbs button:has-text('Devices')").click()
            await pg.locator(".browse-list tr:has-text('ahu-1') button:has-text('Open')").click()
            await pg.locator(".browse-list tbody tr:has-text('Supply fan status') button:has-text('Add')").click()
            assert await pg.locator(".tags-edit tbody tr").count() == 5
            assert (await pg.input_value("#p-tag-0")).endswith(".vav-3-12-zone-temperature")
            await pg.click("#next")
            await pg.wait_for_selector(".ok-line", timeout=10000)
            assert "change of value" in await pg.locator("dl.summary").inner_text()
            await pg.click("#save")
            await pg.wait_for_selector("#view-live:not([hidden])")
            await pg.wait_for_function("[...document.querySelectorAll('#tag-rows tr:not([hidden]) .q-good')].length === 5", timeout=15000)
            await pg.goto(f"{s.base}/#sources")
            await pg.wait_for_selector("tr[data-source='building-a-bms']")
            assert "BACnet/IP · 2 device(s)" in await pg.locator("#sources-table").inner_text()
            assert errors == []
            await browser.close()
    asyncio.run(run())
