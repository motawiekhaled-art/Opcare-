"""WebRTC connector tests (spec 15.58): STUN, SDP, SRTP (RFC 3711 vectors), DTLS 1.2 between our client and server
roles (with loss), RTP statistics and picture sizes, and a simulated WHEP media server watched through the connector —
codec, resolution, frame rate, bitrate, loss, jitter, timings, a stream that stops and comes back, a bearer token,
unknown streams, browse — and that the connector only POSTs its offer, DELETEs its session and never sends media.

Independent implementations, when present (CI): aiortc (OpenSSL DTLS, libsrtp, libvpx / libx264) serves WHEP with
H.264 and VP8 (OPCARE_AIORTC=1); MediaMTX (pion WebRTC) serves a stream published to it by ffmpeg over RTSP
(OPCARE_MEDIAMTX=path, OPCARE_FFMPEG=path).

Run from the repository root:  python -m pytest connectors/webrtc/tests -q
"""
import asyncio
import os
import pathlib
import socket
import struct
import subprocess
import sys
import tempfile
import time

ROOT = pathlib.Path(__file__).resolve().parents[3]
for p in ("connectors/sdk-python", "connectors/webrtc", "tools/simulators"):
    sys.path.insert(0, str(ROOT / p))

import pytest  # noqa: E402

import whep_server as SIM  # noqa: E402
from opcare_connector_sdk import ALLOW  # noqa: E402
from opcare_connector_sdk.testing import Harness  # noqa: E402
from webrtc_connector import WebRtcConnector  # noqa: E402
from webrtc_connector import dtls as D  # noqa: E402
from webrtc_connector import rtp as R  # noqa: E402
from webrtc_connector import sdp as SDP  # noqa: E402
from webrtc_connector import srtp as S  # noqa: E402
from webrtc_connector import stun  # noqa: E402

SITE = "site-a"
ALL = ["online", "receiving", "resolution", "video_codec", "video_fps", "video_bitrate_kbps", "video_packets_lost", "video_loss_pct",
       "video_jitter_ms", "video_freezes", "audio_codec", "audio_bitrate_kbps", "audio_loss_pct", "connect_ms", "ice_ms", "dtls_ms"]
TYPES = {"online": "bool", "receiving": "bool", "resolution": "string", "video_codec": "string", "audio_codec": "string",
         "video_packets_lost": "int", "video_freezes": "int"}


def free_tcp() -> int:
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    port = s.getsockname()[1]
    s.close()
    return port


def config(endpoints: list[dict], metrics=ALL, scan: int = 1000, **acq) -> dict:
    pts = [{"tag_id": f"{SITE}.{e['id']}.{m.replace('_', '-')}", "address": {"endpoint": e["id"], "metric": m}, "data_type": TYPES.get(m, "float")}
           for e in endpoints for m in metrics]
    return {"spec": "1.0", "revision": 1, "site": SITE, "source_id": "src-test", "type": "webrtc", "name": "WebRTC", "enabled": True,
            "connection": {"endpoints": endpoints, "timeout_ms": 5000},
            "acquisition": {"default_scan_ms": scan, "batch_max_ms": 100, "integrity_s": 0, "stream_window_s": 3, **acq}, "points": pts}


def vals(h, eid: str) -> dict:
    return {k.split(".")[-1].replace("-", "_"): v for k, v in h.mq.latest().items() if k.split(".")[1] == eid}


