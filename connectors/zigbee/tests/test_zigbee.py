"""Zigbee connector tests (spec 15.60): Zigbee2MQTT through the test broker (exposes, composite values, binary
value_on / value_off, availability, bridge info and permit join, renamed devices, unknown devices offered by browse),
deCONZ through a simulated gateway (REST polling, scaled values, the event WebSocket, reachability, bad API key) —
and nothing ever written (no PUBLISH, no non-GET request, nothing sent on the WebSocket).

Independent implementation, when present (CI): zigbee-herdsman-converters (npm, the device definitions Zigbee2MQTT
itself uses) gives the exposes and the state conversion of real models; the connector maps those values
(OPCARE_ZHC_SCRIPT = path to a node script that prints them).

Run from the repository root:  python -m pytest connectors/zigbee/tests -q
"""
import asyncio
import json
import os
import pathlib
import subprocess
import sys

ROOT = pathlib.Path(__file__).resolve().parents[3]
for p in ("connectors/sdk-python", "connectors/zigbee", "tools/simulators"):
    sys.path.insert(0, str(ROOT / p))

import pytest  # noqa: E402

import zigbee_network as SIM  # noqa: E402
from mqtt_broker import MqttBroker  # noqa: E402
from opcare_connector_sdk import ALLOW  # noqa: E402
from opcare_connector_sdk.testing import Harness  # noqa: E402
from zigbee_connector import ZigbeeConnector  # noqa: E402
from zigbee_connector.connector import exposes_index  # noqa: E402

SITE = "site-a"


def config(conn: dict, points: list[tuple], scan: int = 300, **acq) -> dict:
    return {"spec": "1.0", "revision": 1, "site": SITE, "source_id": "src-test", "type": "zigbee", "name": "Zigbee", "enabled": True,
            "connection": conn, "acquisition": {"default_scan_ms": scan, "batch_max_ms": 100, "integrity_s": 0, **acq},
            "points": [{"tag_id": f"{SITE}.{t}", "address": a, "data_type": dt} for t, a, dt in points]}


def vals(h) -> dict:
    return {k.split(".", 1)[1]: v for k, v in h.mq.latest().items()}


def v(h, tag):
    return vals(h).get(tag, {}).get("v")


def test_exposes_index():
    idx = exposes_index(SIM.DEVICES[3]["exposes"] + SIM.DEVICES[2]["exposes"])
    assert {"state", "brightness", "color.x", "color.y", "power", "energy", "linkquality"} <= set(idx)
    assert idx["state"]["value_on"] == "ON" and idx["color.x"]["type"] == "numeric"


