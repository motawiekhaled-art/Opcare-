"""Placement on edge nodes (spec 6 rule 9) and the edge bridge: a source with an edge_id runs only on that node; the
main agent keeps every other source; tests before saving go to the named node's agent; moving a source stops it on
the old node. With OPCARE_TEST_MQTT_URL (CI's Mosquitto), the bridge runs over a real broker with the OPC Classic
connector on the simulated OPC servers and its values arrive on the broker.

Run from the repository root:  python -m pytest edge -q
"""
import argparse
import asyncio
import json
import os
import pathlib
import sys
import tempfile
import uuid

ROOT = pathlib.Path(__file__).resolve().parents[2]
for p in ("platform", "edge", "connectors/sdk-python", "connectors/opcda", "tools/simulators"):
    sys.path.insert(0, str(ROOT / p))
for d in sorted((ROOT / "connectors").iterdir()):                  # every connector package, for --connectors all
    if any(d.glob("*_connector")) and str(d) not in sys.path:
        sys.path.append(str(d))

import pytest  # noqa: E402

from daq_platform.bus import InMemoryBus  # noqa: E402
from daq_platform.services import agent_of  # noqa: E402
from edge_agent import AGENT_ID, LocalAgent  # noqa: E402
from edge_agent import bridge as B  # noqa: E402
from edge_agent.agent import agent_component, probe_request  # noqa: E402
from opc_classic import PROGID, Plant, SimBackend  # noqa: E402
from opcare_connector_sdk import SchemaValidator  # noqa: E402
from opcare_connector_sdk.testing import find_schemas  # noqa: E402
from opcda_connector import OpcdaConnector  # noqa: E402

VALIDATOR = SchemaValidator(find_schemas())
PLANT = Plant()


def sim_connector():
    return OpcdaConnector(backend_factory=lambda conn, guard: SimBackend(conn, guard, PLANT))


def cfg(sid="opc-dcs", edge="opc-host-01", rev=1, site="s1"):
    doc = {"spec": "1.0", "revision": rev, "site": site, "source_id": sid, "type": "opcda", "name": "DCS via OPC DA", "enabled": True,
           "connection": {"server_progid": PROGID}, "acquisition": {"default_scan_ms": 200, "batch_max_ms": 100},
           "points": [{"tag_id": f"{site}.{sid}.pt101", "data_type": "float", "address": {"item_id": "Plant.Separator.PT101.PV"}}]}
    if edge:
        doc["edge_id"] = edge
    return doc


