"""HART, WITS0, WITSML, ETP and OPC Classic sources through the platform: test, browse, save and live values through
the edge agents with the simulated instruments, rig and servers. The OPC Classic source is placed on a second edge
node (spec 6 rule 9, `edge_id`): the bridge agent tests, browses and runs it, the main agent never sees it. Plus the
configuration screens in a real browser (skipped without Playwright).

Run from the repository root:  python -m pytest platform/tests/test_oilgas_sources.py -q
"""
import asyncio
import os
import pathlib
import sys
import tempfile

ROOT = pathlib.Path(__file__).resolve().parents[2]
for p in ("platform", "edge", "connectors/sdk-python", "connectors/hart", "connectors/wits0", "connectors/witsml", "connectors/etp",
          "connectors/opcda", "tools/simulators", "tools/demo"):
    sys.path.insert(0, str(ROOT / p))
os.environ["no_proxy"] = os.environ["NO_PROXY"] = ",".join(filter(None, [os.environ.get("NO_PROXY"), "127.0.0.1", "localhost"]))

import pytest  # noqa: E402
import uvicorn  # noqa: E402

from daq_platform.api import create_app  # noqa: E402
from daq_platform.bus import InMemoryBus  # noqa: E402
from daq_platform.services import Platform  # noqa: E402
from daq_platform.store import Store  # noqa: E402
from drilling_rig import PASSWORD, USER, WitsFeed, WitsmlStore  # noqa: E402
from edge_agent import LocalAgent  # noqa: E402
from etp_connector import EtpConnector  # noqa: E402
from etp_store import TIME_LOG, EtpStore  # noqa: E402
from hart_connector import HartConnector  # noqa: E402
from hart_devices import HartIpServer, SerialLoop, default_devices  # noqa: E402
from opc_classic import HDA_PROGID, PROGID, Plant, SimBackend  # noqa: E402
from opcda_connector import OpcdaConnector  # noqa: E402
from test_config_screens import TOKENS, VALIDATOR, free_port, http  # noqa: E402
from wits0_connector import Wits0Connector  # noqa: E402
from witsml_connector import WitsmlConnector  # noqa: E402

MAIN = {"hart": HartConnector, "wits0": Wits0Connector, "witsml": WitsmlConnector, "etp": EtpConnector}
BRIDGE = "opc-host-01"


