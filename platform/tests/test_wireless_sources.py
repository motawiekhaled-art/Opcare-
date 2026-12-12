"""Wireless IoT sources through the platform: LoRaWAN (ChirpStack feed and a packet forwarder), Zigbee (Zigbee2MQTT and
deCONZ), Bluetooth LE (Ruuvi Gateway and Theengs feeds, an encrypted BTHome sensor) and Matter / Thread (a Matter
Server and a border router) — test, browse, save, live values through the edge agent; plus the configuration screens
in a real browser (skipped without Playwright).

Run from the repository root:  python -m pytest platform/tests/test_wireless_sources.py -q
"""
import asyncio
import os
import pathlib
import socket
import sys
import tempfile

ROOT = pathlib.Path(__file__).resolve().parents[2]
for p in ("platform", "edge", "connectors/sdk-python", "connectors/lorawan", "connectors/zigbee", "connectors/ble", "connectors/matter",
          "tools/simulators", "tools/demo"):
    sys.path.insert(0, str(ROOT / p))
os.environ["no_proxy"] = os.environ["NO_PROXY"] = ",".join(filter(None, [os.environ.get("NO_PROXY"), "127.0.0.1", "localhost"]))

import pytest  # noqa: E402
import uvicorn  # noqa: E402

import ble_network  # noqa: E402
import lorawan_network  # noqa: E402
import matter_fabric  # noqa: E402
import zigbee_network  # noqa: E402
from ble_connector import BleConnector  # noqa: E402
from daq_platform.api import create_app  # noqa: E402
from daq_platform.bus import InMemoryBus  # noqa: E402
from daq_platform.services import Platform  # noqa: E402
from daq_platform.store import Store  # noqa: E402
from edge_agent import LocalAgent  # noqa: E402
from lorawan_connector import LoRaWanConnector  # noqa: E402
from matter_connector import MatterConnector  # noqa: E402
from mqtt_broker import MqttBroker  # noqa: E402
from test_config_screens import TOKENS, VALIDATOR, free_port, http  # noqa: E402
from zigbee_connector import ZigbeeConnector  # noqa: E402

TYPES = {"lorawan": LoRaWanConnector, "zigbee": ZigbeeConnector, "ble": BleConnector, "matter": MatterConnector}
NWK, APP = "2b7e151628aed2a6abf7158809cf4f3c", "000102030405060708090a0b0c0d0e0f"
BINDKEY = "231d39c1d7cc1ab1aee224cd096db932"


def free_udp() -> int:
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    s.bind(("127.0.0.1", 0))
    port = s.getsockname()[1]
    s.close()
    return port