def test_stun_sdp_srtp():
    tid = stun.new_tid()
    msg = stun.build(stun.BINDING_REQUEST, tid, [(stun.USERNAME, b"abc:def"), (stun.PRIORITY, struct.pack(">I", 7)), (stun.USE_CANDIDATE, b"")], b"pw")
    p = stun.parse(msg)
    assert p["type"] == stun.BINDING_REQUEST and p["attrs"][stun.USERNAME] == b"abc:def" and stun.check_integrity(p, b"pw")
    assert not stun.check_integrity(p, b"other")
    for ip in ("10.1.2.3", "2001:db8::7"):
        assert stun.parse_xor_address(stun.xor_address(ip, 50000, tid), tid) == (ip, 50000)
    # RFC 5769 2.1 sample request: integrity and fingerprint as published
    sample = bytes.fromhex("000100582112a442b7e7a701bc34d686fa87dfae802200105354554e207465737420636c69656e74"
                           "002400046e0001ff80290008932ff9b151263b36000600096576746a3a68367659202020"
                           "000800149aeaa70cbfd8cb56781ef2b5b2d3f249c1b571a280280004e57a3bcf")
    assert stun.check_integrity(stun.parse(sample), b"VOkJxbRl1RmTxUk/WvJxBt")
    offer = SDP.build_offer("uf", "pw" * 6, "AA:BB", ["a=candidate:1 1 udp 2130706431 127.0.0.1 5000 typ host"], video_codecs=["VP8", "H264"])
    o = SDP.parse(offer)
    assert o["ice_ufrag"] == "uf" and o["fingerprint"] == "AA:BB" and o["setup"] == "actpass" and o["candidates"][0]["port"] == 5000
    assert [m["kind"] for m in o["media"]] == ["video", "audio"] and o["media"][0]["pts"][0] == 98 and o["media"][0]["direction"] == "recvonly"
    with pytest.raises(SDP.SdpError):
        SDP.parse("v=0\r\nm=video 9 UDP/TLS/RTP/SAVPF 96\r\n")
    mk, ms = bytes.fromhex("E1F97A0D3E018BE0D64FA32C06DE4139"), bytes.fromhex("0EC675AD498AFEEBB6960B3AABE6")      # RFC 3711 B.3
    assert S.derive(mk, ms, 0, 16).hex().upper() == "C61E7A93744F39EE10734AFE3FF7A087"
    assert S.derive(mk, ms, 1, 20).hex().upper() == "CEBE321F6FF7716B6FD4AB49AF256A156D38BAA4"
    a, b = S.Context(mk, ms), S.Context(mk, ms)
    for seq in list(range(65530, 65536)) + list(range(0, 6)):                  # the roll-over counter across 65535
        pkt = struct.pack(">BBHII", 0x80, 96, seq, seq * 3000, 0x1234) + os.urandom(80)
        assert b.unprotect_rtp(a.protect_rtp(pkt)) == pkt
    prot = a.protect_rtp(struct.pack(">BBHII", 0x80, 96, 7, 0, 0x1234) + b"x" * 40)
    with pytest.raises(S.SrtpError):
        b.unprotect_rtp(prot[:-1] + bytes([prot[-1] ^ 1]))
    b.unprotect_rtp(prot)
    with pytest.raises(S.SrtpError):
        b.unprotect_rtp(prot)                                                    # replay
    rtcp = struct.pack(">BBHI", 0x81, 201, 1, 0x1234) + os.urandom(24)
    assert b.unprotect_rtcp(a.protect_rtcp(rtcp)) == rtcp


def test_dtls_both_roles_with_loss():
    import random

    async def run(loss, groups):
        loop = asyncio.get_running_loop()
        ck, cc = D.make_certificate("client")
        sk, sc = D.make_certificate("server")
        c = s = None

        def to_s(d):
            if random.random() >= loss:
                loop.call_soon(lambda: s.feed(d))

        def to_c(d):
            if random.random() >= loss:
                loop.call_soon(lambda: c.feed(d))
        c = D.Dtls("client", to_s, ck, cc, D.fingerprint(sc))
        s = D.Dtls("server", to_c, sk, sc, D.fingerprint(cc))
        await asyncio.gather(c.handshake(15), asyncio.wait_for(asyncio.shield(s.done), 15))
        lk, ls, rk, rs = c.srtp_keys()
        assert (lk, ls, rk, rs) == (s.srtp_keys()[2], s.srtp_keys()[3], s.srtp_keys()[0], s.srtp_keys()[1])
        assert c.ems and c.group == D.X25519 and c.srtp_profile == D.SRTP_AES128_CM_SHA1_80
        # a wrong fingerprint is refused
        c2 = D.Dtls("client", to_s, ck, cc, "00:" * 31 + "00")
        s2 = D.Dtls("server", lambda d: loop.call_soon(lambda: c2.feed(d)), sk, sc, D.fingerprint(cc))
        s = s2
        with pytest.raises(D.DtlsError) as e:
            await c2.handshake(5)
        assert "fingerprint" in str(e.value)
        del groups
    random.seed(5)
    asyncio.run(run(0.0, None))
    asyncio.run(run(0.25, None))


