"""GigE Vision connector tests (spec 15.56): GVCP, the GenICam node map and formulas, the passive GVSP monitor, and a
simulated camera watched through the connector while a vision application controls it — identity, features (converter,
swiss knife, enumeration, masked bits, struct entries), control changes, the multicast stream with loss, exclusive
access, browse, discovery, and that the connector never writes, takes control or asks for resends.

Independent implementations, when present (CI): Aravis — the connector reads the arv-fake-gv-camera (its own GenICam
XML, single-register READREG) and the Aravis client (arv-camera-test) controls and streams from our simulated camera
while the connector watches (OPCARE_ARAVIS_FAKE, OPCARE_ARAVIS_TEST = paths).

Run from the repository root:  python -m pytest connectors/gigevision/tests -q
"""
import asyncio
import os
import pathlib
import socket
import struct
import subprocess
import sys

ROOT = pathlib.Path(__file__).resolve().parents[3]
for p in ("connectors/sdk-python", "connectors/gigevision", "tools/simulators"):
    sys.path.insert(0, str(ROOT / p))

import pytest  # noqa: E402

import gige_camera as SIM  # noqa: E402
from gigevision_connector import GigEVisionConnector  # noqa: E402
from gigevision_connector import gvsp  # noqa: E402
from gigevision_connector.genicam import GenicamError, NodeMap, Reader, evaluate  # noqa: E402
from gigevision_connector.gvcp import GvcpClient, GvcpError  # noqa: E402
from opcare_connector_sdk import ALLOW  # noqa: E402
from opcare_connector_sdk.testing import Harness  # noqa: E402

SITE = "site-a"
GROUP = "239.192.40.7"
UNICAST = "127.0.0.1"          # the stream sent to the edge node's own address: works on every test machine (multicast on loopback does not)


def free_udp() -> int:
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    s.bind(("127.0.0.1", 0))
    port = s.getsockname()[1]
    s.close()
    return port


def config(cameras: list[dict], points: list[tuple], scan: int = 500, **conn) -> dict:
    return {"spec": "1.0", "revision": 1, "site": SITE, "source_id": "src-test", "type": "gigevision", "name": "GigE", "enabled": True,
            "connection": {"cameras": cameras, "timeout_ms": 500, "retries": 1, **conn},
            "acquisition": {"default_scan_ms": scan, "batch_max_ms": 100, "integrity_s": 0, "stream_window_s": 3},
            "points": [{"tag_id": f"{SITE}.{t}", "address": a, "data_type": dt} for t, a, dt in points]}


def vals(h) -> dict:
    return {k.split(".", 1)[1]: v for k, v in h.mq.latest().items()}


