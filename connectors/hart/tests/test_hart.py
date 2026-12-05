"""HART connector tests: frames, packed ASCII, command parsers and qualities; the connector end to end against
tools/simulators/hart_devices.py over HART-IP (UDP and TCP), through a multiplexer (sub-devices by unique address
and by command 77) and on a serial HART loop (pyserial's socket:// URL, with the modem echo); browse with the
sub-device list and the loop search; events; read-only. Independent client, test-only: hartip-py (GPL-3) reads the
simulator when it is installed (CI job oil-gas-interop).

Run from the repository root:  python -m pytest connectors/hart/tests -q
"""
import asyncio
import pathlib
import sys
import threading

ROOT = pathlib.Path(__file__).resolve().parents[3]
for p in ("connectors/sdk-python", "connectors/hart", "tools/simulators"):
    sys.path.insert(0, str(ROOT / p))

import pytest  # noqa: E402

from opcare_connector_sdk import ALLOW, ReadOnlyGuard  # noqa: E402
from opcare_connector_sdk.testing import Harness  # noqa: E402
from hart_connector import HartConnector  # noqa: E402
from hart_connector import hart as H  # noqa: E402
from hart_devices import HartIpServer, SerialLoop, default_devices  # noqa: E402

SITE = "hq-cairo"


def cfg(ip_port, gas_port, serial_port, protocol="udp", points=None, devices=None, scan=1000):
    devices = devices or [
        {"id": "mux", "name": "Wellpad multiplexer", "host": "127.0.0.1", "port": ip_port, "protocol": protocol},
        {"id": "pt-101", "name": "Wellhead pressure", "via": "mux", "unique_id": "21A000A101"},
        {"id": "tt-102", "via": "mux", "unique_id": "21A100A102", "card": 1, "channel": 1},
        {"id": "ft-103", "via": "mux", "unique_id": "21A200A103"},
        {"id": "gas", "name": "H2S detector", "host": "127.0.0.1", "port": gas_port, "protocol": protocol},
        {"id": "lt-301", "transport": "serial", "serial": {"device": f"socket://127.0.0.1:{serial_port}"}, "polling_address": 1},
        {"id": "pt-302", "transport": "serial", "serial": {"device": f"socket://127.0.0.1:{serial_port}"}, "polling_address": 2}]
    points = points or [("pt-101", "pressure", {"variable": "pv"}, "float"), ("pt-101", "current", {"variable": "loop_current"}, "float"),
                        ("pt-101", "sensor-temp", {"variable": "device_variable", "code": 1}, "float"),
                        ("tt-102", "temperature", {"variable": "pv"}, "float"), ("tt-102", "percent", {"variable": "percent_range"}, "float"),
                        ("ft-103", "mass-flow", {"variable": "pv"}, "float"), ("ft-103", "density", {"variable": "sv"}, "float"),
                        ("ft-103", "total", {"variable": "device_variable", "code": 3}, "float"),
                        ("gas", "h2s", {"variable": "pv"}, "float"), ("gas", "status", {"variable": "device_status"}, "int"),
                        ("lt-301", "level", {"variable": "pv"}, "float"), ("lt-301", "volume", {"variable": "sv"}, "float"),
                        ("pt-302", "discharge", {"variable": "pv"}, "float"),
                        ("pt-302", "dv-hart5", {"variable": "device_variable", "code": 0}, "float"),     # HART 5: no command 9
                        ("ft-103", "missing", {"variable": "device_variable", "code": 9}, "float")]
    return {"spec": "1.0", "revision": 1, "site": SITE, "source_id": "src-test", "type": "hart", "name": "Wellpad 7 instruments",
            "enabled": True, "connection": {"devices": devices},
            "acquisition": {"batch_max_ms": 100, "integrity_s": 0, "default_scan_ms": scan, "request_timeout_ms": 2000},
            "points": [{"tag_id": f"{SITE}.hart.{n}", "address": {"device": d, **a}, "data_type": dt} for d, n, a, dt in points]}


async def sims():
    mux, gas, loop = default_devices()
    a = await HartIpServer([mux]).start()
    b = await HartIpServer([gas]).start()
    c = await SerialLoop(loop, echo=True).start()
    return (mux, gas, loop), (a, b, c)


