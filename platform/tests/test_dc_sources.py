"""Data-centre and telecom sources through the platform: server BMCs over Redfish (HTTPS, sessions) and IPMI (RMCP+), a
Prometheus exporter (node, UPS, cooling, PDU) and an edge router over NETCONF (SSH) — test, browse, save, live values
and events through the edge agent; plus the configuration screens in a real browser (skipped without Playwright).

Run from the repository root:  python -m pytest platform/tests/test_dc_sources.py -q
"""
import asyncio
import os
import pathlib
import sys
import tempfile

ROOT = pathlib.Path(__file__).resolve().parents[2]
for p in ("platform", "edge", "connectors/sdk-python", "connectors/redfish", "connectors/ipmi", "connectors/prometheus", "connectors/netconf",
          "tools/simulators", "tools/demo"):
    sys.path.insert(0, str(ROOT / p))
os.environ["no_proxy"] = os.environ["NO_PROXY"] = ",".join(filter(None, [os.environ.get("NO_PROXY"), "127.0.0.1", "localhost"]))

import pytest  # noqa: E402
import uvicorn  # noqa: E402

import metrics_exporter  # noqa: E402
from daq_platform.api import create_app  # noqa: E402
from daq_platform.bus import InMemoryBus  # noqa: E402
from daq_platform.services import Platform  # noqa: E402
from daq_platform.store import Store  # noqa: E402
from edge_agent import LocalAgent  # noqa: E402
from ipmi_bmc import IpmiBmc  # noqa: E402
from ipmi_connector import IpmiConnector  # noqa: E402
from netconf_connector import NetconfConnector  # noqa: E402
from netconf_device import NetconfDevice  # noqa: E402
from prometheus_connector import PrometheusConnector  # noqa: E402
from redfish_bmc import RedfishBmc  # noqa: E402
from redfish_connector import RedfishConnector  # noqa: E402
from test_config_screens import TOKENS, VALIDATOR, free_port, http  # noqa: E402

TYPES = {"redfish": RedfishConnector, "ipmi": IpmiConnector, "prometheus": PrometheusConnector, "netconf": NetconfConnector}


class Stack:
    async def __aenter__(self):
        self.bmc = await RedfishBmc(style="legacy", fan_fails_after=6).start(tls=True)
        self.ipmi = await IpmiBmc().start()
        self.exp = await metrics_exporter.exporter().start()
        self.rtr = await NetconfDevice(flap_every=6).start()
        self.bus, self.store = InMemoryBus(), Store("sqlite://:memory:")
        self.platform = Platform(self.store, self.bus, VALIDATOR, available_types=set(TYPES), secrets_dir=pathlib.Path(tempfile.mkdtemp()))
        await self.platform.start()
        self.agent = LocalAgent(self.bus, TYPES, VALIDATOR, secrets_dir=self.platform.secrets_dir)
        await self.agent.start()
        self.demo = {"site": "dc1", "devices": [
            {"type": "redfish", "name": "Row C servers (Redfish BMCs)", "description": self.bmc.url,
             "connection": {"devices": [{"id": "srv-c07", "url": self.bmc.url}], "username": "root", "tls": {"insecure_skip_verify": True}},
             "secrets": {"password": "calvin"}, "acquisition": {"default_scan_ms": 1000},
             "tags": [{"name": "c07-cpu1-temp", "address": {"device": "srv-c07", "sensor": "CPU1 Temp"}, "data_type": "float", "unit": "°C"}]},
            {"type": "ipmi", "name": "Storage head 1 (IPMI)", "description": f"udp/{self.ipmi.port}",
             "connection": {"devices": [{"id": "stor-01", "host": "127.0.0.1", "port": self.ipmi.port}], "username": "admin"},
             "secrets": {"password": "Ipmi@2026"}, "acquisition": {"default_scan_ms": 1000},
             "tags": [{"name": "stor-01-cpu1", "address": {"device": "stor-01", "sensor": "CPU1 Temp"}, "data_type": "float", "unit": "°C"}]},
            {"type": "prometheus", "name": "Row B exporter (Prometheus)", "description": self.exp.url,
             "connection": {"targets": [{"id": "row-b", "url": f"{self.exp.url}/metrics"}]}, "acquisition": {"default_scan_ms": 1000},
             "tags": [{"name": "ups-a-charge", "address": {"metric": "ups_battery_charge_percent", "labels": {"ups": "ups-a"}}, "data_type": "float", "unit": "%"}]},
            {"type": "netconf", "name": "Edge router 07 (NETCONF)", "description": f"ssh {self.rtr.port}",
             "connection": {"devices": [{"id": "edge-rtr-07", "host": "127.0.0.1", "port": self.rtr.port}], "username": "netconf"},
             "secrets": {"password": "Netconf@2026"}, "acquisition": {"default_scan_ms": 1000},
             "tags": [{"name": "optic-ge0-rx", "address": {"device": "edge-rtr-07", "path": "/opcare-optics:optics/transceiver[port='ge-0/0/0']/rx-power-dbm"}, "data_type": "float"}]}]}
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
        for x in (self.bmc, self.ipmi, self.exp, self.rtr):
            x.stop()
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
    return {"site": "dc1", "source_id": sid, "name": sid, "type": type_, "enabled": True, "connection": connection,
            "acquisition": {"batch_max_ms": 200, "integrity_s": 0, "default_scan_ms": scan, "request_timeout_ms": 3000, **acq},
            "points": [{"tag_id": f"dc1.{sid}.{n}", "address": a, "data_type": dt} for n, a, dt in points]}


