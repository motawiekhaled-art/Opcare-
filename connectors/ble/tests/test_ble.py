"""Bluetooth LE connector tests (spec 15.61): decoders against published vectors (BTHome encrypted example, Ruuvi
data format 5 example), and the connector with Ruuvi Gateway, Theengs and raw-JSON gateways through the test broker —
values from BTHome (plain and encrypted), Ruuvi, iBeacon and Eddystone, nearest gateway and RSSI, wrong bindkey,
offline, devices heard but not configured, gateway metrics — never publishing anything.

Independent implementations, when installed (CI): bthome-ble (MIT), ruuvitag-sensor (MIT) and TheengsDecoder
(GPL-3.0, test-only) decode the simulator's advertisements; the values must equal ours.

Run from the repository root:  python -m pytest connectors/ble/tests -q
"""
import asyncio
import importlib.util
import json
import pathlib
import sys

ROOT = pathlib.Path(__file__).resolve().parents[3]
for p in ("connectors/sdk-python", "connectors/ble", "tools/simulators"):
    sys.path.insert(0, str(ROOT / p))

import pytest  # noqa: E402

import ble_network as SIM  # noqa: E402
from ble_connector import BleConnector  # noqa: E402
from ble_connector import decoders as D  # noqa: E402
from mqtt_broker import MqttBroker  # noqa: E402
from opcare_connector_sdk import ALLOW  # noqa: E402
from opcare_connector_sdk.testing import Harness  # noqa: E402

SITE = "site-a"
KEY = "231d39c1d7cc1ab1aee224cd096db932"


def config(conn: dict, points: list[tuple], scan: int = 300, **acq) -> dict:
    return {"spec": "1.0", "revision": 1, "site": SITE, "source_id": "src-test", "type": "ble", "name": "BLE", "enabled": True,
            "connection": conn, "acquisition": {"default_scan_ms": scan, "batch_max_ms": 100, "integrity_s": 0, **acq},
            "points": [{"tag_id": f"{SITE}.{t}", "address": a, "data_type": dt} for t, a, dt in points]}


def vals(h) -> dict:
    return {k.split(".", 1)[1]: v for k, v in h.mq.latest().items()}


def v(h, tag):
    return vals(h).get(tag, {}).get("v")


def test_decoders():
    # BTHome's encrypted example (bthome.io): temperature 25.06 °C, humidity 50.55 %
    r = D.bthome(bytes.fromhex("41a47266c95f730011223378237214"), "54:48:E6:8F:80:A5", bytes.fromhex(KEY))
    assert r["temperature"] == 25.06 and r["humidity"] == 50.55 and r["_encrypted"]
    with pytest.raises(D.DecodeError):
        D.bthome(bytes.fromhex("41a47266c95f730011223378237214"), "54:48:E6:8F:80:A5", bytes(16))
    with pytest.raises(D.DecodeError):
        D.bthome(bytes.fromhex("41a47266c95f730011223378237214"), "54:48:E6:8F:80:A5", None)
    assert D.bthome(bytes.fromhex("40000a016402470903bf13")) == {"_encrypted": False, "_trigger": False, "packet_id": 10, "battery": 100,
                                                                    "temperature": 23.75, "humidity": 50.55}
    assert D.bthome(bytes.fromhex("443a01"))["button"] == "press" and D.bthome(bytes.fromhex("443a01"))["_trigger"]
    # Ruuvi's data format 5 example (docs.ruuvi.com)
    r = D.ruuvi_v5(bytes.fromhex("0512FC5394C37C0004FFFC040CAC364200CDCBB8334C884F"))
    assert (r["temperature"], r["humidity"], r["pressure"], r["battery_voltage"], r["tx_power"], r["movement_counter"], r["measurement_sequence"]) \
        == (24.3, 53.49, 1000.44, 2.977, 4, 66, 205) and r["acceleration_z"] == 1.036 and r["mac"] == "cb:b8:33:4c:88:4f"
    assert D.ibeacon(bytes.fromhex("0215e2c56db5dffb48d2b060d0f5a71096e00001000ac5")) == {
        "uuid": "e2c56db5-dffb-48d2-b060-d0f5a71096e0", "major": 1, "minor": 10, "tx_power": -59}
    assert D.eddystone(bytes.fromhex("10eb03676f6f676c6500"))["url"] == "https://google.com/"
    tlm = D.eddystone(bytes.fromhex("20000bb81a8000000064000004d2"))
    assert tlm == {"frame": "tlm", "adv_count": 100, "uptime_s": 123.4, "battery_voltage": 3.0, "temperature": 26.5}
    ad = D.parse_ad(D.build_ad(name="x", service_data={0xFCD2: b"\x40\x01\x50"}))
    assert ad["flags"] == 6 and ad["name"] == "x" and D.decode(ad, None)[1]["battery"] == 80
    # the simulator's encrypted frames decrypt with the bindkey
    s = SIM.BthomeSensor("3c:2e:f5:aa:bb:cc", kind="door", bindkey=KEY)
    s.door_open = True
    fmt, f = D.decode(D.parse_ad(s.advert()), s.mac, bytes.fromhex(KEY))
    assert fmt == "bthome" and f["door"] is True and f["_counter"] == 1001


