"""Matter / Thread connector tests (spec 15.62): a simulated python-matter-server (WebSocket API) and OpenThread Border
Router — measurements converted from Matter units, raw attribute paths, bridged endpoints, attribute updates, node
unavailable / removed / added, server metrics, Thread role change, wrong token — and only reading commands sent.

Independent implementation, when installed (CI): python-matter-server's own client models (MatterNode with the
CHIP cluster definitions) parse the simulator's nodes; the attribute values the connector converts must match
theirs (OPCARE_MATTER_SERVER_URL additionally runs the connector against a real python-matter-server).

Run from the repository root:  python -m pytest connectors/matter/tests -q
"""
import asyncio
import importlib.util
import os
import pathlib
import sys

ROOT = pathlib.Path(__file__).resolve().parents[3]
for p in ("connectors/sdk-python", "connectors/matter", "tools/simulators"):
    sys.path.insert(0, str(ROOT / p))

import pytest  # noqa: E402

import matter_fabric as SIM  # noqa: E402
from matter_connector import MatterConnector  # noqa: E402
from matter_connector.connector import MEASUREMENTS  # noqa: E402
from opcare_connector_sdk import ALLOW  # noqa: E402
from opcare_connector_sdk.testing import Harness  # noqa: E402

SITE = "site-a"


def config(conn: dict, points: list[tuple], scan: int = 300) -> dict:
    return {"spec": "1.0", "revision": 1, "site": SITE, "source_id": "src-test", "type": "matter", "name": "Matter", "enabled": True,
            "connection": conn, "acquisition": {"default_scan_ms": scan, "batch_max_ms": 100, "integrity_s": 0},
            "points": [{"tag_id": f"{SITE}.{t}", "address": a, "data_type": dt} for t, a, dt in points]}


def vals(h) -> dict:
    return {k.split(".", 1)[1]: v for k, v in h.mq.latest().items()}


def v(h, tag):
    return vals(h).get(tag, {}).get("v")


DEVICES = [{"id": "weather", "node_id": 11}, {"id": "plug", "node_id": 12}, {"id": "door", "node_id": 13},
           {"id": "freezer-1", "node_id": 14, "endpoint": 3}, {"id": "freezer-2", "node_id": 14, "endpoint": 4}]
POINTS = [("w-temp", {"device": "weather", "measurement": "temperature"}, "float"), ("w-hum", {"device": "weather", "measurement": "humidity"}, "float"),
          ("w-press", {"device": "weather", "measurement": "pressure"}, "float"), ("w-batt", {"device": "weather", "measurement": "battery"}, "float"),
          ("w-vendor", {"device": "weather", "metric": "vendor"}, "string"), ("w-sw", {"device": "weather", "metric": "software_version"}, "string"),
          ("w-online", {"device": "weather", "metric": "online"}, "bool"), ("w-min", {"device": "weather", "path": "1/1026/1"}, "int"),
          ("p-on", {"device": "plug", "measurement": "on_off"}, "bool"), ("p-w", {"device": "plug", "measurement": "power"}, "float"),
          ("p-kwh", {"device": "plug", "measurement": "energy"}, "float"), ("p-v", {"device": "plug", "measurement": "voltage"}, "float"),
          ("d-contact", {"device": "door", "measurement": "contact"}, "bool"), ("d-nope", {"device": "door", "measurement": "co2"}, "float"),
          ("f1-temp", {"device": "freezer-1", "measurement": "temperature"}, "float"), ("f2-temp", {"device": "freezer-2", "measurement": "temperature"}, "float"),
          ("f2-name", {"device": "freezer-2", "metric": "product"}, "string"),
          ("srv-online", {"server": "online"}, "bool"), ("srv-nodes", {"server": "nodes"}, "int"), ("srv-off", {"server": "nodes_offline"}, "int"),
          ("srv-sdk", {"server": "sdk_version"}, "string"),
          ("th-state", {"thread": "state"}, "string"), ("th-routers", {"thread": "routers"}, "int"), ("th-name", {"thread": "network_name"}, "string")]