def test_frames_ascii_and_parsers():
    f = H.build_frame(H.short_address(0), 0)
    assert f == bytes([0x02, 0x80, 0x00, 0x00, 0x82])
    frame, used = H.parse_frame(b"\xFF\xFF" + f + b"rest")
    assert used == 2 + len(f) and frame.command == 0 and not frame.is_long and frame.kind == 2
    long = H.build_frame(H.long_address(bytes.fromhex("26060A1B2C")), 3, ack=True)
    assert long[0] == 0x86 and long[1] == 0x80 | 0x26 and H.parse_frame(long)[0].is_long
    with pytest.raises(H.HartError, match="checksum"):
        H.parse_frame(f[:-1] + b"\x00")
    assert H.unpack_ascii(H.pack_ascii("PT-101", 6)) == "PT-101" and H.unpack_ascii(H.pack_ascii("ab", 6)) == "AB"
    r = H.check_reply(3, bytes([0, 0x41]) + b"\x41\x80\x00\x00")
    assert r.status_text == ["configuration changed", "primary variable out of limits"]
    with pytest.raises(H.HartError, match="not implemented"):
        H.check_reply(6, bytes([64, 0]))
    with pytest.raises(H.HartError, match="communication error"):
        H.check_reply(3, bytes([0x88, 0]))
    d3 = H.parse_cmd3(bytes.fromhex("41480000") + bytes([12]) + bytes.fromhex("45A8C000") + bytes([32]) + bytes.fromhex("421A0000"))
    assert d3 == {"current": (12.5, 39), "pv": (5400.0, 12), "sv": (38.5, 32)}
    assert H.variable_quality(0xC0) == 192 and H.variable_quality(0x40) == 80 and H.variable_quality(0x80) == 216
    assert H.variable_quality(0x00) == 0 and H.variable_quality(0xD0) == 84
    assert H.status_quality(0x80, "pv") == 12 and H.status_quality(0x01, "pv") == 84 and H.status_quality(0x01, "sv") == 192
    assert H.status_quality(0x08, "current") == 216 and H.unit_name(12) == "kPa" and H.unit_name(199) == "unit 199"
    assert "CMD_6" not in ALLOW["hart"] and "CMD_77" in ALLOW["hart"] and "CMD_3" in ALLOW["hart"]


