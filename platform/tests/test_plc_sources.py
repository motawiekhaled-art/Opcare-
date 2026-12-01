"""EtherNet/IP and PROFINET sources through the platform: test, browse, save, live values and read_now through the
edge agent with the simulated Logix / SLC controllers and PROFINET devices (on an in-memory Ethernet segment); plus
the configuration screens in a real browser (skipped without Playwright).

Run from the repository root:  python -m pytest platform/tests/test_plc_sources.py -q
"""
import asyncio
import os
import pathlib
import sys
import tempfile

ROOT = pathlib.Path(__file__).resolve().parents[2]
for p in ("platform", "edge", "connectors/sdk-python", "connectors/enip", "connectors/profinet", "tools/simulators"):
    sys.path.insert(0, str(ROOT / p))
os.environ["no_proxy"] = os.environ["NO_PROXY"] = ",".join(filter(None, [os.environ.get("NO_PROXY"), "127.0.0.1", "localhost"]))

import pytest  # noqa: E402
import uvicorn  # noqa: E402

from daq_platform.api import create_app  # noqa: E402
from daq_platform.bus import InMemoryBus  # noqa: E402
from daq_platform.services import Platform  # noqa: E402
from daq_platform.store import Store  # noqa: E402
from edge_agent import LocalAgent  # noqa: E402
from enip_connector import EnipConnector  # noqa: E402
from logix_plc import LogixPlc  # noqa: E402
from profinet_connector import ProfinetConnector  # noqa: E402
from profinet_connector import dcp as D  # noqa: E402
from profinet_device import ProfinetDevices  # noqa: E402
from test_config_screens import TOKENS, VALIDATOR, free_port, http  # noqa: E402


class Stack:
    def __init__(self, monkeypatch):
        self.mp = monkeypatch

    async def __aenter__(self):
        self.plc = await LogixPlc(slot=0, name="OPCARE_TANK_FARM").start()
        self.slc = await LogixPlc(personality="slc", slot=None).start()
        self.seg = D.Segment()
        self.mp.setattr(D, "open_link", lambda interface: self.seg.join())
        self.pn = await ProfinetDevices().start()
        self.pn.force_diag = True
        self.pn.attach(self.seg.join())
        self.bus, self.store = InMemoryBus(), Store("sqlite://:memory:")
        self.platform = Platform(self.store, self.bus, VALIDATOR, available_types={"enip", "profinet"}, secrets_dir=pathlib.Path(tempfile.mkdtemp()))
        await self.platform.start()
        self.agent = LocalAgent(self.bus, {"enip": EnipConnector, "profinet": ProfinetConnector}, VALIDATOR, secrets_dir=self.platform.secrets_dir)
        await self.agent.start()
        self.demo = {"site": "hq-cairo", "devices": [
            {"type": "enip", "name": "Tank farm PLCs (EtherNet/IP)", "description": "ControlLogix in slot 0 and an SLC 5/05",
             "devices": [{"id": "clx", "host": "127.0.0.1", "port": self.plc.port, "slot": 0, "kind": "logix", "name": "ControlLogix tank farm"},
                         {"id": "slc", "host": "127.0.0.1", "port": self.slc.port, "kind": "pccc", "name": "SLC wellhead"}]},
            {"type": "profinet", "name": "Tank farm PROFINET", "interface": "pn0", "rpc_port": self.pn.rpc_port, "description": "ET 200SP and SINAMICS G120",
             "devices": [{"id": "io1", "name_of_station": "et200sp-tank1", "name": "Tank 1 remote I/O"}]}]}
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
        self.plc.stop()
        self.slc.stop()
        self.pn.stop()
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


def enip_cfg(s):
    return {"site": "hq-cairo", "source_id": "tank-plc", "name": "Tank farm PLCs", "type": "enip", "enabled": True,
            "connection": {"devices": [{"id": "clx", "host": "127.0.0.1", "port": s.plc.port, "slot": 0},
                                       {"id": "slc", "host": "127.0.0.1", "port": s.slc.port, "kind": "pccc"}]},
            "acquisition": {"batch_max_ms": 200, "integrity_s": 0, "default_scan_ms": 500, "request_timeout_ms": 2000},
            "points": [{"tag_id": "hq-cairo.tank-plc.level", "address": {"device": "clx", "tag": "Tank_Level"}, "data_type": "float"},
                       {"tag_id": "hq-cairo.tank-plc.pump3-fault", "address": {"device": "clx", "tag": "Pumps[2].Fault"}, "data_type": "bool"},
                       {"tag_id": "hq-cairo.tank-plc.well", "address": {"device": "slc", "pccc": "ST10:0"}, "data_type": "string"}]}


