"""Camera connector tests: unit tests (SPS, SDP, Digest, events, discovery) and end-to-end runs against
tools/simulators/onvif_camera.py (our ONVIF / RTSP code in the camera role), with every published message checked
against the schemas. Two independent opponents run when available (CI job "camera-interop"), both test-only and
never part of the product:
  - OPCARE_CAMERA_MEDIAMTX: path to mediamtx (MIT); ffmpeg on PATH publishes H.264 and H.265 test streams to it and the
    connector checks them over RTSP;
  - OPCARE_CAMERA_ONVIF_PY: a Python with onvif-zeep-async (MIT), which checks that the simulated camera speaks ONVIF
    as real clients expect.

Run from the repository root:  python -m pytest connectors/camera/tests -q
"""
import asyncio
import json
import os
import pathlib
import shutil
import socket
import subprocess
import sys
import time

ROOT = pathlib.Path(__file__).resolve().parents[3]
for p in ("connectors/sdk-python", "connectors/camera", "tools/simulators"):
    sys.path.insert(0, str(ROOT / p))

import pytest  # noqa: E402

from opcare_connector_sdk import ALLOW, ConnectorError, ReadOnlyGuard  # noqa: E402
from opcare_connector_sdk.testing import Harness  # noqa: E402
from camera_connector import CameraConnector  # noqa: E402
from camera_connector import discovery, h26x, http, onvif, rtsp  # noqa: E402
from onvif_camera import OnvifCamera, h264_sps  # noqa: E402

SITE = "hq-cairo"
H265_SPS = "420101016000000300900000030000030078a003c08010e596566924caf0168080000003008000000c84"   # x265 1920x1080
H264_SPS = "6764001eacd940b0126c0440000003004000000c83c58b6580"                                      # x264 High 704x576


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


# ===================================================================== unit tests
def test_parameter_sets_sdp_and_digest(monkeypatch):
    assert h26x.h265_sps(bytes.fromhex(H265_SPS)) == {"codec": "H.265", "width": 1920, "height": 1080, "profile": "Main", "level": "4"}
    assert h26x.h264_sps(bytes.fromhex(H264_SPS)) == {"codec": "H.264", "width": 704, "height": 576, "profile": "High", "level": "3"}
    for w, h in ((1920, 1080), (1280, 720), (2560, 1440), (3840, 2160), (640, 360), (704, 576)):
        info = h26x.h264_sps(h264_sps(w, h))                 # cropping and emulation prevention included
        assert (info["width"], info["height"], info["profile"]) == (w, h, "Main")
    assert h26x.unescape(bytes.fromhex("0000030100000302")) == bytes.fromhex("000001000002")
    with pytest.raises(h26x.SpsError):
        h26x.h264_sps(bytes([0x68, 0xCE]))
    sdp = ("v=0\r\ns=cam\r\na=control:*\r\nm=video 0 RTP/AVP 96\r\na=rtpmap:96 H264/90000\r\n"
           "a=fmtp:96 packetization-mode=1; sprop-parameter-sets=Z2QAHqzZQLASbARAAAADAEAAAAyDxYtlgA==,aOvjyyLA\r\n"
           "a=control:trackID=1\r\nm=audio 0 RTP/AVP 97\r\na=rtpmap:97 MPEG4-GENERIC/16000/1\r\na=control:rtsp://10.0.0.5/a\r\n")
    tracks = rtsp.parse_sdp(sdp, "rtsp://10.0.0.5:554/live/")
    assert tracks[0].control == "rtsp://10.0.0.5:554/live/trackID=1" and tracks[1].control == "rtsp://10.0.0.5/a"
    assert rtsp.sps_from_fmtp(tracks[0])["width"] == 704 and tracks[1].encoding == "MPEG4-GENERIC"
    assert rtsp.strip_credentials("rtsp://admin:p%40ss@10.0.0.5:554/s1") == ("rtsp://10.0.0.5:554/s1", "admin", "p@ss")
    # RFC 2617 3.5 example
    monkeypatch.setattr(http.os, "urandom", lambda n: bytes.fromhex("0a4f113b"))
    d = http.DigestAuth("Mufasa", "Circle Of Life", {"realm": "testrealm@host.com", "nonce": "dcd98b7102dd2f0e8b11d0f600bfb0c093",
                                                     "qop": "auth,auth-int", "opaque": "5ccc069c403ebaf9f0171e9517f40e41"})
    assert 'response="6629fae49393a05397450978507c4ef1"' in d.header("GET", "/dir/index.html")
    scheme, params = http.parse_challenge('Digest realm="cam", nonce="ab,c", qop="auth", algorithm=MD5')
    assert scheme == "digest" and params["nonce"] == "ab,c" and params["algorithm"] == "MD5"


