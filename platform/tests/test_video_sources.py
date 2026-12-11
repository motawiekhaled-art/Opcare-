"""Video and imaging sources through the platform: an SRT encoder (encrypted) and a sender calling the edge node, a
GigE Vision camera streaming to a multicast group, a PACS / RIS with the counting storage receiver (DICOM) and a WHEP
media server (WebRTC) — test, browse, save, live values and events through the edge agent; plus the configuration
screens in a real browser (skipped without Playwright).

Run from the repository root:  python -m pytest platform/tests/test_video_sources.py -q
"""
import asyncio
import json
import os
import pathlib
import socket
import sys
import tempfile

ROOT = pathlib.Path(__file__).resolve().parents[2]
for p in ("platform", "edge", "connectors/sdk-python", "connectors/srt", "connectors/gigevision", "connectors/dicom", "connectors/webrtc",
          "tools/simulators", "tools/demo"):
    sys.path.insert(0, str(ROOT / p))
os.environ["no_proxy"] = os.environ["NO_PROXY"] = ",".join(filter(None, [os.environ.get("NO_PROXY"), "127.0.0.1", "localhost"]))

import pytest  # noqa: E402
import uvicorn  # noqa: E402

import dicom_node  # noqa: E402
import gige_camera  # noqa: E402
import srt_source  # noqa: E402
import whep_server  # noqa: E402
from daq_platform.api import create_app  # noqa: E402
from daq_platform.bus import InMemoryBus  # noqa: E402
from daq_platform.services import Platform  # noqa: E402
from daq_platform.store import Store  # noqa: E402
from dicom_connector import DicomConnector  # noqa: E402
from edge_agent import LocalAgent  # noqa: E402
from gigevision_connector import GigEVisionConnector  # noqa: E402
from srt_connector import SrtConnector  # noqa: E402
from test_config_screens import TOKENS, VALIDATOR, free_port, http  # noqa: E402
from webrtc_connector import WebRtcConnector  # noqa: E402

TYPES = {"srt": SrtConnector, "gigevision": GigEVisionConnector, "dicom": DicomConnector, "webrtc": WebRtcConnector}
GROUP = "127.0.0.1"          # the stream to the edge node's own address (multicast on loopback is not available everywhere)


def free_udp() -> int:
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    s.bind(("127.0.0.1", 0))
    port = s.getsockname()[1]
    s.close()
    return port


class Stack:
    async def __aenter__(self):
        self.enc = await srt_source.SrtSource(passphrase="Studio-A-2026", key_length=32, width=1920, height=1080, fps=25, kbps=3000).start()
        self.cam = await gige_camera.GigeCamera("127.0.0.1", 0, width=320, height=240, fps=20).start()
        self.gport = free_udp()
        self.cam.start_streaming((GROUP, self.gport))
        self.pacs = await dicom_node.Pacs(ae_title="PACS_MAIN").start()
        self.media = await whep_server.WhepServer(token="whep-2026").start()
        self.media.add_stream("gate1", 1280, 720, 25, 1500)
        self.rx_port = free_port()
        self.bus, self.store = InMemoryBus(), Store("sqlite://:memory:")
        self.platform = Platform(self.store, self.bus, VALIDATOR, available_types=set(TYPES), secrets_dir=pathlib.Path(tempfile.mkdtemp()))
        await self.platform.start()
        self.agent = LocalAgent(self.bus, TYPES, VALIDATOR, secrets_dir=self.platform.secrets_dir)
        await self.agent.start()
        self.demo = {"site": "studios", "devices": [
            {"type": "srt", "name": "Studio A encoder (SRT)", "description": f"127.0.0.1:{self.enc.port}",
             "connection": {"streams": [{"id": "studio-a", "host": "127.0.0.1", "port": self.enc.port, "passphrase_ref": "", "key_length": 32}]},
             "secrets": {"srt-passphrase": "Studio-A-2026"}, "acquisition": {"default_scan_ms": 1000},
             "tags": [{"name": "studio-a-bitrate", "address": {"stream": "studio-a", "metric": "bitrate_kbps"}, "data_type": "float"}]},
            {"type": "gigevision", "name": "Line 3 cameras (GigE Vision)", "description": f"127.0.0.1:{self.cam.port}",
             "connection": {"cameras": [{"id": "cam-top", "host": "127.0.0.1", "port": self.cam.port, "stream": {"group": GROUP, "port": self.gport}}]},
             "acquisition": {"default_scan_ms": 1000},
             "tags": [{"name": "cam-top-fps", "address": {"camera": "cam-top", "stream": "fps"}, "data_type": "float"}]},
            {"type": "dicom", "name": "Radiology (DICOM)", "description": f"PACS_MAIN @ 127.0.0.1:{self.pacs.port}",
             "connection": {"ae_title": "OPCARE_DAQ", "nodes": [{"id": "pacs", "host": "127.0.0.1", "port": self.pacs.port, "called_ae": "PACS_MAIN"}]},
             "acquisition": {"default_scan_ms": 10000},
             "tags": [{"name": "pacs-online", "address": {"node": "pacs", "metric": "online"}, "data_type": "bool"}]},
            {"type": "webrtc", "name": "Port gate cameras (WebRTC / WHEP)", "description": f"{self.media.url}/whep/gate1",
             "connection": {"endpoints": [{"id": "gate-1", "url": f"{self.media.url}/whep/gate1", "token_ref": ""}]},
             "secrets": {"token": "whep-2026"}, "acquisition": {"default_scan_ms": 1000},
             "tags": [{"name": "gate-1-online", "address": {"endpoint": "gate-1", "metric": "online"}, "data_type": "bool"}]}]}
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
        for x in (self.enc, self.cam, self.pacs, self.media):
            await x.stop()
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
    return {"site": "studios", "source_id": sid, "name": sid, "type": type_, "enabled": True, "connection": connection,
            "acquisition": {"batch_max_ms": 200, "integrity_s": 0, "default_scan_ms": scan, "request_timeout_ms": 3000, **acq},
            "points": [{"tag_id": f"studios.{sid}.{n}", "address": a, "data_type": dt} for n, a, dt in points]}