def pn_cfg(s):
    return {"site": "hq-cairo", "source_id": "tank-pn", "name": "Tank farm PROFINET", "type": "profinet", "enabled": True,
            "connection": {"interface": "pn0", "rpc_port": s.pn.rpc_port, "identify_interval_s": 5, "identify_timeout_s": 0.5, "rpc_timeout_ms": 500,
                           "devices": [{"id": "io1", "name_of_station": "et200sp-tank1"}, {"id": "drive", "name_of_station": "g120-pump1"}]},
            "acquisition": {"batch_max_ms": 200, "integrity_s": 0, "default_scan_ms": 1000},
            "points": [{"tag_id": "hq-cairo.tank-pn.io1-online", "address": {"device": "io1", "value": "online"}, "data_type": "bool"},
                       {"tag_id": "hq-cairo.tank-pn.io1-fault", "address": {"device": "io1", "value": "diagnosis_active"}, "data_type": "bool"},
                       {"tag_id": "hq-cairo.tank-pn.drive-order", "address": {"device": "drive", "value": "order_id"}, "data_type": "string"}]}


def test_enip_and_profinet_sources_through_the_platform(monkeypatch):
    async def run():
        async with Stack(monkeypatch) as s:
            _, cat = await s.call("GET", f"{s.base}/api/catalog", "t-view")
            assert cat["available"] == ["enip", "profinet"]
            plc = {p["name"]: p for p in next(t for t in cat["types"] if t["id"] == "plc")["protocols"]}
            assert plc["EtherNet/IP (CIP)"]["status"] == "available" and plc["PROFINET (discovery and diagnosis)"]["connector"] == "profinet"

            st, res = await s.call("POST", f"{s.base}/api/sources-test", "t-eng", enip_cfg(s))
            assert st == 200 and [d["ok"] for d in res["result"]["devices"]] == [True, True], res
            assert res["result"]["devices"][0]["info"]["route"] == "backplane slot 0"
            st, res = await s.call("POST", f"{s.base}/api/sources-browse", "t-eng", {"config": enip_cfg(s), "path": "clx"})
            names = {i["name"] for i in res["result"]["items"]}
            assert st == 200 and {"Tank_Level", "Pump1", "Program:MainProgram"} <= names and "__internal" not in names, names
            assert (await s.call("POST", f"{s.base}/api/sources", "t-eng", enip_cfg(s)))[0] == 201
            good = await s.good_values("tank-plc", 3)
            assert good["hq-cairo.tank-plc.pump3-fault"] is True and good["hq-cairo.tank-plc.well"] == "WELL-07 GAS"
            st, res = await s.call("POST", f"{s.base}/api/sources/tank-plc/admin/read_now", "t-eng",
                                   {"addresses": [{"address": {"device": "clx", "tag": "Temps[3]"}, "data_type": "float"}]})
            assert st == 200 and res["result"]["values"][0]["q"] == 192, res

            st, res = await s.call("POST", f"{s.base}/api/sources-test", "t-eng", pn_cfg(s))
            assert st == 200 and [d["ok"] for d in res["result"]["devices"]] == [True, True], res
            st, res = await s.call("POST", f"{s.base}/api/sources-browse", "t-eng", {"config": pn_cfg(s)})
            assert st == 200 and any(i["name"].startswith("(no name)") for i in res["result"]["items"]), res
            assert (await s.call("POST", f"{s.base}/api/sources", "t-eng", pn_cfg(s)))[0] == 201
            good = await s.good_values("tank-pn", 3)
            assert good["hq-cairo.tank-pn.io1-fault"] is True and good["hq-cairo.tank-pn.drive-order"] == "6SL3246-0BA22-1FA0"
            for _ in range(50):
                _, evs = await s.call("GET", f"{s.base}/api/events?source=tank-pn", "t-view")
                if any(e.get("type") == "profinet.diagnosis" for e in evs):
                    break
                await asyncio.sleep(0.2)
            assert any(e.get("type") == "profinet.diagnosis" and "line break" in e.get("message", "") for e in evs), evs
            assert {x for x in s.plc.services if x < 0x100} <= {0x03, 0x0A, 0x0E, 0x4C, 0x52, 0x55}
            assert set(s.pn.received) <= {("DCP", D.SVC_IDENTIFY), ("DCP", D.SVC_GET), ("RPC", 5)}
    asyncio.run(run())


