"""Transport & infrastructure sources through the platform: NTCIP field devices over SNMP (signal controller, message
sign, road weather station, detector), a DATEX II traffic centre, a bus operator's GTFS Realtime and SIRI feeds, and an
ADS-B receiver and ASTERIX datagrams — test, browse, save and live values through the edge agent; plus the
configuration screens in a real browser (skipped without Playwright).

Run from the repository root:  python -m pytest platform/tests/test_transport_sources.py -q
"""
import asyncio
import os
import pathlib
import sys
import tempfile

ROOT = pathlib.Path(__file__).resolve().parents[2]
for p in ("platform", "edge", "connectors/sdk-python", "connectors/snmp", "connectors/datex2", "connectors/transit", "connectors/surveillance",
          "tools/simulators", "tools/demo"):
    sys.path.insert(0, str(ROOT / p))
os.environ["no_proxy"] = os.environ["NO_PROXY"] = ",".join(filter(None, [os.environ.get("NO_PROXY"), "127.0.0.1", "localhost"]))

import pytest  # noqa: E402
import uvicorn  # noqa: E402

import aircraft_sim  # noqa: E402
import ntcip_devices  # noqa: E402
import traffic_centre  # noqa: E402
import transit_operator  # noqa: E402
from daq_platform.api import create_app  # noqa: E402
from daq_platform.bus import InMemoryBus  # noqa: E402
from daq_platform.services import Platform  # noqa: E402
from daq_platform.store import Store  # noqa: E402
from datex2_connector import Datex2Connector  # noqa: E402
from edge_agent import LocalAgent  # noqa: E402
from snmp_connector import SnmpConnector  # noqa: E402
from snmp_sim import SnmpAgent  # noqa: E402
from surveillance_connector import SurveillanceConnector  # noqa: E402
from test_config_screens import TOKENS, VALIDATOR, free_port, http  # noqa: E402
from transit_connector import TransitConnector  # noqa: E402

TYPES = {"snmp": SnmpConnector, "datex2": Datex2Connector, "transit": TransitConnector, "surveillance": SurveillanceConnector}
KEY = "bus-2026"
ASC = ntcip_devices.ASC


class Stack:
    async def __aenter__(self):
        self.ntcip = {}
        for did, make in (("int-12", ntcip_devices.signal_controller), ("vms-7", ntcip_devices.message_sign),
                          ("rwis-3", ntcip_devices.weather_station), ("det-21", ntcip_devices.detector)):
            ag = SnmpAgent("public")
            make(ag)
            await ag.start("127.0.0.1", 0)
            self.ntcip[did] = ag
        self.tmc = await traffic_centre.feeds().start()
        self.buses = await transit_operator.feeds(api_key=("x-api-key", KEY)).start()
        self.asterix_port = free_port()
        self.sky = await aircraft_sim.Sky().start(beast=0, avr=None, sbs=None, asterix=("127.0.0.1", self.asterix_port), period_s=0.5)
        self.bus, self.store = InMemoryBus(), Store("sqlite://:memory:")
        self.platform = Platform(self.store, self.bus, VALIDATOR, available_types=set(TYPES), secrets_dir=pathlib.Path(tempfile.mkdtemp()))
        await self.platform.start()
        self.agent = LocalAgent(self.bus, TYPES, VALIDATOR, secrets_dir=self.platform.secrets_dir)
        await self.agent.start()
        self.demo = {"site": "city", "devices": [
            {"type": "snmp", "name": "Main St corridor (NTCIP devices)", "community": "public", "description": "NTCIP devices",
             "devices": [{"id": did, "host": "127.0.0.1", "port": ag.port, "name": did} for did, ag in self.ntcip.items()]},
            {"type": "datex2", "name": "Ring road traffic centre (DATEX II)", "description": self.tmc.url,
             "connection": {"feeds": [{"id": "measured", "url": f"{self.tmc.url}/v2/measured.xml.gz"}, {"id": "sites", "url": f"{self.tmc.url}/v2/sites.xml"},
                                      {"id": "events", "url": f"{self.tmc.url}/v3/situations.xml"}]}, "acquisition": {"default_scan_ms": 1000},
             "tags": [{"name": "ring-north-flow", "address": {"site": "RR-N-0101", "quantity": "flow"}, "data_type": "float", "unit": "veh/h"}]},
            {"type": "transit", "name": "City buses (GTFS Realtime + SIRI)", "description": self.buses.url,
             "connection": {"feeds": [{"id": "gtfs", "url": f"{self.buses.url}/gtfs-rt/all.pb", "format": "gtfs-rt"}], "auth": "header", "header_name": "x-api-key"},
             "secrets": {"api-key": KEY}, "acquisition": {"default_scan_ms": 1000},
             "tags": [{"name": "route-22-buses", "address": {"route": "R22", "field": "vehicles"}, "data_type": "int"}]},
            {"type": "surveillance", "name": "Cairo airport ADS-B receiver", "description": "Beast",
             "connection": {"input": "beast", "host": "127.0.0.1", "port": self.sky.ports["beast"], "receiver": {"lat": aircraft_sim.AIRPORT[0], "lon": aircraft_sim.AIRPORT[1]},
                            "test_listen_s": 2},
             "tags": [{"name": "aircraft-in-view", "address": {"summary": "aircraft"}, "data_type": "int"}]}]}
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
        self.sky.stop()
        for x in (self.tmc, self.buses):
            x.stop()
        for ag in self.ntcip.values():
            r = ag.stop()
            if asyncio.iscoroutine(r):
                await r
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
    return {"site": "city", "source_id": sid, "name": sid, "type": type_, "enabled": True, "connection": connection,
            "acquisition": {"batch_max_ms": 200, "integrity_s": 0, "default_scan_ms": scan, "request_timeout_ms": 3000, **acq},
            "points": [{"tag_id": f"city.{sid}.{n}", "address": a, "data_type": dt} for n, a, dt in points]}


