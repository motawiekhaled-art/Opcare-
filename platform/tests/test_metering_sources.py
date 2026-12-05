"""DLMS/COSEM, IEC 62056-21, wired and wireless M-Bus sources through the platform: test, browse, save and live values
through the edge agent with the simulated meters; plus the configuration screens in a real browser (skipped without
Playwright).

Run from the repository root:  python -m pytest platform/tests/test_metering_sources.py -q
"""
import asyncio
import os
import pathlib
import sys
import tempfile

ROOT = pathlib.Path(__file__).resolve().parents[2]
for p in ("platform", "edge", "connectors/sdk-python", "connectors/dlms", "connectors/iec62056", "connectors/mbus", "connectors/wmbus",
          "tools/simulators", "tools/demo"):
    sys.path.insert(0, str(ROOT / p))
os.environ["no_proxy"] = os.environ["NO_PROXY"] = ",".join(filter(None, [os.environ.get("NO_PROXY"), "127.0.0.1", "localhost"]))

import pytest  # noqa: E402
import uvicorn  # noqa: E402

from daq_platform.api import create_app  # noqa: E402
from daq_platform.bus import InMemoryBus  # noqa: E402
from daq_platform.services import Platform  # noqa: E402
from daq_platform.store import Store  # noqa: E402
from dlms_connector import DlmsConnector  # noqa: E402
from dlms_meter import AK, EK, PASSWORD, DlmsMeter  # noqa: E402
from edge_agent import LocalAgent  # noqa: E402
from iec62056_connector import Iec62056Connector  # noqa: E402
from iec62056_meter import Iec62056Line  # noqa: E402
from mbus_connector import MbusConnector  # noqa: E402
from mbus_meters import MbusSegment  # noqa: E402
from test_config_screens import TOKENS, VALIDATOR, free_port, http  # noqa: E402
from wmbus_connector import WmbusConnector  # noqa: E402
from wmbus_meters import WATER_KEY, WmbusAir  # noqa: E402

TYPES = {"dlms": DlmsConnector, "iec62056": Iec62056Connector, "mbus": MbusConnector, "wmbus": WmbusConnector}


class Stack:
    async def __aenter__(self):
        self.dlms = await DlmsMeter().start()
        self.iec = await Iec62056Line().start()
        self.mbus = await MbusSegment().start()
        self.air = await WmbusAir(interval_s=0.5).start()
        self.bus, self.store = InMemoryBus(), Store("sqlite://:memory:")
        self.platform = Platform(self.store, self.bus, VALIDATOR, available_types=set(TYPES), secrets_dir=pathlib.Path(tempfile.mkdtemp()))
        await self.platform.start()
        self.agent = LocalAgent(self.bus, TYPES, VALIDATOR, secrets_dir=self.platform.secrets_dir)
        await self.agent.start()
        self.demo = {"site": "hq-cairo", "devices": [
            {"type": "dlms", "name": "Feeder 3 smart meter (DLMS, HLS-GMAC)", "description": f"TCP wrapper 127.0.0.1:{self.dlms.wrapper_port} · management client, HLS-GMAC",
             "connection": {"devices": [{"id": "feeder-3", "name": "Feeder 3 meter", "host": "127.0.0.1", "port": self.dlms.wrapper_port, "client_sap": 1, "auth": "high_gmac",
                                         "system_title": "4F50434152450001", "invocation_counter_obis": "0.0.43.1.1.255", "time_zone": "Africa/Cairo", "profile_backfill_h": 6}]},
             "secrets": {"ek-feeder-3": EK.hex(), "ak-feeder-3": AK.hex()},
             "tags": [{"name": "energy-import", "address": {"obis": "1.0.1.8.0.255"}, "data_type": "float", "unit": "Wh"}]},
            {"type": "iec62056", "name": "Incomer meter (IEC 62056-21)", "description": f"gateway 127.0.0.1:{self.iec.port} · meters 418 and 4711",
             "connection": {"devices": [{"id": "incomer", "name": "Incomer", "host": "127.0.0.1", "port": self.iec.port, "address": "418"},
                                        {"id": "aux", "host": "127.0.0.1", "port": self.iec.port, "address": "4711"}]}},
            {"type": "mbus", "name": "Plant room M-Bus", "description": f"gateway 127.0.0.1:{self.mbus.port} · 4 meters",
             "connection": {"host": "127.0.0.1", "port": self.mbus.port, "answer_timeout_ms": 300, "devices": [{"id": "heat", "name": "Chiller heat meter", "primary_address": 2}]}},
            {"type": "wmbus", "name": "Building B radio meters", "description": f"raw receiver 127.0.0.1:{self.air.ports['raw']}",
             "connection": {"receiver": "raw", "host": "127.0.0.1", "port": self.air.ports["raw"], "devices": [{"id": "water", "name": "Building B water", "meter_id": "12345678"}]},
             "secrets": {"key-water": WATER_KEY.hex()}}]}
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
        for sim in (self.dlms, self.iec, self.mbus, self.air):
            sim.stop()
        self.store.close()

    async def call(self, *a, **k):
        return await asyncio.to_thread(http, *a, **k)

    async def good_values(self, source: str, n: int, timeout: float = 30) -> dict:
        for _ in range(int(timeout * 5)):
            _, tags = await self.call("GET", f"{self.base}/api/tags?source={source}", "t-view")
            good = {t["tag_id"]: t["v"] for t in tags if t["q"] == 192}
            if len(good) >= n:
                return good
            await asyncio.sleep(0.2)
        raise AssertionError(f"{source}: {len(good)} of {n} good values: {tags}")