def test_matter_server_and_thread():
    async def run():
        ms = await SIM.MatterServer(token="ha-token").start()
        ot = await SIM.Otbr().start()
        conn = {"url": ms.url, "token_ref": "matter", "otbr": {"url": ot.url, "poll_s": 5}, "devices": DEVICES}
        async with Harness(MatterConnector(), site=SITE, secrets={"matter": "ha-token"}) as h:
            h.config(config(conn, POINTS))
            await h.wait_for(lambda: v(h, "srv-nodes") == 4 and v(h, "th-state") is not None, timeout=5, what="nodes and thread")
            assert v(h, "w-temp") == 21.5 and v(h, "w-hum") == 45.2 and v(h, "w-press") == 1012 and v(h, "w-batt") == 84
            assert v(h, "w-vendor") == "Eve Systems" and v(h, "w-sw") == "3.2.1" and v(h, "w-online") is True and v(h, "w-min") == -4000
            assert v(h, "p-on") is True and v(h, "p-w") == 745 and v(h, "p-kwh") == 1532.17 and v(h, "p-v") == 229.6
            assert v(h, "d-contact") is True and vals(h)["d-nope"]["q"] == 4 and vals(h)["d-nope"]["f"] == ["NO_SUCH_ATTRIBUTE"]
            assert v(h, "f1-temp") == -18.2 and v(h, "f2-temp") == -19.6 and v(h, "f2-name") == "Hue motion sensor"
            assert v(h, "srv-online") is True and v(h, "srv-sdk") == "2025.7.0" and v(h, "srv-off") == 0
            assert v(h, "th-state") == "leader" and v(h, "th-routers") == 3 and v(h, "th-name") == "Opcare-Plant"
            await ms.update(11, "1/1026/0", 2333)
            await ms.update(14, "4/1026/0", -1500)
            await ms.update(13, "1/69/0", False)
            await h.wait_for(lambda: v(h, "w-temp") == 23.33 and v(h, "f2-temp") == -15.0 and v(h, "d-contact") is False, timeout=3, what="updates")
            assert v(h, "f1-temp") == -18.2
            await ms.set_available(12, False)
            await h.wait_for(lambda: v(h, "srv-off") == 1 and vals(h)["p-w"]["q"] == 64, timeout=3, what="unavailable")
            assert any(e["type"] == "matter.node_offline" for e in h.mq.msgs("event"))
            await ms.remove(13)
            await h.wait_for(lambda: vals(h)["d-contact"].get("f") == ["NODE_REMOVED"], timeout=3, what="removed")
            new = SIM.node(21, {**SIM.descriptor(0, [22], [40]), **SIM.basic("Nanoleaf", 4442, "Essentials Bulb", 66, "4.1", "NL-1", "Aisle"),
                                **SIM.descriptor(1, [269], [6, 8]), "1/6/0": True, "1/8/0": 128})
            await ms.add(new)
            await h.wait_for(lambda: v(h, "srv-nodes") == 4, timeout=3, what="added")
            items = (await h.admin("browse", {}))["result"]["items"]
            entry = next(i for i in items if i["path"] == "node/21")
            assert entry["device_entry"] == {"id": "aisle", "node_id": 21}
            br = {i["name"]: i for i in (await h.admin("browse", {"path": "freezer-1"}))["result"]["items"]}
            assert br["temperature (endpoint 3)"]["address"] == {"device": "freezer-1", "measurement": "temperature", "endpoint": 3}
            assert br["temperature (endpoint 3)"]["info"]["sample"] == "-18.2"
            ot.state = "router"
            await h.wait_for(lambda: v(h, "th-state") == "router", timeout=8, what="thread role")
            assert any(e["type"] == "thread.role_changed" for e in h.mq.msgs("event"))
            t = (await h.admin("test_connection"))["result"]["devices"]
            assert t[0]["ok"] and t[0]["info"]["nodes"] == 4 and t[1]["ok"] and t[1]["info"]["network_name"] == "Opcare-Plant"
            r = (await h.admin("read_now", {"addresses": [{"address": {"device": "weather", "path": "0/40/3"}, "data_type": "string"}]}))["result"]["values"][0]
            assert r["v"] == "Eve Weather"
            assert h.schema_errors() == []
        async with Harness(MatterConnector(), site=SITE, secrets={"matter": "wrong"}) as h:
            h.config(config({k: x for k, x in conn.items() if k != "otbr"}, POINTS[:1]))
            await h.wait_for(lambda: vals(h).get("w-temp", {}).get("f") == ["AUTH"], timeout=5, what="AUTH")
        assert set(ms.commands) <= set(ALLOW["matter"]) and ms.refused == []
        assert all(r.startswith("GET ") for r in ot.requests)
        ms.stop()
        ot.stop()
    asyncio.run(run())