def test_formulas_and_nodemap():
    assert evaluate("W * H * ((PF >> 16) & 0xFF) / 8", {"W": 1280, "H": 1024, "PF": 0x01080001}, integer=True) == 1310720
    assert evaluate("(HI << 32) | LO", {"HI": 1, "LO": 2}) == 4294967298
    assert evaluate("X > 10 ? X - 10 : 0", {"X": 15}) == 5 and evaluate("2 ** 3 ** 2", {}) == 512 and evaluate("-2 ** 2", {}) == -4
    assert evaluate("(A = 1) && (B <> 2) || 0", {"A": 1, "B": 3}) == 1 and evaluate("ABS(-3.5) + TRUNC(2.7) + SGN(-4)", {}) == 4.5
    assert evaluate("7 / 2", {}, integer=True) == 3 and evaluate("7 / 2", {}) == 3.5 and evaluate("-7 % 3", {}) == -1
    for bad in ("1 +", "(1", "FOO", "1 ? 2", "3 $ 4"):
        with pytest.raises(GenicamError):
            evaluate(bad, {})
    with pytest.raises(GenicamError):
        NodeMap(b'<?xml version="1.0"?><!DOCTYPE x [<!ENTITY e "boom">]><RegisterDescription/>')
    cam = SIM.GigeCamera(zipped=False)

    async def read(addr, n):
        b = cam.read_bytes(addr, n)
        if b is None:
            raise GvcpError("POINT_NOT_FOUND", "no register")
        return b

    async def run():
        nm = NodeMap(cam.xml_file)
        r = Reader(nm, read)
        assert (nm.vendor, nm.model) == ("Opcare Vision", "OV-GE1300")
        assert await r.get("DeviceTemperature") == 41.5 and await r.get("PayloadSize") == 320 * 240
        assert (await r.get("PixelFormat"))["entry"] == "Mono8" and await r.get("AcquisitionFrameRate") == 20.0
        assert await r.get("Gain") == 3.5 and await r.get("ExposureTime") == 8000.0 and await r.get("GevTimestampTickFrequency") == 10 ** 9
        assert await r.get("LineStatus1") is True and await r.get("LineStatus0") is False and await r.get("GevSCPSPacketSize") == 1400
        assert await r.get("DeviceStatusOverTemperature") == 0 and await r.get("DeviceID") == "OV21A0042"
        cam.status_flags, cam.temperature, cam.pixel_format = 0x1, -3.2, SIM.RGB8
        r.clear()
        assert await r.get("DeviceStatusOverTemperature") == 1 and await r.get("DeviceTemperature") == -3.2
        assert await r.get("PayloadSize") == 320 * 240 * 3 and (await r.get("PixelFormat"))["display"] == "RGB 8-bit"
        with pytest.raises(GenicamError):
            await r.get("NoSuchFeature")
        assert [n.name for n in nm.children("Root")][:3] == ["DeviceControl", "ImageFormatControl", "AcquisitionControl"]
    asyncio.run(run())


def test_gvsp_monitor_counts_frames_and_losses():
    mon = gvsp.StreamMonitor("10.0.0.9")

    def pkt(block, fmt, pid, body=b""):
        return struct.pack(">HHI", 0, block, (fmt << 24) | pid) + body
    leader = struct.pack(">HHQIIIIIHH", 0, 1, 0, 0x01080001, 640, 480, 0, 0, 0, 0)
    for block in (1, 2, 4):                                  # frame 3 never arrives; frame 4 loses packet 2
        mon.datagram_received(pkt(block, 1, 0, leader), ("10.0.0.9", 1))
        for pid in (1, 2, 3):
            if not (block == 4 and pid == 2):
                mon.datagram_received(pkt(block, 3, pid, b"\x00" * 1000), ("10.0.0.9", 1))
        mon.datagram_received(pkt(block, 2, 4, struct.pack(">HHI", 0, 1, 480)), ("10.0.0.9", 1))
    mon.datagram_received(pkt(5, 1, 0, leader), ("10.9.9.9", 1))      # not the camera: ignored
    m = mon.measure()
    assert (m["frames"], m["frames_incomplete"], m["frames_skipped"], m["packets_lost"]) == (3, 1, 1, 1)
    assert (m["width"], m["height"], m["pixel_format"], m["payload_type"], m["foreign_packets"]) == (640, 480, "Mono8", "image", 1)
    ext = gvsp.StreamMonitor(None)                             # extended IDs (GigE Vision 2.0): 64-bit block, 32-bit packet id
    ext.datagram_received(struct.pack(">HHIQI", 0, 0, 0x81000000, 2 ** 40, 0) + leader, ("1.2.3.4", 1))
    ext.datagram_received(struct.pack(">HHIQI", 0, 0, 0x82000000, 2 ** 40, 1) + struct.pack(">HHI", 0, 1, 480), ("1.2.3.4", 1))
    assert ext.measure()["frames"] == 1 and ext.measure()["frames_incomplete"] == 0


