"""OCPP (read-only proxy), SunSpec and wind turbine (IEC 61400-25 on IEC 61850) sources through the platform: test,
browse, save and live values through the edge agent with the simulated CSMS and chargers, SunSpec devices and wind
turbine; plus the configuration screens in a real browser (skipped without Playwright).

Run from the repository root:  python -m pytest platform/tests/test_energy_sources.py -q
"""
import asyncio
import os
import pathlib
import sys
import tempfile

ROOT = pathlib.Path(__file__).resolve().parents[2]
for p in ("platform", "edge", "connectors/sdk-python", "connectors/modbus", "connectors/ocpp", "connectors/sunspec", "connectors/iec61850",
          "tools/simulators", "tools/demo"):
    sys.path.insert(0, str(ROOT / p))
os.environ["no_proxy"] = os.environ["NO_PROXY"] = ",".join(filter(None, [os.environ.get("NO_PROXY"), "127.0.0.1", "localhost"]))

import pytest  # noqa: E402
import uvicorn  # noqa: E402

from daq_platform.api import create_app  # noqa: E402
from daq_platform.bus import InMemoryBus  # noqa: E402
from daq_platform.services import Platform  # noqa: E402
from daq_platform.store import Store  # noqa: E402
from edge_agent import LocalAgent  # noqa: E402
from iec61850_connector import Iec61850Connector  # noqa: E402
from ocpp_connector import OcppConnector  # noqa: E402
from ocpp_sim import Charger, Csms  # noqa: E402
from sunspec_connector import SunSpecConnector  # noqa: E402
from sunspec_sim import SunSpecDevices  # noqa: E402
from test_config_screens import TOKENS, VALIDATOR, free_port, http  # noqa: E402
from wind_turbine import LD as WLD, WindTurbine  # noqa: E402

TYPES = {"ocpp": OcppConnector, "sunspec": SunSpecConnector, "iec61850": Iec61850Connector}


class Stack:
    async def __aenter__(self):
        self.csms = await Csms(passwords={"CP-DC-1": "dc-secret"}).start()
        self.ocpp_port = free_port()
        proxy = f"ws://127.0.0.1:{self.ocpp_port}/ocpp"
        self.chargers = [Charger("CP-AC-1", "1.6", period_s=0.3, session_every=6, session_len=4).start(proxy),
                         Charger("CP-DC-1", "2.0.1", connectors=1, period_s=0.3, password="dc-secret", model="DC50-Sim", power_kw=50).start(proxy)]
        self.solar = await SunSpecDevices(period_s=0.3).start()
        self.turbine = await WindTurbine(period_s=0.3).start()
        self.bus, self.store = InMemoryBus(), Store("sqlite://:memory:")
        self.platform = Platform(self.store, self.bus, VALIDATOR, available_types=set(TYPES), secrets_dir=pathlib.Path(tempfile.mkdtemp()))
        await self.platform.start()
        self.agent = LocalAgent(self.bus, TYPES, VALIDATOR, secrets_dir=self.platform.secrets_dir)
        await self.agent.start()
        self.demo = {"site": "hq-cairo", "devices": [
            {"type": "ocpp", "name": "Car park EV chargers", "description": f"chargers connect to ws://127.0.0.1:{self.ocpp_port}/ocpp",
             "connection": {"bind_address": "127.0.0.1", "bind_port": self.ocpp_port, "path_prefix": "/ocpp", "upstream": {"url": self.csms.url}, "test_listen_s": 5,
                            "devices": [{"id": "ac-1", "name": "Car park AC 1", "charge_point_id": "CP-AC-1"}, {"id": "dc-1", "name": "Fast charger", "charge_point_id": "CP-DC-1"}]},
             "tags": [{"name": "ac-1-energy", "address": {"device": "ac-1", "connector": 1, "measurand": "Energy.Active.Import.Register"}, "data_type": "float", "unit": "Wh"}]},
            {"type": "sunspec", "name": "Rooftop solar and battery", "description": f"SunSpec 127.0.0.1:{self.solar.port}",
             "connection": {"transport": "tcp", "host": "127.0.0.1", "port": self.solar.port,
                            "devices": [{"id": "inverter", "name": "50 kW inverter", "unit_id": 1}, {"id": "battery", "name": "Battery", "unit_id": 2}]},
             "acquisition": {"default_scan_ms": 1000},
             "tags": [{"name": "pv-power", "address": {"device": "inverter", "model": 103, "point": "W"}, "data_type": "float", "unit": "W"}]},
            {"type": "iec61850", "name": "Wind turbine WTG07 (IEC 61400-25)", "host": "127.0.0.1", "port": self.turbine.port, "ied_name": "WTG07",
             "description": "3.6 MW turbine", "reports": [{"rcb_ref": f"{WLD}/LLN0.RP.urcbMX", "buffered": False, "trigger_options": ["dchg", "qchg", "gi"]}],
             "tags": [{"name": "wtg07-power", "address": {"object_ref": f"{WLD}/WTUR1.W.mag.f", "fc": "MX"}, "data_type": "float", "unit": "kW"}]}]}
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
        for c in self.chargers:
            c.stop()
        self.csms.stop()
        await self.solar.stop()
        await self.turbine.stop()
        self.store.close()

    async def call(self, *a, **k):
        return await asyncio.to_thread(http, *a, **k)

    async def good_values(self, source: str, n: int, timeout: float = 30) -> dict:
        good, tags = {}, []
        for _ in range(int(timeout * 5)):
            _, tags = await self.call("GET", f"{self.base}/api/tags?source={source}", "t-view")
            good = {t["tag_id"]: t["v"] for t in tags if t["q"] == 192}
            if len(good) >= n:
                return good
            await asyncio.sleep(0.2)
        raise AssertionError(f"{source}: {len(good)} of {n} good values: {tags}")


