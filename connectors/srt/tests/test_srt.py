"""SRT connector tests (spec 15.55): packets, handshake fields, key material and AES-CTR, the MPEG-TS analyser, and a
simulated encoder watched through the connector — caller and listener, encryption, loss and retransmission, stream id,
a stream that goes down and comes back, refused senders, browse, read_now, and receiver-only traffic.

Independent implementations, when present (CI): libsrt through ffmpeg / ffprobe and srt-live-transmit —
the connector calls an ffmpeg SRT listener (plain and encrypted, wrong passphrase refused), ffprobe reads the simulator,
and srt-live-transmit pushes a stream into the connector's listener (OPCARE_FFMPEG, OPCARE_FFPROBE,
OPCARE_SRT_LIVE_TRANSMIT = paths).

Run from the repository root:  python -m pytest connectors/srt/tests -q
"""
import asyncio
import os
import pathlib
import socket
import subprocess
import sys

ROOT = pathlib.Path(__file__).resolve().parents[3]
for p in ("connectors/sdk-python", "connectors/srt", "tools/simulators"):
    sys.path.insert(0, str(ROOT / p))

import pytest  # noqa: E402

import srt_source as SIM  # noqa: E402
from opcare_connector_sdk import ALLOW  # noqa: E402
from opcare_connector_sdk.testing import Harness  # noqa: E402
from srt_connector import SrtConnector  # noqa: E402
from srt_connector import srt as S  # noqa: E402
from srt_connector.ts import TsAnalyzer  # noqa: E402

SITE = "site-a"
ALL = ["online", "bitrate_kbps", "packets_received", "packets_lost", "packets_retransmitted", "loss_pct", "rtt_ms", "latency_ms",
       "codec", "resolution", "fps", "audio_codec", "programs", "cc_errors", "encrypted", "peer_version", "stream_id"]
TYPES = {"online": "bool", "encrypted": "bool", "codec": "string", "resolution": "string", "audio_codec": "string",
         "peer_version": "string", "stream_id": "string", "packets_received": "int", "packets_lost": "int",
         "packets_retransmitted": "int", "programs": "int", "cc_errors": "int", "latency_ms": "int"}


def free_udp() -> int:
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    s.bind(("127.0.0.1", 0))
    port = s.getsockname()[1]
    s.close()
    return port


def config(streams: list[dict], metrics=ALL, scan: int = 1000, **acq) -> dict:
    pts = [{"tag_id": f"{SITE}.{s['id']}.{m.replace('_', '-')}", "address": {"stream": s["id"], "metric": m}, "data_type": TYPES.get(m, "float")}
           for s in streams for m in metrics]
    return {"spec": "1.0", "revision": 1, "site": SITE, "source_id": "src-test", "type": "srt", "name": "SRT", "enabled": True,
            "connection": {"streams": streams},
            "acquisition": {"default_scan_ms": scan, "batch_max_ms": 100, "integrity_s": 0, "request_timeout_ms": 3000, **acq},
            "points": pts}


def vals(h, sid: str) -> dict:
    return {k.split(".")[-1].replace("-", "_"): v for k, v in h.mq.latest().items() if k.split(".")[1] == sid}


def test_packets_handshake_and_crypto():
    h = S.Handshake(5, 2, S.FLAG_HSREQ | S.FLAG_KMREQ, 1234, 1500, 8192, S.HS_CONCLUSION, 77, 0xDEADBEEF, S.ip_field("10.1.2.3"),
                    [(S.EXT_HSREQ, b"\x00\x01\x05\x03" + b"\x00" * 8), (S.EXT_SID, S.sid_encode("#!::r=live/cam-7,m=request"))])
    d = S.Handshake.decode(h.encode())
    assert (d.version, d.encryption, d.isn, d.hstype, d.socket_id, d.cookie) == (5, 2, 1234, S.HS_CONCLUSION, 77, 0xDEADBEEF)
    assert S.sid_decode(d.ext[1][1]) == "#!::r=live/cam-7,m=request" and d.peer_ip[:4] == bytes([3, 2, 1, 10])
    assert S.sid_encode("abcde") == b"dcba\x00\x00\x00e"                    # 32-bit words byte-swapped, as libsrt sends it
    p = S.parse(S.control(S.ACK, 9, 100, 55, b"\x00\x00\x00\x07"))
    assert p["control"] and p["type"] == S.ACK and p["info"] == 9 and p["dst"] == 55
    # key material: RFC 3394 key wrap of the stream key with the PBKDF2 key from the passphrase
    sek, salt = bytes(range(16)), bytes(range(100, 116))
    km = S.km_message(sek, salt, "correct horse")
    assert km[:4] == b"\x12\x20\x29\x01" and len(km) == 16 + 16 + 24
    assert S.km_parse(km, "correct horse") == (1, salt, sek)
    with pytest.raises(S.SrtError) as e:
        S.km_parse(km, "wrong horse!")
    assert e.value.code == "AUTH_FAILED"
    from cryptography.hazmat.primitives.keywrap import aes_key_wrap
    kek = bytes.fromhex("000102030405060708090A0B0C0D0E0F")                 # RFC 3394 4.1 vector, through the same library call
    assert aes_key_wrap(kek, bytes.fromhex("00112233445566778899AABBCCDDEEFF")).hex().upper() == \
        "1FA68B0A8112B447AEF34BD8FB5A7B829D3E862371D2CFE5"
    data = os.urandom(1316)
    assert S.ctr(sek, salt, 42, S.ctr(sek, salt, 42, data)) == data and S.ctr(sek, salt, 43, data) != S.ctr(sek, salt, 42, data)


