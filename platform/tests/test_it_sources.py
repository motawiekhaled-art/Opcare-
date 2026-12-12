"""IT, network and cloud sources through the platform: the flow collector (IPFIX and sFlow exporters, an unknown
NetFlow v9 router), a WebSocket feed, a gNMI switch, a gRPC service with reflection (writes refused), S3 object
storage in the file connector and OPC UA history back-fill — test, browse, save and live values through the edge
agent; plus the configuration screens in a real browser (skipped without Playwright).

Run from the repository root:  python -m pytest platform/tests/test_it_sources.py -q
"""
import asyncio
import os
import pathlib
import socket
import sys
import tempfile
from datetime import datetime, timedelta, timezone

ROOT = pathlib.Path(__file__).resolve().parents[2]
for p in ("platform", "edge", "connectors/sdk-python", "connectors/flow", "connectors/websocket", "connectors/grpc", "connectors/file",
          "connectors/opcua", "tools/simulators", "tools/demo"):
    sys.path.insert(0, str(ROOT / p))
os.environ["no_proxy"] = os.environ["NO_PROXY"] = ",".join(filter(None, [os.environ.get("NO_PROXY"), "127.0.0.1", "localhost"]))

import pytest  # noqa: E402
import uvicorn  # noqa: E402

from daq_platform.api import create_app  # noqa: E402
from daq_platform.bus import InMemoryBus  # noqa: E402
from daq_platform.services import Platform  # noqa: E402
from daq_platform.store import Store  # noqa: E402
from edge_agent import LocalAgent  # noqa: E402
from file_connector import FileConnector  # noqa: E402
from file_servers import S3Server  # noqa: E402
from flow_connector import FlowConnector  # noqa: E402
from flow_exporter import FlowExporter  # noqa: E402
from gnmi_target import GnmiTarget  # noqa: E402
from grpc_connector import GrpcConnector  # noqa: E402
from grpc_service import PlantService  # noqa: E402
from opcua_connector import OpcUaConnector  # noqa: E402
from opcua_server import OpcUaServer  # noqa: E402
from test_config_screens import TOKENS, VALIDATOR, free_port, http  # noqa: E402
from websocket_connector import WebSocketConnector  # noqa: E402
from ws_feed import WsFeed  # noqa: E402

TYPES = {"flow": FlowConnector, "websocket": WebSocketConnector, "grpc": GrpcConnector, "file": FileConnector, "opcua": OpcUaConnector}
SVC = "opcare.plant.v1.PlantService"
SUB = '{"action": "subscribe", "channels": ["plant", "weather"], "auth": "${token}"}'


def free_udp_port():
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def exports(root: pathlib.Path) -> pathlib.Path:
    (root / "lims").mkdir(parents=True, exist_ok=True)
    (root / "lims" / "results_0700.csv").write_text("parameter,result\nph,7.1\nturbidity,1.8\n")
    (root / "lims" / "results_0800.csv").write_text("parameter,result\nph,7.3\nturbidity,1.6\n")
    return root