def test_camera_watched_through_the_connector():
    async def run():
        cam = await SIM.GigeCamera("127.0.0.1", 0, width=320, height=240, fps=25, loss=0.002).start()
        sport = free_udp()
        cams = [{"id": "line3-cam", "name": "Line 3 inspection", "host": "127.0.0.1", "port": cam.port,
                 "stream": {"group": UNICAST, "port": sport}}]
        pts = [("temp", {"camera": "line3-cam", "feature": "DeviceTemperature"}, "float"),
               ("over-temp", {"camera": "line3-cam", "feature": "DeviceStatusOverTemperature"}, "bool"),
               ("pixfmt", {"camera": "line3-cam", "feature": "PixelFormat"}, "string"),
               ("pixfmt-code", {"camera": "line3-cam", "feature": "PixelFormat"}, "int"),
               ("payload", {"camera": "line3-cam", "feature": "PayloadSize"}, "int"),
               ("gain", {"camera": "line3-cam", "feature": "Gain"}, "float"),
               ("acquiring", {"camera": "line3-cam", "feature": "AcquisitionStatus"}, "bool"),
               ("frame-counter", {"camera": "line3-cam", "feature": "FrameCounter"}, "int"),
               ("line1", {"camera": "line3-cam", "feature": "LineStatus1"}, "bool"),
               ("missing", {"camera": "line3-cam", "feature": "NoSuchFeature"}, "float"),
               ("ccp", {"camera": "line3-cam", "register": 0x0A00}, "int"),
               ("online", {"camera": "line3-cam", "info": "online"}, "bool"),
               ("serial", {"camera": "line3-cam", "info": "serial"}, "string"),
               ("control", {"camera": "line3-cam", "info": "control"}, "string"),
               ("controller", {"camera": "line3-cam", "info": "controller_ip"}, "string"),
               ("dest", {"camera": "line3-cam", "info": "stream_destination"}, "string"),
               ("fps", {"camera": "line3-cam", "stream": "fps"}, "float"),
               ("frames", {"camera": "line3-cam", "stream": "frames"}, "int"),
               ("incomplete", {"camera": "line3-cam", "stream": "frames_incomplete"}, "int"),
               ("lost", {"camera": "line3-cam", "stream": "packets_lost"}, "int"),
               ("mbps", {"camera": "line3-cam", "stream": "bandwidth_mbps"}, "float"),
               ("width", {"camera": "line3-cam", "stream": "width"}, "int"),
               ("streaming", {"camera": "line3-cam", "stream": "streaming"}, "bool"),
               ("format", {"camera": "line3-cam", "stream": "pixel_format"}, "string")]
        async with Harness(GigEVisionConnector(), site=SITE) as h:
            h.config(config(cams, pts))
            await h.wait_for(lambda: vals(h).get("serial", {}).get("v") == "OV21A0042", timeout=6, what="identity")
            v = {k: x.get("v") for k, x in vals(h).items()}
            assert v["online"] is True and v["control"] == "free" and v["acquiring"] is False and v["streaming"] is False
            assert v["temp"] == pytest.approx(41.5, abs=2.1) and v["pixfmt"] == "Mono8" and v["pixfmt-code"] == 0x01080001
            assert v["payload"] == 76800 and v["gain"] == 3.5 and v["line1"] is True and v["over-temp"] is False and v["ccp"] == 0
            assert vals(h)["missing"]["q"] == 4 and vals(h)["missing"]["f"] == ["NODE_NOT_FOUND"]
            # the vision application takes control and streams to the multicast group
            cam.start_streaming((UNICAST, sport), controller_ip="10.0.0.5")
            await h.wait_for(lambda: vals(h).get("frames", {}).get("v", 0) > 40 and vals(h)["control"]["v"] == "controlled", timeout=8,
                             what="stream and control")
            v = {k: x.get("v") for k, x in vals(h).items()}
            assert v["controller"] == "10.0.0.5" and v["dest"] == f"{UNICAST}:{sport}" and v["acquiring"] is True and v["streaming"] is True
            assert 20 < v["fps"] < 30 and v["width"] == 320 and v["format"] == "Mono8" and 10 < v["mbps"] < 25 and v["frame-counter"] > 0
            assert any(e["type"] == "gige.control" and e["attrs"]["to"] == "controlled" for e in h.mq.msgs("event"))
            await h.wait_for(lambda: vals(h)["lost"]["v"] > 0 and vals(h)["incomplete"]["v"] > 0, timeout=8, what="lost packets seen")
            cam.status_flags = 0x1
            await h.wait_for(lambda: vals(h)["over-temp"]["v"] is True, timeout=4, what="over-temperature flag")
            # browse: categories, features with samples, info and stream folders
            top = {i["path"]: i for i in (await h.admin("browse", {"path": "line3-cam"}))["result"]["items"]}
            assert {"line3-cam/_info", "line3-cam/_stream", "line3-cam/DeviceControl", "line3-cam/AnalogControl"} <= set(top)
            dc = {i["name"]: i for i in (await h.admin("browse", {"path": "line3-cam/DeviceControl"}))["result"]["items"]}
            assert dc["Device temperature"]["address"] == {"camera": "line3-cam", "feature": "DeviceTemperature"}
            assert dc["Device temperature"]["data_type"] == "float" and dc["Device temperature"]["info"]["unit"] == "C"
            acq = {i["name"]: i for i in (await h.admin("browse", {"path": "line3-cam/AcquisitionControl"}))["result"]["items"]}
            assert "AcquisitionStart" not in acq and acq["AcquisitionMode"]["info"]["sample"] == "Continuous"
            st = {i["name"]: i for i in (await h.admin("browse", {"path": "line3-cam/_stream"}))["result"]["items"]}
            assert st["width"]["info"]["sample"] == "320"
            r = (await h.admin("read_now", {"addresses": [{"address": {"camera": "line3-cam", "feature": "Width"}, "data_type": "int"}]}))["result"]
            assert r["values"][0]["v"] == 320
            t = (await h.admin("test_connection"))["result"]["devices"][0]
            assert t["ok"] and t["info"]["model"] == "OV-GE1300" and t["info"]["features_found"] == "9 of 10" and t["info"]["control"] == "controlled"
            # acquisition stops: stream down event, fps falls to 0
            cam.stop_streaming()
            await h.wait_for(lambda: vals(h)["streaming"]["v"] is False, timeout=6, what="stream stopped")
            assert any(e["type"] == "gige.stream_down" for e in h.mq.msgs("event"))
            # exclusive access: the camera refuses even reads -> online but values BAD with EXCLUSIVE_ACCESS
            cam.ccp = 1
            await h.wait_for(lambda: vals(h)["temp"]["q"] == 0, timeout=6, what="exclusive access")
            assert vals(h)["temp"]["f"] == ["EXCLUSIVE_ACCESS"] and vals(h)["online"]["v"] is True
            cam.release()
            await h.wait_for(lambda: vals(h)["temp"]["q"] == 192, timeout=8, what="readable again")
            assert h.schema_errors() == []
            d = (await h.admin("get_diagnostics"))["result"]["connector"]
            assert d["cameras"]["line3-cam"]["gvcp"]["multi_readreg"] is True and d["xml_loaded"] + d["xml_cached"] >= 1
        # monitor access only: the connector never wrote, never took control and never asked for a resend
        mine = {c for ip, c in cam.commands}
        assert cam.writes == [] and mine <= set(ALLOW["gigevision"]) and {"READREG", "READMEM"} <= mine
        await cam.stop()
    asyncio.run(run())