def test_ts_analyser():
    mux = SIM.TsMux(1280, 720, 30.0, 2000)
    ts = TsAnalyzer()
    for _ in range(60):
        ts.feed(b"".join(mux.next_frame()))
    s = ts.summary()
    assert (s["codec"], s["width"], s["height"], s["fps"], s["audio_codec"], s["programs"]) == ("H.264", 1280, 720, 30.0, "AAC", 1)
    assert s["cc_errors"] == 0 and s["sync_errors"] == 0 and s["streams"] == "H.264 (PID 256), AAC (PID 257)"
    mux.cc_glitch = True
    ts.feed(b"".join(mux.next_frame()))
    ts.feed(b"\x00\x11" + b"".join(mux.next_frame()))                        # two bytes of garbage: the analyser finds sync again
    assert ts.summary()["cc_errors"] == 1 and ts.summary()["sync_errors"] == 1


def test_caller_encrypted_with_loss_through_the_connector():
    async def run():
        src = await SIM.SrtSource(passphrase="opcare-srt-pass", key_length=32, width=1920, height=1080, fps=25, kbps=3000, loss=0.03).start()
        streams = [{"id": "enc-1", "name": "Studio encoder", "mode": "caller", "host": "127.0.0.1", "port": src.port,
                    "passphrase_ref": "srt-pass", "key_length": 32, "latency_ms": 200}]
        async with Harness(SrtConnector(), site=SITE, secrets={"srt-pass": "opcare-srt-pass\n"}) as h:
            h.config(config(streams))
            await h.wait_for(lambda: vals(h, "enc-1").get("packets_lost", {}).get("v", 0) > 0 and vals(h, "enc-1").get("resolution", {}).get("q") == 192,
                             timeout=10, what="stream values with loss")
            v = {k: x["v"] for k, x in vals(h, "enc-1").items()}
            assert v["online"] is True and v["encrypted"] is True and v["codec"] == "H.264" and v["resolution"] == "1920x1080"
            assert v["fps"] == 25.0 and v["audio_codec"] == "AAC" and v["programs"] == 1 and v["peer_version"] == "1.5.3"
            assert v["latency_ms"] == 200 and 0 < v["loss_pct"] < 15 and v["packets_retransmitted"] > 0 and 0 <= v["rtt_ms"] < 100
            assert v["cc_errors"] == 0                                    # retransmitted packets are put back in order
            assert 2000 < v["bitrate_kbps"] < 4500 and v["stream_id"] == "none"
            res = (await h.admin("test_connection"))["result"]["devices"][0]
            assert res["ok"] and res["info"]["resolution"] == "1920x1080" and res["info"]["streams"] == "H.264 (PID 256), AAC (PID 257)"
            items = {i["path"]: i for i in (await h.admin("browse", {"path": "enc-1"}))["result"]["items"]}
            assert items["enc-1/resolution"]["info"]["sample"] == "1920x1080" and items["enc-1/rtt_ms"]["address"] == {"stream": "enc-1", "metric": "rtt_ms"}
            top = (await h.admin("browse", {}))["result"]["items"]
            assert top[0]["path"] == "enc-1" and top[0]["info"]["state"] == "connected"
            r = (await h.admin("read_now", {"addresses": [{"address": {"stream": "enc-1", "metric": "codec"}}]}))["result"]["values"][0]
            assert r["v"] == "H.264" and r["q"] == 192
            d = (await h.admin("get_diagnostics"))["result"]["connector"]
            assert d["streams"]["enc-1"]["km_state"] == "secured" and d["streams"]["enc-1"]["nak_sent"] > 0
            assert h.schema_errors() == []
            # the encoder hangs up: the stream is down (event, online false), and the connector calls again
            src.hang_up()
            await h.wait_for(lambda: vals(h, "enc-1")["online"]["v"] is False, timeout=8, what="online false")
            assert any(e["type"] == "srt.stream_down" for e in h.mq.msgs("event"))
            await h.wait_for(lambda: vals(h, "enc-1")["online"]["v"] is True, timeout=12, what="back online")
        # receiver only: control packets on the allow-list, never a data packet
        assert src.received_data == 0 and set(src.log) <= set(ALLOW["srt"]) and {"HANDSHAKE", "ACK", "NAK"} <= set(src.log)
        assert src.stats["connections"] >= 2 and src.stats["retransmitted"] > 0
        await src.stop()
    asyncio.run(run())