def test_dc_sources_through_the_platform():
    async def run():
        async with Stack() as s:
            _, cat = await s.call("GET", f"{s.base}/api/catalog", "t-view")
            dc = next(t for t in cat["types"] if t["id"] == "dc")
            assert {p["connector"] for p in dc["protocols"]} >= {"redfish", "ipmi", "prometheus", "netconf"}
            assert all(p["status"] == "available" for p in dc["protocols"] if p["connector"] in TYPES), dc["protocols"]

            await s.secret("bmc-pw", "calvin")
            rf = base("redfish", "row-c", {"devices": [{"id": "srv-c07", "url": s.bmc.url}], "username": "root", "password_ref": "bmc-pw",
                                           "tls": {"insecure_skip_verify": True}, "log_scan_ms": 5000},
                      [("cpu1", {"device": "srv-c07", "sensor": "CPU1 Temp"}, "float"), ("fan3-health", {"device": "srv-c07", "sensor": "Fan 3", "field": "health"}, "string"),
                       ("watts", {"device": "srv-c07", "summary": "power_watts"}, "float")], scan=1000)
            st, res = await s.call("POST", f"{s.base}/api/sources-test", "t-eng", rf)
            assert st == 200 and res["result"]["devices"][0]["ok"], res
            assert (await s.call("POST", f"{s.base}/api/sources", "t-eng", rf))[0] == 201
            good = await s.good_values("row-c", 3)
            assert 40 < good["dc1.row-c.cpu1"] < 60 and good["dc1.row-c.watts"] > 300

            await s.secret("ipmi-pw", "Ipmi@2026")
            ip = base("ipmi", "storage", {"devices": [{"id": "stor-01", "host": "127.0.0.1", "port": s.ipmi.port}], "username": "admin", "password_ref": "ipmi-pw"},
                      [("cpu1", {"device": "stor-01", "sensor": "CPU1 Temp"}, "float"), ("power", {"device": "stor-01", "summary": "power_watts"}, "float"),
                       ("on", {"device": "stor-01", "chassis": "power_on"}, "bool")], scan=1000)
            st, res = await s.call("POST", f"{s.base}/api/sources-test", "t-eng", ip)
            assert st == 200 and res["result"]["devices"][0]["ok"], res
            assert (await s.call("POST", f"{s.base}/api/sources", "t-eng", ip))[0] == 201
            good = await s.good_values("storage", 3)
            assert good["dc1.storage.on"] is True and 180 < good["dc1.storage.power"] < 240

            pr = base("prometheus", "row-b", {"targets": [{"id": "row-b", "url": f"{s.exp.url}/metrics"}]},
                      [("ups", {"metric": "ups_battery_charge_percent", "labels": {"ups": "ups-a"}}, "float"),
                       ("pdu", {"metric": "pdu_outlet_power_watts", "aggregate": "sum"}, "float")], scan=1000)
            assert (await s.call("POST", f"{s.base}/api/sources", "t-eng", pr))[0] == 201
            good = await s.good_values("row-b", 2)
            assert good["dc1.row-b.ups"] == 100 and good["dc1.row-b.pdu"] > 1000

            await s.secret("nc-pw", "Netconf@2026")
            nc = base("netconf", "edge", {"devices": [{"id": "edge-rtr-07", "host": "127.0.0.1", "port": s.rtr.port}], "username": "netconf", "password_ref": "nc-pw",
                                          "notifications": True},
                      [("rx", {"device": "edge-rtr-07", "path": "/opcare-optics:optics/transceiver[port='ge-0/0/0']/rx-power-dbm"}, "float"),
                       ("host", {"device": "edge-rtr-07", "path": "/ietf-system:system/hostname", "datastore": "running"}, "string")], scan=1000)
            st, res = await s.call("POST", f"{s.base}/api/sources-browse", "t-eng", {"config": nc, "path": "edge-rtr-07"})
            assert res.get("ok"), res
            assert {i["name"] for i in res["result"]["items"]} == {"ietf-interfaces", "ietf-system", "opcare-optics"}, res
            assert (await s.call("POST", f"{s.base}/api/sources", "t-eng", nc))[0] == 201
            good = await s.good_values("edge", 2)
            assert good["dc1.edge.host"] == "edge-rtr-07"
            for _ in range(100):
                _, events = await s.call("GET", f"{s.base}/api/events?limit=500", "t-view")
                types = {e.get("type") for e in events}
                if {"redfish.log", "netconf.notification"} <= types:
                    break
                await asyncio.sleep(0.2)
            assert {"redfish.log", "redfish.health", "netconf.notification"} <= types, types
            assert s.bmc.writes == [] and s.ipmi.writes == [] and s.rtr.writes == [] and s.exp.writes == []
    asyncio.run(run())