def test_onvif_xml_events_and_discovery():
    assert onvif.topic_path("tns1:RuleEngine/CellMotionDetector/Motion") == "tns1:RuleEngine/CellMotionDetector/Motion"
    assert onvif.topic_path("ns2:VideoSource/ns2:MotionAlarm") == "tns1:VideoSource/MotionAlarm"
    assert onvif.Event("t", None, "Changed", {}, {"IsMotion": "true"}).value is True
    assert onvif.Event("t", None, "Changed", {}, {"LogicalState": "0"}).value is False
    assert onvif.parse_duration("PT1M30S") == 90
    with pytest.raises(ConnectorError):
        onvif.parse_xml(b'<?xml version="1.0"?><!DOCTYPE x [<!ENTITY a "aaaa">]><x>&a;</x>')
    token = onvif.security_header("admin", "pw")
    assert "PasswordDigest" in token and "<wsse:Username>admin</wsse:Username>" in token
    cam = OnvifCamera(name="Gate 1", model="DS-2CD", manufacturer="Hik")
    cam.http_port = 8080
    found = discovery.parse_matches(cam._probe_match("uuid:1"))
    assert found == [{"host": "127.0.0.1", "port": 8080, "xaddrs": ["http://127.0.0.1:8080/onvif/device_service"],
                      "name": "Gate 1", "hardware": "DS-2CD", "manufacturer": "Hik", "location": None}]
    assert b"NetworkVideoTransmitter" in discovery.probe_message("x")


def test_only_allowed_requests_exist_and_guard_blocks_others():
    for mod in (onvif, rtsp, discovery, http):
        for name in ("reboot", "factory", "firmware", "relay", "move", "preset", "announce", "record", "set_"):
            assert not any(name in n.lower() for n in dir(mod) if callable(getattr(mod, n)) and not n.startswith("_")), (mod, name)

    async def run():
        blocked = []
        g = ReadOnlyGuard("camera", ALLOW["camera"], on_block=blocked.append)
        c = onvif.OnvifClient("127.0.0.1", free_port(), g)
        for op in ("SystemReboot", "SetSystemFactoryDefault", "ContinuousMove", "SetRelayOutputState", "SetVideoEncoderConfiguration",
                   "CreateUsers", "DeleteProfile", "UpgradeSystemFirmware"):
            with pytest.raises(ConnectorError) as e:
                await c.call(c.device_url, op, f"<tds:{op}/>")
            assert e.value.code == "OP_FORBIDDEN"
        r = rtsp.RtspClient(f"rtsp://127.0.0.1:{free_port()}/s", g)
        for m in ("ANNOUNCE", "RECORD", "SET_PARAMETER"):
            with pytest.raises(ConnectorError):
                await r.request(m, r.url)
        assert blocked == ["SystemReboot", "SetSystemFactoryDefault", "ContinuousMove", "SetRelayOutputState",
                           "SetVideoEncoderConfiguration", "CreateUsers", "DeleteProfile", "UpgradeSystemFirmware",
                           "RTSP_ANNOUNCE", "RTSP_RECORD", "RTSP_SET_PARAMETER"]
    asyncio.run(run())


# ===================================================================== end to end with the simulated camera
POINTS = [("online", "online", None, "bool"), ("fps", "fps", None, "float"), ("kbps", "bitrate_kbps", None, "float"),
          ("res", "resolution", None, "string"), ("codec", "codec", None, "string"),
          ("motion", "onvif_event", "tns1:VideoSource/MotionAlarm", "bool"),
          ("cell", "onvif_event", "tns1:RuleEngine/CellMotionDetector/Motion", "bool"),
          ("input", "onvif_event", "tns1:Device/Trigger/DigitalInput", "string")]