def test_rtp_statistics_and_sizes():
    from onvif_camera import h264_sps
    st = R.StreamStats("video", "H264", 90000)
    sps = h264_sps(1280, 720)
    stap = b"\x18" + struct.pack(">H", len(sps)) + sps
    t0 = time.monotonic()
    seq = 65530
    for i in range(50):
        if i in (10, 11):                                            # two packets lost
            seq = (seq + 1) & 0xFFFF
            continue
        st.add({"seq": seq, "ts": i * 3600, "marker": 1, "payload": stap if i == 0 else b"\x41" + b"x" * 100}, now=t0 + i * 0.04)
        seq = (seq + 1) & 0xFFFF
    m = st.measure()
    assert (st.width, st.height) == (1280, 720) and m["packets_lost"] == 2 and st.expected == 50
    assert R._vp8_size(b"\x10" + bytes([0x50, 0, 0]) + b"\x9d\x01\x2a" + struct.pack("<HH", 640, 480)) == (640, 480)
    assert R._vp8_size(b"\x10" + bytes([0x51, 0, 0]) + b"\x9d\x01\x2a" + struct.pack("<HH", 640, 480)) is None     # not a key frame
    ss = bytes([0x02 | 0x08, 0x10 | 0x00]) + struct.pack(">HH", 1920, 1080)       # VP9: V bit, one spatial layer with sizes
    assert R._vp9_size(ss) == (1920, 1080)
    r = R.parse_rtp(struct.pack(">BBHII", 0x90, 0x60, 1, 2, 3) + struct.pack(">HH", 0xBEDE, 1) + b"\x10\xff\x00\x00" + b"payload")
    assert r["payload"] == b"payload" and r["pt"] == 96