def test_values_through_hart_ip_multiplexer_and_serial_loop():
    pytest.importorskip("serial")                                          # the FSK loop is a pyserial socket:// line
    async def run():
        (mux, gas, loop), (a, b, c) = await sims()
        try:
            async with Harness(HartConnector(), site=SITE) as h:
                res = (await h.admin("test_connection", {"config": cfg(a.port, b.port, c.port)}, timeout_ms=20000))["result"]["devices"]
                assert [r["ok"] for r in res] == [True] * 7, res
                info = {r["id"]: r["info"] for r in res}
                assert info["mux"]["io_system"] and info["mux"]["tag"] == "MUX-1" and info["pt-101"]["pv_unit"] == "kPa"
                assert info["pt-101"]["long_tag"] == "PT-101 Wellhead pressure" and info["pt-302"]["hart_revision"] == 5
                assert info["lt-301"]["unique_id"] == "21C000C001" and info["gas"]["pv_unit"] == "ppm"
                h.config(cfg(a.port, b.port, c.port))
                await h.wait_for(lambda: len(h.mq.latest()) == 15, 15, "values")
                v = {k.split(".")[-1]: x for k, x in h.mq.latest().items()}
                assert 5200 < v["pressure"]["v"] < 5600 and v["pressure"]["q"] == 192
                assert 12 < v["current"]["v"] < 13.3 and 37 < v["sensor-temp"]["v"] < 40
                assert 60 < v["temperature"]["v"] < 67 and 40 < v["percent"]["v"] < 46          # through command 77
                assert 40000 < v["mass-flow"]["v"] < 42500 and 841 < v["density"]["v"] < 843 and v["total"]["v"] > 1.2e6
                assert 0 <= v["h2s"]["v"] < 2.1 and v["status"]["v"] == 0
                assert 7.3 < v["level"]["v"] < 7.5 and 2270 < v["volume"]["v"] < 2310 and 18 < v["discharge"]["v"] < 19
                assert (v["dv-hart5"]["q"], v["dv-hart5"]["f"]) == (4, ["OP_UNSUPPORTED"])
                assert (v["missing"]["q"], v["missing"]["f"]) == (4, ["NOT_FOUND"])
                # a malfunction and a configuration change raise events; the PV turns bad
                n = len(h.mq.msgs("event"))
                mux.subs[0][2].malfunction = True
                mux.subs[0][2].status |= 0x40
                mux.subs[0][2].config_counter += 1
                await h.wait_for(lambda: {m["type"] for m in h.mq.msgs("event")[n:]} >= {"hart.malfunction", "hart.config_changed"}, 10, "events")
                await h.wait_for(lambda: h.mq.latest()[f"{SITE}.hart.pressure"]["q"] == 12, 5, "bad pv")
                assert h.mq.latest()[f"{SITE}.hart.sensor-temp"]["q"] == 12
                diag = (await h.admin("get_diagnostics"))["result"]["connector"]
                assert diag["config_changes"] == 1 and diag["devices"]["pt-101"]["unique_id"] == "21A000A101"
                # the gas detector stops answering: only it is unreachable
                b.stop()
                await h.wait_for(lambda: any(m.get("type") == "conn.lost" and "gas" in str(m) for m in h.mq.msgs("event")), 15, "gas lost")
                assert h.schema_errors() == []
            sent = [x for d in (mux, gas, *loop, *[s for _, _, s in mux.subs]) for x in d.commands]
            assert set(sent) <= {0, 2, 3, 9, 13, 20, 77} and not any(d.refused for d in (mux, gas, *loop, *[s for _, _, s in mux.subs]))
        finally:
            for s in (a, b, c):
                s.stop()
    asyncio.run(run())


def test_tcp_browse_subdevices_loop_search_and_validation():
    pytest.importorskip("serial")                                          # the FSK loop is a pyserial socket:// line
    async def run():
        (mux, gas, loop), (a, b, c) = await sims()
        try:
            async with Harness(HartConnector(), site=SITE) as h:
                conf = cfg(a.port, b.port, c.port, "tcp")
                top = (await h.admin("browse", {"config": conf, "path": ""}))["result"]["items"]
                assert {"subdevices:mux", "scan:lt-301"} <= {i["path"] for i in top}
                subs = (await h.admin("browse", {"config": conf, "path": "subdevices:mux"}, timeout_ms=20000))["result"]["items"]
                assert [s["device_entry"]["unique_id"] for s in subs] == ["21A000A101", "21A100A102", "21A200A103"]
                assert subs[1]["device_entry"] == {"id": "tt-102", "name": "TT-102 Separator temperature", "via": "mux",
                                                   "unique_id": "21A100A102", "card": 1, "channel": 1} and subs[1]["info"]["known"]
                found = (await h.admin("browse", {"config": conf, "path": "scan:lt-301", "last": 4}, timeout_ms=30000))["result"]["items"]
                assert [(i["device_entry"]["polling_address"], i["device_entry"]["id"]) for i in found] == [(1, "lt-301"), (2, "pt-302")]
                vars_ = (await h.admin("browse", {"config": conf, "path": "ft-103"}, timeout_ms=20000))["result"]
                names = {i["name"]: i for i in vars_["items"]}
                assert names["PV (primary variable)"]["info"]["unit"] == "kg/h" and names["SV (secondary variable)"]["info"]["unit"] == "kg/m³"
                assert names["Device variable 3"]["address"] == {"device": "ft-103", "variable": "device_variable", "code": 3}
                assert vars_["device"]["long_tag"] == "FT-103 Export oil Coriolis"
                got = (await h.admin("read_now", {"config": conf, "addresses": [{"address": {"device": "gas", "variable": "pv"}}]}))["result"]["values"]
                assert got[0]["q"] == 192
            errs = await HartConnector().validate(cfg(1, 2, 3, devices=[
                {"id": "a", "host": "x"}, {"id": "b", "via": "a"}, {"id": "c", "via": "zz", "unique_id": "00"},
                {"id": "d", "via": "a", "unique_id": "11", "card": 1}, {"id": "e", "host": "x"}],
                points=[("q", "p", {"variable": "pv"}, "float"), ("a", "dv", {"variable": "device_variable"}, "float")]))
            text = "; ".join(errs)
            for want in ("b: a sub-device needs its unique_id", "c: unknown gateway 'zz'", "d: give both card and channel",
                         "e: the same address as a", "unknown device 'q'", "needs its code"):
                assert want in text, (want, errs)
        finally:
            for s in (a, b, c):
                s.stop()
    asyncio.run(run())