def cfg(cam: OnvifCamera, onvif_on=True, points=POINTS, conn=None, acq=None):
    return {"spec": "1.0", "revision": 1, "site": SITE, "source_id": "src-test", "type": "camera", "name": "Gate 1 camera",
            "enabled": True,
            "connection": {"host": "127.0.0.1", "onvif_port": cam.http_port, "onvif": onvif_on, "username": "admin",
                           "password_ref": "cam-pw", **({} if onvif_on else {"rtsp_url": cam.rtsp_url}), **(conn or {})},
            "acquisition": {"batch_max_ms": 100, "default_scan_ms": 1500, "stream_sample_s": 1, "request_timeout_ms": 3000, **(acq or {})},
            "points": [{"tag_id": f"hq-cairo.gate1.{t}", "address": {"metric": m, **({"topic": tp} if tp else {})}, "data_type": d}
                       for t, m, tp, d in points]}


def test_end_to_end_onvif_events_stream_health_outage_and_schemas():
    async def run():
        cam = OnvifCamera(name="Gate 1", fps=12.5, bitrate_kbps=1024)
        await cam.start()
        conn = CameraConnector()
        conn.discovery_target = ("127.0.0.1", cam.discovery_port)
        async with Harness(conn, site=SITE, secrets={"cam-pw": "admin"}) as h:
            h.config(cfg(cam))
            await h.wait_for(lambda: h.rt.state == "running", what="running")
            await h.wait_for(lambda: len(h.mq.latest()) == 8, timeout=10, what="8 tags")
            v = h.mq.latest()
            assert v["hq-cairo.gate1.online"]["v"] is True and v["hq-cairo.gate1.fps"]["v"] == pytest.approx(12.5)
            assert 900 < v["hq-cairo.gate1.kbps"]["v"] < 1200 and v["hq-cairo.gate1.res"]["v"] == "1920x1080"
            assert v["hq-cairo.gate1.codec"]["v"] == "H.264" and v["hq-cairo.gate1.motion"]["v"] is False
            assert v["hq-cairo.gate1.input"]["v"] == "false"
            cam.event("tns1:VideoSource/MotionAlarm", True)
            await h.wait_for(lambda: h.mq.latest()["hq-cairo.gate1.motion"]["v"] is True, what="motion")
            assert h.mq.latest()["hq-cairo.gate1.motion"]["ts"].startswith(time.strftime("%Y-%m-%dT", time.gmtime()))
            cam.event("tns1:RuleEngine/CellMotionDetector/Motion", True)
            await h.wait_for(lambda: h.mq.latest()["hq-cairo.gate1.cell"]["v"] is True, what="cell motion")

            res = (await h.admin("read_now", {"tag_ids": ["hq-cairo.gate1.res", "hq-cairo.gate1.motion"],
                                              "addresses": [{"address": {"metric": "fps"}}]}))["result"]
            assert [(x["v"], x["q"]) for x in res["values"]] == [("1920x1080", 192), (True, 192), (12.5, 192)]
            t = (await h.admin("test_connection", {}))["result"]["devices"][0]
            assert t["ok"] and t["info"]["manufacturer"] == "Opcare" and t["info"]["resolution"] == "1920x1080"
            assert t["info"]["profiles"] == 2 and t["info"]["event_topics"] == 4 and "admin" not in t["info"]["stream_uri"]
            found = (await h.admin("browse", {"listen_s": 1}))["result"]["items"]
            assert found[0]["path"] == f"127.0.0.1:{cam.http_port}" and found[0]["name"] == "Gate 1 (127.0.0.1)"
            items = (await h.admin("browse", {"path": found[0]["path"]}))["result"]["items"]
            assert [i["name"] for i in items[:5]] == ["Online", "Frames per second", "Bitrate (kbit/s)", "Resolution", "Codec"]
            assert {i["address"]["topic"] for i in items if i["kind"] == "variable" and i["address"]["metric"] == "onvif_event"} == \
                {"tns1:VideoSource/MotionAlarm", "tns1:RuleEngine/CellMotionDetector/Motion",
                 "tns1:VideoSource/ImageTooBlurry/ImagingService", "tns1:Device/Trigger/DigitalInput"}
            prof = next(i for i in items if i["kind"] == "object")
            assert prof["info"]["resolution"] == "1920x1080" and prof["info"]["used"] is True

            # the stream goes down: online = false, the other stream metrics 24; then back
            cam.stream_up = False
            await h.wait_for(lambda: h.mq.latest()["hq-cairo.gate1.online"]["v"] is False, timeout=10, what="offline")
            assert h.mq.latest()["hq-cairo.gate1.fps"]["q"] == 24
            cam.stream_up = True
            await h.wait_for(lambda: h.mq.latest()["hq-cairo.gate1.online"]["v"] is True and
                             h.mq.latest()["hq-cairo.gate1.fps"]["q"] == 192, timeout=15, what="back online")
            assert h.schema_errors() == []
        await cam.stop()
        assert set(cam.requests) <= ALLOW["camera"] | {"RTSP_OPTIONS"}, set(cam.requests)
        assert "Unsubscribe" in cam.requests and cam.playing == 0
    asyncio.run(run())


