"""Wireless M-Bus connector tests: frames (format A CRCs, CI fields), AES modes 5 and 7 (with the AFL MAC), the three
receiver protocols, and the connector end to end against tools/simulators/wmbus_meters.py: values, wrong and missing
keys, meters heard but not configured, silence, browse, read-only. Independent decoder, test-only: wmbusmeters
(GPL-3) decrypts the simulator's telegrams when WMBUSMETERS points at its binary.

Run from the repository root:  python -m pytest connectors/wmbus/tests -q
"""
import asyncio
import os
import pathlib
import subprocess
import sys

ROOT = pathlib.Path(__file__).resolve().parents[3]
for p in ("connectors/sdk-python", "connectors/wmbus", "tools/simulators"):
    sys.path.insert(0, str(ROOT / p))

import pytest  # noqa: E402

from opcare_connector_sdk import ALLOW  # noqa: E402
from opcare_connector_sdk import mbus as M  # noqa: E402
from opcare_connector_sdk.testing import Harness  # noqa: E402
from wmbus_connector import WmbusConnector  # noqa: E402
from wmbus_meters import ELEC_KEY, WATER_KEY, WmbusAir, amber_frame, default_meters, imst_frame  # noqa: E402

SITE = "hq-cairo"
SECRETS = {"water-key": WATER_KEY.hex(), "elec-key": ELEC_KEY.hex(), "bad-key": "00" * 16}
DEVICES = [{"id": "water", "name": "Building B water", "meter_id": "12345678", "key_ref": "water-key"},
           {"id": "heat", "meter_id": "23456789"}, {"id": "elec", "meter_id": "34567890", "key_ref": "elec-key"}]
POINTS = [("water", "volume", {"quantity": "volume"}, "float"), ("water", "volume-month", {"quantity": "volume", "storage": 1}, "float"),
          ("water", "battery-days", {"quantity": "remaining_battery_days"}, "int"), ("heat", "energy", {"quantity": "energy"}, "float"),
          ("heat", "flow-temp", {"quantity": "flow_temperature"}, "float"), ("elec", "power", {"quantity": "power"}, "float"),
          ("elec", "voltage", {"quantity": "voltage"}, "float"), ("elec", "missing", {"quantity": "pressure"}, "float")]


def cfg(port, receiver="imst", devices=DEVICES, points=POINTS):
    return {"spec": "1.0", "revision": 1, "site": SITE, "source_id": "src-test", "type": "wmbus", "name": "Building B radio meters",
            "enabled": True, "connection": {"receiver": receiver, "host": "127.0.0.1", "port": port, "link_mode": "C1+T1", "devices": devices},
            "acquisition": {"batch_max_ms": 100, "integrity_s": 0},
            "points": [{"tag_id": f"{SITE}.wmbus.{n}", "address": {"device": d, **a}, "data_type": dt} for d, n, a, dt in points]}


def test_frames_crypto_and_receivers():
    water, heat, elec, other = default_meters()
    t = water.frame()
    f = M.parse_frame(t)
    assert (f.id, f.manufacturer, f.medium, f.ci) == ("12345678", "OPC", "water", 0x7A)
    assert M.parse_frame(M.add_format_a(t)).raw == t                               # format A CRCs are stripped
    assert M.strip_format_a(t) is None
    dec = M.decode_wireless(f, WATER_KEY)
    assert dec.security_mode == 5 and dec.encrypted and dec.records[0].quantity == "volume"
    with pytest.raises(M.MbusError, match="key"):
        M.decode_wireless(f, None)
    with pytest.raises(M.MbusError, match="key"):
        M.decode_wireless(f, bytes(16))
    e = M.decode_wireless(M.parse_frame(elec.frame()), ELEC_KEY)
    assert e.security_mode == 7 and [r.quantity for r in e.records] == ["energy", "power", "voltage", "current"]
    with pytest.raises(M.MbusError, match="authentication code"):
        M.decode_wireless(M.parse_frame(elec.frame()), WATER_KEY)
    assert M.decode_wireless(M.parse_frame(heat.frame())).security_mode == 0
    # the receivers' own framing
    from wmbus_connector.receivers import Receiver

    class S:
        def __init__(self, data):
            self.data = data

        async def read(self, n):
            d, self.data = self.data, b""
            return d

    class G:
        def check(self, op):
            pass

    async def one(kind, data):
        return await Receiver(S(data), G(), kind).telegram()
    for kind, data in (("imst", imst_frame(t, 0x90)), ("amber", amber_frame(t, 0x90)), ("raw", (M.add_format_a(t).hex() + "\n").encode())):
        got, rssi = asyncio.run(one(kind, b"\x00junk" + data if kind != "raw" else data))
        assert M.parse_frame(got).raw == t and (rssi == -130 if kind != "raw" else rssi is None), kind
    assert ALLOW["wmbus"] == frozenset({"RECEIVER_SETUP", "RECEIVE"})


