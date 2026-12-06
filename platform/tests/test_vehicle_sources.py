"""CAN (J1939, DBC, CANopen), NMEA 2000, AIS and Teltonika sources through the platform: test, browse, save and live
values through the edge agent with the simulated bus, vessel, AIS feed and trackers; plus the configuration screens
in a real browser (skipped without Playwright).

Run from the repository root:  python -m pytest platform/tests/test_vehicle_sources.py -q
"""
import asyncio
import os
import pathlib
import socket
import sys
import tempfile

ROOT = pathlib.Path(__file__).resolve().parents[2]
for p in ("platform", "edge", "connectors/sdk-python", "connectors/can", "connectors/nmea2000", "connectors/ais", "connectors/teltonika",
          "tools/simulators", "tools/demo"):
    sys.path.insert(0, str(ROOT / p))
os.environ["no_proxy"] = os.environ["NO_PROXY"] = ",".join(filter(None, [os.environ.get("NO_PROXY"), "127.0.0.1", "localhost"]))

import pytest  # noqa: E402
import uvicorn  # noqa: E402

from ais_connector import AisConnector  # noqa: E402
from can_connector import CanConnector  # noqa: E402
from daq_platform.api import create_app  # noqa: E402
from daq_platform.bus import InMemoryBus  # noqa: E402
from daq_platform.services import Platform  # noqa: E402
from daq_platform.store import Store  # noqa: E402
from edge_agent import LocalAgent  # noqa: E402
from marine_sim import AisFeed, NmeaNetwork  # noqa: E402
from nmea2000_connector import Nmea2000Connector  # noqa: E402
from teltonika_connector import TeltonikaConnector  # noqa: E402
from teltonika_sim import Tracker  # noqa: E402
from test_config_screens import TOKENS, VALIDATOR, free_port, http  # noqa: E402
from vehicle_bus import DBC_TEXT, VehicleBus  # noqa: E402

TYPES = {"can": CanConnector, "nmea2000": Nmea2000Connector, "ais": AisConnector, "teltonika": TeltonikaConnector}
TRUCK = "356307042441013"


class Stack:
    async def __aenter__(self):
        self.can = await VehicleBus(period_s=0.05).start()
        self.n2k = await NmeaNetwork(period_s=0.1).start()
        self.ais = await AisFeed(interval_s=0.4).start()
        self.tel_port = free_port()
        self.trackers = [Tracker(TRUCK, 0x8E, "ring-road", period_s=0.3).start("127.0.0.1", self.tel_port)]
        self.bus, self.store = InMemoryBus(), Store("sqlite://:memory:")
        self.platform = Platform(self.store, self.bus, VALIDATOR, available_types=set(TYPES), secrets_dir=pathlib.Path(tempfile.mkdtemp()))
        await self.platform.start()
        self.agent = LocalAgent(self.bus, TYPES, VALIDATOR, secrets_dir=self.platform.secrets_dir)
        await self.agent.start()
        self.demo = {"site": "hq-cairo", "devices": [
            {"type": "can", "name": "Genset 1 CAN bus", "description": f"canet 127.0.0.1:{self.can.ports['canet']}",
             "connection": {"adapter": "canet", "transport": "tcp", "host": "127.0.0.1", "port": self.can.ports["canet"],
                            "devices": [{"id": "engine", "name": "Genset 1 engine", "kind": "j1939", "source_address": 0},
                                        {"id": "io", "kind": "canopen", "node_id": 5}, {"id": "body", "name": "Body controller", "kind": "frames"}]},
             "dbc": DBC_TEXT, "tags": [{"name": "engine-speed", "address": {"device": "engine", "spn": 190}, "data_type": "float", "unit": "rpm"}]},
            {"type": "nmea2000", "name": "MV Opcare Pioneer NMEA 2000", "description": f"YDWG 127.0.0.1:{self.n2k.ports['ydraw']}",
             "connection": {"adapter": "ydraw", "transport": "tcp", "host": "127.0.0.1", "port": self.n2k.ports["ydraw"]},
             "tags": [{"name": "latitude", "address": {"pgn": 129025, "field": "latitude"}, "data_type": "float", "unit": "°"}]},
            {"type": "ais", "name": "Port Said AIS receiver", "description": f"AIS 127.0.0.1:{self.ais.port}",
             "connection": {"mode": "client", "host": "127.0.0.1", "port": self.ais.port, "test_listen_s": 3, "devices": [{"id": "receiver", "kind": "receiver"}]},
             "tags": [{"name": "vessels-in-range", "address": {"device": "receiver", "field": "vessels"}, "data_type": "int"}]},
            {"type": "teltonika", "name": "Cairo delivery fleet", "description": f"trackers connect to TCP {self.tel_port}",
             "connection": {"bind_address": "127.0.0.1", "bind_port": self.tel_port, "test_listen_s": 5,
                            "devices": [{"id": "truck-07", "name": "Truck 07", "imei": TRUCK}]},
             "tags": [{"name": "truck-07-speed", "address": {"device": "truck-07", "field": "speed"}, "data_type": "int", "unit": "km/h"}]}]}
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
        for sim in (self.can, self.n2k, self.ais, *self.trackers):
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