def test_rtsp_only_in_band_parameter_sets_http_digest_auth_errors_and_validation():
    async def run():
        cam = OnvifCamera(http_digest=True, sprop=False, width=1280, height=720, fps=30)
        await cam.start()
        pts = POINTS[:5]
        async with Harness(CameraConnector(), site=SITE, secrets={"cam-pw": "admin"}) as h:
            h.config(cfg(cam, onvif_on=False, points=pts))
            await h.wait_for(lambda: len(h.mq.latest()) == 5, timeout=10, what="5 tags without ONVIF")
            # a slow machine (Windows CI) can miss the first stream sample: wait for a complete one
            await h.wait_for(lambda: h.mq.latest()["hq-cairo.gate1.res"].get("v") == "1280x720", timeout=20, what="stream details")
            v = h.mq.latest()
            assert v["hq-cairo.gate1.res"]["v"] == "1280x720" and v["hq-cairo.gate1.fps"]["v"] == pytest.approx(30)
            assert h.schema_errors() == []
        # ONVIF with HTTP Digest
        t = (await CameraConnector_with({"cam-pw": "admin"}).test_connection(cfg(cam, points=pts)))["devices"][0]
        assert t["ok"] and t["info"]["model"] == "SIM-CAM 4K"
        # wrong password: 0 with AUTH
        async with Harness(CameraConnector(), site=SITE, secrets={"cam-pw": "wrong"}) as h:
            h.config(cfg(cam, points=pts))
            await h.wait_for(lambda: len(h.mq.latest()) == 5, timeout=10, what="auth error values")
            assert all(x["q"] == 0 and x["f"] == ["AUTH"] for x in h.mq.latest().values())
            assert h.schema_errors() == []
        await cam.stop()
        assert set(cam.requests) <= ALLOW["camera"]
        bad = cfg(cam, onvif_on=False, points=[("x", "onvif_event", "tns1:VideoSource/MotionAlarm", "bool"), ("y", "fps", None, "string"),
                                                ("z", "online", None, "bool"), ("z2", "online", None, "bool")],
                  conn={"rtsp_transport": "udp"})
        errs = await CameraConnector().validate(bad)
        assert any("'udp' is not supported" in e for e in errs) and any("need connection.onvif" in e for e in errs)
        assert any("cannot be 'string'" in e for e in errs) and any("already tag" in e for e in errs)
        missing = (await CameraConnector().test_connection(cfg(OnvifCamera(), onvif_on=False, points=pts)
                                                           | {"connection": {"host": "127.0.0.1", "onvif": False,
                                                                             "rtsp_url": f"rtsp://127.0.0.1:{free_port()}/x"}}))["devices"][0]
        assert missing["error"]["code"] == "CONN_REFUSED"
    asyncio.run(run())


def CameraConnector_with(secrets: dict) -> CameraConnector:
    c = CameraConnector()
    c.secret = lambda name: secrets[name]
    return c


