"""Siemens S7, Mitsubishi MELSEC and Omron FINS sources through the platform: test, browse, save, live values and
read_now through the edge agent with the simulated CPUs; plus the configuration screens in a real browser (skipped
without Playwright), including a pasted tag list.

Run from the repository root:  python -m pytest platform/tests/test_native_plc_sources.py -q
"""
import asyncio
import os
import pathlib
import sys
import tempfile

ROOT = pathlib.Path(__file__).resolve().parents[2]
for p in ("platform", "edge", "connectors/sdk-python", "connectors/s7", "connectors/melsec", "connectors/fins", "tools/simulators"):
    sys.path.insert(0, str(ROOT / p))
os.environ["no_proxy"] = os.environ["NO_PROXY"] = ",".join(filter(None, [os.environ.get("NO_PROXY"), "127.0.0.1", "localhost"]))

import pytest  # noqa: E402
import uvicorn  # noqa: E402

from daq_platform.api import create_app  # noqa: E402
from daq_platform.bus import InMemoryBus  # noqa: E402
from daq_platform.services import Platform  # noqa: E402
from daq_platform.store import Store  # noqa: E402
from edge_agent import LocalAgent  # noqa: E402
from fins_connector import FinsConnector  # noqa: E402
from fins_plc import FinsPlc  # noqa: E402
from melsec_connector import MelsecConnector  # noqa: E402
from melsec_plc import MelsecPlc  # noqa: E402
from s7_connector import S7Connector  # noqa: E402
from s7_plc import S7Plc  # noqa: E402
from test_config_screens import TOKENS, VALIDATOR, free_port, http  # noqa: E402

TYPES = {"s7": S7Connector, "melsec": MelsecConnector, "fins": FinsConnector}


class Stack:
    async def __aenter__(self):
        self.s7 = await S7Plc().start()
        self.mc = await MelsecPlc().start()
        self.fins = await FinsPlc().start()
        self.bus, self.store = InMemoryBus(), Store("sqlite://:memory:")
        self.platform = Platform(self.store, self.bus, VALIDATOR, available_types=set(TYPES), secrets_dir=pathlib.Path(tempfile.mkdtemp()))
        await self.platform.start()
        self.agent = LocalAgent(self.bus, TYPES, VALIDATOR, secrets_dir=self.platform.secrets_dir)
        await self.agent.start()
        self.demo = {"site": "hq-cairo", "devices": [
            {"type": "s7", "name": "Tank farm S7-300", "description": "CPU 315-2 PN/DP",
             "devices": [{"id": "cpu315", "host": "127.0.0.1", "port": self.s7.port, "cpu": "s7-300", "name": "CPU 315"}],
             "tags": [{"name": "tank-level", "address": {"address": "DB1.DBD0", "type": "REAL"}, "data_type": "float", "unit": "m"}]},
            {"type": "melsec", "name": "Press line MELSEC", "description": "Q03UDV",
             "devices": [{"id": "q03", "host": "127.0.0.1", "port": self.mc.port, "transport": "tcp", "name": "Q03UDV"}]},
            {"type": "fins", "name": "Bottling line Omron", "description": "CJ2M",
             "devices": [{"id": "cj2m", "host": "127.0.0.1", "port": self.fins.port, "transport": "udp", "name": "CJ2M"}]}]}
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
        for sim in (self.s7, self.mc, self.fins):
            sim.stop()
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


def src(type_, sid, dev, points):
    return {"site": "hq-cairo", "source_id": sid, "name": sid, "type": type_, "enabled": True, "connection": {"devices": [dev]},
            "acquisition": {"batch_max_ms": 200, "integrity_s": 0, "default_scan_ms": 500, "request_timeout_ms": 2000},
            "points": [{"tag_id": f"hq-cairo.{sid}.{n}", "address": {"device": dev["id"], **a}, "data_type": dt} for n, a, dt in points]}


def test_s7_melsec_and_fins_sources_through_the_platform():
    async def run():
        async with Stack() as s:
            _, cat = await s.call("GET", f"{s.base}/api/catalog", "t-view")
            assert cat["available"] == ["fins", "melsec", "s7"]
            plc = {p["name"]: p for p in next(t for t in cat["types"] if t["id"] == "plc")["protocols"]}
            assert plc["Siemens S7 (S7comm)"]["status"] == "available" and plc["Omron FINS"]["port"] == 9600
            s7 = src("s7", "tanks-s7", {"id": "cpu", "host": "127.0.0.1", "port": s.s7.port, "cpu": "s7-300"},
                     [("level", {"address": "DB1.DBD0", "type": "REAL"}, "float"), ("running", {"address": "DB1.DBX18.0"}, "bool"),
                      ("state", {"status": "cpu_state"}, "string")])
            mc = src("melsec", "press-mc", {"id": "q", "host": "127.0.0.1", "port": s.mc.port},
                     [("level", {"address": "D100", "type": "REAL"}, "float"), ("guard", {"address": "X1A"}, "bool"), ("die", {"address": "D110", "type": "STRING", "length": 16}, "string")])
            fins = src("fins", "filler-fins", {"id": "cj", "host": "127.0.0.1", "port": s.fins.port},
                       [("level", {"address": "D100", "type": "REAL"}, "float"), ("conveyor", {"address": "CIO0.00"}, "bool"), ("mode", {"status": "run_mode"}, "string")])
            for conf, info_key, want in ((s7, "order_number", "6ES7 315-2EH14-0AB0"), (mc, "model", "Q03UDVCPU"), (fins, "model", "CJ2M-CPU33")):
                st, res = await s.call("POST", f"{s.base}/api/sources-test", "t-eng", conf)
                assert st == 200 and res["result"]["devices"][0]["info"][info_key] == want, (st, res)
                assert (await s.call("POST", f"{s.base}/api/sources", "t-eng", conf))[0] == 201
            good = await s.good_values("tanks-s7", 3)
            assert good["hq-cairo.tanks-s7.state"] == "RUN" and good["hq-cairo.tanks-s7.running"] is True
            good = await s.good_values("press-mc", 3)
            assert good["hq-cairo.press-mc.die"] == "LINE 3 PRESS" and good["hq-cairo.press-mc.guard"] is True
            good = await s.good_values("filler-fins", 3)
            assert good["hq-cairo.filler-fins.mode"] == "RUN" and 55 <= good["hq-cairo.filler-fins.level"] <= 70
            st, res = await s.call("POST", f"{s.base}/api/sources-browse?mode=update&source_id=tanks-s7", "t-eng", {"config": s7, "path": "cpu/DB1"})
            assert st == 200 and res["result"]["info"]["size_bytes"] == 40
            st, res = await s.call("POST", f"{s.base}/api/sources/press-mc/admin/read_now", "t-eng",
                                   {"addresses": [{"address": {"device": "q", "address": "W1A0", "type": "WORD"}, "data_type": "int"}]})
            assert st == 200 and res["result"]["values"][0]["v"] == 0x1234, res
            assert set(s.s7.functions) <= {0xF0, 0x04} and set(s.mc.commands) <= {(0x0401, 0), (0x0101, 0)} and set(s.fins.commands) <= {(1, 1), (5, 1), (6, 1)}
    asyncio.run(run())