def test_errors_discovery_and_single_register_devices():
    async def run():
        cam = await SIM.GigeCamera("127.0.0.1", 0, multi_readreg=False, zipped=False, user_name="Dock Cam").start()
        c = GigEVisionConnector()
        c.discovery_target = ("127.0.0.1", cam.port)
        res = await c.test_connection(config([{"id": "a", "host": "127.0.0.1", "port": cam.port},
                                              {"id": "gone", "host": "127.0.0.1", "port": free_udp()}], []))
        a, gone = res["devices"]
        assert a["ok"] and a["info"]["genicam"].startswith("Opcare Vision OV-GE1300") and a["info"]["features"] > 40
        assert gone["error"]["code"] in ("CONN_TIMEOUT", "CONN_REFUSED")        # Windows reports the ICMP port-unreachable
        items = (await c.browse({"config": config([{"id": "other", "host": "10.9.9.9"}], []), "listen_s": 0.5}))["items"]
        found = [i for i in items if i["path"].startswith("discovered/")]
        assert found and found[0]["info"]["serial"] == "OV21A0042" and found[0]["device_entry"]["id"] == "dock-cam"
        cli = await GvcpClient("127.0.0.1", cam.port).open()
        assert (await cli.readregs([0x0A00, 0x0D04, 0x0938]))[1] == 1400 and cli.multi is False
        with pytest.raises(GvcpError) as e:
            await cli.readreg(0x7777770)
        assert e.value.code == "POINT_NOT_FOUND"
        cli.close()
        cam.ccp, cam.controller = 1, ("10.1.1.1", 0)
        res = await c.test_connection(config([{"id": "a", "host": "127.0.0.1", "port": cam.port}], []))
        assert res["devices"][0]["error"]["code"] == "DEVICE_BUSY"
        await cam.stop()
        errs = await c.validate(config([{"id": "a", "host": "h"}], [("x", {"camera": "a", "stream": "fps"}, "float"),
                                                                     ("y", {"camera": "b", "info": "online"}, "bool")]))
        assert any("need the camera's 'stream'" in e for e in errs) and any("no camera 'b'" in e for e in errs)
    asyncio.run(run())