def test_screens_create_dc_sources_in_a_browser():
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
                await pg.click(".type:has-text('Data Centres & Telecom')")
                await pg.click(f".proto:has-text('{proto}')")
                await pg.click("#next")
                try:
                    await pg.locator(f".demo-dev:has-text('{demo}') button").click(timeout=8000)
                except Exception:
                    raise AssertionError(await pg.locator("#view-editor").inner_text()) from None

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

            await start("Redfish", "Row C servers")
            await test_ok("Redfish 1.17.0")
            await pg.click("#next")
            await pg.click("#discover")
            await browse_open("srv-c07")
            await browse_open("Chassis System.Embedded.1")
            await browse_add("System Board Inlet Temp")
            await save(2)

            await start("IPMI", "Storage head 1")
            await test_ok("cipher suite 17")
            await pg.click("#next")
            await pg.click("#discover")
            await browse_open("stor-01")
            await browse_add("DCMI power reading")
            await save(2)

            await start("Prometheus", "Row B exporter")
            await test_ok("OpenMetrics")
            await pg.click("#next")
            await pg.click("#discover")
            await browse_open("row-b")
            await browse_open("crah_supply_air_temperature_celsius")
            await browse_add('unit="crah-2"')
            await save(2)

            await start("NETCONF", "Edge router 07")
            await test_ok("NETCONF 1.1")
            await pg.click("#next")
            await pg.click("#discover")
            await browse_open("edge-rtr-07")
            await browse_open("ietf-system")
            await browse_open("system")
            await browse_add("hostname")
            await save(2)
            await browser.close()
            assert errors == [], errors
    asyncio.run(run())
