"""DLMS/COSEM connector tests: codecs (A-XDR, OBIS, date-time, HDLC frames and CRC, AES-GCM suite 0), the connector
end to end against tools/simulators/dlms_meter.py over the TCP wrapper, HDLC over TCP and HDLC over a "serial" line
(pyserial's socket:// URL), with low-level and HLS-GMAC security: registers with scalers, load profile back-fill and
continuation, invocation counters across restarts, errors, browse, read-only. Independent clients, test-only: Gurux
(GPLv2) and dlms-cosem (MIT) read the simulator.

Run from the repository root:  python -m pytest connectors/dlms/tests -q
"""
import asyncio
import json
import pathlib
import socket
import sys
from datetime import datetime, timedelta, timezone

ROOT = pathlib.Path(__file__).resolve().parents[3]
for p in ("connectors/sdk-python", "connectors/dlms", "tools/simulators"):
    sys.path.insert(0, str(ROOT / p))

import pytest  # noqa: E402

from opcare_connector_sdk import ALLOW  # noqa: E402
from opcare_connector_sdk.testing import Harness  # noqa: E402
from dlms_connector import DlmsConnector  # noqa: E402
from dlms_connector import axdr as X  # noqa: E402
from dlms_connector import cosem as C  # noqa: E402
from dlms_connector import hdlc as H  # noqa: E402
from dlms_meter import AK, EK, PASSWORD, DlmsMeter  # noqa: E402

SITE = "hq-cairo"
SECRETS = {"meter-pw": PASSWORD.decode(), "bad-pw": "nope", "ek": EK.hex(), "ak": AK.hex(), "bad-ak": "00" * 16}
POINTS = [("energy-import", {"obis": "1.0.1.8.0.255"}, "float"),
          ("voltage-l1", {"obis": "1-0:32.7.0"}, "float"),
          ("current-l2", {"obis": "1.0.51.7.0.255"}, "float"),
          ("frequency", {"obis": "1.0.14.7.0.255"}, "float"),
          ("serial", {"obis": "0.0.96.1.0.255", "class_id": 1}, "string"),
          ("meter-time", {"obis": "0.0.1.0.0.255", "class_id": 8}, "string"),
          ("unit-code", {"obis": "1.0.32.7.0.255", "attribute": 3, "element": 1}, "int"),
          ("missing", {"obis": "1.0.99.99.0.255"}, "float"),
          ("profile-import", {"obis": "1.0.99.1.0.255", "class_id": 7, "column": "1.0.1.8.0.255"}, "float"),
          ("profile-status", {"obis": "1.0.99.1.0.255", "class_id": 7, "column": "0.0.96.10.1.255"}, "int")]


def device(meter, mode="wrapper", auth="low", **kw):
    d = {"id": "m1", "name": "Feeder 3 meter", "host": "127.0.0.1", "time_zone": "Africa/Cairo", "profile_backfill_h": 6}
    if mode == "wrapper":
        d.update(port=meter.wrapper_port, framing="wrapper")
    elif mode == "hdlc":
        d.update(port=meter.hdlc_port, framing="hdlc", server_physical=17)
    else:                                                   # HDLC on a serial line (pyserial socket:// URL)
        d = {k: v for k, v in d.items() if k != "host"}
        d.update(transport="serial", serial={"device": f"socket://127.0.0.1:{meter.hdlc_port}", "baud": 9600}, framing="hdlc",
                 server_physical=17)
    if auth == "low":
        d.update(client_sap=32, auth="low", password_ref="meter-pw")
    elif auth == "high_gmac":
        d.update(client_sap=1, auth="high_gmac", system_title="4F50434152450001", encryption_key_ref="ek", authentication_key_ref="ak")
    d.update(kw)
    return d