def test_transport_sources_through_the_platform():
    async def run():
        async with Stack() as s:
            _, cat = await s.call("GET", f"{s.base}/api/catalog", "t-view")
            tr = next(t for t in cat["types"] if t["id"] == "transport")
            assert all(p["status"] == "available" for p in tr["protocols"]), tr["protocols"]
            assert {p["connector"] for p in tr["protocols"]} == {"snmp", "datex2", "transit", "surveillance"}

            # NTCIP: named objects by profile, a phase bit, a MULTI message and a missing detector reading
            await s.secret("community", "public")
            nt = base("snmp", "corridor", {"version": "2c", "community_ref": "community",
                                           "devices": [{"id": did, "host": "127.0.0.1", "port": ag.port} for did, ag in s.ntcip.items()]},
                      [("greens", {"device": "int-12", "oid": f"{ASC}.1.4.1.4.1"}, "int"),
                       ("phase-2-green", {"device": "int-12", "oid": f"{ASC}.1.4.1.4.1", "bit": 1}, "bool"),
                       ("det-1-volume", {"device": "int-12", "oid": f"{ASC}.2.5.4.1.1.1"}, "int"),
                       ("det-4-occupancy", {"device": "int-12", "oid": f"{ASC}.2.5.4.1.2.4"}, "float"),
                       ("sign", {"device": "vms-7", "oid": f"{ntcip_devices.DMS}.5.8.1.3.3.7", "transform": "multi"}, "string")], scan=1000)
            st, res = await s.call("POST", f"{s.base}/api/sources-test", "t-eng", nt)
            assert st == 200 and all(d["ok"] for d in res["result"]["devices"]), res
            st, res = await s.call("POST", f"{s.base}/api/sources-browse", "t-eng", {"config": nt, "path": "int-12/ntcip:ntcip1202"})
            names = {i["name"] for i in res["result"]["items"]}
            assert any(n.startswith("phaseMinimumGreen.1") for n in names) and "phase 2 green" in names, sorted(names)[:40]
            assert (await s.call("POST", f"{s.base}/api/sources", "t-eng", nt))[0] == 201
            good = await s.good_values("corridor", 4)
            assert isinstance(good["city.corridor.phase-2-green"], bool) and "ACCIDENT AHEAD" in good["city.corridor.sign"]
            _, tags = await s.call("GET", f"{s.base}/api/tags?source=corridor", "t-view")
            occ = next(t for t in tags if t["tag_id"] == "city.corridor.det-4-occupancy")
            assert occ["q"] != 192, occ                                                 # 211 = detector fault: not a reading

            # DATEX II: per-site flow (sum of lanes), a lane in error, situations from the v3 feed
            dx = base("datex2", "ring", {"feeds": [{"id": "measured", "url": f"{s.tmc.url}/v2/measured.xml.gz"}, {"id": "events", "url": f"{s.tmc.url}/v3/situations.xml"}]},
                      [("flow", {"site": "RR-N-0101", "quantity": "flow"}, "float"), ("speed", {"site": "RR-N-0101", "quantity": "speed"}, "float"),
                       ("incidents", {"feed": "events", "situation": "active"}, "int")], scan=1000)
            st, res = await s.call("POST", f"{s.base}/api/sources-test", "t-eng", dx)
            assert st == 200 and all(d["ok"] for d in res["result"]["devices"]), res
            assert (await s.call("POST", f"{s.base}/api/sources", "t-eng", dx))[0] == 201
            good = await s.good_values("ring", 3)
            assert good["city.ring.flow"] > 0 and 18 <= good["city.ring.speed"] <= 120 and good["city.ring.incidents"] >= 2
            assert {m for m, _, _ in s.tmc.requests} == {"GET"} and not s.tmc.writes

            # GTFS Realtime with an API key header, and a SIRI StopMonitoring request
            await s.secret("bus-key", KEY)
            tr = base("transit", "buses", {"feeds": [{"id": "gtfs", "url": f"{s.buses.url}/gtfs-rt/all.pb", "format": "gtfs-rt"},
                                                     {"id": "tahrir", "url": f"{s.buses.url}/siri/service", "format": "siri",
                                                      "siri_request": {"type": "sm", "requestor": "opcare", "stop": "S105"}}],
                                           "auth": "header", "header_name": "x-api-key", "header_value_ref": "bus-key"},
                      [("r22-buses", {"route": "R22", "field": "vehicles"}, "int"), ("bus-101-delay", {"vehicle": "BUS-101", "field": "delay"}, "int"),
                       ("tahrir-next", {"feed": "tahrir", "stop": "S105", "field": "next_arrival"}, "int")], scan=1000)
            st, res = await s.call("POST", f"{s.base}/api/sources-test", "t-eng", tr)
            assert st == 200 and all(d["ok"] for d in res["result"]["devices"]), res
            assert (await s.call("POST", f"{s.base}/api/sources", "t-eng", tr))[0] == 201
            good = await s.good_values("buses", 2)
            assert good["city.buses.r22-buses"] == 2
            assert {m for m, _, _ in s.buses.requests} <= {"GET", "POST"} and not s.buses.writes

            # ADS-B (Beast) and ASTERIX: passive, values for a flight by address and by callsign
            ad = base("surveillance", "adsb", {"input": "beast", "host": "127.0.0.1", "port": s.sky.ports["beast"],
                                               "receiver": {"lat": aircraft_sim.AIRPORT[0], "lon": aircraft_sim.AIRPORT[1]}, "test_listen_s": 2},
                      [("in-view", {"summary": "aircraft"}, "int"), ("msr777-alt", {"aircraft": "010203", "field": "altitude"}, "float")], scan=1000)
            st, res = await s.call("POST", f"{s.base}/api/sources-test", "t-eng", ad)
            assert st == 200 and res["result"]["devices"][0]["ok"], res
            assert (await s.call("POST", f"{s.base}/api/sources", "t-eng", ad))[0] == 201
            good = await s.good_values("adsb", 2)
            assert good["city.adsb.in-view"] >= 4 and good["city.adsb.msr777-alt"] >= 1500
            ax = base("surveillance", "acc", {"input": "asterix", "bind_host": "127.0.0.1", "port": s.asterix_port, "test_listen_s": 2},
                      [("uae923-alt", {"callsign": "UAE923", "field": "altitude"}, "float")], scan=1000)
            assert (await s.call("POST", f"{s.base}/api/sources", "t-eng", ax))[0] == 201
            assert (await s.good_values("acc", 1))["city.acc.uae923-alt"] > 30000
            _, events = await s.call("GET", f"{s.base}/api/events?limit=500", "t-view")
            assert any(e.get("type") == "surveillance.emergency" for e in events), [e.get("type") for e in events][:30]
    asyncio.run(run())