def test_video_sources_through_the_platform():
    async def run():
        async with Stack() as s:
            _, cat = await s.call("GET", f"{s.base}/api/catalog", "t-view")
            cam = next(t for t in cat["types"] if t["id"] == "cam")
            med = next(t for t in cat["types"] if t["id"] == "med")
            assert {p["connector"] for p in cam["protocols"]} >= {"srt", "gigevision", "webrtc"} and "dicom" in {p["connector"] for p in med["protocols"]}
            assert all(p["status"] == "available" for p in cam["protocols"] + med["protocols"] if p["connector"] in TYPES), cam["protocols"]

            # SRT: an encrypted caller stream and a sender that calls the edge node
            await s.secret("srt-pass", "Studio-A-2026")
            lport = free_udp()
            srt = base("srt", "contribution", {"streams": [{"id": "studio-a", "host": "127.0.0.1", "port": s.enc.port, "passphrase_ref": "srt-pass", "key_length": 32},
                                                           {"id": "ob-van", "mode": "listener", "bind_host": "127.0.0.1", "port": lport, "allowed_senders": ["127.0.0.1/32"]}]},
                       [("a-res", {"stream": "studio-a", "metric": "resolution"}, "string"), ("a-rtt", {"stream": "studio-a", "metric": "rtt_ms"}, "float"),
                        ("a-enc", {"stream": "studio-a", "metric": "encrypted"}, "bool"), ("ob-res", {"stream": "ob-van", "metric": "resolution"}, "string")])
            st, res = await s.call("POST", f"{s.base}/api/sources-test", "t-eng", srt)
            assert st == 200 and res["result"]["devices"][0]["ok"] and res["result"]["devices"][0]["info"]["resolution"] == "1920x1080", res
            assert (await s.call("POST", f"{s.base}/api/sources", "t-eng", srt))[0] == 201
            van = await srt_source.SrtSource(mode="caller", peer=("127.0.0.1", lport), width=1280, height=720).start()
            good = await s.good_values("contribution", 4)
            assert good["studios.contribution.a-res"] == "1920x1080" and good["studios.contribution.a-enc"] is True
            assert good["studios.contribution.ob-res"] == "1280x720"
            await van.stop()

            # GigE Vision: features and the multicast stream
            gv = base("gigevision", "line3", {"cameras": [{"id": "cam-top", "host": "127.0.0.1", "port": s.cam.port,
                                                          "stream": {"group": GROUP, "port": s.gport}}]},
                      [("temp", {"camera": "cam-top", "feature": "DeviceTemperature"}, "float"), ("fps", {"camera": "cam-top", "stream": "fps"}, "float"),
                       ("control", {"camera": "cam-top", "info": "control"}, "string")], stream_window_s=3)
            st, res = await s.call("POST", f"{s.base}/api/sources-browse", "t-eng", {"config": gv, "path": "cam-top/DeviceControl"})
            assert res.get("ok") and any(i["name"] == "Device temperature" for i in res["result"]["items"]), res
            assert (await s.call("POST", f"{s.base}/api/sources", "t-eng", gv))[0] == 201
            good = await s.good_values("line3", 3)
            assert 18 < good["studios.line3.fps"] < 22 and good["studios.line3.control"] == "controlled"

            # DICOM: counts from the PACS, and the receiver counting what a modality sends
            rx = s.rx_port
            dc = base("dicom", "radiology", {"ae_title": "OPCARE_DAQ", "nodes": [{"id": "pacs", "host": "127.0.0.1", "port": s.pacs.port, "called_ae": "PACS_MAIN"}],
                                             "time_zone": "UTC", "receiver": {"bind_host": "127.0.0.1", "port": rx, "ae_title": "OPCARE_RX",
                                                                              "allowed_callers": [{"host": "127.0.0.1", "ae_title": "CT01"}]}},
                      [("ct-today", {"node": "pacs", "query": {"model": "study", "match": {"StudyDate": "today", "ModalitiesInStudy": "CT"}}}, "int"),
                       ("wl-ct01", {"node": "pacs", "query": {"model": "worklist", "match": {"ScheduledStationAETitle": "CT01"}}}, "int"),
                       ("rx-ct", {"receiver": "images_today", "modality": "CT"}, "int")], scan=10000, receiver_publish_ms=1000)
            st, res = await s.call("POST", f"{s.base}/api/sources-test", "t-eng", dc)
            assert st == 200 and res["result"]["devices"][0]["info"]["studies_today"] == 22, res
            assert (await s.call("POST", f"{s.base}/api/sources", "t-eng", dc))[0] == 201
            before = (await s.good_values("radiology", 3))["studios.radiology.rx-ct"]     # today's count is kept in /data across runs
            assert await dicom_node.send_images("127.0.0.1", rx, "CT01", "OPCARE_RX", count=7, modality="CT") == [0] * 7
            good = await s.good_values("radiology", 3)
            assert good["studios.radiology.ct-today"] == 6 and good["studios.radiology.wl-ct01"] == 5
            for _ in range(50):
                good = await s.good_values("radiology", 3)
                if good["studios.radiology.rx-ct"] == before + 7:
                    break
                await asyncio.sleep(0.2)
            assert good["studios.radiology.rx-ct"] == before + 7
            _, tags = await s.call("GET", f"{s.base}/api/tags?source=radiology", "t-view")
            assert "PATIENT" not in json.dumps(tags).upper()

            # WebRTC: a WHEP stream with a bearer token
            await s.secret("whep-token", "whep-2026")
            wr = base("webrtc", "gates", {"endpoints": [{"id": "gate-1", "url": f"{s.media.url}/whep/gate1", "token_ref": "whep-token"}]},
                      [("res", {"endpoint": "gate-1", "metric": "resolution"}, "string"), ("fps", {"endpoint": "gate-1", "metric": "video_fps"}, "float"),
                       ("codec", {"endpoint": "gate-1", "metric": "video_codec"}, "string")], stream_window_s=3)
            assert (await s.call("POST", f"{s.base}/api/sources", "t-eng", wr))[0] == 201
            good = await s.good_values("gates", 3)
            assert good["studios.gates.res"] == "1280x720" and good["studios.gates.codec"] == "H264" and 20 < good["studios.gates.fps"] < 30

            assert s.cam.writes == [] and s.enc.received_data == 0 and set(s.pacs.commands) <= {"C-ECHO-RQ", "C-FIND-RQ", "C-CANCEL-RQ"}
            assert {m for m, _ in s.media.requests} <= {"POST", "DELETE"}
    asyncio.run(run())


def test_screens_create_video_sources_in_a_browser():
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

            await start("Video & Cameras", "SRT streams", "Studio A encoder")
            await test_ok("1920x1080")
            await pg.click("#next")
            await pg.click("#discover")
            await browse_open("studio-a")
            await browse_add("Round-trip time")
            await save(2)

            await start("Video & Cameras", "GigE Vision", "Line 3 cameras")
            await test_ok("OV-GE1300")
            await pg.click("#next")
            await pg.click("#discover")
            await browse_open("cam-top")
            await browse_open("DeviceControl")
            await browse_add("Device temperature")
            await save(2)

            await start("Medical & Clinical", "DICOM", "Radiology")
            await test_ok("C-ECHO")
            await pg.click("#next")
            await pg.click("#discover")
            await browse_open("pacs")
            await browse_add("CT studies today")
            await save(2)

            await start("Video & Cameras", "WebRTC (WHEP)", "Port gate cameras")
            await test_ok("H264")
            await pg.click("#next")
            await pg.click("#discover")
            await browse_open("gate-1")
            await browse_add("Frames per second")
            await save(2)
            await browser.close()
            assert errors == [], errors
    asyncio.run(run())