class Stack:
    async def __aenter__(self):
        self.broker = MqttBroker()
        self.mport = await self.broker.start()
        self.burl = f"mqtt://127.0.0.1:{self.mport}"
        self.cs = lorawan_network.ChirpStackFeed(self.broker)
        self.lora = [lorawan_network.LoraDevice("cold-room-1", "70b3d57ed0050a01", "26011f01", NWK, APP, base_temp=4.0),
                     lorawan_network.LoraDevice("tank-2", "70b3d57ed0050a02", "26011f02", NWK, APP, base_temp=28.0, sf=11)]
        self.z2m = zigbee_network.Z2mBridge(self.broker)
        self.z2m.announce()
        self.deconz = await zigbee_network.DeconzGateway().start()
        self.ble = ble_network.fleet()
        self.ruuvi_gw, self.theengs = ble_network.RuuviGateway(self.broker), ble_network.TheengsGateway(self.broker)
        self.ms = await matter_fabric.MatterServer().start()
        self.otbr = await matter_fabric.Otbr().start()
        self.udp_port = free_udp()
        self.fwd = None
        self.feeder = asyncio.create_task(self._feed())
        self.bus, self.store = InMemoryBus(), Store("sqlite://:memory:")
        self.platform = Platform(self.store, self.bus, VALIDATOR, available_types=set(TYPES), secrets_dir=pathlib.Path(tempfile.mkdtemp()))
        await self.platform.start()
        self.agent = LocalAgent(self.bus, TYPES, VALIDATOR, secrets_dir=self.platform.secrets_dir)
        await self.agent.start()
        cs_app = self.cs.app_id
        self.demo = {"site": "farm", "devices": [
            {"type": "lorawan", "name": "Cold chain sensors (ChirpStack)", "description": f"ChirpStack on {self.burl}",
             "connection": {"source": "chirpstack", "broker_url": self.burl, "chirpstack": {"application_ids": [cs_app]},
                            "devices": [{"id": "cold-room-1", "dev_eui": "70b3d57ed0050a01"}, {"id": "tank-2", "dev_eui": "70b3d57ed0050a02", "decoder": "cayenne"}]},
             "acquisition": {"default_scan_ms": 1000},
             "tags": [{"name": "cold-room-1-rssi", "address": {"device": "cold-room-1", "metric": "rssi"}, "data_type": "float"}]},
            {"type": "zigbee", "name": "Cold store Zigbee (Zigbee2MQTT)", "description": f"Zigbee2MQTT on {self.burl}",
             "connection": {"source": "zigbee2mqtt", "broker_url": self.burl, "zigbee2mqtt": {"base_topic": "zigbee2mqtt"},
                            "devices": [{"id": "climate", "name": "Cold room climate", "friendly_name": "cold-room/climate"}]},
             "acquisition": {"default_scan_ms": 1000},
             "tags": [{"name": "climate-online", "address": {"device": "climate", "metric": "online"}, "data_type": "bool"}]},
            {"type": "ble", "name": "Cold chain BLE tags", "description": f"Ruuvi Gateway and Theengs on {self.burl}",
             "connection": {"broker_url": self.burl, "gateways": [{"id": "store-gw", "kind": "ruuvi_gateway", "mac": self.ruuvi_gw.mac}, {"id": "dock-gw", "kind": "theengs"}],
                            "devices": [{"id": "fridge", "name": "Fridge", "mac": self.ble["fridge"].mac}, {"id": "ruuvi", "name": "Ruuvi tag", "mac": self.ble["ruuvi"].mac}]},
             "acquisition": {"default_scan_ms": 1000},
             "tags": [{"name": "fridge-online", "address": {"device": "fridge", "metric": "online"}, "data_type": "bool"}]},
            {"type": "matter", "name": "Building Matter fabric", "description": self.ms.url,
             "connection": {"url": self.ms.url, "otbr": {"url": self.otbr.url, "poll_s": 5}, "devices": [{"id": "weather", "name": "Roof weather", "node_id": 11}]},
             "acquisition": {"default_scan_ms": 1000},
             "tags": [{"name": "weather-online", "address": {"device": "weather", "metric": "online"}, "data_type": "bool"}]}]}
        self.port = free_port()
        self.server = uvicorn.Server(uvicorn.Config(create_app(self.platform, TOKENS, demo_info=self.demo), host="127.0.0.1", port=self.port, log_level="error"))
        self.srv = asyncio.create_task(self.server.serve())
        while not self.server.started:
            await asyncio.sleep(0.05)
        self.base = f"http://127.0.0.1:{self.port}"
        return self

    async def _feed(self):
        door = ble_network.BthomeSensor("3c:2e:f5:aa:bb:cc", "SBDW", kind="door", bindkey=BINDKEY)
        while True:
            for d in self.lora:
                self.cs.uplink(d)
            self.z2m.report()
            self.ruuvi_gw.hear(self.ble["fridge"], rssi=-82)
            self.theengs.hear(self.ble["fridge"], rssi=-63)
            self.ruuvi_gw.hear(self.ble["ruuvi"])
            self.theengs.hear(door)
            if self.fwd:
                for d in self.lora:
                    self.fwd.uplink(d)
                self.fwd.stat()
            await asyncio.sleep(1)

    async def __aexit__(self, *exc):
        self.feeder.cancel()
        self.server.should_exit = True
        await asyncio.gather(self.srv, self.feeder, return_exceptions=True)
        await self.agent.stop()
        await self.platform.stop()
        if self.fwd:
            self.fwd.close()
        self.deconz.stop()
        self.ms.stop()
        self.otbr.stop()
        await self.broker.stop()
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


def base(type_, sid, connection, points, scan=1000, **acq):
    return {"site": "farm", "source_id": sid, "name": sid, "type": type_, "enabled": True, "connection": connection,
            "acquisition": {"batch_max_ms": 200, "integrity_s": 0, "default_scan_ms": scan, "request_timeout_ms": 3000, **acq},
            "points": [{"tag_id": f"farm.{sid}.{n}", "address": a, "data_type": dt} for n, a, dt in points]}