def base(type_, sid, connection, points, scan=500):
    return {"site": "hq-cairo", "source_id": sid, "name": sid, "type": type_, "enabled": True, "connection": connection,
            "acquisition": {"batch_max_ms": 200, "integrity_s": 0, "default_scan_ms": scan, "request_timeout_ms": 3000},
            "points": [{"tag_id": f"hq-cairo.{sid}.{n}", "address": a, "data_type": dt} for n, a, dt in points]}


def test_energy_sources_through_the_platform():
    async def run():
        async with Stack() as s:
            _, cat = await s.call("GET", f"{s.base}/api/catalog", "t-view")
            en = {p["name"]: p for p in next(t for t in cat["types"] if t["id"] == "transition")["protocols"]}
            assert en["OCPP EV chargers (read-only proxy)"]["status"] == "available" and en["Wind turbines (IEC 61400-25)"]["connector"] == "iec61850"

            # OCPP: saved, the chargers connect through the proxy; their unknown neighbour would be listed
            oc = base("ocpp", "chargers", {"bind_address": "127.0.0.1", "bind_port": s.ocpp_port, "path_prefix": "/ocpp", "upstream": {"url": s.csms.url},
                                           "devices": [{"id": "ac-1", "charge_point_id": "CP-AC-1"}, {"id": "dc-1", "charge_point_id": "CP-DC-1"}]},
                      [("ac-energy", {"device": "ac-1", "connector": 1, "measurand": "Energy.Active.Import.Register"}, "float"),
                       ("ac-status", {"device": "ac-1", "connector": 1, "field": "status"}, "string"),
                       ("dc-power", {"device": "dc-1", "connector": 1, "measurand": "Power.Active.Import"}, "float"),
                       ("dc-model", {"device": "dc-1", "field": "model"}, "string")])
            assert (await s.call("POST", f"{s.base}/api/sources", "t-eng", oc))[0] == 201
            good = await s.good_values("chargers", 4)
            assert good["hq-cairo.chargers.ac-energy"] > 153_000 and good["hq-cairo.chargers.dc-model"] == "DC50-Sim"
            st, res = await s.call("POST", f"{s.base}/api/sources-browse?mode=update&source_id=chargers", "t-eng", {"config": oc, "path": "ac-1"})
            assert any(i["address"].get("phase") == "L2" for i in res["result"]["items"]), res
            assert any(c[0] == "CP-AC-1" and c[1] == "MeterValues" for c in s.csms.calls)

            # SunSpec: test (discovery), browse a model, save
            sp = base("sunspec", "solar", {"transport": "tcp", "host": "127.0.0.1", "port": s.solar.port,
                                           "devices": [{"id": "inverter", "unit_id": 1}, {"id": "battery", "unit_id": 2}]},
                      [("pv-power", {"device": "inverter", "model": 103, "point": "W"}, "float"),
                       ("string-2", {"device": "inverter", "model": 160, "point": "module[2].DCW"}, "float"),
                       ("soc", {"device": "battery", "model": 802, "point": "SoC"}, "float")])
            st, res = await s.call("POST", f"{s.base}/api/sources-test", "t-eng", sp)
            assert st == 200 and all(d["ok"] for d in res["result"]["devices"]) and res["result"]["devices"][0]["info"]["serial"] == "INV-0001", res
            st, res = await s.call("POST", f"{s.base}/api/sources-browse", "t-eng", {"config": sp, "path": "battery"})
            assert [i["info"]["model"] for i in res["result"]["items"]] == [1, 802, 124, 203]
            assert (await s.call("POST", f"{s.base}/api/sources", "t-eng", sp))[0] == 201
            good = await s.good_values("solar", 3)
            assert good["hq-cairo.solar.pv-power"] > 30_000 and 5 < good["hq-cairo.solar.soc"] < 98
            assert {fc for _, fc, _, _ in s.solar.log} == {3}

            # wind turbine through the IEC 61850 connector
            wt = base("iec61850", "wtg07", {"host": "127.0.0.1", "port": s.turbine.port, "ied_name": "WTG07", "timeout_ms": 3000},
                      [("power", {"object_ref": f"{WLD}/WTUR1.W.mag.f", "fc": "MX"}, "float"), ("state", {"object_ref": f"{WLD}/WTUR1.TurSt.actSt", "fc": "ST"}, "int"),
                       ("energy", {"object_ref": f"{WLD}/WTUR1.TotWh.actCtVal", "fc": "ST"}, "int")])
            st, res = await s.call("POST", f"{s.base}/api/sources-browse", "t-eng", {"config": wt, "path": WLD})
            assert any(i["info"].get("description") == "Wind turbine nacelle" for i in res["result"]["items"])
            assert (await s.call("POST", f"{s.base}/api/sources", "t-eng", wt))[0] == 201
            good = await s.good_values("wtg07", 3)
            assert good["hq-cairo.wtg07.state"] == 4 and good["hq-cairo.wtg07.energy"] > 18_000_000_000
    asyncio.run(run())