def test_passphrase_errors():
    async def run():
        src = await SIM.SrtSource(passphrase="the-right-one", fps=10, kbps=500).start()
        plain = await SIM.SrtSource(fps=10, kbps=500).start()
        c = SrtConnector()
        c.secrets_dir = None
        import tempfile
        with tempfile.TemporaryDirectory() as d:
            pathlib.Path(d, "wrong").write_text("not-the-right-one")
            pathlib.Path(d, "right").write_text("the-right-one")
            c.secrets_dir = pathlib.Path(d)
            res = await c.test_connection(config([
                {"id": "wrong", "host": "127.0.0.1", "port": src.port, "passphrase_ref": "wrong"},
                {"id": "missing", "host": "127.0.0.1", "port": src.port},
                {"id": "right", "host": "127.0.0.1", "port": src.port, "passphrase_ref": "right"},
                {"id": "unneeded", "host": "127.0.0.1", "port": plain.port, "passphrase_ref": "right"},
                {"id": "nobody", "host": "127.0.0.1", "port": free_udp()}], [], sample_s=1, request_timeout_ms=1500))
        got = {x["id"]: (x["ok"], x.get("error", {}).get("code")) for x in res["devices"]}
        if got["nobody"] == (False, "CONN_REFUSED"):                # Windows reports the ICMP port-unreachable
            got["nobody"] = (False, "CONN_TIMEOUT")
        assert got == {"wrong": (False, "AUTH_FAILED"), "missing": (False, "AUTH_FAILED"), "right": (True, None),
                       "unneeded": (False, "AUTH_FAILED"), "nobody": (False, "CONN_TIMEOUT")}
        # through the running connector: a wrong passphrase -> every point quality 0 with AUTH
        async with Harness(SrtConnector(), site=SITE, secrets={"p": "not-the-right-one"}) as h:
            h.config(config([{"id": "enc", "host": "127.0.0.1", "port": src.port, "passphrase_ref": "p"}], ["online", "codec"]))
            await h.wait_for(lambda: vals(h, "enc").get("online", {}).get("q") == 0, timeout=6, what="AUTH")
            assert vals(h, "enc")["online"]["f"] == ["AUTH"]
        await src.stop()
        await plain.stop()
    asyncio.run(run())