def test_validation():
    async def run():
        errs = await MatterConnector().validate(config({"url": "ws://x/ws", "devices": [{"id": "a", "node_id": 1}, {"id": "b", "node_id": 1}]},
                                                       [("t", {"thread": "state"}, "string"), ("x", {"device": "zz", "metric": "online"}, "bool"),
                                                        ("v", {"device": "a", "metric": "vendor"}, "int")]))
        for want in ("node_id is given twice", "need connection.otbr", "no device 'zz'", "use data_type string"):
            assert any(want in e for e in errs), (want, errs)
    asyncio.run(run())


@pytest.mark.skipif(importlib.util.find_spec("matter_server") is None, reason="needs python-matter-server (Apache-2.0, CI)")
def test_python_matter_server_models_read_our_nodes():
    """python-matter-server's MatterNode (CHIP cluster definitions) parses the simulator's nodes: same values."""
    from chip.clusters import Objects as C
    from matter_server.client.models.node import MatterNode
    from matter_server.common.helpers.util import dataclass_from_dict
    from matter_server.common.models import MatterNodeData
    nodes = {nid: MatterNode(dataclass_from_dict(MatterNodeData, n)) for nid, n in SIM.fabric().items()}
    w, p, d, b = nodes[11], nodes[12], nodes[13], nodes[14]
    tm = C.TemperatureMeasurement.Attributes.MeasuredValue
    assert w.get_attribute_value(1, C.TemperatureMeasurement, tm) / 100 == MEASUREMENTS["temperature"][2](2150) == 21.5
    assert w.get_attribute_value(1, C.RelativeHumidityMeasurement, C.RelativeHumidityMeasurement.Attributes.MeasuredValue) == 4520
    assert w.get_attribute_value(0, C.PowerSource, C.PowerSource.Attributes.BatPercentRemaining) / 2 == 84
    assert w.get_attribute_value(0, C.BasicInformation, C.BasicInformation.Attributes.VendorName) == "Eve Systems"
    assert p.get_attribute_value(1, C.OnOff, C.OnOff.Attributes.OnOff) is True
    assert p.get_attribute_value(1, C.ElectricalPowerMeasurement, C.ElectricalPowerMeasurement.Attributes.ActivePower) == 745000
    e = p.get_attribute_value(1, C.ElectricalEnergyMeasurement, C.ElectricalEnergyMeasurement.Attributes.CumulativeEnergyImported)
    assert getattr(e, "energy", None) == 1532170000
    assert d.get_attribute_value(1, C.BooleanState, C.BooleanState.Attributes.StateValue) is True
    assert b.is_bridge_device and set(b.endpoints) >= {0, 1, 3, 4}
    assert b.get_attribute_value(3, C.BridgedDeviceBasicInformation, C.BridgedDeviceBasicInformation.Attributes.NodeLabel) == "Freezer 1"
    assert b.get_attribute_value(4, C.TemperatureMeasurement, tm) == -1960


MS_URL = os.environ.get("OPCARE_MATTER_SERVER_URL")


@pytest.mark.skipif(not MS_URL, reason="needs a running python-matter-server (OPCARE_MATTER_SERVER_URL, CI)")
def test_real_matter_server():
    """The connector against a real python-matter-server (an empty or commissioned fabric): server info, node list."""
    async def run():
        async with Harness(MatterConnector(), site=SITE) as h:
            h.config(config({"url": MS_URL, "devices": []}, [("srv-online", {"server": "online"}, "bool"), ("srv-nodes", {"server": "nodes"}, "int"),
                                                              ("srv-sdk", {"server": "sdk_version"}, "string")]))
            await h.wait_for(lambda: v(h, "srv-online") is True and v(h, "srv-nodes") is not None, timeout=20, what="real Matter Server")
            assert v(h, "srv-sdk")
            t = (await h.admin("test_connection"))["result"]["devices"][0]
            assert t["ok"], t
            assert h.schema_errors() == []
    asyncio.run(run())
