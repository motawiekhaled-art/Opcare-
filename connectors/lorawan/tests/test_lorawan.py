"""LoRaWAN connector tests (spec 15.59): frames (MIC, encryption, a published test vector), Cayenne LPP and layout
decoders, and the connector with ChirpStack and The Things Stack MQTT feeds (test broker) and a Semtech UDP packet
forwarder — values, radio metrics, lost uplinks, joins, unknown devices, offline, browse — never publishing anything.

Independent implementations, when present (CI): ChirpStack v4 with its gateway bridge decodes and decrypts the uplinks
of our packet forwarder and publishes them to Mosquitto, where the connector reads them (OPCARE_CHIRPSTACK_API =
REST API URL, OPCARE_CHIRPSTACK_MQTT = broker URL, OPCARE_CHIRPSTACK_UDP = gateway bridge host:port); and
lora-packet (npm) checks our frames (OPCARE_LORA_PACKET = path to a node script).

Run from the repository root:  python -m pytest connectors/lorawan/tests -q
"""
import asyncio
import base64
import json
import os
import pathlib
import socket
import subprocess
import sys
import time

ROOT = pathlib.Path(__file__).resolve().parents[3]
for p in ("connectors/sdk-python", "connectors/lorawan", "tools/simulators"):
    sys.path.insert(0, str(ROOT / p))

import pytest  # noqa: E402

import lorawan_network as SIM  # noqa: E402
from lorawan_connector import LoRaWanConnector  # noqa: E402
from lorawan_connector import decoders as DEC  # noqa: E402
from lorawan_connector import phy as L  # noqa: E402
from mqtt_broker import MqttBroker  # noqa: E402
from opcare_connector_sdk import ALLOW  # noqa: E402
from opcare_connector_sdk.testing import Harness  # noqa: E402

SITE = "site-a"
NWK, APP = "2b7e151628aed2a6abf7158809cf4f3c", "000102030405060708090a0b0c0d0e0f"


def free_udp() -> int:
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    s.bind(("127.0.0.1", 0))
    port = s.getsockname()[1]
    s.close()
    return port


def devices():
    return [SIM.LoraDevice("cold-room-1", "70b3d57ed0050a01", "26011f01", NWK, APP, base_temp=4.0),
            SIM.LoraDevice("tank-2", "70b3d57ed0050a02", "26011f02", NWK, APP, base_temp=28.0, rssi=-112, sf=11)]


def config(conn: dict, points: list[tuple], scan: int = 500, **acq) -> dict:
    return {"spec": "1.0", "revision": 1, "site": SITE, "source_id": "src-test", "type": "lorawan", "name": "LoRaWAN", "enabled": True,
            "connection": conn, "acquisition": {"default_scan_ms": scan, "batch_max_ms": 100, "integrity_s": 0, **acq},
            "points": [{"tag_id": f"{SITE}.{t}", "address": a, "data_type": dt} for t, a, dt in points]}


def vals(h) -> dict:
    return {k.split(".", 1)[1]: v for k, v in h.mq.latest().items()}