def cfg(devices, points=POINTS, scan=1500):
    return {"spec": "1.0", "revision": 1, "site": SITE, "source_id": "src-test", "type": "dlms", "name": "Substation meters",
            "enabled": True, "connection": {"devices": devices},
            "acquisition": {"batch_max_ms": 100, "integrity_s": 0, "default_scan_ms": scan, "request_timeout_ms": 4000},
            "points": [{"tag_id": f"{SITE}.dlms.{n}", "address": {"device": "m1", **a}, "data_type": dt} for n, a, dt in points]}


# ===================================================================== codecs
def test_codecs():
    assert H.crc16(b"123456789") == 0x906E                                       # CRC-16/X-25 check value
    f = H.build_frame(H.enc_addr((1 << 16) | 17, 2), H.enc_addr(16, 1), 0x10, b"\xE6\xE6\x00hello")
    p = H.parse_frame(f[1:-1])
    assert (p["dest"], p["dest_size"], p["src"], p["info"]) == ((1 << 16) | 17, 2, 16, b"\xE6\xE6\x00hello")
    assert H.dec_addr(H.enc_addr((0x1234 << 16) | 0x3FFF, 4), 0)[:2] == ((0x1234 << 16) | 0x3FFF, 4)
    v = [(1, -2, 70000, 2 ** 40), (b"\x01", "abc", True, 1.5, None)]
    enc = X.encode(v)
    assert X.decode(enc) == (v, len(enc))
    assert X.decode(bytes([X.UINT16, 0x12, 0x34]))[0] == 0x1234 and X.decode(bytes([X.BIT_STRING, 4, 0xA0]))[0] == "1010"
    assert X.decode(bytes([X.COMPACT_ARRAY, X.STRUCTURE, 2, X.UINT8, X.INT16, 6, 1, 0, 2, 2, 0xFF, 0xFE]))[0] == [(1, 2), (2, -2)]
    assert X.obis_bytes("1-0:1.8.0*255") == X.obis_bytes("1.0.1.8.0.255") == X.obis_bytes("1-0:1.8.0") == bytes([1, 0, 1, 8, 0, 255])
    assert X.obis_name("1.0.32.7.0.255") == "Voltage L1, instantaneous" and X.obis_name("1.0.1.8.2.255") == "+A active energy import, tariff 2"
    with pytest.raises(ValueError):
        X.obis_bytes("1.0.1.8")
    t = datetime(2026, 12, 1, 10, 0, 0, tzinfo=timezone.utc)
    raw = X.encode_datetime(t, -120)                                            # Cairo: local 12:00, deviation -120
    d = X.parse_datetime(raw)
    assert (d.hour, d.deviation) == (12, -120) and d.to_utc() == t
    assert X.parse_datetime(X.encode_datetime(t, 120, inverted=True)).to_utc(inverted=True) == t
    unspecified = X.parse_datetime(X.encode_datetime(t.replace(tzinfo=None)))  # no deviation: the meter's time zone
    from zoneinfo import ZoneInfo
    assert unspecified.to_utc(ZoneInfo("Africa/Cairo")) == t - timedelta(hours=2)
    sec = C.Security(b"OPCARE01", EK, AK)
    peer = C.Security(b"PEERTITL", EK, AK)
    peer.server_title = b"OPCARE01"
    assert peer.decrypt(sec.encrypt(0xC8, b"\xC0\x01\xC1hello"))[3:] == b"hello"
    ch = b"0123456789abcdef"
    assert C.Security(b"PEERTITL", EK, AK, server_title=b"OPCARE01").check_server_reply(sec.hls_reply(ch), ch)
    assert ALLOW["dlms"] == frozenset({"ASSOCIATE", "GET", "HLS_REPLY", "RELEASE"})