class Stack:
    async def __aenter__(self):
        self.flow_port, self.sflow_port = free_udp_port(), free_udp_port()
        self.exporters = [FlowExporter("ipfix", ("127.0.0.1", self.flow_port), period_s=0.4, domain=7, sampling=4).start(),
                          FlowExporter("sflow5", ("127.0.0.1", self.sflow_port), period_s=0.4, agent="10.10.0.2", sampling=128).start(),
                          FlowExporter("netflow9", ("127.0.0.1", self.flow_port), period_s=0.4, domain=99).start()]
        self.feed = await WsFeed(token="feed-2026", period_s=0.3).start()
        self.switch = await GnmiTarget(username="opcare-ro", password="Gnmi@2026").start()
        self.mes = await PlantService(token="mes-2026").start()
        self.bucket = exports(pathlib.Path(tempfile.mkdtemp()))
        self.s3 = S3Server(str(self.bucket)).start()
        self.ua = OpcUaServer("urn:opcare:test:line", path="/line1")
        self.ua.add_variable("Line1.Oven.Temperature", 182.0, folder="Line1/ShrinkOven", name="Temperature")
        now = datetime.now(timezone.utc)
        self.ua.historize("Line1.Oven.Temperature", [(now - timedelta(minutes=m), 180.0 + m / 100) for m in range(50, 0, -1)])
        await self.ua.start()
        self.bus, self.store = InMemoryBus(), Store("sqlite://:memory:")
        self.platform = Platform(self.store, self.bus, VALIDATOR, available_types=set(TYPES), secrets_dir=pathlib.Path(tempfile.mkdtemp()))
        await self.platform.start()
        self.agent = LocalAgent(self.bus, TYPES, VALIDATOR, secrets_dir=self.platform.secrets_dir)
        await self.agent.start()
        self.demo = {"site": "hq-cairo", "devices": [
            {"type": "flow", "name": "Core router and plant switches", "description": f"IPFIX to UDP {self.flow_port}, sFlow to UDP {self.sflow_port}",
             "connection": {"bind_address": "127.0.0.1", "bind_port": self.flow_port, "sflow_port": self.sflow_port, "window_s": 10, "test_listen_s": 5,
                            "devices": [{"id": "core-router", "name": "Core router", "host": "127.0.0.1", "source_id": 7},
                                        {"id": "plant-switches", "name": "Plant switches", "host": "127.0.0.1", "source_id": "10.10.0.2"}]},
             "acquisition": {"default_scan_ms": 1000},
             "tags": [{"name": "wan-bps", "address": {"device": "core-router", "metric": "bits_per_s"}, "data_type": "float", "unit": "bit/s"}]},
            {"type": "websocket", "name": "Plant data platform feed", "description": f"{self.feed.url} · bearer token",
             "connection": {"url": self.feed.url, "auth": "bearer", "subscribe": [SUB], "test_listen_s": 2}, "secrets": {"token": "feed-2026"},
             "tags": [{"name": "feed-flow", "address": {"pointer": "/values/flow", "match": [{"pointer": "/type", "equals": "telemetry"}]}, "data_type": "float"}]},
            {"type": "grpc", "name": "Leaf switch (gNMI)", "description": f"gNMI 127.0.0.1:{self.switch.port}",
             "connection": {"mode": "gnmi", "host": "127.0.0.1", "port": self.switch.port, "auth": "password", "username": "opcare-ro"},
             "secrets": {"password": "Gnmi@2026"}, "acquisition": {"default_scan_ms": 1000},
             "tags": [{"name": "switch-cpu", "address": {"path": "/system/cpus/cpu[index=0]/state/total/instant"}, "data_type": "float"}]},
            {"type": "grpc", "name": "MES tank service (gRPC)", "description": f"gRPC 127.0.0.1:{self.mes.port}",
             "connection": {"mode": "generic", "host": "127.0.0.1", "port": self.mes.port, "auth": "bearer"}, "secrets": {"token": "mes-2026"},
             "acquisition": {"default_scan_ms": 1000},
             "tags": [{"name": "tk-1-level", "address": {"method": f"{SVC}/GetTank", "request": {"id": "TK-1"}, "pointer": "/level_m"}, "data_type": "float"}]},
            {"type": "file", "kind": "s3", "name": "Lab exports (S3 bucket)", "bucket": "plant-exports", "region": "eu-central-1", "endpoint": self.s3.endpoint, "root": "/",
             "access_key_id": "OPCAREKEY", "secret_access_key": "opcare-secret", "time_zone": "UTC",
             "files": [{"id": "lab", "pattern": "lims/results_*.csv", "key_column": "parameter", "value_column": "result", "scan_ms": 2000}],
             "description": "MinIO-style bucket"}]}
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
        for x in (*self.exporters, self.feed, self.switch, self.mes, self.s3):
            x.stop()
        await self.ua.stop()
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
    return {"site": "hq-cairo", "source_id": sid, "name": sid, "type": type_, "enabled": True, "connection": connection,
            "acquisition": {"batch_max_ms": 200, "integrity_s": 0, "default_scan_ms": scan, "request_timeout_ms": 3000, **acq},
            "points": [{"tag_id": f"hq-cairo.{sid}.{n}", "address": a, "data_type": dt} for n, a, dt in points]}


