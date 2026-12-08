"""IPMI connector tests (spec 15.52): the RMCP+ handshake with cipher suites 17 and 3, the SDR repository read in
chunks, analog and discrete sensors with thresholds, chassis status, DCMI power, a fan that fails (SEL event and
uncertain quality), wrong passwords, browse, and proof that only read commands reach the BMC.

Independent implementations, when present (CI): ipmitool talks to our simulated BMC with both cipher suites
(OPCARE_IPMITOOL=1); the connector reads OpenIPMI's lanserv BMC simulator ipmi_sim (OPCARE_IPMI_SIM=host:port).

Run from the repository root:  python -m pytest connectors/ipmi/tests -q
"""
import asyncio
import os
import pathlib
import shutil
import struct
import subprocess
import sys

ROOT = pathlib.Path(__file__).resolve().parents[3]
for p in ("connectors/sdk-python", "connectors/ipmi", "tools/simulators"):
    sys.path.insert(0, str(ROOT / p))

import pytest  # noqa: E402

from ipmi_bmc import IpmiBmc  # noqa: E402
from ipmi_connector import IpmiConnector  # noqa: E402
from ipmi_connector import rmcp as R  # noqa: E402
from opcare_connector_sdk.testing import Harness  # noqa: E402

SITE = "site-a"


def config(devices: list[dict], points: list, extra: dict | None = None, scan: int = 1000) -> dict:
    return {"spec": "1.0", "revision": 1, "site": SITE, "source_id": "src-test", "type": "ipmi", "name": "IPMI", "enabled": True,
            "connection": {"devices": devices, "username": "admin", "password_ref": "ipmi-pw", "timeout_ms": 1000, "retries": 1, **(extra or {})},
            "acquisition": {"default_scan_ms": scan, "batch_max_ms": 100, "integrity_s": 0},
            "points": [{"tag_id": f"{SITE}.{t}", "address": a, "data_type": dt} for t, a, dt in points]}


def test_sdr_decoding_and_conversion():
    sd = R.parse_sdr(bytes.fromhex("0700510131") + bytes([0x20, 0, 0x41, 7, 1, 0x7F, 0x68, 2, 1]) + bytes(6)
                     + bytes([0, 4, 0, 0, 6, 0, 0, 0, 0, 0xE0, 0, 0, 0, 0, 0xFF, 0, 0, 215, 210, 0, 185, 190, 2, 2, 0, 0, 0, 0xC3]) + b"12V")
    assert (sd.name, sd.units, sd.m, sd.r_exp) == ("12V", "V", 6, -2) and sd.convert(201) == pytest.approx(12.06)
    neg = R.Sdr(1, 1, "t", analog=2, m=1)
    assert neg.convert(0xFE) == -2 and R.threshold_state(0b000011) == "lower_critical" and R.threshold_state(0) == "ok"
    msg = R.ipmi_request(R.NETFN_APP, 0x01, b"", 5)
    nf, seq, cmd, data, _ = R.ipmi_request_parse(msg)
    assert (nf, seq, cmd, data) == (R.NETFN_APP, 5, 0x01, b"")
    keys = R.derive(17, R.pad_key(b"pw"), bytes(16), bytes(16), 0x14, b"admin")
    pkt = R.v20_packet(R.PT_IPMI, 7, 3, b"hello world", keys)
    assert R.parse_packet(pkt, keys)[1:] == (R.PT_IPMI, 7, 3, b"hello world")
    bad = pkt[:-1] + bytes([pkt[-1] ^ 1])
    with pytest.raises(R.IpmiError):
        R.parse_packet(bad, keys)