def test_listener_with_stream_id_and_refused_senders():
    async def run():
        port, port2 = free_udp(), free_udp()
        streams = [{"id": "ingest", "mode": "listener", "bind_host": "127.0.0.1", "port": port, "allowed_senders": ["127.0.0.0/8"],
                    "passphrase_ref": "k"},
                   {"id": "closed", "mode": "listener", "bind_host": "127.0.0.1", "port": port2, "allowed_senders": ["10.20.0.0/16"]}]
        async with Harness(SrtConnector(), site=SITE, secrets={"k": "ingest-passphrase"}) as h:
            h.config(config(streams, ["online", "stream_id", "resolution", "encrypted", "packets_received"]))
            await h.wait_for(lambda: vals(h, "ingest").get("online", {}).get("v") is False, timeout=5, what="waiting for a caller")
            src = await SIM.SrtSource(mode="caller", peer=("127.0.0.1", port), passphrase="ingest-passphrase", stream_id="#!::r=live/ob-van-2",
                                      width=1280, height=720, kbps=1500).start()
            stranger = await SIM.SrtSource(mode="caller", peer=("127.0.0.1", port2), kbps=500).start()
            await h.wait_for(lambda: vals(h, "ingest").get("resolution", {}).get("v") == "1280x720", timeout=10, what="pushed stream")
            v = {k: x["v"] for k, x in vals(h, "ingest").items()}
            assert v["online"] is True and v["stream_id"] == "#!::r=live/ob-van-2" and v["encrypted"] is True and v["packets_received"] > 50
            await asyncio.sleep(1.5)
            d = (await h.admin("get_diagnostics"))["result"]["connector"]
            assert d["streams"]["closed"]["refused_senders"].get("127.0.0.1", 0) > 0 and stranger.stats["connections"] == 0
            assert vals(h, "closed")["online"]["v"] is False
            # the sender goes away and comes back: the listener takes the next call
            src.hang_up()
            await src.stop()
            await h.wait_for(lambda: vals(h, "ingest")["online"]["v"] is False, timeout=8, what="sender gone")
            src2 = await SIM.SrtSource(mode="caller", peer=("127.0.0.1", port), passphrase="ingest-passphrase", width=640, height=360).start()
            await h.wait_for(lambda: vals(h, "ingest")["resolution"]["v"] == "640x360", timeout=10, what="second sender")
            # a caller with the wrong passphrase is refused
            await src2.stop()
            await h.wait_for(lambda: vals(h, "ingest")["online"]["v"] is False, timeout=8, what="sender gone again")
            bad = await SIM.SrtSource(mode="caller", peer=("127.0.0.1", port), passphrase="wrong-passphrase").start()
            await h.wait_for(lambda: bad.stats["rejected"] > 0, timeout=6, what="refused caller")
            await bad.stop()
            await stranger.stop()
            assert h.schema_errors() == []
    asyncio.run(run())


def test_sample_mode_and_validation():
    async def run():
        src = await SIM.SrtSource(width=1280, height=720, fps=50, kbps=4000).start()
        async with Harness(SrtConnector(), site=SITE) as h:
            h.config(config([{"id": "dec", "host": "127.0.0.1", "port": src.port, "monitor": "sample"}], ["online", "fps", "bitrate_kbps"],
                            scan=2000, sample_s=2))
            await h.wait_for(lambda: vals(h, "dec").get("fps", {}).get("v") == 50.0, timeout=8, what="sampled values")
            assert 2500 < vals(h, "dec")["bitrate_kbps"]["v"] < 6000
            await h.wait_for(lambda: src.stats["connections"] >= 2, timeout=8, what="a second sample")
        await src.stop()
        c = SrtConnector()
        bad = config([{"id": "l", "mode": "listener", "port": 9000, "monitor": "sample"}, {"id": "c", "mode": "caller"},
                      {"id": "l2", "mode": "listener", "port": 9000, "allowed_senders": ["10.0.0.0/8"]}], ["online"])
        bad["points"].append({"tag_id": f"{SITE}.x", "address": {"stream": "zz", "metric": "codec"}, "data_type": "float"})
        errs = await c.validate(bad)
        assert any("monitor must be 'continuous'" in e for e in errs) and any("needs allowed_senders" in e for e in errs)
        assert any("a caller needs host" in e for e in errs) and any("already the listener" in e for e in errs)
        assert any("no stream 'zz'" in e for e in errs) and any("cannot be 'float'" in e for e in errs)
    asyncio.run(run())


# ---------------------------------------------------------------------------------------------- independent implementations
FFMPEG, FFPROBE, SLT = os.environ.get("OPCARE_FFMPEG"), os.environ.get("OPCARE_FFPROBE"), os.environ.get("OPCARE_SRT_LIVE_TRANSMIT")