def test_frames_and_decoders():
    # lora-packet's published example: DevAddr 49be7df1, FCnt 2, FPort 1, payload "test"
    f = L.parse(bytes.fromhex("40F17DBE4900020001954378762B11FF0D"))
    assert (f["dev_addr"], f["fcnt16"], f["fport"], f["mtype"]) == ("49be7df1", 2, 1, "unconfirmed_up")
    assert L.check_mic(f, bytes.fromhex("44024241ed4ce9a68c6a8bc055233fd3"), 2)
    assert L.decrypt(f, bytes.fromhex("ec925802ae430ca77fd3dd73cb2cc588"), None, 2) == b"test"
    phy = L.build_data_up(0x26011F01, 70000, 5, b"\x01\x02\x03" * 7, bytes.fromhex(NWK), bytes.fromhex(APP), confirmed=True)
    g = L.parse(phy)
    fc = L.full_fcnt(g["fcnt16"], 69990)
    assert fc == 70000 and g["confirmed"] and L.check_mic(g, bytes.fromhex(NWK), fc) and not L.check_mic(g, bytes.fromhex(NWK), 4464)
    assert L.decrypt(g, bytes.fromhex(APP), None, fc) == b"\x01\x02\x03" * 7
    assert L.full_fcnt(3, 65530) == 65539 and L.full_fcnt(65535, 2) == 65535
    j = L.parse(L.build_join_request("70b3d57ed0000000", "0004a30b001c0530", 0x1234, bytes(16)))
    assert (j["mtype"], j["dev_eui"], j["dev_nonce"]) == ("join_request", "0004a30b001c0530", 0x1234)
    # Cayenne LPP examples from its documentation
    assert DEC.cayenne(bytes.fromhex("03670110056700FF")) == {"temperature_3": 27.2, "temperature_5": 25.5}
    assert DEC.cayenne(bytes.fromhex("018806765ff2960a0003e8")) == {"gps_1": {"lat": 42.3519, "lon": -87.9094, "alt": 10.0}}
    with pytest.raises(DEC.DecodeError):
        DEC.cayenne(b"\x01\x67\x01")
    lay = [{"name": "level_cm", "offset": 0, "type": "u16", "scale": 0.1}, {"name": "temp", "offset": 2, "type": "s16", "endian": "little", "scale": 0.01},
           {"name": "alarm", "offset": 4, "type": "u8", "bit": 7}, {"name": "only_port_9", "offset": 0, "type": "u8", "fport": 9}]
    assert DEC.layout(bytes.fromhex("04d2f6ff80"), 2, lay) == {"level_cm": 123.4, "temp": -0.1, "alarm": 1}
    assert DEC.get_path({"a": {"1": 5}}, "a.1") == 5 and DEC.flatten({"a": {"1": 5}, "b": [1, 2]}) == {"a.1": 5, "b.0": 1, "b.1": 2}
    # Semtech UDP
    pkt = L.parse_udp(L.push_data("0016c001ff10a235", [L.rxpk(phy)], token=0xBEEF))
    assert pkt["gateway"] == "0016c001ff10a235" and pkt["json"]["rxpk"][0]["datr"] == "SF7BW125" and L.ack(pkt) == b"\x02\xbe\xef\x01"