def test_wireless_sources_through_the_platform():
    async def run():
        async with Stack() as s:
            _, cat = await s.call("GET", f"{s.base}/api/catalog", "t-view")
            wl = next(t for t in cat["types"] if t["id"] == "wireless")
            assert {p["connector"] for p in wl["protocols"]} == set(TYPES)
            assert all(p["status"] == "available" for p in wl["protocols"]), wl["protocols"]

            # LoRaWAN: ChirpStack integration, then gateways with the packet forwarder
            lw = base("lorawan", "cold-chain", {"source": "chirpstack", "broker_url": s.burl, "chirpstack": {"application_ids": [s.cs.app_id]},
                                                "devices": [{"id": "cold-room-1", "dev_eui": "70b3d57ed0050a01"}, {"id": "tank-2", "dev_eui": "70b3d57ed0050a02", "decoder": "cayenne"}]},
                      [("cold-temp", {"device": "cold-room-1", "field": "temperatureSensor.1"}, "float"), ("cold-rssi", {"device": "cold-room-1", "metric": "rssi"}, "float"),
                       ("tank-temp", {"device": "tank-2", "field": "temperature_1"}, "float"), ("tank-sf", {"device": "tank-2", "metric": "sf"}, "int")])
            st, res = await s.call("POST", f"{s.base}/api/sources-test", "t-eng", lw)
            assert st == 200 and res["result"]["devices"][0]["ok"] and res["result"]["devices"][0]["info"]["configured_heard"] == 2, res
            assert (await s.call("POST", f"{s.base}/api/sources", "t-eng", lw))[0] == 201
            good = await s.good_values("cold-chain", 4)
            assert good["farm.cold-chain.cold-rssi"] == -95 and good["farm.cold-chain.tank-sf"] == 11

            await s.secret("tank-app", APP)
            await s.secret("tank-nwk", NWK)
            gw = base("lorawan", "gateways", {"source": "semtech_udp", "semtech_udp": {"bind_host": "127.0.0.1", "port": s.udp_port, "allowed_senders": ["127.0.0.1/32"]},
                                              "devices": [{"id": "tank-2", "dev_addr": "26011f02", "decoder": "cayenne", "app_s_key_ref": "tank-app", "nwk_s_key_ref": "tank-nwk"}]},
                      [("tank-temp", {"device": "tank-2", "field": "temperature_1"}, "float"), ("tank-mic", {"device": "tank-2", "metric": "mic_ok"}, "bool"),
                       ("gw-rx", {"gateway": "0016c001ff10a235", "metric": "rx_packets"}, "int")])
            assert (await s.call("POST", f"{s.base}/api/sources", "t-eng", gw))[0] == 201
            await asyncio.sleep(1.0)
            s.fwd = await lorawan_network.PacketForwarder(("127.0.0.1", s.udp_port), "0016c001ff10a235").start()
            good = await s.good_values("gateways", 3)
            assert good["farm.gateways.tank-mic"] is True and good["farm.gateways.gw-rx"] >= 1

            # Zigbee: Zigbee2MQTT and deCONZ
            zb = base("zigbee", "cold-store", {"source": "zigbee2mqtt", "broker_url": s.burl, "devices": [{"id": "climate", "friendly_name": "cold-room/climate"},
                                                                                                         {"id": "plug", "friendly_name": "compressor-plug"}]},
                      [("temp", {"device": "climate", "property": "temperature"}, "float"), ("plug-on", {"device": "plug", "property": "state"}, "bool"),
                       ("devices", {"network": "devices"}, "int")])
            st, res = await s.call("POST", f"{s.base}/api/sources-browse", "t-eng", {"config": zb, "path": "climate"})
            assert res.get("ok") and any(i["name"] == "Temperature" for i in res["result"]["items"]), res
            assert (await s.call("POST", f"{s.base}/api/sources", "t-eng", zb))[0] == 201
            good = await s.good_values("cold-store", 3)
            assert good["farm.cold-store.plug-on"] is True and good["farm.cold-store.devices"] == 4
            await s.secret("deconz-key", s.deconz.key)
            dz = base("zigbee", "phoscon", {"source": "deconz", "deconz": {"url": s.deconz.url, "api_key_ref": "deconz-key", "poll_s": 5},
                                            "devices": [{"id": "climate", "mac": "00:15:8d:00:01:a2:b3:c4"}]},
                      [("hum", {"device": "climate", "property": "humidity"}, "float"), ("battery", {"device": "climate", "metric": "battery"}, "int")])
            assert (await s.call("POST", f"{s.base}/api/sources", "t-eng", dz))[0] == 201
            good = await s.good_values("phoscon", 2)
            assert good["farm.phoscon.battery"] == 91

            # Bluetooth LE: two gateway kinds and an encrypted BTHome sensor
            await s.secret("door-bindkey", BINDKEY)
            bl = base("ble", "tags", {"broker_url": s.burl, "gateways": [{"id": "store-gw", "kind": "ruuvi_gateway", "mac": s.ruuvi_gw.mac}, {"id": "dock-gw", "kind": "theengs"}],
                                      "devices": [{"id": "fridge", "mac": s.ble["fridge"].mac}, {"id": "ruuvi", "mac": s.ble["ruuvi"].mac},
                                                  {"id": "door", "mac": "3c:2e:f5:aa:bb:cc", "bindkey_ref": "door-bindkey"}]},
                      [("fridge-t", {"device": "fridge", "field": "temperature"}, "float"), ("fridge-gw", {"device": "fridge", "metric": "gateway"}, "string"),
                       ("ruuvi-p", {"device": "ruuvi", "field": "pressure"}, "float"), ("door", {"device": "door", "field": "door"}, "bool")])
            assert (await s.call("POST", f"{s.base}/api/sources", "t-eng", bl))[0] == 201
            good = await s.good_values("tags", 4)
            assert good["farm.tags.fridge-gw"] == "theengsgateway" and good["farm.tags.ruuvi-p"] == 1009.87 and good["farm.tags.door"] is False

            # Matter / Thread
            mt = base("matter", "building", {"url": s.ms.url, "otbr": {"url": s.otbr.url, "poll_s": 5},
                                             "devices": [{"id": "weather", "node_id": 11}, {"id": "freezer-1", "node_id": 14, "endpoint": 3}]},
                      [("temp", {"device": "weather", "measurement": "temperature"}, "float"), ("f1", {"device": "freezer-1", "measurement": "temperature"}, "float"),
                       ("nodes", {"server": "nodes"}, "int"), ("role", {"thread": "state"}, "string")])
            st, res = await s.call("POST", f"{s.base}/api/sources-test", "t-eng", mt)
            assert st == 200 and res["result"]["devices"][0]["info"]["nodes"] == 4 and res["result"]["devices"][1]["info"]["state"] == "leader", res
            assert (await s.call("POST", f"{s.base}/api/sources", "t-eng", mt))[0] == 201
            good = await s.good_values("building", 4)
            assert good["farm.building.temp"] == 21.5 and good["farm.building.f1"] == -18.2 and good["farm.building.role"] == "leader"

            assert s.deconz.writes == [] and s.ms.refused == [] and "PUBLISH" not in s.broker.sent_by("opcare")
            assert s.fwd.other == []
    asyncio.run(run())


