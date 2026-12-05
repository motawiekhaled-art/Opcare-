"""CoAP, LwM2M and AMQP sources through the platform: test, browse, save and live values through the edge agent with the
simulated CoAP gateway, LwM2M devices and AMQP broker; plus the configuration screens in a real browser (skipped
without Playwright).

Run from the repository root:  python -m pytest platform/tests/test_iot_sources.py -q
"""
import asyncio
import json
import os
import pathlib
import socket
import sys
import tempfile

ROOT = pathlib.Path(__file__).resolve().parents[2]
for p in ("platform", "edge", "connectors/sdk-python", "connectors/coap", "connectors/lwm2m", "connectors/amqp", "tools/simulators", "tools/demo"):
    sys.path.insert(0, str(ROOT / p))
os.environ["no_proxy"] = os.environ["NO_PROXY"] = ",".join(filter(None, [os.environ.get("NO_PROXY"), "127.0.0.1", "localhost"]))

import pytest  # noqa: E402
import uvicorn  # noqa: E402

from daq_platform.api import create_app  # noqa: E402
from daq_platform.bus import InMemoryBus  # noqa: E402
from daq_platform.services import Platform  # noqa: E402
from daq_platform.store import Store  # noqa: E402
from edge_agent import LocalAgent  # noqa: E402
from amqp_broker import AmqpBroker  # noqa: E402
from amqp_connector import AmqpConnector  # noqa: E402
from coap_connector import CoapConnector  # noqa: E402
from coap_device import CoapDevice  # noqa: E402
from lwm2m_connector import Lwm2mConnector  # noqa: E402
from lwm2m_device import Lwm2mDevice  # noqa: E402
from test_config_screens import TOKENS, VALIDATOR, free_port, http  # noqa: E402

TYPES = {"coap": CoapConnector, "lwm2m": Lwm2mConnector, "amqp": AmqpConnector}
COAP_PSK = "6f70636172652d707368617265642d6b"
LWM2M_PSK = "6f70636172652d6c776d326d2d6b6579"


def free_udp() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


async def keep_registered(make) -> None:
    while True:
        dev = make()
        try:
            await dev.start()
            await asyncio.gather(dev.tasks[0])
        except asyncio.CancelledError:
            await dev.stop(deregister=False)
            raise
        except Exception:                                            # noqa: BLE001 — the server is not up yet
            pass
        await dev.stop(deregister=False)
        await asyncio.sleep(1)


async def feed(mq: AmqpBroker) -> None:
    n = 0
    while True:
        n += 1
        mq.publish("plant", "line1.filler.status", json.dumps({"speed": 120 + n % 5, "running": True}))
        mq.publish("plant", "utilities.chiller.meter", json.dumps({"kw": 84.5}), {"headers": {"meter": "chiller-1"}})
        if len(mq.queues["meters"].messages) < 50:
            mq.enqueue("meters", json.dumps({"kwh": 48000 + n}), {"headers": {"meter": "bldg-b"}})
        await asyncio.sleep(0.5)