def _ffmpeg_listener(port: int, extra: str = "", size: str = "1280x720", rate: int = 25, seconds: int = 25) -> subprocess.Popen:
    return subprocess.Popen([FFMPEG, "-loglevel", "error", "-re", "-f", "lavfi", "-i", f"testsrc=size={size}:rate={rate}", "-f", "lavfi", "-i", "sine",
                             "-t", str(seconds), "-c:v", "libx264", "-preset", "ultrafast", "-g", str(rate), "-c:a", "aac", "-f", "mpegts",
                             f"srt://127.0.0.1:{port}?mode=listener{extra}"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)


@pytest.mark.skipif(not FFMPEG, reason="needs ffmpeg with libsrt (OPCARE_FFMPEG=path, CI)")
def test_against_libsrt_in_ffmpeg():
    async def run():
        for extra, pw, expect in (("", None, True), ("&passphrase=libsrt-secret-1&pbkeylen=24", "libsrt-secret-1", True),
                                  ("&passphrase=libsrt-secret-1&pbkeylen=16", "a-different-one", False)):
            port = free_udp()
            proc = _ffmpeg_listener(port, extra, size="1280x720" if expect else "320x240")
            await asyncio.sleep(1.5)
            stream = {"id": "ff", "host": "127.0.0.1", "port": port, **({"passphrase_ref": "p", "key_length": 24 if "24" in extra else 16} if pw else {})}
            try:
                async with Harness(SrtConnector(), site=SITE, secrets={"p": pw or "unused-passphrase"}) as h:
                    h.config(config([stream], ["online", "codec", "resolution", "fps", "audio_codec", "encrypted", "peer_version", "cc_errors"]))
                    if expect:
                        await h.wait_for(lambda: vals(h, "ff").get("resolution", {}).get("v") == "1280x720", timeout=12, what="libsrt stream")
                        v = {k: x["v"] for k, x in vals(h, "ff").items()}
                        assert v["codec"] == "H.264" and v["fps"] == 25.0 and v["audio_codec"] == "AAC" and v["encrypted"] is bool(pw)
                        assert v["peer_version"].startswith("1.") and v["cc_errors"] == 0
                    else:
                        await h.wait_for(lambda: vals(h, "ff").get("online", {}).get("q") == 0, timeout=8, what="libsrt refuses the passphrase")
                        assert vals(h, "ff")["online"]["f"] == ["AUTH"]
            finally:
                proc.kill()
                proc.wait()
    asyncio.run(run())


@pytest.mark.skipif(not FFPROBE, reason="needs ffprobe with libsrt (OPCARE_FFPROBE=path, CI)")
def test_libsrt_reads_the_simulator():
    async def run():
        src = await SIM.SrtSource(width=1280, height=720, fps=30, passphrase="probe-passphrase", key_length=32, loss=0.02).start()
        out = await asyncio.create_subprocess_exec(FFPROBE, "-v", "error", "-show_entries", "stream=codec_name,width,height,r_frame_rate",
                                                   "-of", "compact", f"srt://127.0.0.1:{src.port}?mode=caller&passphrase=probe-passphrase&pbkeylen=32",
                                                   stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE)
        text, err = await asyncio.wait_for(out.communicate(), 30)
        await src.stop()
        assert b"codec_name=h264|width=1280|height=720|r_frame_rate=30/1" in text and b"codec_name=aac" in text, err
    asyncio.run(run())


@pytest.mark.skipif(not (SLT and FFMPEG), reason="needs srt-live-transmit and ffmpeg (OPCARE_SRT_LIVE_TRANSMIT, OPCARE_FFMPEG, CI)")
def test_srt_live_transmit_pushes_into_the_listener():
    async def run():
        port, udp = free_udp(), free_udp()
        async with Harness(SrtConnector(), site=SITE, secrets={"k": "relay-passphrase"}) as h:
            h.config(config([{"id": "relay", "mode": "listener", "bind_host": "127.0.0.1", "port": port, "allowed_senders": ["127.0.0.1/32"],
                              "passphrase_ref": "k", "latency_ms": 250}], ["online", "resolution", "stream_id", "encrypted", "latency_ms"]))
            await asyncio.sleep(1)
            relay = subprocess.Popen([SLT, "-q", f"udp://127.0.0.1:{udp}",
                                      f"srt://127.0.0.1:{port}?mode=caller&passphrase=relay-passphrase&streamid=relay-7&latency=300"],
                                     stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            feed = subprocess.Popen([FFMPEG, "-loglevel", "error", "-re", "-f", "lavfi", "-i", "testsrc=size=960x540:rate=25", "-t", "20",
                                     "-c:v", "libx264", "-preset", "ultrafast", "-f", "mpegts", f"udp://127.0.0.1:{udp}?pkt_size=1316"],
                                    stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            try:
                await h.wait_for(lambda: vals(h, "relay").get("resolution", {}).get("v") == "960x540", timeout=15, what="relayed stream")
                v = {k: x["v"] for k, x in vals(h, "relay").items()}
                assert v["online"] is True and v["stream_id"] == "relay-7" and v["encrypted"] is True and v["latency_ms"] >= 250
            finally:
                for p in (feed, relay):
                    p.kill()
                    p.wait()
    asyncio.run(run())