def test_screens_create_enip_and_profinet_sources_in_a_browser(monkeypatch):
    pw = pytest.importorskip("playwright.async_api")

    async def run():
        async with Stack(monkeypatch) as s, pw.async_playwright() as p:
            browser = await p.chromium.launch()
            pg = await browser.new_page(viewport={"width": 1440, "height": 1000})
            errors = []
            pg.on("pageerror", lambda e: errors.append(str(e)))
            await pg.goto(f"{s.base}/?token=t-eng")
            await pg.wait_for_selector("#source-list")

            async def start(proto):
                await pg.goto(f"{s.base}/#new-source")
                await pg.click(".type:has-text('Industrial PLC')")
                await pg.click(f".proto:has-text('{proto}')")
                await pg.click("#next")

            # EtherNet/IP: demo settings, test, browse the controller's tags and a structure, a PCCC tag by hand, save
            await start("EtherNet/IP")
            await pg.locator(".demo-dev:has-text('Tank farm PLCs') button").click()
            await pg.click("#test-btn")
            await pg.wait_for_selector(".test-results .q-good >> nth=1", timeout=15000)
            assert "backplane slot 0" in await pg.locator(".test-results").inner_text()
            await pg.click("#next")
            await pg.click("#discover")
            await pg.locator(".browse-list tr:has-text('ControlLogix tank farm') button:has-text('Open')").click()
            await pg.wait_for_selector(".browse-list tr:has-text('Tank_Level')", timeout=15000)
            await pg.locator(".browse-list tbody tr:has-text('Tank_Level') button:has-text('Add')").click()
            await pg.locator(".browse-list tr:has-text('Pump1') button:has-text('Open')").first.click()
            await pg.wait_for_selector(".browse-list tr:has-text('Speed')", timeout=15000)
            await pg.locator(".browse-list tbody tr:has-text('Speed') button:has-text('Add')").click()
            assert await pg.locator(".tags-edit tbody tr").count() == 2
            assert await pg.locator("#p-addr-1").input_value() == "Pump1.Speed"
            await pg.click("#add-tag")
            await pg.select_option("#p-dev-2", "slc")
            await pg.fill("#p-addr-2", "f8:1")
            await pg.select_option("#p-type-2", "float")
            await pg.click("#next")
            await pg.wait_for_selector(".ok-line", timeout=10000)
            assert "unconnected reads only" in await pg.locator("dl.summary").inner_text()
            await pg.click("#save")
            await pg.wait_for_selector("#view-live:not([hidden])")
            await pg.wait_for_function("[...document.querySelectorAll('#tag-rows tr:not([hidden]) .q-good')].length >= 3", timeout=30000)

            # PROFINET: demo settings, test, add the discovered drive from browse, the usual values, save
            await start("PROFINET")
            await pg.locator(".demo-dev:has-text('Tank farm PROFINET') button").click()
            await pg.click("#test-btn")
            await pg.wait_for_selector(".test-results .q-good", timeout=15000)
            assert "6ES7155-6AU01-0BN0" in await pg.locator(".test-results").inner_text()
            await pg.click("#next")
            await pg.click("#discover")
            await pg.wait_for_selector(".browse-list tr:has-text('g120-pump1')", timeout=15000)
            assert "no NameOfStation yet" in await pg.locator(".browse-list").inner_text()
            await pg.locator(".browse-list tr:has-text('g120-pump1') button:has-text('Add device')").click()
            await pg.click("#add-standard")
            assert await pg.locator(".tags-edit tbody tr").count() == 12
            await pg.click("#next")
            await pg.wait_for_selector(".ok-line", timeout=10000)
            assert "g120-pump1" in await pg.locator("dl.summary").inner_text()
            await pg.click("#save")
            await pg.wait_for_selector("#view-live:not([hidden])")
            await pg.wait_for_function("[...document.querySelectorAll('#tag-rows tr:not([hidden]) .q-good')].length >= 10", timeout=30000)
            await browser.close()
            assert errors == [], errors
    asyncio.run(run())