def test_whep_endpoint_through_the_connector():
    async def run():
        srv = await SIM.WhepServer(token="whep-secret").start()
        cam = srv.add_stream("dock-cam", 1920, 1080, 25, 2500, loss=0.01)
        srv.add_stream("audio-only", 640, 360, 10, 200)
        eps = [{"id": "dock", "name": "Dock camera", "url": f"{srv.url}/whep/dock-cam", "token_ref": "tok"},
               {"id": "missing", "url": f"{srv.url}/whep/nothing-here", "token_ref": "tok"}]
        async with Harness(WebRtcConnector(), site=SITE, secrets={"tok": "whep-secret\n"}) as h:
            h.config(config(eps))
            await h.wait_for(lambda: vals(h, "dock").get("resolution", {}).get("v") == "1920x1080" and vals(h, "dock")["video_packets_lost"]["v"] > 0,
                             timeout=10, what="stream values")
            v = {k: x["v"] for k, x in vals(h, "dock").items()}
            assert v["online"] is True and v["receiving"] is True and v["video_codec"] == "H264" and v["audio_codec"] == "opus"
            assert 23 <= v["video_fps"] <= 26 and 1800 < v["video_bitrate_kbps"] < 3200 and 0 < v["video_loss_pct"] < 5
            assert 0 <= v["video_jitter_ms"] < 50 and v["video_freezes"] == 0 and 0 <= v["ice_ms"] <= v["dtls_ms"] <= v["connect_ms"] < 3000
            assert vals(h, "missing")["online"]["v"] is False
            t = (await h.admin("test_connection"))["result"]["devices"]
            assert t[0]["ok"] and t[0]["info"]["resolution"] == "1920x1080" and t[0]["info"]["srtp_profile"] == "SRTP_AES128_CM_HMAC_SHA1_80"
            assert t[0]["info"]["server"] == "opcare-whep-sim" and t[1]["error"]["code"] == "POINT_NOT_FOUND"
            items = {i["path"]: i for i in (await h.admin("browse", {"path": "dock"}))["result"]["items"]}
            assert items["dock/resolution"]["info"]["sample"] == "1920x1080" and items["dock/video_fps"]["address"] == {"endpoint": "dock", "metric": "video_fps"}
            r = (await h.admin("read_now", {"addresses": [{"address": {"endpoint": "dock", "metric": "video_codec"}}]}))["result"]["values"][0]
            assert r["v"] == "H264" and r["q"] == 192
            assert h.schema_errors() == []
            # the source stops: no media for 10 s ends the session (event, online false); it comes back
            cam["live"] = False
            await h.wait_for(lambda: vals(h, "dock")["receiving"]["v"] is False, timeout=6, what="not receiving")
            await h.wait_for(lambda: vals(h, "dock")["online"]["v"] is False, timeout=15, what="session ended")
            assert any(e["type"] == "webrtc.stream_down" for e in h.mq.msgs("event"))
            cam["live"] = True
            await h.wait_for(lambda: vals(h, "dock")["online"]["v"] is True and vals(h, "dock")["receiving"]["v"] is True, timeout=15, what="back")
            d = (await h.admin("get_diagnostics"))["result"]["connector"]
            assert d["endpoints"]["dock"]["session"]["srtp_errors"] == 0
        await asyncio.sleep(0.3)
        # only the offer and its DELETE over HTTP, and nothing but STUN and DTLS on the media path
        assert {m for m, _ in srv.requests} <= {"POST", "DELETE"} and ("DELETE" in {m for m, _ in srv.requests})
        assert all(v.received_media == 0 for v in srv.viewers.values()) and len(srv.viewers) == 0
        await srv.stop()
    asyncio.run(run())


def test_errors_auth_and_sample_mode():
    async def run():
        srv = await SIM.WhepServer(token="right").start()
        srv.add_stream("cam", 320, 240, 15, 300)
        c = WebRtcConnector()
        with tempfile.TemporaryDirectory() as d:
            pathlib.Path(d, "bad").write_text("wrong")
            c.secrets_dir = pathlib.Path(d)
            res = await c.test_connection(config([{"id": "a", "url": f"{srv.url}/whep/cam", "token_ref": "bad"},
                                                  {"id": "b", "url": f"http://127.0.0.1:{free_tcp()}/whep/x"}], []))
        assert [x["error"]["code"] for x in res["devices"]] == ["AUTH_FAILED", "CONN_REFUSED"]
        srv.token = None
        srv.dtls_role = "client"                                     # an answer with a=setup:active: the connector is the DTLS server
        res = await c.test_connection(config([{"id": "a", "url": f"{srv.url}/whep/cam"}], []))
        assert res["devices"][0]["ok"] and res["devices"][0]["info"]["resolution"] == "320x240", res
        srv.dtls_role = "server"
        async with Harness(WebRtcConnector(), site=SITE) as h:
            h.config(config([{"id": "s", "url": f"{srv.url}/whep/cam", "monitor": "sample", "audio": False}],
                            ["online", "resolution", "video_fps"], scan=1000, sample_s=2))
            await h.wait_for(lambda: vals(h, "s").get("resolution", {}).get("v") == "320x240", timeout=8, what="sampled")
            await h.wait_for(lambda: sum(1 for m, _ in srv.requests if m == "POST") >= 2, timeout=8, what="a second sample")
        bad = config([{"id": "x", "url": "http://h/whep", "video": False, "audio": False}], ["video_fps"])
        errs = await WebRtcConnector().validate(bad)
        assert any("does not receive video" in e for e in errs) and any("receive video, audio or both" in e for e in errs)
        await srv.stop()
    asyncio.run(run())