def test_placement_routing_and_moves():
    async def run():
        bus = InMemoryBus()
        status, replies = {}, []
        bus.subscribe("opcare/v1/+/status/+", lambda t, p: status.__setitem__(t.split("/")[4], json.loads(p)["state"] if p else None))
        bus.subscribe("opcare/v1/+/admin/+/res", lambda t, p: replies.append((t.split("/")[4], json.loads(p))))
        main = LocalAgent(bus, {"opcda": sim_connector}, VALIDATOR, edge_id="edge-01")
        node = LocalAgent(bus, {"opcda": sim_connector}, VALIDATOR, edge_id="opc-host-01", main=False)
        await main.start()
        await node.start()
        try:
            assert main.components == [AGENT_ID, "agent-edge-01"] and node.components == ["agent-opc-host-01"]
            bus.publish("opcare/v1/s1/config/opc-dcs", json.dumps(cfg()), retain=True)
            bus.publish("opcare/v1/s1/config/opc-main", json.dumps(cfg("opc-main", None)), retain=True)
            for _ in range(50):
                await asyncio.sleep(0.05)
                if status.get("opc-dcs") == "running" and status.get("opc-main") == "running":
                    break
            assert set(node.running) == {("s1", "opc-dcs")} and set(main.running) == {("s1", "opc-main")}
            # a test before saving goes to the named node's agent only
            assert agent_of(cfg()) == ("agent-opc-host-01", "the edge node 'opc-host-01'") and agent_of(cfg(edge=None))[0] == "edge-agent"
            req = probe_request("test_connection", {"config": cfg("new-one")}, "tester")
            bus.publish(f"opcare/v1/s1/admin/{agent_component('opc-host-01')}/req", json.dumps(req))
            req2 = probe_request("test_connection", {"config": cfg("other", None)}, "tester")
            bus.publish(f"opcare/v1/s1/admin/{AGENT_ID}/req", json.dumps(req2))
            for _ in range(50):
                await asyncio.sleep(0.05)
                if len(replies) >= 2:
                    break
            by = {r["request_id"]: (c, r) for c, r in replies}
            assert by[req["request_id"]][0] == "agent-opc-host-01" and by[req["request_id"]][1]["ok"]
            assert by[req2["request_id"]][0] == AGENT_ID and by[req2["request_id"]][1]["result"]["devices"][0]["ok"]
            assert len(replies) == 2                                   # nobody else answered
            # move the source to the main node: it stops on the bridge (its status is kept) and starts on the main node
            bus.publish("opcare/v1/s1/config/opc-dcs", json.dumps({**cfg(rev=2), "edge_id": "edge-01"}), retain=True)
            for _ in range(60):
                await asyncio.sleep(0.05)
                if ("s1", "opc-dcs") in main.running and not node.running:
                    break
            assert ("s1", "opc-dcs") in main.running and not node.running
        finally:
            await node.stop()
            await main.stop()
    asyncio.run(run())


def test_bridge_arguments():
    a = B.parse(["--broker", "mqtts://edge-01:8883", "--site", "s1", "--edge-id", "opc-host-01", "--username", "u", "--password-file", "pw"])
    assert a.connectors == "opcda" and a.ca_file is None
    with pytest.raises(SystemExit):
        B.parse(["--broker", "x", "--site", "s", "--edge-id", "e", "--username", "u", "--password-file", "p", "--connectors", "nosuch"])
    a = B.parse(["--main", "--broker", "x", "--site", "s", "--edge-id", "e", "--username", "u", "--password-file", "p", "--connectors", "all"])
    assert a.main and a.connectors == "all"
    loaded = B.load_connectors(["all"])
    assert len(loaded) >= 61 and set(loaded) <= set(B.CONNECTORS)
    connector_dirs = {d.name for d in (ROOT / "connectors").iterdir() if any(d.glob("*_connector"))}
    assert connector_dirs == set(B.CONNECTORS), connector_dirs ^ set(B.CONNECTORS)
    assert B.topic_matches("opcare/v1/+/config/+", "opcare/v1/s1/config/a") and not B.topic_matches("opcare/v1/+/config/+", "opcare/v1/s1/data/a")


@pytest.mark.skipif(not os.environ.get("OPCARE_TEST_MQTT_URL"), reason="needs a broker (CI sets OPCARE_TEST_MQTT_URL)")
def test_bridge_over_a_real_broker():
    url = os.environ["OPCARE_TEST_MQTT_URL"]
    site = f"bridge-{uuid.uuid4().hex[:6]}"

    async def run():
        tmp = pathlib.Path(tempfile.mkdtemp())
        (tmp / "pw").write_text("unused")
        a = argparse.Namespace(broker=url, site=site, edge_id="opc-host-01", username="bridge", password_file=str(tmp / "pw"), ca_file=None,
                               data_dir=str(tmp / "data"), secrets_dir=str(tmp / "secrets"), connectors="opcda", log_level="warn")
        orig = B.load_connectors
        B.load_connectors = lambda names: {"opcda": sim_connector}
        watcher = B.MqttBus(url, f"{site}.watcher", "w", "w")
        values = []
        watcher.subscribe(f"opcare/v1/{site}/data/+", lambda t, p: values.extend(json.loads(p)["values"]))
        stop = asyncio.Event()
        task = asyncio.create_task(B.run(a, stop))
        try:
            await asyncio.sleep(1.0)
            watcher.publish(f"opcare/v1/{site}/config/opc-dcs", json.dumps(cfg(site=site)), retain=True)
            for _ in range(100):
                await asyncio.sleep(0.1)
                if values:
                    break
            assert values and values[0]["t"] == f"{site}.opc-dcs.pt101" and values[0]["q"] == 192
        finally:
            watcher.publish(f"opcare/v1/{site}/config/opc-dcs", b"", retain=True)
            stop.set()
            await asyncio.wait_for(task, 20)
            watcher.close()
            B.load_connectors = orig
    asyncio.run(run())