def test_chirpstack_feed_through_the_connector():
    async def run():
        broker = MqttBroker()
        port = await broker.start()
        feed = SIM.ChirpStackFeed(broker)
        cold, tank = devices()
        stranger = SIM.LoraDevice("someone-else", "a840410000000001", "26011fff", NWK, APP)
        conn = {"source": "chirpstack", "broker_url": f"mqtt://127.0.0.1:{port}", "chirpstack": {"application_ids": [feed.app_id]},
                "devices": [{"id": "cold-room-1", "dev_eui": cold.dev_eui}, {"id": "tank-2", "dev_eui": tank.dev_eui, "decoder": "cayenne"}]}
        pts = [("cold-temp", {"device": "cold-room-1", "field": "temperatureSensor.1"}, "float"),
               ("cold-hum", {"device": "cold-room-1", "field": "humiditySensor.2"}, "float"),
               ("cold-rssi", {"device": "cold-room-1", "metric": "rssi"}, "float"),
               ("cold-snr", {"device": "cold-room-1", "metric": "snr"}, "float"),
               ("cold-sf", {"device": "cold-room-1", "metric": "sf"}, "int"),
               ("cold-gw", {"device": "cold-room-1", "metric": "gateways"}, "int"),
               ("cold-lost", {"device": "cold-room-1", "metric": "frames_lost"}, "int"),
               ("cold-loss", {"device": "cold-room-1", "metric": "loss_pct"}, "float"),
               ("cold-battery", {"device": "cold-room-1", "metric": "battery"}, "float"),
               ("cold-joins", {"device": "cold-room-1", "metric": "joins"}, "int"),
               ("cold-online", {"device": "cold-room-1", "metric": "online"}, "bool"),
               ("cold-seen", {"device": "cold-room-1", "metric": "last_seen_s"}, "float"),
               ("tank-temp", {"device": "tank-2", "field": "temperature_1"}, "float"),
               ("tank-volts", {"device": "tank-2", "field": "voltage_3"}, "float"),
               ("tank-freq", {"device": "tank-2", "metric": "frequency_mhz"}, "float"),
               ("tank-missing", {"device": "tank-2", "field": "nothing_here"}, "float")]
        async with Harness(LoRaWanConnector(), site=SITE) as h:
            h.config(config(conn, pts, offline_after_s=60))
            await h.wait_for(lambda: vals(h).get("cold-online", {}).get("f") == ["NOT_SEEN_YET"], timeout=5, what="subscribed")
            feed.uplink(cold)
            feed.uplink(tank, gateways=1)
            feed.uplink(cold, skip=2)                               # two uplinks lost on the way
            feed.status(cold, battery=87.5)
            feed.uplink(stranger)
            await h.wait_for(lambda: vals(h).get("cold-battery", {}).get("v") == 87.5 and vals(h).get("tank-temp", {}).get("v") is not None,
                             timeout=5, what="uplinks")
            v = {k: x.get("v") for k, x in vals(h).items()}
            t, hum, volts = cold.last
            assert v["cold-temp"] == t and v["cold-hum"] == hum and v["cold-rssi"] == -95 and v["cold-snr"] == 6.0 and v["cold-sf"] == 9
            assert v["cold-gw"] == 2 and v["cold-lost"] == 2 and v["cold-loss"] == pytest.approx(100 * 2 / 4) and v["cold-online"] is True
            assert v["tank-temp"] == tank.last[0] and v["tank-volts"] == 3.6 and v["tank-freq"] == 868.3
            assert vals(h)["tank-missing"]["f"] == ["NOT_IN_UPLINK"]
            feed.join(cold)
            feed.uplink(cold)                                       # fcnt 0 after the join: no loss counted
            await h.wait_for(lambda: vals(h)["cold-joins"]["v"] == 1, timeout=5, what="join")
            assert vals(h)["cold-lost"]["v"] == 2 and any(e["type"] == "lorawan.join" for e in h.mq.msgs("event"))
            items = (await h.admin("browse", {}))["result"]["items"]
            heard = [i for i in items if i["path"].startswith("heard/")]
            assert heard and heard[0]["device_entry"] == {"id": "someone-else", "dev_eui": "a840410000000001"}
            fields = {i["name"]: i for i in (await h.admin("browse", {"path": "cold-room-1"}))["result"]["items"]}
            assert fields["temperatureSensor.1"]["address"] == {"device": "cold-room-1", "field": "temperatureSensor.1"}
            assert fields["rssi"]["info"]["sample"] == "-95"
            t = (await h.admin("test_connection"))["result"]["devices"][0]
            assert t["ok"] and t["info"]["topics"].startswith("application/")
            r = (await h.admin("read_now", {"addresses": [{"address": {"device": "tank-2", "metric": "sf"}, "data_type": "int"}]}))["result"]["values"][0]
            assert r["v"] == 11 and r["q"] == 192
            assert h.schema_errors() == []
        # read-only: the connector never published (no downlink)
        assert "PUBLISH" not in broker.sent_by("opcare") and broker.sent_by("opcare") <= set(ALLOW["lorawan"])
        await broker.stop()
    asyncio.run(run())