# ===================================================================== end to end
@pytest.mark.parametrize("mode,auth", [("wrapper", "low"), ("hdlc", "high_gmac"), ("serial", "low")])
def test_registers_profile_backfill_and_read_only(mode, auth):
    pytest.importorskip("serial") if mode == "serial" else None

    async def run():
        meter = await DlmsMeter().start()
        try:
            async with Harness(DlmsConnector(), site=SITE, secrets=SECRETS) as h:
                res = (await h.admin("test_connection", {"config": cfg([device(meter, mode, auth)])}, timeout_ms=15000))["result"]["devices"][0]
                assert res["ok"], res
                info = res["info"]
                assert info["serial_number"] == "OPC2026000417" and info["objects"] == 22 and abs(info["clock_offset_s"]) <= 2
                assert "selective-access" in info["conformance"]
                if auth == "high_gmac":
                    assert info["system_title"] == "4F50434D45544552" and "HLS-GMAC" in info["security"]
                h.config(cfg([device(meter, mode, auth)]))
                await h.wait_for(lambda: f"{SITE}.dlms.serial" in h.mq.latest(), 15, "first scan")
                v = {k.split(".")[-1]: x for k, x in h.mq.latest().items()}
                assert v["voltage-l1"]["v"] == pytest.approx(meter_voltage(), abs=3) and isinstance(v["voltage-l1"]["v"], float)
                assert 9 < v["current-l2"]["v"] < 12 and 49.9 < v["frequency"]["v"] < 50.1
                assert v["energy-import"]["v"] > 1e9 and v["serial"]["v"] == "OPC2026000417" and v["unit-code"]["v"] == 35
                assert v["meter-time"]["v"].endswith("Z")
                assert (v["missing"]["q"], v["missing"]["f"]) == (4, ["NOT_FOUND"])
                await h.wait_for(lambda: len([m for m in h.mq.values() if m["t"] == f"{SITE}.dlms.profile-import"]) >= 23, 15, "profile back-fill")
                rows = [m for m in h.mq.values() if m["t"] == f"{SITE}.dlms.profile-import"]
                assert 23 <= len(rows) <= 25                                       # 6 h of 15-minute rows, back-filled
                times = [datetime.fromisoformat(m["ts"].replace("Z", "+00:00")) for m in rows]
                assert all(t.minute % 15 == 0 and t.second == 0 for t in times) and times == sorted(times)
                assert all(b - a == timedelta(minutes=15) for a, b in zip(times, times[1:]))
                assert times[-1] > datetime.now(timezone.utc) - timedelta(minutes=16)
                status = {m["ts"]: m["v"] for m in h.mq.values() if m["t"] == f"{SITE}.dlms.profile-status"}
                assert set(status) == {m["ts"] for m in rows}
                n = len(h.mq.values())
                await h.wait_for(lambda: len(h.mq.values()) > n + 4, 10, "second scan")
                again = [m for m in h.mq.values() if m["t"] == f"{SITE}.dlms.profile-import"]
                assert again[:len(rows)] == rows and len({m["ts"] for m in again}) == len(again)   # rows already read are not read again
                assert all(m["ts"] > rows[-1]["ts"] for m in again[len(rows):])     # only a row that closed since (quarter-hour boundary)
                diag = (await h.admin("get_diagnostics"))["result"]["connector"]
                assert diag["devices"]["m1"]["sessions"] >= 2 and diag["profiles"]["m1|1.0.99.1.0.255"] == again[-1]["ts"]
                assert h.schema_errors() == []
            assert not meter.refused
            allowed = {"AARQ", "GET", "GET-LIST", "GET-NEXT", "RELEASE", "ACTION 15/0.0.40.0.0.255/1"}
            assert set(meter.services) <= allowed, set(meter.services) - allowed
            assert ("ACTION 15/0.0.40.0.0.255/1" in meter.services) == (auth == "high_gmac")
            assert "GET-NEXT" in meter.services                                   # the object list and profile needed blocks
        finally:
            meter.stop()
    asyncio.run(run())


def meter_voltage():
    return 230.0