@pytest.mark.skipif(not os.environ.get("OPCARE_TEST_MQTT_URL"), reason="needs a broker (CI sets OPCARE_TEST_MQTT_URL)")
def test_main_edge_agent_over_a_real_broker():
    """The main edge node (deploy/): runs sources without an edge_id, answers "Test connection" as edge-agent, and a
    deleted source's connector releases its port at once (it is not left half stopped)."""
    import socket
    url = os.environ["OPCARE_TEST_MQTT_URL"]
    site = f"main-{uuid.uuid4().hex[:6]}"
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
    udp = {"spec": "1.0", "revision": 1, "site": site, "source_id": "udp-1", "type": "udp", "name": "UDP", "enabled": True,
           "connection": {"bind_host": "127.0.0.1", "bind_port": port, "senders": [{"id": "s", "host": "127.0.0.1"}]},
           "acquisition": {"batch_max_ms": 100},
           "points": [{"tag_id": f"{site}.udp.v", "data_type": "float", "address": {"device": "s", "format": "json", "value_pointer": "/v"}}]}

    def port_free() -> bool:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
            try:
                s.bind(("127.0.0.1", port))
                return True
            except OSError:
                return False

    async def run():
        tmp = pathlib.Path(tempfile.mkdtemp())
        (tmp / "pw").write_text("unused")
        a = B.parse(["--main", "--broker", url, "--site", site, "--edge-id", "edge-01", "--username", "edge", "--password-file", str(tmp / "pw"),
                     "--connectors", "udp", "--data-dir", str(tmp / "data"), "--secrets-dir", str(tmp / "secrets"), "--log-level", "warn"])
        watcher = B.MqttBus(url, f"{site}.watcher", "w", "w")
        answers = []
        watcher.subscribe(f"opcare/v1/{site}/admin/{AGENT_ID}/res", lambda t, p: answers.append(json.loads(p)))
        stop = asyncio.Event()
        task = asyncio.create_task(B.run(a, stop))
        try:
            await asyncio.sleep(1.0)
            req = probe_request("test_connection", {"config": udp}, "test")
            watcher.publish(f"opcare/v1/{site}/admin/{AGENT_ID}/req", json.dumps(req))
            for _ in range(100):
                await asyncio.sleep(0.1)
                if any(x.get("request_id") == req["request_id"] for x in answers):
                    break
            assert any(x.get("request_id") == req["request_id"] and x.get("ok") for x in answers), answers
            for _ in range(3):
                watcher.publish(f"opcare/v1/{site}/config/udp-1", json.dumps(udp), retain=True)
                for _ in range(50):
                    await asyncio.sleep(0.1)
                    if not port_free():
                        break
                assert not port_free(), "the source did not start"
                watcher.publish(f"opcare/v1/{site}/config/udp-1", b"", retain=True)
                for _ in range(50):
                    await asyncio.sleep(0.1)
                    if port_free():
                        break
                assert port_free(), "the deleted source still holds its port"
        finally:
            watcher.publish(f"opcare/v1/{site}/config/udp-1", b"", retain=True)
            stop.set()
            await asyncio.wait_for(task, 20)
            watcher.close()
    asyncio.run(run())