def test_tts_feed_offline_and_auth():
    async def run():
        broker = MqttBroker(users={"site-sensors@ttn": "NNSXS.KEY"})
        port = await broker.start()
        feed = SIM.TtsFeed(broker)
        cold, _ = devices()
        conn = {"source": "tts", "broker_url": f"mqtt://127.0.0.1:{port}", "password_ref": "api-key", "tts": {"application_id": "site-sensors"},
                "devices": [{"id": "cold-room-1", "dev_eui": cold.dev_eui.upper(), "offline_after_s": 60}]}
        pts = [("t", {"device": "cold-room-1", "field": "temperature_1"}, "float"), ("air", {"device": "cold-room-1", "metric": "airtime_ms"}, "float"),
               ("online", {"device": "cold-room-1", "metric": "online"}, "bool"), ("lost", {"device": "cold-room-1", "metric": "frames_lost"}, "int")]
        async with Harness(LoRaWanConnector(), site=SITE, secrets={"api-key": "NNSXS.KEY"}) as h:
            h.config(config(conn, pts))
            await asyncio.sleep(0.6)
            feed.uplink(cold)
            feed.uplink(cold, skip=1)
            await h.wait_for(lambda: vals(h).get("lost", {}).get("v") == 1, timeout=5, what="TTS uplinks")
            assert vals(h)["air"]["v"] == 185.344 and vals(h)["t"]["v"] == cold.last[0]
            h.rt.c.devs["cold-room-1"].last_seen -= 120          # as if two minutes had gone by without an uplink
            await h.wait_for(lambda: vals(h)["online"]["v"] is False, timeout=5, what="offline")
            assert any(e["type"] == "lorawan.device_offline" for e in h.mq.msgs("event"))
        async with Harness(LoRaWanConnector(), site=SITE, secrets={"api-key": "wrong"}) as h:
            h.config(config(conn, pts))
            await h.wait_for(lambda: vals(h).get("t", {}).get("f") == ["AUTH"], timeout=6, what="AUTH")
        await broker.stop()
    asyncio.run(run())


def test_packet_forwarder():
    async def run():
        port = free_udp()
        cold, tank = devices()
        conn = {"source": "semtech_udp", "semtech_udp": {"bind_host": "127.0.0.1", "port": port, "allowed_senders": ["127.0.0.1/32"]},
                "devices": [{"id": "cold-room-1", "dev_addr": cold.dev_addr, "decoder": "cayenne", "app_s_key_ref": "app", "nwk_s_key_ref": "nwk"},
                            {"id": "tank-2", "dev_addr": tank.dev_addr}]}
        gw = "0016c001ff10a235"
        pts = [("cold-temp", {"device": "cold-room-1", "field": "temperature_1"}, "float"), ("cold-mic", {"device": "cold-room-1", "metric": "mic_ok"}, "bool"),
               ("cold-rssi", {"device": "cold-room-1", "metric": "rssi"}, "float"), ("cold-lost", {"device": "cold-room-1", "metric": "frames_lost"}, "int"),
               ("tank-sf", {"device": "tank-2", "metric": "sf"}, "int"), ("tank-up", {"device": "tank-2", "metric": "uplinks"}, "int"),
               ("gw-online", {"gateway": gw, "metric": "online"}, "bool"), ("gw-rx", {"gateway": gw, "metric": "rx_packets"}, "int"),
               ("gw-up", {"gateway": gw, "metric": "uplinks"}, "int"), ("gw-lat", {"gateway": gw, "metric": "latitude"}, "float")]
        async with Harness(LoRaWanConnector(), site=SITE, secrets={"app": APP, "nwk": NWK}) as h:
            h.config(config(conn, pts))
            await asyncio.sleep(0.5)
            fwd = await SIM.PacketForwarder(("127.0.0.1", port), gw).start()
            fwd.pull()
            fwd.uplink(cold)
            fwd.uplink(tank)
            fwd.uplink(cold, skip=3)
            fwd.join_request("70b3d57ed00599ff")
            fwd.stat()
            await h.wait_for(lambda: vals(h).get("gw-rx", {}).get("v") == 3 and vals(h).get("cold-lost", {}).get("v") == 3, timeout=5, what="gateway data")
            v = {k: x.get("v") for k, x in vals(h).items()}
            assert v["cold-temp"] == cold.last[0] and v["cold-mic"] is True and v["cold-rssi"] == -95 and v["tank-sf"] == 11 and v["tank-up"] == 1
            assert v["gw-online"] is True and v["gw-up"] == 4 and v["gw-lat"] == 30.0444
            # a frame with a wrong MIC is dropped and counted
            bad = SIM.LoraDevice("cold-room-1", cold.dev_eui, cold.dev_addr, "ff" * 16, APP)
            bad.fcnt = cold.fcnt
            fwd.uplink(bad)
            await asyncio.sleep(0.4)
            d = (await h.admin("get_diagnostics"))["result"]["connector"]
            assert d["mic_failures"] == 1 and d["unknown_devices"] == 1                # the join request of an unknown device
            items = {i["path"]: i for i in (await h.admin("browse", {}))["result"]["items"]}
            assert f"gateway/{gw}" in items and "heard/70b3d57ed00599ff" in items
            fwd.close()
        assert fwd.acks.get(L.PUSH_ACK) >= 5 and fwd.acks.get(L.PULL_ACK) == 1 and fwd.other == []     # acknowledgements only, no downlink
    asyncio.run(run())