def test_it_sources_through_the_platform():
    async def run():
        async with Stack() as s:
            _, cat = await s.call("GET", f"{s.base}/api/catalog", "t-view")
            protos = {p["name"]: p for t in cat["types"] for p in t["protocols"]}
            for name in ("NetFlow / IPFIX", "sFlow", "gNMI streaming telemetry", "WebSocket (JSON streams)", "gRPC (server reflection)", "S3 object storage",
                         "OPC UA Historical Access (back-fill)"):
                assert protos[name]["status"] == "available", (name, protos[name])

            # flow collector: test hears both exporters, browse lists the unknown router, values flow
            fl = base("flow", "flows", {"bind_address": "127.0.0.1", "bind_port": s.flow_port, "sflow_port": s.sflow_port, "window_s": 10, "test_listen_s": 5,
                                        "devices": [{"id": "core-router", "host": "127.0.0.1", "source_id": 7},
                                                    {"id": "plant-switches", "host": "127.0.0.1", "source_id": "10.10.0.2"}]},
                      [("wan-bps", {"device": "core-router", "metric": "bits_per_s"}, "float"),
                       ("sql-bps", {"device": "core-router", "metric": "bits_per_s", "filter": {"protocol": "tcp", "port": 1433}}, "float"),
                       ("uplink", {"device": "plant-switches", "interface": 5, "counter": "in_bps"}, "float")], scan=1000)
            st, res = await s.call("POST", f"{s.base}/api/sources-test", "t-eng", fl)
            assert st == 200 and all(d["ok"] for d in res["result"]["devices"]), res
            assert (await s.call("POST", f"{s.base}/api/sources", "t-eng", fl))[0] == 201
            good = await s.good_values("flows", 3)
            for _ in range(50):                                              # the averaging window fills
                if good["hq-cairo.flows.sql-bps"] > 0 and good["hq-cairo.flows.uplink"] > 0:
                    break
                await asyncio.sleep(0.2)
                good = await s.good_values("flows", 3)
            assert good["hq-cairo.flows.wan-bps"] > good["hq-cairo.flows.sql-bps"] > 0 and good["hq-cairo.flows.uplink"] > 0
            st, res = await s.call("POST", f"{s.base}/api/sources-browse?mode=update&source_id=flows", "t-eng", {"config": fl, "path": ""})
            assert any(i.get("device_entry", {}).get("source_id") == 99 for i in res["result"]["items"]), res

            # WebSocket feed with the token in the subscribe message
            await s.secret("feed-token", "feed-2026")
            ws = base("websocket", "feed", {"url": s.feed.url, "auth": "bearer", "token_ref": "feed-token", "subscribe": [SUB], "test_listen_s": 2},
                      [("flow", {"pointer": "/values/flow", "match": [{"pointer": "/type", "equals": "telemetry"}]}, "float"),
                       ("tt101", {"pointer": "/items/[tag=TT-101]/v", "match": [{"pointer": "/type", "equals": "batch"}]}, "float")])
            st, res = await s.call("POST", f"{s.base}/api/sources-test", "t-eng", ws)
            assert st == 200 and res["result"]["devices"][0]["info"]["points_found"] == "2 of 2", res
            assert (await s.call("POST", f"{s.base}/api/sources", "t-eng", ws))[0] == 201
            good = await s.good_values("feed", 2)
            assert 400 < good["hq-cairo.feed.flow"] < 420

            # gNMI: browse the tree, subscribe with a rate
            await s.secret("leaf-pass", "Gnmi@2026")
            gn = base("grpc", "leaf", {"mode": "gnmi", "host": "127.0.0.1", "port": s.switch.port, "auth": "password", "username": "opcare-ro", "password_ref": "leaf-pass"},
                      [("eth1-bps", {"path": "/interfaces/interface[name=Ethernet1]/state/counters/in-octets", "rate": True, "rate_factor": 8, "sample_interval_ms": 300}, "float"),
                       ("eth1-status", {"path": "/interfaces/interface[name=Ethernet1]/state/oper-status", "mode": "on_change"}, "string")])
            st, res = await s.call("POST", f"{s.base}/api/sources-browse", "t-eng", {"config": gn, "path": "/interfaces/interface[name=Ethernet2]/state"})
            assert {"counters", "oper-status"} <= {i["name"] for i in res["result"]["items"]}, res
            assert (await s.call("POST", f"{s.base}/api/sources", "t-eng", gn))[0] == 201
            good = await s.good_values("leaf", 2)
            assert abs(good["hq-cairo.leaf.eth1-bps"] - 8e6) < 1.2e6 and good["hq-cairo.leaf.eth1-status"] == "UP"

            # generic gRPC: reflection, a unary and a streaming method; a write method is refused by validation
            await s.secret("mes-token", "mes-2026")
            conn = {"mode": "generic", "host": "127.0.0.1", "port": s.mes.port, "auth": "bearer", "token_ref": "mes-token"}
            bad = base("grpc", "mes", conn, [("sp", {"method": f"{SVC}/SetSetpoint", "request": {"tank_id": "TK-1"}, "pointer": "/accepted"}, "bool")])
            st, res = await s.call("POST", f"{s.base}/api/sources", "t-eng", bad)
            assert st in (400, 422), (st, res)
            gg = base("grpc", "mes", conn, [("tk1-level", {"method": f"{SVC}/GetTank", "request": {"id": "TK-1"}, "pointer": "/level_m"}, "float"),
                                            ("tk2-temp", {"method": f"{SVC}/ListTanks", "pointer": "/tanks/[id=TK-2]/temperature_c"}, "float"),
                                            ("tk3-live", {"method": f"{SVC}/StreamReadings", "request": {"tank_id": "TK-3", "interval_ms": 300}, "pointer": "/level_m"}, "float")])
            st, res = await s.call("POST", f"{s.base}/api/sources-browse", "t-eng", {"config": gg, "path": f"svc:{SVC}"})
            refused = {i["name"] for i in res["result"]["items"] if not i["info"]["read_only"]}
            assert refused == {"SetSetpoint", "UploadLog", "WatchCommands"}, res
            assert (await s.call("POST", f"{s.base}/api/sources", "t-eng", gg))[0] == 201
            good = await s.good_values("mes", 3)
            assert 2 <= good["hq-cairo.mes.tk1-level"] <= 6 and not {"SetSetpoint", "UploadLog", "WatchCommands"} & set(s.mes.calls)

            # S3 object storage in the file connector
            await s.secret("s3-secret", "opcare-secret")
            s3 = base("file", "lab-s3", {"kind": "s3", "root": "/", "bucket": "plant-exports", "region": "eu-central-1", "endpoint": s.s3.endpoint,
                                        "access_key_id": "OPCAREKEY", "secret_access_key_ref": "s3-secret"},
                      [("ph", {"file": "lab", "key": "ph"}, "float")], scan=2000,
                      files=[{"id": "lab", "pattern": "lims/results_*.csv", "key_column": "parameter", "value_column": "result"}])
            st, res = await s.call("POST", f"{s.base}/api/sources-test", "t-eng", s3)
            assert st == 200 and res["result"]["devices"][0]["ok"], res
            assert (await s.call("POST", f"{s.base}/api/sources", "t-eng", s3))[0] == 201
            good = await s.good_values("lab-s3", 1)
            assert good["hq-cairo.lab-s3.ph"] in (7.1, 7.3) and {m for m, _ in s.s3.requests} == {"GET"}

            # OPC UA with history back-fill: the historized values arrive as records
            ua = base("opcua", "line1", {"endpoint_url": s.ua.url, "security_policy": "None", "security_mode": "None"},
                      [("oven", {"node_id": "nsu=urn:opcare:test:line;s=Line1.Oven.Temperature", "history": True}, "float")], history_backfill_s=3600)
            assert (await s.call("POST", f"{s.base}/api/sources", "t-eng", ua))[0] == 201
            for _ in range(100):
                _, ev = await s.call("GET", f"{s.base}/api/events?limit=1000", "t-view")
                if any(e["type"] == "opcua.history_backfilled" for e in ev):
                    break
                await asyncio.sleep(0.2)
            else:
                raise AssertionError(f"no back-fill event: {ev}")
    asyncio.run(run())


