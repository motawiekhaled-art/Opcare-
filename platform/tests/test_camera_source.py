"""Camera sources through the platform: test, discovery, browse (metrics, profiles, events), save, live stream health
and ONVIF events, read_now through the edge agent; plus the configuration screens in a real browser (skipped without
Playwright).

Run from the repository root:  python -m pytest platform/tests/test_camera_source.py -q
"""
import asyncio
import pathlib
import sys
import tempfile

ROOT = pathlib.Path(__file__).resolve().parents[2]
for p in ("platform", "edge", "connectors/sdk-python", "connectors/camera", "tools/simulators", "tools/demo"):
    sys.path.insert(0, str(ROOT / p))

import pytest  # noqa: E402
import uvicorn  # noqa: E402

from daq_platform.api import create_app  # noqa: E402
from daq_platform.bus import InMemoryBus  # noqa: E402
from daq_platform.services import Platform  # noqa: E402
from daq_platform.store import Store  # noqa: E402
from edge_agent import LocalAgent  # noqa: E402
from camera_connector import CameraConnector  # noqa: E402
from opcare_connector_sdk import ALLOW  # noqa: E402
from test_config_screens import TOKENS, VALIDATOR, free_port, http  # noqa: E402


class Stack:
    """Gate and loading-bay cameras + agent + platform + HTTP server, like the demo."""

    async def __aenter__(self):
        import run_demo
        self.gate, self.bay = run_demo.demo_cameras(0, 0, 0, 0)
        await self.gate.start()
        await self.bay.start()
        self.bus, self.store = InMemoryBus(), Store("sqlite://:memory:")
        self.platform = Platform(self.store, self.bus, VALIDATOR, available_types={"camera"},
                                 secrets_dir=pathlib.Path(tempfile.mkdtemp()))
        await self.platform.start()
        self.agent = LocalAgent(self.bus, {"camera": CameraConnector}, VALIDATOR, secrets_dir=self.platform.secrets_dir)
        await self.agent.start()
        self.demo = {"site": "hq-cairo", "devices": [
            {"type": "camera", "name": "Gate 1 camera", "host": "127.0.0.1", "onvif": True, "onvif_port": self.gate.http_port,
             "username": "viewer", "password": "viewer", "probe_address": f"127.0.0.1:{self.gate.discovery_port}", "description": "gate"},
            {"type": "camera", "name": "Loading bay camera", "host": "127.0.0.1", "onvif": False, "rtsp_url": self.bay.rtsp_url,
             "username": "viewer", "password": "viewer", "description": "bay"}]}
        self.port = free_port()
        self.server = uvicorn.Server(uvicorn.Config(create_app(self.platform, TOKENS, demo_info=self.demo),
                                                    host="127.0.0.1", port=self.port, log_level="error"))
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
        await self.gate.stop()
        await self.bay.stop()
        self.store.close()

    async def call(self, *a, **k):
        return await asyncio.to_thread(http, *a, **k)


def gate_cfg(port: int) -> dict:
    pts = [("online", "online", None, "bool"), ("fps", "fps", None, "float"), ("res", "resolution", None, "string"),
           ("motion", "onvif_event", "tns1:VideoSource/MotionAlarm", "bool")]
    return {"site": "hq-cairo", "source_id": "gate1", "name": "Gate 1 camera", "type": "camera", "enabled": True,
            "connection": {"host": "127.0.0.1", "onvif": True, "onvif_port": port, "username": "viewer", "password_ref": "gate1-password"},
            "acquisition": {"batch_max_ms": 200, "integrity_s": 0, "default_scan_ms": 10000, "stream_sample_s": 1},
            "points": [{"tag_id": f"hq-cairo.gate1.{t}", "address": {"metric": m, **({"topic": tp} if tp else {})}, "data_type": d}
                       for t, m, tp, d in pts]}