def test_guard_blocks_write_commands_and_wrong_instrument():
    pytest.importorskip("serial")                                          # the FSK loop is a pyserial socket:// line
    async def run():
        (mux, gas, loop), (a, b, c) = await sims()
        blocked = []
        try:
            g = ReadOnlyGuard("hart", ALLOW["hart"], on_block=blocked.append)
            link = await H.HartIp.open("127.0.0.1", a.port, g, "udp")
            for cmd in (6, 18, 35, 38, 40, 42, 79):
                with pytest.raises(Exception, match="read-only"):
                    await link.command(H.short_address(0), cmd, b"\x00")
            ident = await H.identify(link, polling_address=0)
            with pytest.raises(Exception, match="read-only"):
                await link.sub_command(H.long_address(ident.unique), 1, 0, bytes.fromhex("21A000A101"), 40, b"\x00\x00\x00\x00")
            await link.close()
            assert blocked == ["CMD_6", "CMD_18", "CMD_35", "CMD_38", "CMD_40", "CMD_42", "CMD_79", "CMD_40"]
            assert not mux.refused and not any(s.refused for _, _, s in mux.subs)
            async with Harness(HartConnector(), site=SITE) as h:                           # a different instrument at the address
                dev = [{"id": "lt", "transport": "serial", "serial": {"device": f"socket://127.0.0.1:{c.port}"}, "polling_address": 1,
                        "unique_id": "21C100C002"}]
                res = (await h.admin("test_connection", {"config": cfg(a.port, b.port, c.port, devices=dev, points=[("lt", "x", {}, "float")])},
                                     timeout_ms=10000))["result"]["devices"]
                assert not res[0]["ok"] and "21C000C001 answers at polling address 1" in res[0]["error"]["message"]
        finally:
            for s in (a, b, c):
                s.stop()
    asyncio.run(run())


def test_interop_hartip_py_reads_the_simulator():
    """hartip-py (GPL-3, test-only, never in an image) reads the simulated multiplexer and a sub-device."""
    hl = pytest.importorskip("hartip.high_level")
    client = pytest.importorskip("hartip.client")
    mux, gas, loop = default_devices()
    ready, box = threading.Event(), {}

    def serve():
        async def m():
            s = await HartIpServer([mux]).start()
            box["port"], box["stop"] = s.port, asyncio.Event()
            ready.set()
            await box["stop"].wait()
            s.stop()
        box["loop"] = asyncio.new_event_loop()
        box["loop"].run_until_complete(m())
    t = threading.Thread(target=serve, daemon=True)
    t.start()
    ready.wait(5)
    try:
        for proto in ("udp", "tcp"):
            with hl.Device(host="127.0.0.1", port=box["port"], protocol=proto) as dev:
                assert dev.tag == "MUX-1" and dev.long_tag == "MUX-1 Wellpad HART multiplexer" and dev.hart_revision == 7
            c = client.HARTIPClient("127.0.0.1", box["port"], protocol=proto)
            c.connect()
            r = c.send_command(3, unique_addr=bytes.fromhex("21A000A101"))
            ours = H.parse_cmd3(r.payload)
            assert r.response_code == 0 and ours["pv"][1] == 12 and 5200 < ours["pv"][0] < 5600
            r = c.send_command(84, unique_addr=bytes.fromhex("21AF00AF01"), data=(3).to_bytes(2, "big"))
            assert H.parse_cmd84(r.payload)["long_tag"] == "FT-103 Export oil Coriolis"
            c.close()
    finally:
        box["loop"].call_soon_threadsafe(box["stop"].set)
        t.join(5)