# ===================================================================== independent opponents (CI: camera-interop)
def test_interop_rtsp_with_mediamtx_and_ffmpeg():
    mediamtx = os.environ.get("OPCARE_CAMERA_MEDIAMTX")
    if not mediamtx or not shutil.which("ffmpeg"):
        pytest.skip("OPCARE_CAMERA_MEDIAMTX not set or ffmpeg missing (the CI interop job provides both)")
    port = free_port()
    env = {**os.environ, "MTX_RTSPADDRESS": f"127.0.0.1:{port}", "MTX_RTMP": "no", "MTX_HLS": "no", "MTX_WEBRTC": "no",
           "MTX_SRT": "no", "MTX_API": "no"}
    server = subprocess.Popen([mediamtx], env=env, cwd=pathlib.Path(mediamtx).parent, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    pubs = []
    try:
        time.sleep(1.0)
        for path, size, codec in (("h264", "1280x720", ["-c:v", "libx264", "-pix_fmt", "yuv420p"]),
                                  ("h265", "1920x1080", ["-c:v", "libx265", "-pix_fmt", "yuv420p", "-x265-params", "log-level=error"])):
            pubs.append(subprocess.Popen(["ffmpeg", "-hide_banner", "-loglevel", "error", "-re", "-f", "lavfi", "-i",
                                          f"testsrc=size={size}:rate=25", *codec, "-preset", "ultrafast", "-g", "25", "-b:v", "1200k",
                                          "-f", "rtsp", "-rtsp_transport", "tcp", f"rtsp://127.0.0.1:{port}/{path}"],
                                         stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL))
        time.sleep(4.0)

        async def run():
            for path, res, codec in (("h264", "1280x720", "H.264"), ("h265", "1920x1080", "H.265")):
                conf = {"spec": "1.0", "revision": 1, "site": SITE, "source_id": "src-test", "type": "camera", "name": path,
                        "enabled": True, "connection": {"host": "127.0.0.1", "onvif": False, "rtsp_url": f"rtsp://127.0.0.1:{port}/{path}"},
                        "acquisition": {"batch_max_ms": 100, "default_scan_ms": 5000, "stream_sample_s": 3},
                        "points": [{"tag_id": f"hq-cairo.{path}.{m.replace('_', '-')}", "address": {"metric": m}, "data_type": d}
                                   for m, d in (("online", "bool"), ("fps", "float"), ("bitrate_kbps", "float"), ("resolution", "string"), ("codec", "string"))]}
                async with Harness(CameraConnector(), site=SITE) as h:
                    h.config(conf)
                    try:
                        await h.wait_for(lambda: len(h.mq.latest()) == 5, timeout=15, what=f"{path} stream health")
                    except AssertionError:
                        raise AssertionError(f"{path}: {h.mq.latest()} {[e.get('message') for e in h.mq.msgs('event')]} "
                                             f"{(await h.admin('get_diagnostics'))['result']}")
                    v = {k.rsplit(".", 1)[1].replace("-", "_"): x["v"] for k, x in h.mq.latest().items()}
                    assert v["online"] is True and v["resolution"] == res and v["codec"] == codec, v
                    # ffmpeg encodes 1080p live on a two-core runner: under load it delivers fewer than its 25 frames a
                    # second, and the connector rightly measures what arrives, so the floor is generous, the ceiling not
                    assert 17 <= v["fps"] <= 26.5 and 200 < v["bitrate_kbps"] < 3000, v
                    assert h.schema_errors() == []
        asyncio.run(run())
    finally:
        for p in pubs:
            p.terminate()
        server.terminate()
        server.wait(10)


def test_interop_simulated_camera_with_onvif_zeep_async():
    py = os.environ.get("OPCARE_CAMERA_ONVIF_PY")
    if not py:
        pytest.skip("OPCARE_CAMERA_ONVIF_PY not set (the CI interop job sets it to a Python with onvif-zeep-async)")

    async def run():
        cam = OnvifCamera(name="Gate 1")
        await cam.start()
        try:
            proc = await asyncio.create_subprocess_exec(py, str(ROOT / "tools/interop/onvif_zeep_check.py"), "127.0.0.1",
                                                        str(cam.http_port), "admin", "admin", stdout=asyncio.subprocess.PIPE,
                                                        stderr=asyncio.subprocess.DEVNULL)
            out, _ = await asyncio.wait_for(proc.communicate(), 90)
            got = json.loads(out.decode().strip().splitlines()[-1])
            assert proc.returncode == 0, got
            assert got["manufacturer"] == "Opcare" and got["profiles"][0] == ["main", "H264", 1920, 1080]
            assert got["stream_uri"] == cam.rtsp_url and got["topic_set"] is True
            assert got["initial_messages"] == sorted(["tns1:VideoSource/MotionAlarm", "tns1:RuleEngine/CellMotionDetector/Motion",
                                                      "tns1:VideoSource/ImageTooBlurry/ImagingService", "tns1:Device/Trigger/DigitalInput"])
        finally:
            await cam.stop()
    asyncio.run(run())