def test_test_discover_browse_save_live_values_events_and_read_now():
    async def run():
        async with Stack() as s:
            _, cat = await s.call("GET", f"{s.base}/api/catalog", "t-view")
            assert cat["available"] == ["camera"]
            status, _ = await s.call("PUT", f"{s.base}/api/secrets/gate1-password", "t-eng", {"value": "viewer"})
            assert status in (200, 204)
            status, res = await s.call("POST", f"{s.base}/api/sources-test", "t-eng", gate_cfg(s.gate.http_port))
            dev = res["result"]["devices"][0]
            assert status == 200 and dev["ok"] and dev["info"]["resolution"] == "1920x1080" and dev["info"]["event_topics"] == 4
            status, res = await s.call("POST", f"{s.base}/api/sources-browse", "t-eng",
                                       {"config": gate_cfg(s.gate.http_port), "address": f"127.0.0.1:{s.gate.discovery_port}", "listen_s": 1})
            assert status == 200 and res["result"]["items"][0]["name"] == "Gate 1 camera (127.0.0.1)"
            assert (await s.call("POST", f"{s.base}/api/sources", "t-eng", gate_cfg(s.gate.http_port)))[0] == 201
            for _ in range(100):
                _, tags = await s.call("GET", f"{s.base}/api/tags", "t-view")
                good = {t["tag_id"]: t["v"] for t in tags if t["q"] == 192}
                if len(good) == 4:
                    break
                await asyncio.sleep(0.2)
            assert good["hq-cairo.gate1.online"] is True and good["hq-cairo.gate1.fps"] == pytest.approx(25)
            assert good["hq-cairo.gate1.res"] == "1920x1080" and good["hq-cairo.gate1.motion"] is False
            s.gate.event("tns1:VideoSource/MotionAlarm", True)
            for _ in range(50):
                _, tags = await s.call("GET", f"{s.base}/api/tags?source=gate1", "t-view")
                if {x["tag_id"]: x for x in tags}["hq-cairo.gate1.motion"]["v"] is True:
                    break
                await asyncio.sleep(0.1)
            else:
                raise AssertionError("motion event did not arrive")
            status, res = await s.call("POST", f"{s.base}/api/sources/gate1/admin/read_now", "t-eng",
                                       {"addresses": [{"address": {"metric": "bitrate_kbps"}}]})
            assert status == 200 and 1500 < res["result"]["values"][0]["v"] < 2600
            assert set(s.gate.requests) <= ALLOW["camera"], set(s.gate.requests)
    asyncio.run(run())


def test_screens_create_camera_source_in_a_browser():
    pw = pytest.importorskip("playwright.async_api")

    async def run():
        async with Stack() as s, pw.async_playwright() as p:
            browser = await p.chromium.launch()
            pg = await browser.new_page(viewport={"width": 1440, "height": 1000})
            errors = []
            pg.on("pageerror", lambda e: errors.append(str(e)))
            await pg.goto(f"{s.base}/?token=t-eng")
            await pg.wait_for_selector("#source-list")
            await pg.goto(f"{s.base}/#new-source")
            await pg.click(".type:has-text('Video')")
            await pg.click(".proto:has-text('ONVIF')")
            await pg.click("#next")
            await pg.locator(".demo-dev:has-text('Gate 1 camera') button").click()
            await pg.click("#test-btn")
            await pg.wait_for_selector(".test-results .q-good", timeout=15000)
            assert "1920x1080" in await pg.locator(".test-results").inner_text()
            await pg.click("#next")
            await pg.click("#add-health")
            await pg.click("#discover")
            await pg.wait_for_selector(".browse-list tr:has-text('MotionAlarm')", timeout=15000)
            await pg.locator(".browse-list tbody tr:has-text('MotionAlarm') button:has-text('Add')").click()
            assert await pg.locator(".tags-edit tbody tr").count() == 6
            await pg.click("#find-cameras")
            await pg.wait_for_selector(".browse-list tr:has-text('Gate 1 camera (127.0.0.1)')", timeout=15000)
            await pg.click("#next")
            await pg.wait_for_selector(".ok-line", timeout=10000)
            assert "stream checked every 60 s" in await pg.locator("dl.summary").inner_text()
            await pg.click("#save")
            await pg.wait_for_selector("#view-live:not([hidden])")
            await pg.wait_for_function("[...document.querySelectorAll('#tag-rows tr:not([hidden]) .q-good')].length === 6", timeout=20000)
            await pg.goto(f"{s.base}/#sources")
            await pg.wait_for_selector("tr[data-source='gate-1-camera']")
            assert "Camera · ONVIF · 127.0.0.1" in await pg.locator("#sources-table").inner_text()
            assert errors == []
            await browser.close()
    asyncio.run(run())