class Stack:
    async def __aenter__(self):
        self.mux, self.gas, self.loop = default_devices()
        self.hart_ip = await HartIpServer([self.mux]).start()
        self.hart_gas = await HartIpServer([self.gas]).start()
        self.hart_loop = await SerialLoop(self.loop, echo=True).start()
        self.wits = await WitsFeed(interval_s=0.5).start()
        self.witsml = WitsmlStore(max_rows=500).start()
        self.etp = await EtpStore(step_s=1.0).start()
        self.plant = Plant()
        self.bus, self.store = InMemoryBus(), Store("sqlite://:memory:")
        self.platform = Platform(self.store, self.bus, VALIDATOR, available_types={*MAIN, "opcda"}, secrets_dir=pathlib.Path(tempfile.mkdtemp()))
        await self.platform.start()
        self.agent = LocalAgent(self.bus, MAIN, VALIDATOR, secrets_dir=self.platform.secrets_dir)
        await self.agent.start()
        self.bridge = LocalAgent(self.bus, {"opcda": lambda: OpcdaConnector(backend_factory=lambda c, g: SimBackend(c, g, self.plant))}, VALIDATOR,
                                 edge_id=BRIDGE, secrets_dir=self.platform.secrets_dir, main=False)
        await self.bridge.start()
        self.demo = {"site": "hq-cairo", "devices": [
            {"type": "hart", "name": "Wellpad 7 HART instruments", "description": f"multiplexer 127.0.0.1:{self.hart_ip.port}",
             "connection": {"devices": [{"id": "mux", "name": "Wellpad multiplexer", "host": "127.0.0.1", "port": self.hart_ip.port, "protocol": "tcp"},
                                        {"id": "pt-101", "name": "PT-101 Wellhead pressure", "via": "mux", "unique_id": "21A000A101"}]},
             "tags": [{"name": "wellhead-pressure", "address": {"device": "pt-101", "variable": "pv"}, "data_type": "float", "unit": "kPa"}]},
            {"type": "wits0", "name": "Rig 7 WITS0 feed", "description": f"EDR 127.0.0.1:{self.wits.port}",
             "connection": {"mode": "client", "host": "127.0.0.1", "port": self.wits.port}},
            {"type": "witsml", "name": "Rig 7 WITSML store", "description": self.witsml.url,
             "connection": {"url": self.witsml.url, "username": USER, "devices": [{"id": "surface", "name": "Surface time log", "uid_well": "w-zohr-7",
                                                                                   "uid_wellbore": "wb-zohr-7-st0", "uid_log": "log-time", "backfill_h": 0.2}]},
             "secrets": {"password": PASSWORD}},
            {"type": "etp", "name": "Rig 7 ETP 1.2 store", "description": self.etp.url,
             "connection": {"url": self.etp.url, "username": USER, "devices": [{"id": "surface", "name": "Surface time log", "uri": TIME_LOG, "backfill_h": 0.05}]},
             "secrets": {"password": PASSWORD}},
            {"type": "opcda", "name": "Gas plant DCS (OPC DA / HDA)", "description": f"{PROGID} on the bridge {BRIDGE}", "edge_id": BRIDGE,
             "connection": {"server_progid": PROGID, "hda_progid": HDA_PROGID, "hda_backfill_h": 0.1},
             "tags": [{"name": "separator-pressure", "address": {"item_id": "Plant.Separator.PT101.PV"}, "data_type": "float", "unit": "bar"}]}]}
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
        await self.bridge.stop()
        await self.agent.stop()
        await self.platform.stop()
        for sim in (self.hart_ip, self.hart_gas, self.hart_loop, self.wits, self.witsml, self.etp):
            sim.stop()
        self.store.close()

    async def call(self, *a, **k):
        return await asyncio.to_thread(http, *a, **k)

    async def good_values(self, source: str, n: int, timeout: float = 40) -> dict:
        for _ in range(int(timeout * 5)):
            _, tags = await self.call("GET", f"{self.base}/api/tags?source={source}", "t-view")
            good = {t["tag_id"]: t["v"] for t in tags if t["q"] == 192}
            if len(good) >= n:
                return good
            await asyncio.sleep(0.2)
        raise AssertionError(f"{source}: {len(good)} of {n} good values: {tags}")


def base(type_, sid, connection, points, scan=1000, **extra):
    return {"site": "hq-cairo", "source_id": sid, "name": sid, "type": type_, "enabled": True, **extra, "connection": connection,
            "acquisition": {"batch_max_ms": 200, "integrity_s": 0, "default_scan_ms": scan, "request_timeout_ms": 3000},
            "points": [{"tag_id": f"hq-cairo.{sid}.{n}", "address": a, "data_type": dt} for n, a, dt in points]}