def test_screens_create_it_sources_in_a_browser():
    pw = pytest.importorskip("playwright.async_api")

    async def run():
        async with Stack() as s, pw.async_playwright() as p:
            browser = await p.chromium.launch()
            pg = await browser.new_page(viewport={"width": 1440, "height": 1000})
            errors = []
            pg.on("pageerror", lambda e: errors.append(str(e)))
            await pg.goto(f"{s.base}/?token=t-eng")
            await pg.wait_for_selector("#source-list")

            async def start(category, proto, demo):
                await pg.goto(f"{s.base}/#new-source")
                await pg.click(f".type:has-text('{category}')")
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

            # flow: test hears the exporters; browse an exporter and add the Modbus-like service traffic
            await start("IT & Network", "NetFlow / IPFIX", "Core router and plant switches")
            await test_ok("ipfix")
            await pg.click("#next")
            await pg.click("#discover")
            await browse_open("Core router")
            await browse_add("Conversations")
            await save(2)

            # WebSocket: listen, open a message kind, add a value
            await start("Web & Cloud APIs", "WebSocket", "Plant data platform feed")
            await test_ok("type=telemetry")
            await pg.click("#next")
            await pg.click("#discover")
            await browse_open("type = weather")
            await browse_add("/data/temp_c")
            await save(2)

            # gNMI: browse the switch's tree down to the counters
            await start("IT & Network", "gNMI", "Leaf switch (gNMI)")
            await test_ok("gNMI 0.10.0")
            await pg.click("#next")
            await pg.click("#discover")
            await browse_open("interfaces")
            await browse_open("interface[name=Ethernet2]")
            await browse_open("state")
            await browse_open("counters")
            await browse_add("in-octets")
            await save(2)

            # gRPC by reflection: write methods cannot be opened; a read method's answer gives the values
            await start("Web & Cloud APIs", "gRPC", "MES tank service")
            await test_ok("reflection v1")
            await pg.click("#next")
            await pg.click("#discover")
            await browse_open(SVC)
            assert await pg.locator(".browse-list tr:has-text('SetSetpoint') button:has-text('Open')").count() == 0
            await browse_open("ListTanks")
            await browse_add("/tanks/[id=TK-2]/temperature_c")
            await save(2)

            # S3 bucket through the file screens: browse the lab file's columns
            await start("Files", "S3 object storage", "Lab exports (S3 bucket)")
            await test_ok("lab: 2 file(s)")
            await pg.click("#next")
            await pg.click("#discover")
            await browse_open("lab")
            await browse_add("result")
            await pg.fill("#p-key-0", "ph")
            await save(1)
            await browser.close()
            assert errors == [], errors
    asyncio.run(run())