def test_screens_create_wireless_sources_in_a_browser():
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
                await pg.click(".type:has-text('Wireless IoT Networks')")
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
                try:
                    await pg.locator(f".browse-list tr:has-text('{text}') button:has-text('Open')").first.click(timeout=20000)
                except Exception:
                    raise AssertionError(await pg.locator(".step3").inner_text()) from None

            async def browse_add(text):
                row = pg.locator(f".browse-list tbody tr:has-text('{text}') button:has-text('Add')").first
                await row.wait_for(timeout=20000)
                await row.click()

            await start("ChirpStack", "Cold chain sensors")
            await test_ok("2 configured")
            await pg.click("#next")
            await pg.click("#discover")
            await browse_open("cold-room-1")
            await browse_add("temperatureSensor.1")
            await save(2)

            await start("Zigbee2MQTT", "Cold store Zigbee")
            await test_ok("4 device(s)")
            await pg.click("#next")
            await pg.click("#discover")
            await browse_open("Cold room climate")
            await browse_add("Humidity")
            await save(2)

            await start("Bluetooth LE", "Cold chain BLE tags")
            await test_ok("message(s) heard")
            await pg.click("#next")
            await pg.click("#discover")
            await browse_open("Ruuvi tag")
            await browse_add("pressure")
            await save(2)

            await start("Matter / Thread", "Building Matter fabric")
            await test_ok("4 node(s)")
            await pg.click("#next")
            await pg.click("#discover")
            await browse_open("Roof weather")
            await browse_add("humidity")
            await save(2)
            await browser.close()
            assert errors == [], errors
    asyncio.run(run())