def _multicast_loopback() -> bool:
    import struct as st
    try:
        r = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        r.bind(("", 0))
        r.setsockopt(socket.IPPROTO_IP, socket.IP_ADD_MEMBERSHIP, socket.inet_aton(GROUP) + socket.inet_aton("127.0.0.1"))
        r.settimeout(1)
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        s.setsockopt(socket.IPPROTO_IP, socket.IP_MULTICAST_IF, socket.inet_aton("127.0.0.1"))
        s.setsockopt(socket.IPPROTO_IP, socket.IP_MULTICAST_LOOP, 1)
        s.sendto(b"x", (GROUP, r.getsockname()[1]))
        ok = r.recv(8) == b"x"
        r.close()
        s.close()
        del st
        return ok
    except OSError:
        return False


@pytest.mark.skipif(not os.environ.get("OPCARE_MULTICAST") and not _multicast_loopback(), reason="no multicast on the loopback interface here")
def test_multicast_stream():
    async def run():
        cam = await SIM.GigeCamera("127.0.0.1", 0, width=160, height=120, fps=20).start()
        sport = free_udp()
        cams = [{"id": "c", "host": "127.0.0.1", "port": cam.port, "stream": {"group": GROUP, "port": sport, "interface": "127.0.0.1"}}]
        async with Harness(GigEVisionConnector(), site=SITE) as h:
            h.config(config(cams, [("fps", {"camera": "c", "stream": "fps"}, "float"), ("w", {"camera": "c", "stream": "width"}, "int")]))
            await asyncio.sleep(0.5)
            cam.start_streaming((GROUP, sport))
            await h.wait_for(lambda: vals(h).get("w", {}).get("v") == 160 and 15 < (vals(h)["fps"]["v"] or 0) < 25, timeout=8, what="multicast stream")
        assert cam.writes == []
        await cam.stop()
    asyncio.run(run())


# ---------------------------------------------------------------------------------------------- Aravis (independent)
FAKE, ARVTEST = os.environ.get("OPCARE_ARAVIS_FAKE"), os.environ.get("OPCARE_ARAVIS_TEST")