# ---------------------------------------------------------------------------------------------- independent implementations
AIORTC_SERVER = '''
import asyncio, sys, numpy as np
from aiortc import RTCPeerConnection, RTCSessionDescription, VideoStreamTrack
from aiortc.mediastreams import AudioStreamTrack
from av import VideoFrame
class Pattern(VideoStreamTrack):
    def __init__(s, w, h): super().__init__(); s.w, s.h, s.n = w, h, 0
    async def recv(s):
        pts, tb = await s.next_timestamp()
        img = np.zeros((s.h, s.w, 3), np.uint8); img[:, :, 1] = (s.n * 4) % 255; s.n += 1
        f = VideoFrame.from_ndarray(img, format="bgr24"); f.pts, f.time_base = pts, tb
        return f
pcs = set()
async def handle(r, w):
    head = (await r.readuntil(b"\\r\\n\\r\\n")).decode(); lines = head.split("\\r\\n"); method = lines[0].split(" ")[0]
    hdr = {l.split(":", 1)[0].lower(): l.split(":", 1)[1].strip() for l in lines[1:] if ":" in l}
    body = await r.readexactly(int(hdr.get("content-length", 0)))
    if method == "POST":
        pc = RTCPeerConnection(); pcs.add(pc); pc.addTrack(Pattern(int(sys.argv[2]), int(sys.argv[3]))); pc.addTrack(AudioStreamTrack())
        await pc.setRemoteDescription(RTCSessionDescription(body.decode(), "offer")); await pc.setLocalDescription(await pc.createAnswer())
        a = pc.localDescription.sdp.encode()
        w.write(b"HTTP/1.1 201 Created\\r\\nContent-Type: application/sdp\\r\\nLocation: /whep/s\\r\\nServer: aiortc\\r\\nContent-Length: %d\\r\\nConnection: close\\r\\n\\r\\n" % len(a) + a)
    else:
        w.write(b"HTTP/1.1 200 OK\\r\\nContent-Length: 0\\r\\nConnection: close\\r\\n\\r\\n")
        for pc in list(pcs): await pc.close(); pcs.discard(pc)
    await w.drain(); w.close()
async def main():
    await asyncio.start_server(handle, "127.0.0.1", int(sys.argv[1])); print("ready", flush=True); await asyncio.sleep(120)
asyncio.run(main())
'''