def test_gateways_through_the_connector():
    async def run():
        broker = MqttBroker()
        port = await broker.start()
        f = SIM.fleet()
        ruuvi_gw, theengs, raw = SIM.RuuviGateway(broker), SIM.TheengsGateway(broker), SIM.RawGateway(broker)
        conn = {"broker_url": f"mqtt://127.0.0.1:{port}",
                "gateways": [{"id": "cold-store-gw", "kind": "ruuvi_gateway", "mac": ruuvi_gw.mac}, {"id": "dock-gw", "kind": "theengs"},
                             {"id": "proxy", "kind": "raw_json", "topic": "ble/#"}],
                "devices": [{"id": "fridge", "mac": f["fridge"].mac}, {"id": "door", "mac": f["door"].mac.upper(), "bindkey_ref": "door-key"},
                            {"id": "ruuvi", "mac": "CB-B8-33-4C-88-4F", "decoder": "ruuvi"},
                            {"id": "pallet", "ibeacon": {"uuid": f["pallet"].uuid.upper(), "major": 100, "minor": 7}},
                            {"id": "eddy", "eddystone": {"namespace": f["eddy"].ns}}]}
        pts = [("fridge-t", {"device": "fridge", "field": "temperature"}, "float"), ("fridge-batt", {"device": "fridge", "field": "battery"}, "int"),
               ("fridge-rssi", {"device": "fridge", "metric": "rssi"}, "float"), ("fridge-gw", {"device": "fridge", "metric": "gateway"}, "string"),
               ("fridge-gws", {"device": "fridge", "metric": "gateways"}, "int"), ("fridge-online", {"device": "fridge", "metric": "online"}, "bool"),
               ("fridge-fmt", {"device": "fridge", "metric": "format"}, "string"), ("fridge-nope", {"device": "fridge", "field": "co2"}, "float"),
               ("door-open", {"device": "door", "field": "door"}, "bool"), ("door-errs", {"device": "door", "metric": "decode_errors"}, "int"),
               ("ruuvi-t", {"device": "ruuvi", "field": "temperature"}, "float"), ("ruuvi-p", {"device": "ruuvi", "field": "pressure"}, "float"),
               ("ruuvi-move", {"device": "ruuvi", "field": "movement_counter"}, "int"),
               ("pallet-dist", {"device": "pallet", "metric": "distance_m"}, "float"), ("pallet-gw", {"device": "pallet", "metric": "gateway"}, "string"),
               ("eddy-temp", {"device": "eddy", "field": "temperature"}, "float"), ("eddy-ns", {"device": "eddy", "field": "namespace"}, "string"),
               ("gw-online", {"gateway": "cold-store-gw", "metric": "online"}, "bool"), ("gw-devices", {"gateway": "cold-store-gw", "metric": "devices"}, "int"),
               ("dock-adverts", {"gateway": "dock-gw", "metric": "adverts"}, "int")]
        async with Harness(BleConnector(), site=SITE, secrets={"door-key": KEY}) as h:
            h.config(config(conn, pts, offline_after_s=10))
            await asyncio.sleep(0.6)
            
            ruuvi_gw.hear(f["fridge"], rssi=-80)
            theengs.hear(f["fridge"], rssi=-61)
            f["door"].door_open = True
            raw.hear(f["door"])
            ruuvi_gw.hear(f["ruuvi"])
            theengs.hear(f["pallet"], rssi=-65)
            ruuvi_gw.hear(f["eddy"])
            ruuvi_gw.hear(f["eddy"])
            ruuvi_gw.hear(SIM.BthomeSensor("11:22:33:44:55:66", "STRANGER"))
            raw.hear(SIM.IBeacon("66:55:44:33:22:11", "fda50693-a4e2-4fb1-afcf-c6eb07647825", 1, 2))
            await h.wait_for(lambda: v(h, "eddy-temp") is not None and v(h, "door-open") is not None and v(h, "pallet-dist") is not None,
                             timeout=5, what="adverts")
            r = f["fridge"].last
            assert v(h, "fridge-t") == r["temperature"] and v(h, "fridge-batt") == 88 and v(h, "fridge-fmt") == "bthome"
            assert v(h, "fridge-rssi") == -61 and v(h, "fridge-gw") == "theengsgateway" and v(h, "fridge-gws") == 2 and v(h, "fridge-online") is True
            assert vals(h)["fridge-nope"]["f"] == ["NOT_IN_ADVERT"]
            assert v(h, "door-open") is True and v(h, "door-errs") == 0
            rr = f["ruuvi"].last
            assert v(h, "ruuvi-t") == rr["temperature"] and v(h, "ruuvi-p") == 1009.87 and v(h, "ruuvi-move") == 3
            assert v(h, "pallet-dist") == round(10 ** ((-59 + 65) / 20), 2) and v(h, "pallet-gw") == "theengsgateway"
            assert v(h, "eddy-temp") == 19.5 and v(h, "eddy-ns") == "edd1ebeac04e5defa017"
            await h.wait_for(lambda: v(h, "gw-devices") == 4 and v(h, "dock-adverts") == 2, timeout=3, what="gateway metrics")
            assert v(h, "gw-online") is True
            # a replayed encrypted frame changes nothing; a frame with a wrong key is counted
            adv = f["door"].advert()
            raw.hear(f["door"], adv=adv)
            ruuvi_gw.hear(f["door"], adv=adv)
            await asyncio.sleep(0.3)
            d = (await h.admin("get_diagnostics"))["result"]["connector"]
            assert d["replays"] == 1
            liar = SIM.BthomeSensor(f["door"].mac, kind="door", bindkey="00" * 16)
            raw.hear(liar)
            await h.wait_for(lambda: v(h, "door-errs") == 1, timeout=3, what="bad bindkey")
            items = (await h.admin("browse", {}))["result"]["items"]
            heard = {i["path"]: i for i in items if i["path"].startswith("heard/")}
            assert heard["heard/11:22:33:44:55:66"]["device_entry"] == {"id": "stranger", "mac": "11:22:33:44:55:66"}
            ib = next(i for i in heard.values() if "ibeacon" in i["device_entry"])
            assert ib["device_entry"]["ibeacon"] == {"uuid": "fda50693-a4e2-4fb1-afcf-c6eb07647825", "major": 1, "minor": 2}
            fields = {i["name"]: i for i in (await h.admin("browse", {"path": "ruuvi"}))["result"]["items"]}
            assert fields["humidity"]["address"] == {"device": "ruuvi", "field": "humidity"} and fields["humidity"]["info"]["sample"] == "41.5"
            h.rt.c.devs["fridge"].last_seen -= 60
            await h.wait_for(lambda: v(h, "fridge-online") is False, timeout=3, what="offline")
            assert any(e["type"] == "ble.device_offline" and e.get("device") == "fridge" for e in h.mq.msgs("event"))
            t = (await h.admin("test_connection"))["result"]["devices"][0]
            assert t["ok"] and "ruuvi/#" in t["info"]["topics"]
            assert h.schema_errors() == []
        assert "PUBLISH" not in broker.sent_by("opcare") and broker.sent_by("opcare") <= set(ALLOW["ble"])
        await broker.stop()
    asyncio.run(run())