def test_screens_create_s7_melsec_and_fins_sources_in_a_browser():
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
                await pg.click(".type:has-text('Industrial PLC')")
                await pg.click(f".proto:has-text('{proto}')")
                await pg.click("#next")
                await pg.locator(f".demo-dev:has-text('{demo}') button").click()
                await pg.click("#test-btn")
                await pg.wait_for_selector(".test-results .q-good", timeout=15000)
                await pg.click("#next")

            # S7: demo settings (one tag), browse DB1, a pasted tag list, the CPU state, save
            await start("Siemens S7", "Tank farm S7-300")
            assert await pg.locator(".tags-edit tbody tr").count() == 1
            await pg.click("#discover")
            await pg.locator(".browse-list tr:has-text('CPU 315') button:has-text('Open')").click()
            await pg.locator(".browse-list tr:has-text('DB1') button:has-text('Open')").click()
            await pg.wait_for_selector(".browse-list tr:has-text('DB1.DBW16')", timeout=15000)
            await pg.locator(".browse-list tbody tr:has-text('DB1.DBW16') button:has-text('Add')").click()
            await pg.click("#paste-open")
            await pg.fill("#paste-text", "Name\tAddress\tType\nPressure\tDB1.DBD4\tREAL\nRunning\tDB1.DBX18.0\tBOOL\nProduct\tDB1.DBB20\tString[16]\nBad\tXY12\tINT\n")
            await pg.click("#paste-add")
            assert "3 tag(s) added, 1 line(s)" in await pg.locator(".toolbar").inner_text()
            assert await pg.locator("#p-len-4").input_value() == "16"
            await pg.click("#add-tag")
            await pg.select_option("#p-ptype-5", "@status")
            assert await pg.locator(".tags-edit tbody tr").count() == 6
            await pg.click("#next")
            await pg.wait_for_selector(".ok-line", timeout=10000)
            await pg.click("#save")
            await pg.wait_for_selector("#view-live:not([hidden])")
            await pg.wait_for_function("[...document.querySelectorAll('#tag-rows tr:not([hidden]) .q-good')].length >= 6", timeout=30000)

            # MELSEC: browse D and X, add two, a typed address, save
            await start("MELSEC", "Press line MELSEC")
            await pg.click("#discover")
            await pg.locator(".browse-list tr:has-text('Q03UDV') button:has-text('Open')").click()
            await pg.locator(".browse-list tr:has-text('X · inputs') button:has-text('Open')").click()
            await pg.wait_for_selector(".browse-list tr:has-text('X1A')", timeout=15000)
            await pg.locator(".browse-list tbody tr:has-text('X1A') button:has-text('Add')").click()
            await pg.click("#add-tag")
            await pg.fill("#p-addr-1", "D100")
            await pg.select_option("#p-ptype-1", "REAL")
            assert await pg.locator("#p-type-1").input_value() == "float"
            await pg.click("#next")
            await pg.wait_for_selector(".ok-line", timeout=10000)
            await pg.click("#save")
            await pg.wait_for_selector("#view-live:not([hidden])")
            await pg.wait_for_function("[...document.querySelectorAll('#tag-rows tr:not([hidden]) .q-good')].length >= 2", timeout=30000)

            # FINS: run mode and a bit, save
            await start("Omron FINS", "Bottling line Omron")
            await pg.click("#add-tag")
            await pg.select_option("#p-ptype-0", "@status")
            await pg.click("#add-tag")
            await pg.fill("#p-addr-1", "CIO0.00")
            await pg.select_option("#p-ptype-1", "BOOL")
            await pg.click("#next")
            await pg.wait_for_selector(".ok-line", timeout=10000)
            assert "FINS" in await pg.locator("dl.summary").inner_text()
            await pg.click("#save")
            await pg.wait_for_selector("#view-live:not([hidden])")
            await pg.wait_for_function("[...document.querySelectorAll('#tag-rows tr:not([hidden]) .q-good')].length >= 2", timeout=30000)
            await browser.close()
            assert errors == [], errors
    asyncio.run(run())