def test_backfill_after_outage_and_invocation_counter_across_restarts(tmp_path):
    async def run():
        meter = await DlmsMeter().start()
        pts = [p for p in POINTS if p[0] in ("profile-import", "serial")]
        try:
            for round_ in range(2):
                conn = DlmsConnector()
                conn.data_dir = tmp_path
                async with Harness(conn, site=SITE, secrets=SECRETS) as h:
                    conn.data_dir = tmp_path
                    h.config(cfg([device(meter, "hdlc", "high_gmac", profile_backfill_h=3)], pts, scan=60000))
                    await h.wait_for(lambda: f"{SITE}.dlms.serial" in h.mq.latest(), 15, f"round {round_}")
                    rows = [m for m in h.mq.values() if m["t"] == f"{SITE}.dlms.profile-import"]
                    if round_ == 0:
                        assert 11 <= len(rows) <= 13
                    else:
                        assert 4 <= len(rows) <= 5                                          # only the missed hour
                if round_ == 0:                                                             # as if offline for an hour
                    state = json.loads((tmp_path / "dlms-src-test.json").read_text())
                    state["profiles"]["m1|1.0.99.1.0.255"] = (datetime.now(timezone.utc) - timedelta(hours=1, minutes=1)) \
                        .replace(second=0, microsecond=0).isoformat().replace("+00:00", "Z")
                    (tmp_path / "dlms-src-test.json").write_text(json.dumps(state))
                    ic = state["invocation_counters"]["m1"]
                else:
                    assert json.loads((tmp_path / "dlms-src-test.json").read_text())["invocation_counters"]["m1"] > ic
            assert meter.ic[1] > 3
            # a fresh edge node without saved counters: read the meter's own counter with the public client first
            fresh = DlmsConnector()
            fresh.data_dir = tmp_path / "fresh"
            async with Harness(fresh, site=SITE, secrets=SECRETS) as h:
                bad = (await h.admin("test_connection", {"config": cfg([device(meter, "hdlc", "high_gmac")])}, timeout_ms=15000))["result"]["devices"][0]
                assert not bad["ok"] and bad["error"]["code"] == "PROTOCOL_ERROR" and "invocation counter" in bad["error"]["message"]
                good = (await h.admin("test_connection", {"config": cfg([device(meter, "hdlc", "high_gmac", invocation_counter_obis="0.0.43.1.1.255")])},
                                      timeout_ms=15000))["result"]["devices"][0]
                assert good["ok"], good
        finally:
            meter.stop()
    asyncio.run(run())