def test_bmc_through_the_connector():
    async def run():
        bmc = await IpmiBmc(fan_fails_after=3).start()
        D = "srv-07"
        pts = [("cpu1", {"device": D, "sensor": "CPU1 Temp"}, "float"), ("inlet", {"device": D, "sensor": "inlet temp"}, "float"),
               ("fan3", {"device": D, "sensor": "Fan3"}, "float"), ("fan3-state", {"device": D, "sensor": "Fan3", "field": "state"}, "string"),
               ("fan3-status", {"device": D, "sensor": "Fan3", "field": "status"}, "int"), ("v12", {"device": D, "sensor_number": 0x41}, "float"),
               ("psu-w", {"device": D, "sensor": "PSU1 Power"}, "float"), ("ps1", {"device": D, "sensor": "PS1 Status"}, "int"),
               ("intrusion", {"device": D, "sensor": "Intrusion"}, "bool"), ("power-on", {"device": D, "chassis": "power_on"}, "bool"),
               ("restore", {"device": D, "chassis": "restore_policy"}, "string"), ("dcmi", {"device": D, "summary": "power_watts"}, "float"),
               ("sel", {"device": D, "summary": "sel_entries"}, "int"), ("fw", {"device": D, "summary": "firmware"}, "string"),
               ("missing", {"device": D, "sensor": "No Such"}, "float")]
        async with Harness(IpmiConnector(), site=SITE, secrets={"ipmi-pw": "Ipmi@2026\n"}) as h:
            h.config(config([{"id": D, "host": "127.0.0.1", "port": bmc.port}], pts, {"sel_scan_ms": 5000}))
            await h.wait_for(lambda: len(h.mq.latest()) == len(pts), timeout=10, what="all values")
            v = {k.split(".", 1)[1]: x for k, x in h.mq.latest().items()}
            assert 40 < v["cpu1"]["v"] < 60 and 21 < v["inlet"]["v"] < 25 and v["fan3"]["v"] > 7000 and v["fan3-state"]["v"] == "ok"
            assert v["v12"]["v"] == pytest.approx(12.06, abs=0.07) and 190 < v["psu-w"]["v"] < 240 and v["ps1"]["v"] == 1
            assert v["intrusion"]["v"] is False and v["power-on"]["v"] is True and v["restore"]["v"] == "always-on"
            assert 190 < v["dcmi"]["v"] < 240 and v["sel"]["v"] == 1 and v["fw"]["v"] == "2.47"
            assert v["missing"]["q"] == 4 and v["missing"]["f"] == ["SENSOR_NOT_FOUND"]
            await h.wait_for(lambda: h.mq.latest()[f"{SITE}.fan3-state"]["v"] == "lower_critical", timeout=8, what="fan 3 fails")
            f3 = h.mq.latest()[f"{SITE}.fan3"]
            assert f3["v"] == 1200 and f3["q"] == 64 and f3["f"] == ["LOWER_CRITICAL"] and h.mq.latest()[f"{SITE}.fan3-status"]["v"] == 2
            await h.wait_for(lambda: any(e["type"] == "ipmi.sel" for e in h.mq.msgs("event")), timeout=10, what="SEL event")
            ev = [e for e in h.mq.msgs("event") if e["type"] == "ipmi.sel"]
            assert len(ev) == 1 and ev[0]["severity"] == "high" and ev[0]["message"] == "Fan3 (Fan): lower critical going low, reading 1200 RPM asserted"
            items = {i["name"]: i for i in (await h.admin("browse", {"path": D}))["result"]["items"]}
            assert items["CPU1 Temp (°C)"]["info"]["upper_critical"] == 95 and items["Fan3 state"]["address"]["field"] == "state"
            assert items["Chassis: intrusion"]["address"] == {"device": D, "chassis": "intrusion"} and items["DCMI power reading (W)"]["info"]["unit"] == "W"
            t = (await h.admin("test_connection"))["result"]["devices"][0]
            assert t["ok"] and t["info"]["cipher_suite"] == 17 and t["info"]["sdr_records"] == 9 and t["info"]["points_found"] == "14 of 15"
            assert h.schema_errors() == []
        assert bmc.writes == [] and bmc.opened >= 2 and not bmc.sessions                          # every session closed again
        allowed = {(R.NETFN_APP, c) for c in (0x01, 0x38, 0x3B, 0x3C)} | {(R.NETFN_CHASSIS, 0x01), (R.NETFN_SE, 0x2D), (R.NETFN_DCMI, 0x02)} | \
                  {(R.NETFN_STORAGE, c) for c in (0x22, 0x23, 0x40, 0x43)}
        assert set(bmc.commands) <= allowed, set(bmc.commands) - allowed
        bmc.stop()
    asyncio.run(run())


def test_suite_3_wrong_password_and_guard():
    async def run():
        bmc = await IpmiBmc(suites=(3,)).start()
        c = IpmiConnector()
        c.secret = lambda ref: {"ipmi-pw": "Ipmi@2026", "bad": "nope"}[ref]
        res = await c.test_connection(config([{"id": "a", "host": "127.0.0.1", "port": bmc.port},
                                              {"id": "b", "host": "127.0.0.1", "port": bmc.port, "password_ref": "bad"},
                                              {"id": "c", "host": "127.0.0.1", "port": bmc.port, "username": "nobody"}], []))
        d = res["devices"]
        assert d[0]["ok"] and d[0]["info"]["cipher_suite"] == 3                   # suite 17 refused, 3 accepted
        assert [x["error"]["code"] for x in d[1:]] == ["AUTH_FAILED", "AUTH_FAILED"]
        # the guard: a write command never leaves the connector
        s = R.Session("127.0.0.1", bmc.port, "admin", "Ipmi@2026", guard=c.guard)
        await s.open()
        from opcare_connector_sdk import ConnectorError
        with pytest.raises(ConnectorError):
            await s.command(R.NETFN_CHASSIS, 0x02, bytes([0x00]), "CHASSIS_CONTROL")             # power down: refused before sending
        await s.close()
        assert bmc.writes == [] and (R.NETFN_CHASSIS, 0x02) not in bmc.commands
        res = await c.test_connection(config([{"id": "x", "host": "127.0.0.1", "port": 9}], [], {"timeout_ms": 300, "retries": 0}))
        assert res["devices"][0]["error"]["code"] in ("CONN_TIMEOUT", "CONN_REFUSED")
        bmc.stop()
    asyncio.run(run())