class Stack:
    async def __aenter__(self):
        self.coap = await CoapDevice(dtls_port=0).start()
        self.lw_port, self.lw_dport = free_udp(), free_udp()
        self.lw_tasks = [asyncio.create_task(keep_registered(lambda: Lwm2mDevice(("127.0.0.1", self.lw_dport), psk=(b"wm-004117", bytes.fromhex(LWM2M_PSK)), lifetime=60))),
                         asyncio.create_task(keep_registered(lambda: Lwm2mDevice(("127.0.0.1", self.lw_port), endpoint="urn:dev:tracker-07", version="1.0", lifetime=60)))]
        self.mq = AmqpBroker(users={"daq": "daq-demo"})
        await self.mq.start()
        self.mq.declare_exchange("plant", "topic")
        self.mq.declare_queue("meters")
        self.feed = asyncio.create_task(feed(self.mq))
        self.bus, self.store = InMemoryBus(), Store("sqlite://:memory:")
        self.platform = Platform(self.store, self.bus, VALIDATOR, available_types=set(TYPES), secrets_dir=pathlib.Path(tempfile.mkdtemp()))
        await self.platform.start()
        self.agent = LocalAgent(self.bus, TYPES, VALIDATOR, secrets_dir=self.platform.secrets_dir)
        await self.agent.start()
        self.demo = {"site": "hq-cairo", "devices": [
            {"type": "coap", "name": "Pump room CoAP gateway", "description": "DTLS PSK",
             "devices": [{"id": "gw", "host": "127.0.0.1", "port": self.coap.dtls_port, "security": "psk", "psk_identity": "pump-room-gw", "psk": COAP_PSK, "name": "Pump room gateway"}],
             "tags": [{"name": "pump-room-temp", "address": {"path": "/sensors/temp", "observe": True}, "data_type": "float", "unit": "°C"}]},
            {"type": "lwm2m", "name": "NB-IoT devices (LwM2M server)", "description": "a meter and a tracker", "port": self.lw_port, "dtls_port": self.lw_dport,
             "devices": [{"id": "wm-004117", "endpoint": "urn:imei:356938035643809", "security": "psk", "psk_identity": "wm-004117", "psk": LWM2M_PSK, "name": "Water meter"}],
             "tags": [{"name": "meter-temp", "address": {"path": "/3303/0/5700"}, "data_type": "float"}]},
            {"type": "amqp", "name": "Plant RabbitMQ (AMQP 0-9-1)", "description": "exchange plant", "version": "0-9-1", "host": "127.0.0.1", "port": self.mq.port,
             "username": "daq", "password": "daq-demo", "sources": [{"exchange": "plant", "binding_keys": ["#"]}]},
            {"type": "amqp", "name": "Building meters (AMQP 1.0)", "description": "queue meters", "version": "1.0", "host": "127.0.0.1", "port": self.mq.port10,
             "username": "daq", "password": "daq-demo", "sources": [{"address": "meters"}],
             "tags": [{"name": "bldg-b-kwh", "address": {"format": "json", "headers": {"meter": "bldg-b"}, "value_pointer": "/kwh"}, "data_type": "float"}]}]}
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
        for t in [*self.lw_tasks, self.feed]:
            t.cancel()
        await asyncio.gather(*self.lw_tasks, self.feed, return_exceptions=True)
        self.coap.stop()
        await self.mq.stop()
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


def base(type_, sid, connection, points, scan=1000):
    return {"site": "hq-cairo", "source_id": sid, "name": sid, "type": type_, "enabled": True, "connection": connection,
            "acquisition": {"batch_max_ms": 200, "integrity_s": 0, "default_scan_ms": scan, "request_timeout_ms": 3000},
            "points": [{"tag_id": f"hq-cairo.{sid}.{n}", "address": a, "data_type": dt} for n, a, dt in points]}