@pytest.mark.skipif(not os.environ.get("OPCARE_AIORTC"), reason="needs aiortc (OPCARE_AIORTC=1, CI)")
def test_aiortc_whep_server():
    port = free_tcp()
    with tempfile.NamedTemporaryFile("w", suffix=".py", delete=False) as f:
        f.write(AIORTC_SERVER)
    proc = subprocess.Popen([sys.executable, f.name, str(port), "640", "360"], stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
    try:
        assert proc.stdout.readline().strip() == b"ready"

        async def run():
            eps = [{"id": "h264", "url": f"http://127.0.0.1:{port}/whep", "video_codecs": ["H264"]},
                   {"id": "vp8", "url": f"http://127.0.0.1:{port}/whep", "video_codecs": ["VP8"]}]
            async with Harness(WebRtcConnector(), site=SITE) as h:
                h.config(config(eps))
                await h.wait_for(lambda: all(vals(h, e).get("resolution", {}).get("v") == "640x360" for e in ("h264", "vp8")), timeout=20,
                                 what="aiortc streams")
                for e, codec in (("h264", "H264"), ("vp8", "VP8")):
                    v = {k: x["v"] for k, x in vals(h, e).items()}
                    assert v["video_codec"] == codec and v["audio_codec"] == "opus" and 20 < v["video_fps"] < 35 and v["online"] is True
                    assert v["video_loss_pct"] == 0.0
                d = (await h.admin("get_diagnostics"))["result"]["connector"]
                assert d["endpoints"]["h264"]["session"]["srtp_errors"] == 0
        asyncio.run(run())
    finally:
        proc.kill()
        proc.wait()
        os.unlink(f.name)


MEDIAMTX, FFMPEG = os.environ.get("OPCARE_MEDIAMTX"), os.environ.get("OPCARE_FFMPEG")


@pytest.mark.skipif(not (MEDIAMTX and FFMPEG), reason="needs MediaMTX and ffmpeg (OPCARE_MEDIAMTX, OPCARE_FFMPEG, CI)")
def test_mediamtx_whep():
    rtsp, whep, udp = free_tcp(), free_tcp(), free_tcp()
    with tempfile.TemporaryDirectory() as d:
        cfg = pathlib.Path(d, "mediamtx.yml")
        cfg.write_text(f"logLevel: warn\nrtspAddress: 127.0.0.1:{rtsp}\nrtmp: no\nhls: no\nsrt: no\napi: no\nmetrics: no\n"
                       f"webrtcAddress: 127.0.0.1:{whep}\nwebrtcLocalUDPAddress: 127.0.0.1:{udp}\nwebrtcLocalTCPAddress: ''\n"
                       f"webrtcIPsFromInterfaces: no\nwebrtcAdditionalHosts: [127.0.0.1]\npaths:\n  all_others:\n")
        mlog = open(pathlib.Path(d, "mediamtx.log"), "w")
        mtx = subprocess.Popen([MEDIAMTX, str(cfg)], stdout=mlog, stderr=subprocess.STDOUT)
        time.sleep(1.5)
        pub = subprocess.Popen([FFMPEG, "-loglevel", "error", "-re", "-f", "lavfi", "-i", "testsrc=size=1280x720:rate=25", "-f", "lavfi", "-i",
                                "sine=frequency=440", "-c:v", "libx264", "-preset", "ultrafast", "-tune", "zerolatency", "-bf", "0", "-g", "25",
                                "-c:a", "libopus", "-f", "rtsp", f"rtsp://127.0.0.1:{rtsp}/line1"],
                               stdout=subprocess.DEVNULL, stderr=mlog)
        try:
            async def run():
                await asyncio.sleep(3)
                eps = [{"id": "mtx", "url": f"http://127.0.0.1:{whep}/line1/whep"}, {"id": "none", "url": f"http://127.0.0.1:{whep}/nothing/whep"}]
                async with Harness(WebRtcConnector(), site=SITE) as h:
                    h.config(config(eps))
                    try:
                        await h.wait_for(lambda: vals(h, "mtx").get("resolution", {}).get("v") == "1280x720", timeout=25, what="MediaMTX stream")
                    except AssertionError:
                        mlog.flush()
                        d_ = (await h.admin("get_diagnostics"))["result"]["connector"]
                        raise AssertionError(f"values {vals(h, 'mtx')}\ndiagnostics {d_}\nstatus {h.mq.msgs('status')[-1:]}\n"
                                             f"mediamtx: {pathlib.Path(d, 'mediamtx.log').read_text()[-3000:]}") from None
                    v = {k: x["v"] for k, x in vals(h, "mtx").items()}
                    assert v["video_codec"] == "H264" and v["audio_codec"] == "opus" and 20 < v["video_fps"] < 30 and v["online"] is True
                    t = (await h.admin("test_connection"))["result"]["devices"]
                    assert t[0]["ok"] and t[1]["error"]["code"] in ("POINT_NOT_FOUND", "PROTOCOL_ERROR")
            asyncio.run(run())
        finally:
            for p in (pub, mtx):
                p.kill()
                p.wait()
            mlog.close()