@pytest.mark.skipif(not FAKE, reason="needs arv-fake-gv-camera (OPCARE_ARAVIS_FAKE=path, CI)")
def test_aravis_fake_camera():
    proc = subprocess.Popen([FAKE, "-i", "127.0.0.1", "-s", "ARV-GV01"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)

    async def run():
        await asyncio.sleep(1.0)
        pts = [("vendor", {"camera": "arv", "feature": "DeviceVendorName"}, "string"),
               ("width", {"camera": "arv", "feature": "Width"}, "int"),
               ("pixfmt", {"camera": "arv", "feature": "PixelFormat"}, "string"),
               ("payload", {"camera": "arv", "feature": "PayloadSize"}, "int"),
               ("rate", {"camera": "arv", "feature": "AcquisitionFrameRate"}, "float"),
               ("exposure", {"camera": "arv", "feature": "ExposureTimeAbs"}, "float"),
               ("trigger", {"camera": "arv", "feature": "TriggerMode"}, "string"),
               ("serial", {"camera": "arv", "info": "serial"}, "string"),
               ("control", {"camera": "arv", "info": "control"}, "string")]
        async with Harness(GigEVisionConnector(), site=SITE) as h:
            h.config(config([{"id": "arv", "host": "127.0.0.1"}], pts))
            await h.wait_for(lambda: len(vals(h)) == len(pts), timeout=10, what="Aravis fake camera values")
            v = {k: x["v"] for k, x in vals(h).items()}
            assert v == {"vendor": "Aravis", "width": 512, "pixfmt": "Mono8", "payload": 262144, "rate": 25.0, "exposure": 10000.0,
                         "trigger": "Off", "serial": "ARV-GV01", "control": "free"}
            d = (await h.admin("get_diagnostics"))["result"]["connector"]
            assert d["cameras"]["arv"]["gvcp"]["multi_readreg"] is False           # Aravis' fake camera reads one register at a time
            top = {i["name"] for i in (await h.admin("browse", {"path": "arv"}))["result"]["items"]}
            assert {"DeviceControl", "ImageFormatControl", "AcquisitionControl"} <= top
    try:
        asyncio.run(run())
    finally:
        proc.kill()
        proc.wait()


@pytest.mark.skipif(not ARVTEST, reason="needs arv-camera-test (OPCARE_ARAVIS_TEST=path, CI)")
def test_aravis_controls_our_camera_while_the_connector_watches():
    async def run():
        cam = await SIM.GigeCamera("127.0.0.2", 3956, width=640, height=480, fps=15).start()
        pts = [("control", {"camera": "c", "info": "control"}, "string"), ("acq", {"camera": "c", "feature": "AcquisitionStatus"}, "bool"),
               ("frames", {"camera": "c", "feature": "FrameCounter"}, "int"), ("controller", {"camera": "c", "info": "controller_ip"}, "string")]
        async with Harness(GigEVisionConnector(), site=SITE) as h:
            h.config(config([{"id": "c", "host": "127.0.0.2"}], pts))
            await h.wait_for(lambda: vals(h).get("control", {}).get("v") == "free", timeout=6, what="free camera")
            arv = await asyncio.create_subprocess_exec(ARVTEST, "-n", "127.0.0.2", "-j", "never", "--no-packet-socket",
                                                       stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.STDOUT)
            try:
                await h.wait_for(lambda: vals(h)["control"]["v"] == "controlled" and vals(h)["acq"]["v"] is True and vals(h)["frames"]["v"] > 20,
                                 timeout=12, what="Aravis in control and acquiring")
                assert vals(h)["controller"]["v"] == "127.0.0.1"
            finally:
                arv.send_signal(2)
                out, _ = await asyncio.wait_for(arv.communicate(), 10)
            assert b"n_completed_buffers" in out
            done = int(out.split(b"n_completed_buffers")[1].split(b"=")[1].split()[0])
            assert done > 20, out[-2000:]
            await h.wait_for(lambda: vals(h)["control"]["v"] == "free", timeout=8, what="control released")
        await cam.stop()
    asyncio.run(run())