def test_validation():
    async def run():
        c = LoRaWanConnector()
        errs = await c.validate(config({"source": "semtech_udp", "semtech_udp": {"allowed_senders": []},
                                        "devices": [{"id": "a", "dev_eui": "70b3d57ed0050a01", "decoder": "network"}, {"id": "b", "dev_addr": "01020304", "decoder": "cayenne"}]},
                                       [("x", {"device": "zz", "metric": "rssi"}, "float")]))
        assert any("dev_addr is needed" in e for e in errs) and any("no network codec" in e for e in errs) and any("needs app_s_key_ref" in e for e in errs)
        assert any("allowed_senders is required" in e for e in errs) and any("no device 'zz'" in e for e in errs)
        errs = await c.validate(config({"source": "chirpstack", "devices": [{"id": "a"}]}, [("g", {"gateway": "0016c001ff10a235", "metric": "online"}, "bool")]))
        assert any("broker_url is required" in e for e in errs) and any("dev_eui is needed" in e for e in errs) and any("packet forwarder" in e for e in errs)
    asyncio.run(run())


# ---------------------------------------------------------------------------------------------- independent implementations
CS_API, CS_MQTT, CS_UDP = os.environ.get("OPCARE_CHIRPSTACK_API"), os.environ.get("OPCARE_CHIRPSTACK_MQTT"), os.environ.get("OPCARE_CHIRPSTACK_UDP")
CS_TOKEN = os.environ.get("OPCARE_CHIRPSTACK_TOKEN")


def _cs(method: str, path: str, token: str | None, body: dict | None = None) -> dict:
    import urllib.request
    req = urllib.request.Request(CS_API.rstrip("/") + path, data=json.dumps(body).encode() if body is not None else None, method=method,
                                 headers={"Content-Type": "application/json", **({"Authorization": f"Bearer {token}"} if token else {})})
    with urllib.request.urlopen(req, timeout=15) as r:
        return json.loads(r.read() or b"{}")