def base(type_, sid, connection, points, scan=2000):
    return {"site": "hq-cairo", "source_id": sid, "name": sid, "type": type_, "enabled": True, "connection": connection,
            "acquisition": {"batch_max_ms": 200, "integrity_s": 0, "default_scan_ms": scan, "request_timeout_ms": 4000},
            "points": [{"tag_id": f"hq-cairo.{sid}.{n}", "address": a, "data_type": dt} for n, a, dt in points]}


def test_metering_sources_through_the_platform():
    async def run():
        async with Stack() as s:
            _, cat = await s.call("GET", f"{s.base}/api/catalog", "t-view")
            assert cat["available"] == ["dlms", "iec62056", "mbus", "wmbus"]
            meter = {p["name"]: p for p in next(t for t in cat["types"] if t["id"] == "meter")["protocols"]}
            assert meter["DLMS/COSEM over TCP (wrapper)"]["status"] == "available" and meter["Wireless M-Bus (OMS)"]["status"] == "available"
            for name, value in (("f3-pw", PASSWORD.decode()), ("f3-ek", EK.hex()), ("f3-ak", AK.hex()), ("water-key", WATER_KEY.hex())):
                assert (await s.call("PUT", f"{s.base}/api/secrets/{name}", "t-eng", {"value": value}))[0] in (200, 204)

            # DLMS: low and high security, browse the object list and a load profile, registers and profile rows
            dl = base("dlms", "feeders", {"devices": [
                {"id": "f3", "host": "127.0.0.1", "port": s.dlms.wrapper_port, "client_sap": 32, "auth": "low", "password_ref": "f3-pw", "time_zone": "Africa/Cairo", "profile_backfill_h": 2},
                {"id": "f3h", "host": "127.0.0.1", "port": s.dlms.hdlc_port, "framing": "hdlc", "server_physical": 17, "client_sap": 1, "auth": "high_gmac",
                 "system_title": "4F50434152450001", "encryption_key_ref": "f3-ek", "authentication_key_ref": "f3-ak", "invocation_counter_obis": "0.0.43.1.1.255"}]},
                      [("energy", {"device": "f3", "obis": "1.0.1.8.0.255"}, "float"), ("voltage", {"device": "f3h", "obis": "1-0:32.7.0"}, "float"),
                       ("profile", {"device": "f3", "obis": "1.0.99.1.0.255", "class_id": 7, "column": "1.0.1.8.0.255"}, "float")])
            st, res = await s.call("POST", f"{s.base}/api/sources-test", "t-eng", dl)
            assert st == 200 and [d["ok"] for d in res["result"]["devices"]] == [True, True], res
            assert "HLS-GMAC" in res["result"]["devices"][1]["info"]["security"]
            st, res = await s.call("POST", f"{s.base}/api/sources-browse", "t-eng", {"config": dl, "path": "f3"})
            items = {i["path"]: i for i in res["result"]["items"]}
            assert items["f3/1.0.1.8.0.255"]["info"]["unit"] == "Wh" and items["f3/1.0.99.1.0.255"]["kind"] == "folder", res
            st, res = await s.call("POST", f"{s.base}/api/sources-browse", "t-eng", {"config": dl, "path": "f3/1.0.99.1.0.255"})
            assert any(i.get("address", {}).get("column") == "1.0.1.8.0.255" for i in res["result"]["items"]), res
            assert (await s.call("POST", f"{s.base}/api/sources", "t-eng", dl))[0] == 201
            good = await s.good_values("feeders", 3)
            assert good["hq-cairo.feeders.energy"] > 1000 and 220 < good["hq-cairo.feeders.voltage"] < 240

            # IEC 62056-21: two meters on one gateway
            iec = base("iec62056", "old-meters", {"devices": [{"id": "inc", "host": "127.0.0.1", "port": s.iec.port, "address": "418"},
                                                              {"id": "aux", "host": "127.0.0.1", "port": s.iec.port, "address": "4711"}]},
                       [("energy", {"device": "inc", "code": "1.8.0"}, "float"), ("aux-number", {"device": "aux", "code": "C.1.0"}, "string")])
            st, res = await s.call("POST", f"{s.base}/api/sources-browse", "t-eng", {"config": iec, "path": "inc"})
            assert any(i["address"] == {"device": "inc", "code": "1.8.0"} for i in res["result"]["items"]), res
            assert (await s.call("POST", f"{s.base}/api/sources", "t-eng", iec))[0] == 201
            await s.good_values("old-meters", 2)

            # wired M-Bus: search the bus by secondary address, add the meter found, read by meaning
            mb = base("mbus", "plant-room", {"host": "127.0.0.1", "port": s.mbus.port, "answer_timeout_ms": 300, "devices": [{"id": "heat", "primary_address": 2}]},
                      [("heat-energy", {"device": "heat", "quantity": "energy"}, "float")])
            st, res = await s.call("POST", f"{s.base}/api/sources-browse", "t-eng", {"config": mb, "path": "scan:secondary"})
            found = {i["device_entry"].get("secondary_address"): i for i in res["result"]["items"]}
            assert "33333333" in found and found["33333333"]["info"]["medium"] == "water", res
            mb["connection"]["devices"].append({**found["33333333"]["device_entry"], "id": "water"})
            mb["points"].append({"tag_id": "hq-cairo.plant-room.water-volume", "address": {"device": "water", "quantity": "volume"}, "data_type": "float"})
            assert (await s.call("POST", f"{s.base}/api/sources", "t-eng", mb))[0] == 201
            good = await s.good_values("plant-room", 2)
            assert good["hq-cairo.plant-room.heat-energy"] > 1000

            # wireless M-Bus: a configured encrypted meter, and meters heard but not configured
            wm = base("wmbus", "radio", {"receiver": "raw", "host": "127.0.0.1", "port": s.air.ports["raw"],
                                         "devices": [{"id": "water", "meter_id": "12345678", "key_ref": "water-key"}]},
                      [("volume", {"device": "water", "quantity": "volume"}, "float")])
            st, res = await s.call("POST", f"{s.base}/api/sources-test", "t-eng", wm)
            assert st == 200 and res["result"]["devices"][0]["info"]["security_mode"] == 5, res
            st, res = await s.call("POST", f"{s.base}/api/sources-browse", "t-eng", {"config": wm, "path": "", "listen_s": 3})
            heard = {i["path"]: i for i in res["result"]["items"]}
            assert heard["heard:34567890"]["device_entry"]["meter_id"] == "34567890", res
            assert (await s.call("POST", f"{s.base}/api/sources", "t-eng", wm))[0] == 201
            good = await s.good_values("radio", 1)
            assert good["hq-cairo.radio.volume"] > 1000

            # read-only: nothing but reads reached the meters
            assert not s.dlms.refused and not s.mbus.refused
            assert all(("SET_CONFIG" in x or "SET_MODE" in x) for x in s.air.setup)
    asyncio.run(run())