def test_zigbee2mqtt():
    async def run():
        broker = MqttBroker()
        port = await broker.start()
        z = SIM.Z2mBridge(broker)
        z.announce()
        conn = {"source": "zigbee2mqtt", "broker_url": f"mqtt://127.0.0.1:{port}",
                "devices": [{"id": "climate", "friendly_name": "cold-room/climate"}, {"id": "door", "ieee_address": "0x00158d0001d4e5f6"},
                            {"id": "plug", "friendly_name": "compressor-plug"}, {"id": "light", "friendly_name": "aisle-light"}]}
        pts = [("temp", {"device": "climate", "property": "temperature"}, "float"), ("hum", {"device": "climate", "property": "humidity"}, "float"),
               ("climate-battery", {"device": "climate", "metric": "battery"}, "int"), ("climate-lqi", {"device": "climate", "metric": "linkquality"}, "int"),
               ("climate-model", {"device": "climate", "metric": "model"}, "string"), ("climate-online", {"device": "climate", "metric": "online"}, "bool"),
               ("climate-seen", {"device": "climate", "metric": "last_seen_s"}, "float"),
               ("door-contact", {"device": "door", "property": "contact"}, "bool"), ("door-power", {"device": "door", "metric": "power_source"}, "string"),
               ("plug-on", {"device": "plug", "property": "state"}, "bool"), ("plug-w", {"device": "plug", "property": "power"}, "float"),
               ("plug-kwh", {"device": "plug", "property": "energy"}, "float"), ("plug-online", {"device": "plug", "metric": "online"}, "bool"),
               ("light-x", {"device": "light", "property": "color.x"}, "float"), ("light-bri", {"device": "light", "property": "brightness"}, "int"),
               ("light-nope", {"device": "light", "property": "power"}, "float"),
               ("net-online", {"network": "bridge_online"}, "bool"), ("net-devices", {"network": "devices"}, "int"),
               ("net-channel", {"network": "channel"}, "int"), ("net-permit", {"network": "permit_join"}, "bool"),
               ("net-offline", {"network": "devices_offline"}, "int"), ("net-version", {"network": "version"}, "string")]
        async with Harness(ZigbeeConnector(), site=SITE) as h:
            h.config(config(conn, pts))
            await h.wait_for(lambda: v(h, "net-devices") == 4, timeout=5, what="bridge/devices")
            r = z.report()
            await h.wait_for(lambda: v(h, "light-x") is not None and v(h, "door-contact") is not None, timeout=5, what="state messages")
            assert v(h, "temp") == r["cold-room/climate"]["temperature"] and v(h, "hum") == r["cold-room/climate"]["humidity"]
            assert v(h, "climate-battery") == 91 and v(h, "climate-lqi") == 116 and v(h, "climate-model") == "WSDCGQ11LM"
            assert v(h, "door-contact") is False                    # contact: true = closed (value_on false): the door is closed
            assert v(h, "door-power") == "Battery" and v(h, "plug-on") is True and v(h, "plug-kwh") == 1532.17
            assert v(h, "light-x") == 0.4573 and v(h, "light-bri") == 200 and v(h, "climate-online") is True
            assert vals(h)["light-nope"]["q"] == 4 and vals(h)["light-nope"]["f"] == ["NOT_EXPOSED"]
            assert v(h, "net-online") is True and v(h, "net-channel") == 15 and v(h, "net-permit") is False and v(h, "net-version") == "2.1.3"
            await h.wait_for(lambda: v(h, "climate-seen") is not None, timeout=3, what="last seen")
            assert 0 <= v(h, "climate-seen") < 5
            z.report(only="cold-room/door", contact=False)
            await h.wait_for(lambda: v(h, "door-contact") is True, timeout=3, what="door opened")
            z.availability("compressor-plug", False)
            await h.wait_for(lambda: v(h, "plug-online") is False and v(h, "net-offline") == 1, timeout=3, what="offline")
            assert any(e["type"] == "zigbee.device_offline" for e in h.mq.msgs("event"))
            z.open_network()
            await h.wait_for(lambda: v(h, "net-permit") is True, timeout=3, what="permit join")
            ev = [e for e in h.mq.msgs("event") if e["type"] == "zigbee.permit_join"]
            assert ev and ev[0]["severity"] == "high"
            z.bridge_offline()
            await h.wait_for(lambda: v(h, "net-online") is False, timeout=3, what="bridge offline")
            # browse: properties with units and access; devices on the bridge but not configured
            items = {i["name"]: i for i in (await h.admin("browse", {"path": "climate"}))["result"]["items"]}
            assert items["Temperature"]["address"] == {"device": "climate", "property": "temperature"} and items["Temperature"]["info"]["unit"] == "°C"
            light = {i["address"].get("property"): i for i in (await h.admin("browse", {"path": "light"}))["result"]["items"]}
            assert light["state"]["info"]["access"] == "read, settable" and light["color.y"]["data_type"] == "float"
            t = (await h.admin("test_connection"))["result"]["devices"][0]
            assert t["ok"] and t["info"]["devices"] == 4, t
            r = (await h.admin("read_now", {"addresses": [{"address": {"device": "plug", "property": "voltage"}, "data_type": "float"}]}))["result"]["values"][0]
            assert r["v"] == 229.6
            assert h.schema_errors() == []
        async with Harness(ZigbeeConnector(), site=SITE) as h:
            h.config(config({**conn, "devices": conn["devices"][:1]}, pts[:1]))
            await asyncio.sleep(0.5)
            items = (await h.admin("browse", {}))["result"]["items"]
            avail = {i["device_entry"].get("ieee_address") for i in items if "device_entry" in i}
            assert avail == {"0x00158d0001d4e5f6", "0xa4c138aabbccdd01", "0x0017880104e45501"}
        assert "PUBLISH" not in broker.sent_by("opcare") and broker.sent_by("opcare") <= set(ALLOW["zigbee"])
        await broker.stop()
    asyncio.run(run())


def test_deconz():
    async def run():
        gw = await SIM.DeconzGateway().start()
        conn = {"source": "deconz", "deconz": {"url": gw.url, "api_key_ref": "deconz", "poll_s": 5},
                "devices": [{"id": "climate", "mac": "00:15:8d:00:01:a2:b3:c4"}, {"id": "door", "mac": "00:15:8D:00:01:D4:E5:F6"},
                            {"id": "plug", "mac": "a4:c1:38:aa:bb:cc:dd:01"}]}
        pts = [("temp", {"device": "climate", "property": "temperature"}, "float"), ("hum", {"device": "climate", "property": "humidity"}, "float"),
               ("press", {"device": "climate", "property": "pressure"}, "float"), ("battery", {"device": "climate", "metric": "battery"}, "int"),
               ("door-open", {"device": "door", "property": "open"}, "bool"), ("plug-on", {"device": "plug", "property": "on"}, "bool"),
               ("plug-w", {"device": "plug", "property": "power"}, "float"), ("plug-online", {"device": "plug", "metric": "online"}, "bool"),
               ("plug-vendor", {"device": "plug", "metric": "vendor"}, "string"),
               ("net-channel", {"network": "channel"}, "int"), ("net-devices", {"network": "devices"}, "int")]
        async with Harness(ZigbeeConnector(), site=SITE, secrets={"deconz": gw.key}) as h:
            h.config(config(conn, pts))
            await h.wait_for(lambda: v(h, "temp") is not None and v(h, "net-devices") == 4, timeout=5, what="REST poll")
            r = SIM.readings()["cold-room/climate"]
            assert abs(v(h, "temp") - r["temperature"]) < 0.05 and v(h, "press") == 1012 and v(h, "battery") == 91
            assert v(h, "door-open") is False and v(h, "plug-on") is True and v(h, "plug-online") is True and v(h, "net-channel") == 15
            assert v(h, "plug-vendor") == "_TZ3000_gjnozsaz"
            await h.wait_for(lambda: len(gw.clients) == 1, timeout=5, what="event WebSocket")
            await gw.event("sensors", "2", {"temperature": -1850})
            await gw.event("sensors", "5", {"open": True})
            await h.wait_for(lambda: v(h, "temp") == -18.5 and v(h, "door-open") is True, timeout=3, what="WebSocket events")
            await gw.event("lights", "1", config=None, state={"on": True, "reachable": False})
            await h.wait_for(lambda: v(h, "plug-online") is False, timeout=3, what="unreachable")
            d = (await h.admin("get_diagnostics"))["result"]["connector"]
            assert d["deconz_websocket"] and d["ws_events"] == 3
            t = (await h.admin("test_connection"))["result"]["devices"][0]
            assert t["ok"] and t["info"]["sensors"] == 7 and t["info"]["lights"] == 2
            items = (await h.admin("browse", {}))["result"]["items"]
            assert any(i.get("device_entry", {}).get("mac") == "00:17:88:01:04:e4:55:01" for i in items)
            assert h.schema_errors() == []
        async with Harness(ZigbeeConnector(), site=SITE, secrets={"deconz": "WRONG"}) as h:
            h.config(config(conn, pts))
            await h.wait_for(lambda: vals(h).get("temp", {}).get("f") == ["AUTH"], timeout=5, what="AUTH")
        assert gw.writes == [] and all(r.startswith("GET ") for r in gw.requests)
        gw.stop()
    asyncio.run(run())