def base(type_, sid, connection, points, scan=500):
    return {"site": "hq-cairo", "source_id": sid, "name": sid, "type": type_, "enabled": True, "connection": connection,
            "acquisition": {"batch_max_ms": 200, "integrity_s": 0, "default_scan_ms": scan, "request_timeout_ms": 3000},
            "points": [{"tag_id": f"hq-cairo.{sid}.{n}", "address": a, "data_type": dt} for n, a, dt in points]}


def test_vehicle_and_marine_sources_through_the_platform():
    async def run():
        async with Stack() as s:
            _, cat = await s.call("GET", f"{s.base}/api/catalog", "t-view")
            assert cat["available"] == ["ais", "can", "nmea2000", "teltonika"]
            vm = {p["name"]: p for p in next(t for t in cat["types"] if t["id"] == "vehicle")["protocols"]}
            assert vm["SAE J1939 (engines, gensets, trucks)"]["status"] == "available" and vm["Teltonika trackers"]["status"] == "available"

            # CAN: J1939 + CANopen + DBC signals imported through browse
            cn = base("can", "genset-1", {"adapter": "canet", "transport": "tcp", "host": "127.0.0.1", "port": s.can.ports["canet"],
                                          "request_pgns": [{"pgn": 65253, "device": "engine", "interval_s": 5}],
                                          "devices": [{"id": "engine", "kind": "j1939", "source_address": 0}, {"id": "io", "kind": "canopen", "node_id": 5},
                                                      {"id": "body", "kind": "frames"}]},
                      [("rpm", {"device": "engine", "spn": 190}, "float"), ("hours", {"device": "engine", "spn": 247}, "float"),
                       ("faults", {"device": "engine", "dm1": "active_count"}, "int"), ("io-name", {"device": "io", "index": 0x1008, "data_kind": "string"}, "string")])
            st, res = await s.call("POST", f"{s.base}/api/sources-test", "t-eng", cn)
            assert st == 200 and all(d["ok"] for d in res["result"]["devices"]), res
            st, res = await s.call("POST", f"{s.base}/api/sources-browse", "t-eng", {"config": cn, "path": "dbc", "dbc": DBC_TEXT})
            sig = {i["name"]: i for i in res["result"]["items"]}
            cn["points"].append({"tag_id": "hq-cairo.genset-1.vehicle-speed", "address": sig["BodyStatus.VehicleSpeed"]["address"], "data_type": "float"})
            assert (await s.call("POST", f"{s.base}/api/sources", "t-eng", cn))[0] == 201
            good = await s.good_values("genset-1", 5)
            assert 1480 < good["hq-cairo.genset-1.rpm"] < 1520 and good["hq-cairo.genset-1.faults"] == 2 and good["hq-cairo.genset-1.io-name"] == "Opcare IO-8 simulated node"

            # NMEA 2000 through the YDWG
            nk = base("nmea2000", "pioneer-n2k", {"adapter": "ydraw", "transport": "tcp", "host": "127.0.0.1", "port": s.n2k.ports["ydraw"]},
                      [("lat", {"pgn": 129025, "field": "latitude"}, "float"), ("stbd-rpm", {"pgn": 127488, "field": "speed", "instance": 1}, "float"),
                       ("fuel-1", {"pgn": 127505, "field": "level", "instance": 1, "match": {"fluid_type": "fuel"}}, "float")])
            st, res = await s.call("POST", f"{s.base}/api/sources-browse", "t-eng", {"config": nk, "path": "pgns", "listen_s": 2})
            assert any(i["path"] == "pgn:127505:1" for i in res["result"]["items"]), res
            assert (await s.call("POST", f"{s.base}/api/sources", "t-eng", nk))[0] == 201
            good = await s.good_values("pioneer-n2k", 3)
            assert 31.2 < good["hq-cairo.pioneer-n2k.lat"] < 31.3

            # AIS: listen, add a heard vessel, follow it
            ai = base("ais", "port-said-ais", {"mode": "client", "host": "127.0.0.1", "port": s.ais.port, "devices": [{"id": "receiver", "kind": "receiver"}]},
                      [("vessels", {"device": "receiver", "field": "vessels"}, "int")])
            st, res = await s.call("POST", f"{s.base}/api/sources-browse", "t-eng", {"config": ai, "path": "", "listen_s": 3})
            nile = next(i for i in res["result"]["items"] if i.get("device_entry", {}).get("mmsi") == 636091234)
            ai["connection"]["devices"].append(nile["device_entry"])
            ai["points"].append({"tag_id": "hq-cairo.port-said-ais.nile-star-destination", "address": {"device": nile["device_entry"]["id"], "field": "destination"}, "data_type": "string"})
            assert (await s.call("POST", f"{s.base}/api/sources", "t-eng", ai))[0] == 201
            good = await s.good_values("port-said-ais", 2)
            assert good["hq-cairo.port-said-ais.nile-star-destination"] == "EGPSE"

            # Teltonika: the tracker connects once the source listens
            tl = base("teltonika", "fleet", {"bind_address": "127.0.0.1", "bind_port": s.tel_port, "devices": [{"id": "truck-07", "imei": TRUCK}]},
                      [("truck-lat", {"device": "truck-07", "field": "latitude"}, "float"), ("truck-volts", {"device": "truck-07", "io": 66}, "float")])
            assert (await s.call("POST", f"{s.base}/api/sources", "t-eng", tl))[0] == 201
            good = await s.good_values("fleet", 2, timeout=30)
            assert 27 < good["hq-cairo.fleet.truck-volts"] < 29

            # read-only everywhere
            assert s.can.bus.refused == [] and s.n2k.refused == [] and s.ais.received == b""
            assert all(len(x) in (1, 4) for x in s.trackers[0].replies) and s.trackers[0].replies[0] == b"\x01"
    asyncio.run(run())