def test_oilgas_sources_through_the_platform():
    pytest.importorskip("serial")                                          # the FSK loop is a pyserial socket:// line
    async def run():
        async with Stack() as s:
            _, cat = await s.call("GET", f"{s.base}/api/catalog", "t-view")
            assert cat["available"] == ["etp", "hart", "opcda", "wits0", "witsml"]
            og = {p["name"]: p for p in next(t for t in cat["types"] if t["id"] == "oilgas")["protocols"]}
            assert og["HART-IP"]["status"] == "available" and og["OPC DA / HDA (OPC Classic)"]["status"] == "available"
            assert (await s.call("PUT", f"{s.base}/api/secrets/rig-pw", "t-eng", {"value": PASSWORD}))[0] in (200, 204)

            # HART: a multiplexer with its sub-devices (found by browse), a gas detector, an FSK loop
            ha = base("hart", "wellpad-7", {"devices": [
                {"id": "mux", "host": "127.0.0.1", "port": s.hart_ip.port, "protocol": "tcp"},
                {"id": "gas", "host": "127.0.0.1", "port": s.hart_gas.port},
                {"id": "lt-301", "transport": "serial", "serial": {"device": f"socket://127.0.0.1:{s.hart_loop.port}"}, "polling_address": 1}]},
                [("h2s", {"device": "gas", "variable": "pv"}, "float"), ("level", {"device": "lt-301"}, "float")])
            st, res = await s.call("POST", f"{s.base}/api/sources-test", "t-eng", ha)
            assert st == 200 and [d["ok"] for d in res["result"]["devices"]] == [True, True, True], res
            st, res = await s.call("POST", f"{s.base}/api/sources-browse", "t-eng", {"config": ha, "path": "subdevices:mux"})
            found = {i["device_entry"]["unique_id"]: i["device_entry"] for i in res["result"]["items"]}
            assert set(found) == {"21A000A101", "21A100A102", "21A200A103"}, res
            ha["connection"]["devices"].append(found["21A000A101"])
            ha["points"].append({"tag_id": "hq-cairo.wellpad-7.wellhead", "address": {"device": found["21A000A101"]["id"], "variable": "pv"}, "data_type": "float"})
            assert (await s.call("POST", f"{s.base}/api/sources", "t-eng", ha))[0] == 201
            good = await s.good_values("wellpad-7", 3)
            assert good["hq-cairo.wellpad-7.wellhead"] > 1000

            # WITS0: the rig feed, browse by listening
            wi = base("wits0", "rig-7-wits", {"mode": "client", "host": "127.0.0.1", "port": s.wits.port}, [("bit-depth", {"item": "0108"}, "float")])
            st, res = await s.call("POST", f"{s.base}/api/sources-browse", "t-eng", {"config": wi, "path": "", "listen_s": 2})
            assert any(i["address"] == {"item": "0114"} for i in res["result"]["items"]), res
            assert (await s.call("POST", f"{s.base}/api/sources", "t-eng", wi))[0] == 201
            assert (await s.good_values("rig-7-wits", 1))["hq-cairo.rig-7-wits.bit-depth"] > 1000

            # WITSML: walk the store to a log, add it, read a curve (back-filled)
            wm = base("witsml", "rig-7-witsml", {"url": s.witsml.url, "username": USER, "password_ref": "rig-pw", "devices": [
                {"id": "surface", "uid_well": "w-zohr-7", "uid_wellbore": "wb-zohr-7-st0", "uid_log": "log-time", "backfill_h": 0.1}]},
                [("hookload", {"device": "surface", "mnemonic": "HKLD"}, "float")])
            st, res = await s.call("POST", f"{s.base}/api/sources-browse", "t-eng", {"config": wm, "path": "wellbore:w-zohr-7/wb-zohr-7-st0"})
            logs = {i["device_entry"]["uid_log"]: i for i in res["result"]["items"]}
            assert logs["log-depth"]["info"]["index_type"] == "measured depth", res
            assert (await s.call("POST", f"{s.base}/api/sources", "t-eng", wm))[0] == 201
            assert (await s.good_values("rig-7-witsml", 1))["hq-cairo.rig-7-witsml.hookload"] > 100

            # ETP 1.2: test, browse a log's channels, stream
            et = base("etp", "rig-7-etp", {"url": s.etp.url, "username": USER, "password_ref": "rig-pw", "devices": [{"id": "surface", "uri": TIME_LOG, "backfill_h": 0.02}]},
                      [("rpm", {"device": "surface", "mnemonic": "RPM"}, "float")])
            st, res = await s.call("POST", f"{s.base}/api/sources-test", "t-eng", et)
            assert st == 200 and res["result"]["devices"][0]["info"]["channels"] == 14, res
            st, res = await s.call("POST", f"{s.base}/api/sources-browse", "t-eng", {"config": et, "path": "surface"})
            assert any(i["address"] == {"device": "surface", "mnemonic": "HKLD"} for i in res["result"]["items"]), res
            assert (await s.call("POST", f"{s.base}/api/sources", "t-eng", et))[0] == 201
            assert (await s.good_values("rig-7-etp", 1))["hq-cairo.rig-7-etp.rpm"] >= 0   # 0 while the simulated rig is on a connection

            # OPC Classic on the bridge node: test and browse go to agent-opc-host-01, the source runs there only
            op = base("opcda", "gas-plant-dcs", {"server_progid": PROGID, "hda_progid": HDA_PROGID, "hda_backfill_h": 0.05},
                      [("pt101", {"item_id": "Plant.Separator.PT101.PV"}, "float"), ("pt101-hist", {"item_id": "Plant.Separator.PT101.PV", "source": "hda"}, "float")],
                      edge_id=BRIDGE)
            st, res = await s.call("POST", f"{s.base}/api/sources-test", "t-eng", op)
            assert st == 200 and [d["ok"] for d in res["result"]["devices"]] == [True, True], res
            st, res = await s.call("POST", f"{s.base}/api/sources-browse", "t-eng", {"config": op, "path": "da/Plant/Separator"})
            assert res["result"]["items"], res
            nobridge = {**op, "edge_id": "nowhere-01"}
            st, res = await s.call("POST", f"{s.base}/api/sources-test", "t-eng", nobridge)
            assert st != 200 or not res.get("ok", True), res                    # no node 'nowhere-01' answers
            assert (await s.call("POST", f"{s.base}/api/sources", "t-eng", op))[0] == 201
            good = await s.good_values("gas-plant-dcs", 2)
            assert 5 < good["hq-cairo.gas-plant-dcs.pt101"] < 100
            assert ("hq-cairo", "gas-plant-dcs") in s.bridge.running and ("hq-cairo", "gas-plant-dcs") not in s.agent.running

            # read-only: nothing but reads reached the instruments and stores
            assert not s.mux.refused and not s.gas.refused and not any(d.refused for d in s.loop)
            assert not s.witsml.refused and not s.etp.refused and s.wits.received.replace(b"&&\r\n!!\r\n", b"") == b""
    asyncio.run(run())