def test_validation():
    async def run():
        c = ZigbeeConnector()
        errs = await c.validate(config({"source": "zigbee2mqtt", "devices": [{"id": "a"}]},
                                       [("x", {"device": "zz", "metric": "online"}, "bool"), ("m", {"device": "a", "metric": "model"}, "int")]))
        assert any("friendly_name or ieee_address" in e for e in errs) and any("broker_url is required" in e for e in errs)
        assert any("no device 'zz'" in e for e in errs) and any("use data_type string" in e for e in errs)
        errs = await c.validate(config({"source": "deconz", "deconz": {"url": "http://x", "api_key_ref": "k"}, "devices": [{"id": "a"}]},
                                       [("i", {"device": "a", "metric": "interview_ok"}, "bool")]))
        assert any("mac" in e for e in errs) and any("Zigbee2MQTT only" in e for e in errs)
    asyncio.run(run())


ZHC = os.environ.get("OPCARE_ZHC_SCRIPT")


@pytest.mark.skipif(not ZHC, reason="needs zigbee-herdsman-converters (npm; OPCARE_ZHC_SCRIPT, CI)")
def test_herdsman_converters_definitions():
    """Real Zigbee2MQTT definitions (exposes) and converted state for three models -> the connector's values."""
    out = subprocess.run(["node", ZHC], capture_output=True, text=True, timeout=120)
    assert out.returncode == 0, out.stderr
    models = json.loads(out.stdout)          # [{model, vendor, exposes, state, expect: {property: value}}]
    assert len(models) >= 3

    async def run():
        broker = MqttBroker()
        port = await broker.start()
        devices, pts = [], []
        bridge = [{"ieee_address": "0x00124b0000000000", "type": "Coordinator", "friendly_name": "Coordinator", "definition": None}]
        for i, m in enumerate(models):
            name, ieee = f"dev{i}", f"0x00158d00000000{i:02x}"
            bridge.append({"ieee_address": ieee, "type": "EndDevice", "supported": True, "friendly_name": name, "interview_completed": True,
                           "definition": {"model": m["model"], "vendor": m["vendor"], "description": "", "exposes": m["exposes"]}, "power_source": "Battery"})
            devices.append({"id": name, "friendly_name": name})
            for prop, (dt, _) in m["expect"].items():
                pts.append((f"{name}-{prop.replace('.', '-').replace('_', '-')}", {"device": name, "property": prop}, dt))
        broker.publish("zigbee2mqtt/bridge/devices", json.dumps(bridge), retain=True)
        broker.publish("zigbee2mqtt/bridge/state", '{"state":"online"}', retain=True)
        async with Harness(ZigbeeConnector(), site=SITE) as h:
            h.config(config({"source": "zigbee2mqtt", "broker_url": f"mqtt://127.0.0.1:{port}", "devices": devices}, pts))
            await asyncio.sleep(0.8)
            for i, m in enumerate(models):
                broker.publish(f"zigbee2mqtt/dev{i}", json.dumps(m["state"]))
            await h.wait_for(lambda: len([x for x in vals(h).values() if x.get("v") is not None]) == len(pts), timeout=5, what="values")
            for i, m in enumerate(models):
                for prop, (dt, want) in m["expect"].items():
                    got = v(h, f"dev{i}-{prop.replace('.', '-').replace('_', '-')}")
                    assert got == want, (m["model"], prop, got, want)
        await broker.stop()
    asyncio.run(run())