def test_errors_browse_and_validation():
    async def run():
        meter = await DlmsMeter().start()
        try:
            async with Harness(DlmsConnector(), site=SITE, secrets=SECRETS) as h:
                async def tc(d):
                    return (await h.admin("test_connection", {"config": cfg([d], [])}, timeout_ms=15000))["result"]["devices"][0]
                r = await tc(device(meter, "wrapper", "low", password_ref="bad-pw"))
                assert r["error"]["code"] == "AUTH_FAILED" and "password" in r["error"]["message"]
                r = await tc(device(meter, "hdlc", "high_gmac", authentication_key_ref="bad-ak"))
                assert r["error"]["code"] == "AUTH_FAILED"
                r = await tc(device(meter, "wrapper", "none", client_sap=99))
                assert r["error"]["code"] == "OP_FORBIDDEN"
                r = await tc(device(meter, "hdlc", "low", server_physical=18))                   # another meter's address
                assert r["error"]["code"] == "CONN_TIMEOUT" and "SNRM" in r["error"]["message"]
                with socket.socket() as s:
                    s.bind(("127.0.0.1", 0))
                    dead = s.getsockname()[1]
                r = await tc({**device(meter, "wrapper", "low"), "port": dead})
                assert r["error"]["code"] == "CONN_REFUSED"
                pub = await tc(device(meter, "wrapper", "none"))
                assert pub["ok"] and pub["info"]["objects"] == 5                                 # the public client sees five objects
                h.config(cfg([device(meter, "wrapper", "none")], POINTS[:1] + POINTS[4:5], scan=60000))
                await h.wait_for(lambda: len(h.mq.latest()) == 2, 10, "public values")
                assert h.mq.latest()[f"{SITE}.dlms.energy-import"]["f"] == ["ACCESS_DENIED"]
                assert h.mq.latest()[f"{SITE}.dlms.serial"]["v"] == "OPC2026000417"
                conf = cfg([device(meter, "hdlc", "low")])
                top = (await h.admin("browse", {"config": conf, "path": ""}))["result"]["items"]
                assert top[0]["path"] == "m1"
                items = {i["path"]: i for i in (await h.admin("browse", {"config": conf, "path": "m1"}, timeout_ms=15000))["result"]["items"]}
                v1 = items["m1/1.0.32.7.0.255"]
                assert v1["name"] == "1.0.32.7.0.255 · Voltage L1, instantaneous" and v1["info"]["unit"] == "V"
                assert v1["address"] == {"device": "m1", "obis": "1.0.32.7.0.255", "class_id": 3} and v1["data_type"] == "float"
                assert 225 < float(v1["info"]["sample"]) < 236
                assert items["m1/1.0.99.1.0.255"]["kind"] == "folder" and items["m1/0.0.1.0.0.255"]["address"]["class_id"] == 8
                cols = (await h.admin("browse", {"config": conf, "path": "m1/1.0.99.1.0.255"}, timeout_ms=15000))["result"]["items"]
                assert [c.get("address", {}).get("column") for c in cols] == [None, "0.0.96.10.1.255", "1.0.1.8.0.255", "1.0.2.8.0.255"]
                assert cols[2]["info"]["unit"] == "Wh" and cols[0]["info"]["capture_period_s"] == 900
                rn = (await h.admin("read_now", {"config": conf, "addresses": [{"address": {"device": "m1", "obis": "1.0.14.7.0.255"}}]},
                                    timeout_ms=15000))["result"]["values"]
                assert 49.9 < rn[0]["v"] < 50.1
            errs = await DlmsConnector().validate(cfg([{"id": "m1", "transport": "serial", "serial": {"device": "/dev/x"}, "framing": "wrapper",
                                                        "auth": "high_gmac", "time_zone": "Mars/Base"}],
                                                      [("p", {"obis": "1.0.99.1.0.255", "class_id": 7}, "float"),
                                                       ("q", {"obis": "1.0.1.8.0.255", "column": "1.0.1.8.0.255"}, "float"),
                                                       ("r", {"obis": "1.2.3"}, "float")]))
            for want in ("carries HDLC", "encryption_key_ref", "unknown time zone", "needs 'column'", "for load profiles", "not an OBIS code"):
                assert any(want in e for e in errs), (want, errs)
        finally:
            meter.stop()
    asyncio.run(run())


# ===================================================================== independent clients (test-only)
def _thread_meter():
    import threading
    loop = asyncio.new_event_loop()
    threading.Thread(target=loop.run_forever, daemon=True).start()
    meter = asyncio.run_coroutine_threadsafe(DlmsMeter().start(), loop).result(5)
    return loop, meter