def test_coap_lwm2m_and_amqp_sources_through_the_platform():
    async def run():
        async with Stack() as s:
            _, cat = await s.call("GET", f"{s.base}/api/catalog", "t-view")
            assert cat["available"] == ["amqp", "coap", "lwm2m"]
            iot = {p["name"]: p for p in next(t for t in cat["types"] if t["id"] == "iot")["protocols"]}
            assert iot["CoAP (UDP / DTLS)"]["status"] == "available" and iot["AMQP 1.0 (Event Hubs, Service Bus)"]["preset"] == {"version": "1.0"}
            for name, value in (("coap-gw-psk", COAP_PSK), ("meter-psk", LWM2M_PSK), ("mq-password", "daq-demo")):
                assert (await s.call("PUT", f"{s.base}/api/secrets/{name}", "t-eng", {"value": value}))[0] in (200, 204)

            coap = base("coap", "pumproom", {"devices": [{"id": "gw", "host": "127.0.0.1", "port": s.coap.dtls_port, "security": "psk",
                                                          "psk_identity": "pump-room-gw", "psk_key_ref": "coap-gw-psk"}]},
                        [("temp", {"device": "gw", "path": "/sensors/temp", "observe": True}, "float"),
                         ("power", {"device": "gw", "path": "/meter/energy", "pointer": "power"}, "float")])
            st, res = await s.call("POST", f"{s.base}/api/sources-test", "t-eng", coap)
            assert st == 200 and res["result"]["devices"][0]["info"]["resources"] == 8, res
            st, res = await s.call("POST", f"{s.base}/api/sources-browse", "t-eng", {"config": coap, "path": "gw"})
            assert st == 200 and "/sensors/temp" in [i["name"] for i in res["result"]["items"]]
            assert (await s.call("POST", f"{s.base}/api/sources", "t-eng", coap))[0] == 201
            good = await s.good_values("pumproom", 2)
            assert 19 <= good["hq-cairo.pumproom.temp"] <= 24

            lw = base("lwm2m", "meters", {"bind_host": "127.0.0.1", "port": s.lw_port, "dtls_port": s.lw_dport,
                                          "devices": [{"id": "wm", "endpoint": "urn:imei:356938035643809", "psk_identity": "wm-004117", "psk_key_ref": "meter-psk"}]},
                      [("temp", {"device": "wm", "path": "/3303/0/5700"}, "float"), ("battery", {"device": "wm", "path": "/3/0/9", "observe": False}, "int")], scan=2000)
            assert (await s.call("POST", f"{s.base}/api/sources", "t-eng", lw))[0] == 201
            good = await s.good_values("meters", 2, timeout=30)
            assert good["hq-cairo.meters.battery"] >= 90
            for _ in range(60):                                          # the tracker is not configured: it is refused and listed
                st, res = await s.call("POST", f"{s.base}/api/sources-browse?mode=update&source_id=meters", "t-eng", {"config": lw, "path": ""})
                items = {i["path"]: i for i in res["result"]["items"]}
                if "new:urn:dev:tracker-07" in items:
                    break
                await asyncio.sleep(0.5)
            assert items["wm"]["info"]["registered"] is True and items["new:urn:dev:tracker-07"]["device_entry"]["endpoint"] == "urn:dev:tracker-07"
            st, res = await s.call("POST", f"{s.base}/api/sources-browse?mode=update&source_id=meters", "t-eng", {"config": lw, "path": "wm/3303/0"})
            assert any(i["address"] == {"device": "wm", "path": "/3303/0/5700"} for i in res["result"]["items"]), res

            for version, port, sources, pts in (
                    ("0-9-1", s.mq.port, [{"exchange": "plant", "binding_keys": ["#"]}],
                     [("speed", {"format": "json", "routing_key": "line1.filler.status", "value_pointer": "/speed"}, "float"),
                      ("chiller", {"format": "json", "routing_key": "utilities.*.meter", "headers": {"meter": "chiller-1"}, "value_pointer": "/kw"}, "float")]),
                    ("1.0", s.mq.port10, [{"address": "meters"}], [("kwh", {"format": "json", "headers": {"meter": "bldg-b"}, "value_pointer": "/kwh"}, "float")])):
                sid = "plant-mq" if version == "0-9-1" else "meters-mq"
                conf = base("amqp", sid, {"version": version, "host": "127.0.0.1", "port": port, "username": "daq", "password_ref": "mq-password", "sources": sources}, pts)
                st, res = await s.call("POST", f"{s.base}/api/sources-test", "t-eng", conf)
                assert st == 200 and res["result"]["devices"][0]["ok"], res
                assert (await s.call("POST", f"{s.base}/api/sources", "t-eng", conf))[0] == 201
                good = await s.good_values(sid, len(pts))
            assert good["hq-cairo.meters-mq.kwh"] > 48000
            st, res = await s.call("POST", f"{s.base}/api/sources-browse", "t-eng", {"config": base("amqp", "x", {"version": "0-9-1", "host": "127.0.0.1", "port": s.mq.port,
                                   "username": "daq", "password_ref": "mq-password", "sources": [{"exchange": "plant"}]}, []), "listen_s": 2})
            assert st == 200 and "line1.filler.status|/speed" in [i["path"] for i in res["result"]["items"]], res
            assert not [m for m in s.mq.methods if m in {(60, 40), (40, 10), (50, 40), (50, 30)}]
    asyncio.run(run())