@pytest.mark.skipif(not (CS_API and CS_MQTT and CS_UDP and CS_TOKEN), reason="needs ChirpStack v4 (OPCARE_CHIRPSTACK_API / _MQTT / _UDP / _TOKEN, CI)")
def test_chirpstack_v4():
    """Our packet forwarder -> ChirpStack's gateway bridge -> ChirpStack (MIC, decryption, Cayenne LPP codec) -> Mosquitto -> the connector."""
    token = os.environ["OPCARE_CHIRPSTACK_TOKEN"]                         # an admin API key (chirpstack create-api-key)
    tenant = _cs("GET", "/api/tenants?limit=10", token)["result"][0]["id"]
    gw = "0016c001ff10a235"
    try:
        _cs("POST", "/api/gateways", token, {"gateway": {"gatewayId": gw, "name": "opcare-test-gw", "tenantId": tenant, "statsInterval": 30}})
    except Exception:                                                    # noqa: BLE001 - already there from an earlier run
        pass
    prof = _cs("POST", "/api/device-profiles", token, {"deviceProfile": {"tenantId": tenant, "name": f"lpp-{int(time.time())}", "region": "EU868",
                                                                          "macVersion": "LORAWAN_1_0_3", "regParamsRevision": "RP002_1_0_3",
                                                                          "supportsOtaa": False, "payloadCodecRuntime": "CAYENNE_LPP",
                                                                          "uplinkInterval": 60}})["id"]
    app = _cs("POST", "/api/applications", token, {"application": {"tenantId": tenant, "name": f"opcare-{int(time.time())}"}})["id"]
    cold, tank = devices()
    base = int(time.time()) & 0x00FFFFFE                                 # NetID 000000: DevAddr prefix 0000000/7
    cold.dev_addr, tank.dev_addr = f"{base:08x}", f"{base + 1:08x}"
    for d in (cold, tank):
        _cs("POST", "/api/devices", token, {"device": {"devEui": d.dev_eui, "name": d.name, "applicationId": app, "deviceProfileId": prof,
                                                       "skipFcntCheck": False, "isDisabled": False}})
        _cs("POST", f"/api/devices/{d.dev_eui}/activate", token, {"deviceActivation": {"devAddr": d.dev_addr, "appSKey": APP, "nwkSEncKey": NWK,
                                                                                    "sNwkSIntKey": NWK, "fNwkSIntKey": NWK, "fCntUp": 0, "nFCntDown": 0, "aFCntDown": 0}})
    host, _, port = CS_UDP.rpartition(":")

    async def run():
        conn = {"source": "chirpstack", "broker_url": CS_MQTT, "chirpstack": {"application_ids": [app]},
                "devices": [{"id": "cold", "dev_eui": cold.dev_eui}, {"id": "tank", "dev_eui": tank.dev_eui, "decoder": "cayenne"}]}
        pts = [("cold-temp", {"device": "cold", "field": "temperatureSensor.1"}, "float"), ("cold-rssi", {"device": "cold", "metric": "rssi"}, "float"),
               ("cold-lost", {"device": "cold", "metric": "frames_lost"}, "int"), ("tank-temp", {"device": "tank", "field": "temperature_1"}, "float"),
               ("tank-sf", {"device": "tank", "metric": "sf"}, "int")]
        async with Harness(LoRaWanConnector(), site=SITE) as h:
            h.config(config(conn, pts))
            await asyncio.sleep(1.5)
            fwd = await SIM.PacketForwarder((host, int(port)), gw, bind="0.0.0.0").start()
            fwd.pull()
            for skip in (0, 2):
                fwd.uplink(cold, skip=skip)
                fwd.uplink(tank)
                await asyncio.sleep(1.5)                               # ChirpStack deduplicates over a short window
            await h.wait_for(lambda: vals(h).get("cold-lost", {}).get("v") == 2 and vals(h).get("tank-sf", {}).get("v") == 11, timeout=20,
                             what="ChirpStack uplinks")
            v = {k: x["v"] for k, x in vals(h).items()}
            assert v["cold-temp"] == cold.last[0] and v["tank-temp"] == tank.last[0] and v["cold-rssi"] == -95
            fwd.close()
            assert fwd.acks.get(L.PUSH_ACK, 0) >= 4
    asyncio.run(run())


LORA_PACKET = os.environ.get("OPCARE_LORA_PACKET")


@pytest.mark.skipif(not LORA_PACKET, reason="needs lora-packet (npm; OPCARE_LORA_PACKET=path to the check script, CI)")
def test_lora_packet_reads_our_frames():
    phy = L.build_data_up(0x26011F01, 77, 2, b"opcare", bytes.fromhex(NWK), bytes.fromhex(APP))
    out = subprocess.run(["node", LORA_PACKET, phy.hex(), NWK, APP], capture_output=True, text=True, timeout=30)
    assert out.returncode == 0, out.stderr
    r = json.loads(out.stdout)
    assert r == {"devAddr": "26011f01", "fCnt": 77, "fPort": 2, "payload": base64.b64encode(b"opcare").decode(), "micOk": True}, r