def test_screens_create_energy_sources_in_a_browser():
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
                await pg.click(".type:has-text('Energy Transition')")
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

            # OCPP: the test runs a temporary proxy, the chargers connect through it; then a measurand from browse
            await start("OCPP EV chargers", "Car park EV chargers")
            await test_ok("OCPP 1.6")
            await pg.click("#next")
            await pg.click("#add-tag")
            await pg.select_option("#p-dev-1", "dc-1")
            await pg.select_option("#p-what-1", "f:firmware")
            await save(2)

            # SunSpec: test, browse a device's model 160, add a string's power
            await start("SunSpec Modbus", "Rooftop solar and battery")
            await test_ok("INV-0001")
            await pg.click("#next")
            await pg.click("#discover")
            await pg.locator(".browse-list tr:has-text('50 kW inverter') button:has-text('Open')").click()
            await pg.locator(".browse-list tr:has-text('Model 160') button:has-text('Open')").click()
            await pg.wait_for_selector(".browse-list tbody tr:has-text('module[2].DCW · ') button:has-text('Add')", timeout=20000)
            await pg.locator(".browse-list tbody tr:has-text('module[2].DCW · ') button:has-text('Add')").click()
            await save(2)

            # wind turbine: the IEC 61850 screens with the wind demo
            await start("Wind turbines", "Wind turbine WTG07")
            await test_ok("WTG07")
            await pg.click("#next")
            await pg.click("#discover")
            await pg.locator(".browse-list tr:has-text('WTG07WTG') button:has-text('Open')").click()
            await pg.wait_for_selector(".browse-list tr:has-text('Wind turbine rotor')", timeout=20000)
            await save(1)
            await browser.close()
            assert errors == [], errors
    asyncio.run(run())