def test_validation():
    async def run():
        c = BleConnector()
        errs = await c.validate(config({"broker_url": "mqtt://x", "gateways": [{"id": "g", "kind": "raw_json"}],
                                        "devices": [{"id": "a"}, {"id": "b", "ibeacon": {"uuid": "e2c56db5dffb48d2b060d0f5a71096e0"}, "bindkey_ref": "k"}]},
                                       [("x", {"device": "zz", "metric": "rssi"}, "float"), ("y", {"device": "a", "metric": "gateway"}, "float"),
                                        ("z", {"gateway": "nope", "metric": "online"}, "bool")]))
        for want in ("exactly one of mac", "needs the device's mac", "raw_json needs its topic", "no device 'zz'", "use data_type string",
                     "neither a configured gateway"):
            assert any(want in e for e in errs), (want, errs)
    asyncio.run(run())


# ------------------------------------------------------------------------------------- independent implementations
def _have(mod: str) -> bool:
    return importlib.util.find_spec(mod) is not None


@pytest.mark.skipif(not (_have("bthome_ble") and _have("habluetooth")), reason="needs bthome-ble (CI)")
def test_bthome_ble_reads_our_adverts():
    from bthome_ble import BTHomeBluetoothDeviceData
    from types import SimpleNamespace
    for s in (SIM.BthomeSensor("a4:c1:38:11:22:33", "ATC"), SIM.BthomeSensor("3c:2e:f5:aa:bb:cc", kind="door", bindkey=KEY)):
        s.door_open = True
        adv = s.advert()
        ad = D.parse_ad(adv)
        sd = ad["service_data"][D.BTHOME_UUID]
        ours = D.bthome(sd, s.mac, s.key)
        theirs = BTHomeBluetoothDeviceData(bindkey=s.key)
        up = theirs.update(SimpleNamespace(name=ad.get("name") or "x", address=s.mac.upper(), rssi=-60, manufacturer_data={}, time=0.0,
                                           service_data={"0000fcd2-0000-1000-8000-00805f9b34fb": sd}, service_uuids=[], source="local",
                                           connectable=False, tx_power=None, raw=None))
        got = {k.key: x.native_value for k, x in up.entity_values.items()}
        got.update({k.key: x.native_value for k, x in up.binary_entity_values.items()})
        assert got["battery"] == ours["battery"]
        if s.kind == "door":
            assert got["door"] is True and ours["door"] is True
        else:
            assert got["temperature"] == ours["temperature"] and got["humidity"] == ours["humidity"]