def test_screens_create_vehicle_and_marine_sources_in_a_browser():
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
                await pg.click(".type:has-text('Vehicles, Marine & Fleet')")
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

            # CAN: demo, test, the demo's DBC file, add a signal; a J1939 parameter by hand
            await start("SAE J1939", "Genset 1 CAN bus")
            await test_ok("EEC1")
            await pg.click("#next")
            await pg.click("#demo-dbc")
            await pg.wait_for_selector(".browse-list tbody tr:has-text('BodyStatus.VehicleSpeed') button:has-text('Add')", timeout=20000)
            await pg.locator(".browse-list tbody tr:has-text('BodyStatus.VehicleSpeed') button:has-text('Add')").click()
            await pg.click("#add-tag")
            await pg.select_option("#p-dev-2", "engine")
            await pg.select_option("#p-what-2", "spn:110")
            await save(3)

            # NMEA 2000: demo, browse an engine's fields, add one
            await start("NMEA 2000", "MV Opcare Pioneer")
            await test_ok("device(s)")
            await pg.click("#next")
            await pg.click("#discover")
            await pg.locator(".browse-list tr:has-text('Data on the network') button:has-text('Open')").click()
            await pg.locator(".browse-list tr:has-text('127489 · Engine parameters, dynamic · instance 1') button:has-text('Open')").click()
            await pg.wait_for_selector(".browse-list tbody tr:has-text('Oil pressure') button:has-text('Add')", timeout=20000)
            await pg.locator(".browse-list tbody tr:has-text('Oil pressure') button:has-text('Add')").click()
            await save(2)

            # AIS: listen, add a heard vessel as a device, pick its destination
            await start("AIS", "Port Said AIS receiver")
            await test_ok("vessel(s)")
            await pg.click("#next")
            await pg.click("#discover")
            await pg.wait_for_selector(".browse-list [data-add-device='mmsi-622123456']", timeout=20000)
            await pg.click(".browse-list [data-add-device='mmsi-622123456']")
            await pg.click("#add-tag")
            await pg.select_option("#p-dev-1", "mmsi-622123456")
            await pg.select_option("#p-field-1", "destination")
            await save(2)

            # Teltonika: the tracker connects while the test listens
            await start("Teltonika", "Cairo delivery fleet")
            await test_ok("satellites")
            await pg.click("#next")
            await pg.click("#add-tag")
            await pg.select_option("#p-tel-1", "io:66")
            await save(2)
            await browser.close()
            assert errors == [], errors
    asyncio.run(run())