def test_screens_create_transport_sources_in_a_browser():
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
                await pg.click(".type:has-text('Transport & Infrastructure')")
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

            # NTCIP signal controller: named objects, a phase green bit
            await start("Traffic signal controller", "Main St corridor")
            await test_ok()
            await pg.click("#next")
            await pg.click("#ntcip-browse")
            await browse_add("phase 2 green")
            await save(1)

            # DATEX II: browse a site's lanes from the measured data
            await start("DATEX II", "Ring road traffic centre")
            await test_ok("MeasuredDataPublication")
            await pg.click("#next")
            await pg.click("#discover")
            await browse_open("measured")
            await browse_open("RR-N-0145")
            await browse_add("speed · all")
            await save(2)

            # GTFS Realtime: the API key comes with the demo settings and is stored as a secret on save
            await start("GTFS Realtime", "City buses")
            await test_ok("GTFS Realtime")
            await pg.click("#next")
            await pg.click("#discover")
            await browse_open("gtfs")
            await browse_open("Routes")
            await browse_open("R22")
            await browse_add("mean delay")
            await save(1)

            # ADS-B: aircraft in view
            await start("ADS-B", "Cairo airport ADS-B receiver")
            await test_ok("aircraft")
            await pg.click("#next")
            await pg.click("#discover")
            await browse_open("MSR777")
            await browse_add("ground speed")
            await save(2)
            await browser.close()
            assert errors == [], errors
    asyncio.run(run())