def test_screens_create_metering_sources_in_a_browser():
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
                await pg.click(".type:has-text('Utility Metering')")
                await pg.click(f".proto:has-text('{proto}')")
                await pg.click("#next")
                await pg.locator(f".demo-dev:has-text('{demo}') button").click()

            async def test_ok(text=None):
                await pg.click("#test-btn")
                await pg.wait_for_selector(".test-results .q-good", timeout=30000)
                if text:
                    assert text in await pg.locator(".test-results").inner_text()

            async def save(n):
                await pg.click("#next")
                await pg.wait_for_selector(".ok-line", timeout=10000)
                await pg.click("#save")
                await pg.wait_for_selector("#view-live:not([hidden])")
                await pg.wait_for_function(f"[...document.querySelectorAll('#tag-rows tr:not([hidden]) .q-good')].length >= {n}", timeout=40000)

            # DLMS: demo with HLS-GMAC keys, test, browse the meter, add the voltage, save
            await start("DLMS/COSEM over TCP", "Feeder 3 smart meter")
            assert await pg.locator("#d-auth-0").input_value() == "high_gmac"
            await test_ok("HLS-GMAC")
            await pg.click("#next")
            assert await pg.locator(".tags-edit tbody tr").count() == 1
            await pg.click("#discover")
            await pg.locator(".browse-list tr:has-text('Feeder 3 meter') button:has-text('Open')").click()
            await pg.wait_for_selector(".browse-list tr:has-text('1.0.32.7.0.255')", timeout=20000)
            await pg.locator(".browse-list tbody tr:has-text('1.0.32.7.0.255') button:has-text('Add')").click()
            assert await pg.locator(".tags-edit tbody tr").count() == 2
            await save(2)

            # IEC 62056-21: two meters on one gateway, add a code by hand
            await start("IEC 62056-21", "Incomer meter")
            await test_ok("418")
            await pg.click("#next")
            await pg.click("#add-tag")
            await pg.fill("#p-code-0", "1.8.0")
            await pg.click("#add-tag")
            await pg.select_option("#p-dev-1", "aux")
            await pg.fill("#p-code-1", "C.1.0")
            await pg.select_option("#p-type-1", "string")
            await save(2)

            # M-Bus: search the bus by secondary address, add the water meter, pick its volume
            await start("M-Bus (wired)", "Plant room M-Bus")
            await test_ok("heat")
            await pg.click("#next")
            await pg.click("#add-tag")                                  # heat energy (the default quantity)
            await pg.click("#discover")
            await pg.locator(".browse-list tr:has-text('secondary address') button:has-text('Open')").click()
            await pg.wait_for_selector(".browse-list [data-add-device='m-33333333']", timeout=60000)
            await pg.click(".browse-list [data-add-device='m-33333333']")
            await pg.click("#add-tag")
            await pg.select_option("#p-dev-1", "m-33333333")
            await pg.select_option("#p-q-1", "volume")
            await save(2)

            # wireless M-Bus: demo (raw receiver, water key), test, listen, add a heard meter's record, save
            await start("Wireless M-Bus", "Building B radio meters")
            await test_ok("mode 5")
            await pg.click("#next")
            await pg.click("#discover")
            await pg.wait_for_selector(".browse-list tr:has-text('Building B water')", timeout=30000)
            await pg.locator(".browse-list tr:has-text('Building B water') button:has-text('Open')").click()
            await pg.wait_for_selector(".browse-list tbody tr:has-text('volume') button:has-text('Add')", timeout=20000)
            await pg.locator(".browse-list tbody tr:has-text('volume') button:has-text('Add')").first.click()
            await save(1)
            await browser.close()
            assert errors == [], errors
    asyncio.run(run())