def test_screens_create_coap_lwm2m_and_amqp_sources_in_a_browser():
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
                await pg.click(".type:has-text('IoT Sensors')")
                await pg.click(f".proto:has-text('{proto}')")
                await pg.click("#next")
                await pg.locator(f".demo-dev:has-text('{demo}') button").click()

            async def save(n):
                await pg.click("#next")
                await pg.wait_for_selector(".ok-line", timeout=10000)
                await pg.click("#save")
                await pg.wait_for_selector("#view-live:not([hidden])")
                await pg.wait_for_function(f"[...document.querySelectorAll('#tag-rows tr:not([hidden]) .q-good')].length >= {n}", timeout=40000)

            # CoAP: demo (DTLS PSK), test, browse the gateway, add a SenML value, save
            await start("CoAP", "Pump room CoAP gateway")
            assert await pg.locator("#d-sec-0").input_value() == "psk"
            await pg.click("#test-btn")
            await pg.wait_for_selector(".test-results .q-good", timeout=20000)
            assert "DTLS 1.2 PSK" in await pg.locator(".test-results").inner_text()
            await pg.click("#next")
            assert await pg.locator(".tags-edit tbody tr").count() == 1
            await pg.click("#discover")
            await pg.locator(".browse-list tr:has-text('Pump room gateway') button:has-text('Open')").click()
            await pg.wait_for_selector(".browse-list tr:has-text('/sensors/hum')", timeout=15000)
            await pg.locator(".browse-list tbody tr:has-text('/sensors/hum') button:has-text('Add')").click()
            await pg.click("#add-tag")
            await pg.fill("#p-addr-2", "/meter/energy")
            await pg.select_option("#p-accept-2", "senml+json")
            await pg.fill("#p-ptr-2", "voltage")
            assert await pg.locator(".tags-edit tbody tr").count() == 3
            await save(3)

            # LwM2M: demo, ports, save; values once the meter registers
            await start("LwM2M", "NB-IoT devices")
            assert await pg.locator("#f-dtls-port").input_value() == str(s.lw_dport)
            await pg.click("#test-btn")
            await pg.wait_for_selector(".test-results .q-good", timeout=10000)
            await pg.click("#next")
            await pg.click("#add-tag")
            await pg.fill("#p-addr-1", "/3/0/9")
            await pg.select_option("#p-type-1", "int")
            await pg.uncheck("#p-obs-1")
            await save(2)

            # AMQP 0-9-1: demo, test, listen and pick a JSON field, a header-selected tag, save
            await start("AMQP 0-9-1", "Plant RabbitMQ")
            await pg.click("#test-btn")
            await pg.wait_for_selector(".test-results .q-good", timeout=10000)
            assert "AMQP 0-9-1" in await pg.locator(".test-results").inner_text()
            await pg.click("#next")
            await pg.click("#discover")
            await pg.wait_for_selector(".browse-list tr:has-text('/speed')", timeout=20000)
            await pg.locator(".browse-list tbody tr:has-text('/speed') button:has-text('Add')").click()
            await pg.click("#add-tag")
            await pg.fill("#p-key-1", "utilities.*.meter")
            await pg.fill("#p-hdr-1", "meter=chiller-1")
            await pg.fill("#p-ptr-1", "/kw")
            await save(2)

            # AMQP 1.0: demo with its tag, save
            await start("AMQP 1.0", "Building meters")
            assert await pg.locator("#f-amqp-ver").input_value() == "1.0"
            await pg.click("#test-btn")
            await pg.wait_for_selector(".test-results .q-good", timeout=10000)
            await pg.click("#next")
            await save(1)
            await browser.close()
            assert errors == [], errors
    asyncio.run(run())