def test_screens_create_oilgas_sources_in_a_browser():
    pytest.importorskip("serial")                                          # the FSK loop is a pyserial socket:// line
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
                await pg.click(".type:has-text('Oil & Gas / Process')")
                await pg.click(f".proto:has-text('{proto}')")
                await pg.click("#next")
                await pg.locator(f".demo-dev:has-text('{demo}') button").click()

            async def test_ok(text=None):
                await pg.click("#test-btn")
                await pg.wait_for_selector(".test-results .q-good", timeout=40000)
                if text:
                    assert text in await pg.locator(".test-results").inner_text()

            async def save(n):
                await pg.click("#next")
                await pg.wait_for_selector(".ok-line", timeout=10000)
                await pg.click("#save")
                await pg.wait_for_selector("#view-live:not([hidden])")
                await pg.wait_for_function(f"[...document.querySelectorAll('#tag-rows tr:not([hidden]) .q-good')].length >= {n}", timeout=60000)

            # HART: demo (multiplexer and PT-101 behind it), test, browse the instruments behind the multiplexer, add TT-102
            await start("HART-IP", "Wellpad 7 HART instruments")
            assert await pg.locator("#d-kind-1").input_value() == "sub"
            await test_ok("PT-101")
            await pg.click("#next")
            await pg.click("#discover")
            await pg.locator(".browse-list tr:has-text('Instruments behind Wellpad multiplexer') button:has-text('Open')").click()
            await pg.wait_for_selector(".browse-list [data-add-device='tt-102']", timeout=20000)
            await pg.click(".browse-list [data-add-device='tt-102']")
            await pg.click("#add-tag")
            await pg.select_option("#p-dev-1", "tt-102")
            await save(2)

            # WITS0: demo feed, listen and pick hookload
            await start("WITS level 0", "Rig 7 WITS0 feed")
            await test_ok("ZOHR-7")
            await pg.click("#next")
            await pg.click("#discover")
            await pg.wait_for_selector(".browse-list tbody tr:has-text('Hookload') button:has-text('Add')", timeout=20000)
            await pg.locator(".browse-list tbody tr:has-text('Hookload') button:has-text('Add')").first.click()
            await save(1)

            # WITSML: demo store with its password, a curve by hand
            await start("WITSML 1.4.1.1", "Rig 7 WITSML store")
            await test_ok("Surface time log")
            await pg.click("#next")
            await pg.click("#add-tag")
            await pg.fill("#p-mn-0", "HKLD")
            await save(1)

            # ETP: demo store, browse the log's channels, add RPM
            await start("ETP 1.2", "Rig 7 ETP 1.2 store")
            await test_ok("14 channel")
            await pg.click("#next")
            await pg.click("#discover")
            await pg.locator(".browse-list tr:has-text('Surface time log') button:has-text('Open')").first.click()
            await pg.wait_for_selector(".browse-list tbody tr:has-text('RPM') button:has-text('Add')", timeout=20000)
            await pg.locator(".browse-list tbody tr:has-text('RPM') button:has-text('Add')").first.click()
            await save(1)

            # OPC Classic: the demo places the source on the bridge node; test and browse are answered there
            await start("OPC DA / HDA", "Gas plant DCS")
            assert await pg.locator("#f-edge").input_value() == BRIDGE
            await test_ok("Historian up")
            await pg.click("#next")
            await pg.click("#add-tag")
            await pg.fill("#p-item-1", "Plant.Compressor.K201.Speed")
            await save(2)
            await browser.close()
            assert errors == [], errors
    asyncio.run(run())