@pytest.mark.parametrize("receiver", ["imst", "amber", "raw"])
def test_meters_keys_unknown_meters_silence_and_read_only(receiver):
    async def run():
        air = await WmbusAir(interval_s=0.5).start()
        try:
            async with Harness(WmbusConnector(), site=SITE, secrets=SECRETS) as h:
                res = (await h.admin("test_connection", {"config": cfg(air.ports[receiver], receiver)}, timeout_ms=20000))["result"]["devices"]
                assert [r["ok"] for r in res] == [True, True, True], res
                assert res[0]["info"]["security_mode"] == 5 and res[2]["info"]["security_mode"] == 7 and res[0]["info"]["heard_meters"] == 4
                if receiver != "raw":
                    assert res[0]["info"]["rssi_dbm"] == -74 - 40
                h.config(cfg(air.ports[receiver], receiver))
                await h.wait_for(lambda: len(h.mq.latest()) == len(POINTS), 10, "values")
                v = {k.split(".")[-1]: x for k, x in h.mq.latest().items()}
                assert v["volume"]["v"] > 1000 and v["volume-month"]["v"] == pytest.approx(v["volume"]["v"] - 5, abs=0.2)
                assert v["battery-days"]["v"] == 2911 and v["energy"]["v"] > 1000 and 60 < v["flow-temp"]["v"] < 80
                assert 1.5 < v["power"]["v"] < 3 and 229 < v["voltage"]["v"] < 233 and (v["missing"]["q"], v["missing"]["f"]) == (4, ["NOT_FOUND"])
                top = (await h.admin("browse", {"config": cfg(air.ports[receiver], receiver), "path": ""}))["result"]["items"]
                other = next(i for i in top if i["path"] == "heard:99999999")
                assert other["device_entry"]["meter_id"] == "99999999" and other["info"]["encrypted"] is True
                recs = (await h.admin("browse", {"config": cfg(air.ports[receiver], receiver), "path": "elec"}))["result"]["items"]
                assert {r["name"] for r in recs} == {"energy", "power", "voltage", "current"}
                assert next(r for r in recs if r["name"] == "voltage")["info"]["unit"] == "V"
                diag = (await h.admin("get_diagnostics"))["result"]["connector"]
                assert diag["decoded"] >= 3 and diag["receiver"]["kind"] == receiver
                assert h.schema_errors() == []
            if receiver == "imst":
                assert any(s.startswith("imst SET_CONFIG mode 10") for s in air.setup)          # C1+T1
            if receiver == "amber":
                assert any(s == "amber SET_MODE 9" for s in air.setup)
            assert all(("SET_CONFIG" in s or "SET_MODE" in s) for s in air.setup)               # nothing else was sent
        finally:
            air.stop()
    asyncio.run(run())


def test_wrong_key_silence_and_validation():
    async def run():
        air = await WmbusAir(interval_s=0.5).start()
        try:
            async with Harness(WmbusConnector(), site=SITE, secrets=SECRETS) as h:
                devs = [{**DEVICES[0], "key_ref": "bad-key"}, {"id": "nokey", "meter_id": "34567890"}, {"id": "ghost", "meter_id": "55555555", "silence_s": 30}]
                res = (await h.admin("test_connection", {"config": cfg(air.ports["raw"], "raw", devs, [])}, timeout_ms=20000))["result"]["devices"]
                assert res[0]["error"]["code"] == "AUTH_FAILED" and res[1]["error"]["code"] == "AUTH_FAILED"
                assert res[2]["error"]["code"] == "TIMEOUT" and "not heard" in res[2]["error"]["message"]
                h.config(cfg(air.ports["raw"], "raw", devs, [("water", "v", {"quantity": "volume"}, "float")]))
                await h.wait_for(lambda: any(m.get("type") == "conn.auth_failed" for m in h.mq.msgs("event")), 10, "auth failure")
                air.stop()
                await h.wait_for(lambda: any(m.get("type") == "wmbus.receiver_lost" for m in h.mq.msgs("event")), 10, "receiver lost")
            errs = await WmbusConnector().validate(cfg(1, "raw", [{"id": "a", "meter_id": "1"}, {"id": "b", "meter_id": "12345678"}, {"id": "c", "meter_id": "12345678"}],
                                                       [("x", "p", {"quantity": "volume"}, "float"), ("a", "q", {}, "float")]))
            assert any("is also b" in e for e in errs) and any("unknown device" in e for e in errs) and any("either record" in e for e in errs)
        finally:
            air.stop()
    asyncio.run(run())


@pytest.mark.skipif(not os.environ.get("WMBUSMETERS"), reason="wmbusmeters not built (CI sets WMBUSMETERS)")
def test_interop_wmbusmeters_decrypts_the_simulator():
    """wmbusmeters (GPL-3, test-only) decrypts mode 5 and mode 7 telegrams of the simulator (with the AFL MAC) and
    reads the same value information blocks."""
    water, heat, elec, _ = default_meters()
    for meter, key, want in ((water, WATER_KEY, ["Volume l", "Volume flow l/h", "Remaining battery in days"]),
                             (elec, ELEC_KEY, ["Energy Wh", "Power W", "10^-1 Volts", "10^-3 Ampere"]),
                             (heat, None, ["Energy kWh", "Flow temperature 10⁻² °C", "Fabrication no"])):
        args = [os.environ["WMBUSMETERS"], f"--analyze={key.hex()}" if key else "--analyze", meter.frame().hex().upper()]
        out = subprocess.run(args, capture_output=True, text=True, timeout=30).stdout
        if key:
            assert "decrypt check bytes (OK)" in out, out
        assert "mac check failed" not in out.lower()
        for w in want:
            assert w in out, (w, out)