@pytest.mark.parametrize("iface", ["wrapper", "hdlc"])
def test_interop_gurux_client_reads_the_simulator(iface):
    """Gurux (GPLv2, test-only) as the client: LLS and HLS-GMAC, scaler and unit, clock, profile by entry."""
    pytest.importorskip("gurux_dlms")
    from gurux_dlms import GXByteBuffer, GXReplyData
    from gurux_dlms.enums import Authentication, InterfaceType, Security
    from gurux_dlms.objects import GXDLMSClock, GXDLMSProfileGeneric, GXDLMSRegister
    from gurux_dlms.secure import GXDLMSSecureClient
    loop, meter = _thread_meter()
    try:
        for sap, auth in ((32, Authentication.LOW), (1, Authentication.HIGH_GMAC)):
            it = InterfaceType.WRAPPER if iface == "wrapper" else InterfaceType.HDLC
            server = 1 if iface == "wrapper" else GXDLMSSecureClient.getServerAddress(1, 17)
            c = GXDLMSSecureClient(True, sap, server, auth, PASSWORD if auth == Authentication.LOW else None, it)
            if auth == Authentication.HIGH_GMAC:
                c.ciphering.security = Security.AUTHENTICATION_ENCRYPTION
                c.ciphering.systemTitle = b"GXCLIENT"
                c.ciphering.blockCipherKey, c.ciphering.authenticationKey = EK, AK
                c.ciphering.invocationCounter = 5000 + (iface == "hdlc") * 1000
            s = socket.create_connection(("127.0.0.1", meter.wrapper_port if iface == "wrapper" else meter.hdlc_port))
            s.settimeout(5)

            def xfer(data, reply=None):
                reply = reply or GXReplyData()
                s.sendall(bytes(data))
                buf = GXByteBuffer()
                while not c.getData(buf, reply, None):
                    buf.set(s.recv(4096))
                return reply

            def read(frames):
                reply = GXReplyData()
                for f in frames:
                    reply = xfer(f)
                while reply.isMoreData():
                    xfer(c.receiverReady(reply), reply)
                return reply
            if it == InterfaceType.HDLC:
                c.parseUAResponse(xfer(c.snrmRequest()).data)
            r = None
            for f in c.aarqRequest():
                r = xfer(f)
            c.parseAareResponse(r.data)
            if auth == Authentication.HIGH_GMAC:
                for f in c.getApplicationAssociationRequest():
                    r = xfer(f)
                c.parseApplicationAssociationResponse(r.data)
            reg = GXDLMSRegister("1.0.32.7.0.255")
            for attr in (3, 2):
                c.updateValue(reg, attr, read(c.read(reg, attr)).value)
            assert reg.scaler == 0.1 and (225 < reg.value < 236 or 2250 < reg.value < 2360)   # Gurux may apply the scaler itself
            clock = GXDLMSClock("0.0.1.0.0.255")
            c.updateValue(clock, 2, read(c.read(clock, 2)).value)
            assert abs(clock.time.value.timestamp() - datetime.now().timestamp()) < 5 or clock.time.value.year == datetime.now().year
            pg = GXDLMSProfileGeneric("1.0.99.1.0.255")
            c.updateValue(pg, 3, read(c.read(pg, 3)).value)
            c.updateValue(pg, 2, read(c.readRowsByEntry(pg, 1, 12)).value)
            assert len(pg.buffer) == 12 and len(pg.captureObjects) == 4
            if it == InterfaceType.HDLC:
                xfer(c.disconnectRequest())
            s.close()
        assert not meter.refused
    finally:
        loop.call_soon_threadsafe(meter.stop)
        loop.call_soon_threadsafe(loop.stop)


def test_interop_dlms_cosem_client_reads_the_simulator():
    """dlms-cosem (MIT, test-only) over the TCP wrapper with low-level security."""
    pytest.importorskip("dlms_cosem")
    from dlms_cosem import cosem, enumerations
    from dlms_cosem.client import DlmsClient
    from dlms_cosem.io import BlockingTcpIO, TcpTransport
    from dlms_cosem.security import LowLevelSecurityAuthentication
    loop, meter = _thread_meter()
    try:
        io = BlockingTcpIO(host="127.0.0.1", port=meter.wrapper_port)
        transport = TcpTransport(client_logical_address=32, server_logical_address=1, io=io)
        client = DlmsClient(transport=transport, authentication=LowLevelSecurityAuthentication(secret=PASSWORD))
        with client.session() as dlms:
            raw = dlms.get(cosem.CosemAttribute(interface=enumerations.CosemInterface.REGISTER,
                                                instance=cosem.Obis(1, 0, 14, 7, 0), attribute=2))
            freq = X.decode(raw)[0]
            assert 4990 < freq < 5010
            raw = dlms.get(cosem.CosemAttribute(interface=enumerations.CosemInterface.DATA, instance=cosem.Obis(0, 0, 96, 1, 0), attribute=2))
            assert X.decode(raw)[0] == "OPC2026000417"
        assert set(meter.services) <= {"AARQ", "GET", "RELEASE"}
    finally:
        loop.call_soon_threadsafe(meter.stop)
        loop.call_soon_threadsafe(loop.stop)