@pytest.mark.skipif(not _have("ruuvitag_sensor"), reason="needs ruuvitag-sensor (CI)")
def test_ruuvitag_sensor_reads_our_adverts():
    from ruuvitag_sensor.decoder import get_decoder
    s = SIM.RuuviTag("cb:b8:33:4c:88:4f")
    m = D.parse_ad(s.advert())["manufacturer"][D.RUUVI_ID]
    theirs = get_decoder(5).decode_data(m.hex())
    ours = D.ruuvi_v5(m)
    assert abs(theirs["temperature"] - ours["temperature"]) <= 0.005           # ruuvitag-sensor rounds to 0.01 °C (resolution 0.005)
    assert theirs["humidity"] == ours["humidity"] and theirs["pressure"] == ours["pressure"]
    assert theirs["battery"] == round(ours["battery_voltage"] * 1000) and theirs["movement_counter"] == ours["movement_counter"]
    assert theirs["measurement_sequence_number"] == ours["measurement_sequence"] and theirs["acceleration_z"] == round(ours["acceleration_z"] * 1000)


@pytest.mark.skipif(not _have("TheengsDecoder"), reason="needs TheengsDecoder (GPL-3.0, test-only, CI)")
def test_theengs_decoder_reads_our_adverts():
    from TheengsDecoder import decodeBLE
    f = SIM.fleet()
    for name in ("ruuvi", "pallet"):
        s = f[name]
        ad = D.parse_ad(s.advert())
        cid, m = next(iter(ad["manufacturer"].items()))
        theirs = json.loads(decodeBLE(json.dumps({"id": s.mac.upper(), "manufacturerdata": (cid.to_bytes(2, "little") + m).hex(), "rssi": -60})))
        _, ours = D.decode(ad, s.mac)
        if name == "ruuvi":
            assert abs(theirs["tempc"] - ours["temperature"]) <= 0.005
            assert (theirs["hum"], theirs["pres"], theirs["volt"], theirs["mov"], theirs["seq"]) == \
                (ours["humidity"], ours["pressure"], ours["battery_voltage"], ours["movement_counter"], ours["measurement_sequence"])
        else:
            assert (theirs["uuid"], theirs["major"], theirs["minor"], theirs["txpower"]) == (ours["uuid"].replace("-", ""), ours["major"], ours["minor"],
                                                                                              ours["tx_power"])