@pytest.mark.skipif(not os.environ.get("OPCARE_IPMITOOL") or not shutil.which("ipmitool"), reason="needs ipmitool (OPCARE_IPMITOOL=1, CI)")
def test_simulator_against_ipmitool():
    async def run():
        bmc = await IpmiBmc().start()

        def tool(*args, suite=17):
            return subprocess.run(["ipmitool", "-I", "lanplus", "-H", "127.0.0.1", "-p", str(bmc.port), "-U", "admin", "-P", "Ipmi@2026",
                                   "-C", str(suite), "-N", "2", "-R", "2", *args], capture_output=True, text=True, timeout=30)
        for suite in (17, 3):
            r = await asyncio.to_thread(tool, "sdr", "list", suite=suite)
            assert r.returncode == 0, r.stderr
            rows = {ln.split("|")[0].strip(): ln.split("|")[1].strip() for ln in r.stdout.splitlines() if "|" in ln}
            assert rows["CPU1 Temp"].endswith("degrees C") and rows["Fan1"].endswith("RPM") and rows["12V"].endswith("Volts")
        r = await asyncio.to_thread(tool, "sensor", "get", "Inlet Temp")
        assert r.returncode == 0 and "Upper Critical        : 42.000" in r.stdout, r.stdout + r.stderr
        r = await asyncio.to_thread(tool, "chassis", "status")
        assert "System Power         : on" in r.stdout
        r = await asyncio.to_thread(tool, "dcmi", "power", "reading")
        assert "Instantaneous power reading" in r.stdout
        r = await asyncio.to_thread(tool, "sel", "list")
        assert r.returncode == 0 and "Event Logging Disabled" in r.stdout, r.stdout + r.stderr
        r = await asyncio.to_thread(tool, "chassis", "power", "off")                # a write: the simulator refuses it and records it
        assert r.returncode != 0 and bmc.writes
        bmc.stop()
    asyncio.run(run())


@pytest.mark.skipif(not os.environ.get("OPCARE_IPMI_SIM"), reason="needs OpenIPMI's ipmi_sim (OPCARE_IPMI_SIM=host:port, CI)")
def test_openipmi_lanserv_simulator():
    async def run():
        host, port = os.environ["OPCARE_IPMI_SIM"].rsplit(":", 1)
        c = IpmiConnector()
        c.secret = lambda ref: os.environ.get("OPCARE_IPMI_SIM_PASSWORD", "test")
        cfg = config([{"id": "sim", "host": host, "port": int(port), "username": os.environ.get("OPCARE_IPMI_SIM_USER", "ipmiusr")}],
                     [("p", {"device": "sim", "chassis": "power_on"}, "bool")], {"timeout_ms": 2000})
        res = await c.test_connection(cfg)
        d = res["devices"][0]
        assert d["ok"], d
        assert d["info"]["ipmi"] == "2.0" and d["info"]["points_found"] == "1 of 1"
        b = await c.browse({"config": cfg, "path": "sim"})
        assert any(i["address"].get("chassis") == "power_on" for i in b["items"])
        cpu = next(i for i in b["items"] if i["name"] == "CPU Temp (°C)")                     # the SDR and reading set in sim.emu
        raw = None
        if cpu["info"]["sample"] != 42:                                                    # for the failure message: the raw answer
            sess = R.Session(host, int(port), os.environ.get("OPCARE_IPMI_SIM_USER", "ipmiusr"), c.secret("x"), suites=(3,), guard=c.guard)
            await sess.open()
            try:
                raw = (await sess.command(R.NETFN_SE, 0x2D, bytes([1]), "GET_SENSOR_READING")).hex()
            except R.IpmiError as e:
                raw = f"{e} cc={e.cc}"
            await sess.close()
        assert cpu["info"]["sample"] == 42 and cpu["info"]["upper_critical"] == 90, (cpu, raw)
    asyncio.run(run())
