"""Flow collector tests: the NetFlow v5 / v9, IPFIX and sFlow v5 decoders (templates, options with the sampling
interval, variable-length fields, missing templates, sampled packet headers, interface counters), and the connector
end to end with tools/simulators/flow_exporter.py exporters: rates per exporter and per filter, top talkers, sFlow
interface counters, unknown exporters dropped, silence, browse, test_connection, and receive-only. Where installed (CI),
the same datagrams are decoded by independent implementations — the python `netflow` package (MIT) for NetFlow and
IPFIX, and Wireshark's tshark (test-only) for all four formats — and must agree.

Run from the repository root:  python -m pytest connectors/flow/tests -q
"""
import asyncio
import importlib.util
import json
import os
import pathlib
import shutil
import socket
import struct
import subprocess
import sys
import tempfile

ROOT = pathlib.Path(__file__).resolve().parents[3]
for p in ("connectors/sdk-python", "connectors/flow", "tools/simulators"):
    sys.path.insert(0, str(ROOT / p))

import pytest  # noqa: E402

from flow_connector import FlowConnector  # noqa: E402
from flow_connector import flows as F  # noqa: E402
from flow_exporter import CONVERSATIONS, FlowExporter, expected, ipfix, pcap  # noqa: E402
from opcare_connector_sdk import ALLOW  # noqa: E402
from opcare_connector_sdk.testing import Harness  # noqa: E402

SITE = "hq-cairo"


def free_udp():
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    s.bind(("127.0.0.1", 0))
    p = s.getsockname()[1]
    s.close()
    return p


def cfg(port, points, devices=None, **conn):
    devices = devices or [{"id": "core-router", "name": "Core router", "host": "127.0.0.1", "source_id": 7},
                          {"id": "plant-switch", "host": "127.0.0.1", "source_id": "10.10.0.2", "silence_s": 5}]
    return {"spec": "1.0", "revision": 1, "site": SITE, "source_id": "src-test", "type": "flow", "name": "Plant flows", "enabled": True,
            "connection": {"bind_address": "127.0.0.1", "bind_port": port, "window_s": 10, "test_listen_s": 4, "devices": devices, **conn},
            "acquisition": {"batch_max_ms": 100, "integrity_s": 0, "default_scan_ms": 1000},
            "points": [{"tag_id": f"{SITE}.flows.{n}", "address": a, "data_type": dt} for n, a, dt in points]}


POINTS = [("router-bps", {"device": "core-router", "metric": "bits_per_s"}, "float"),
          ("router-sql-bps", {"device": "core-router", "metric": "bits_per_s", "filter": {"protocol": "tcp", "port": 1433}}, "float"),
          ("router-ot-bps", {"device": "core-router", "metric": "bits_per_s", "filter": {"dst": "10.10.4.0/24"}}, "float"),
          ("router-cloud-bps", {"device": "core-router", "metric": "bits_per_s", "filter": {"host": "172.16.0.0/12"}}, "float"),
          ("router-conv", {"device": "core-router", "metric": "conversations"}, "int"),
          ("router-top", {"device": "core-router", "metric": "top_conversations", "top_n": 2}, "string"),
          ("switch-bps", {"device": "plant-switch", "metric": "bits_per_s"}, "float"),
          ("switch-udp-pps", {"device": "plant-switch", "metric": "packets_per_s", "filter": {"protocol": "udp"}}, "float"),
          ("switch-if5-out", {"device": "plant-switch", "interface": 5, "counter": "out_bps"}, "float"),
          ("switch-if11-err", {"device": "plant-switch", "interface": 11, "counter": "in_errors"}, "int"),
          ("switch-if5-status", {"device": "plant-switch", "interface": 5, "counter": "status"}, "string")]
TOTAL_BPS = sum(c[5] for c in CONVERSATIONS) * 8


def test_decoders():
    cache = F.TemplateCache()
    for kind, rate in (("netflow5", 4), ("netflow9", 1), ("ipfix", 8)):
        e = FlowExporter(kind, ("127.0.0.1", 9), sampling=rate, skip_first_template=kind != "netflow5")
        first = F.parse(e.datagram(1), "10.0.0.1", cache)
        if kind != "netflow5":
            assert first.flows == [] and first.no_template == 1                  # data before its template: dropped
        dg = F.parse(e.datagram(6), "10.0.0.1", cache)                            # templates come again in datagram 6
        dg = F.parse(e.datagram(7), "10.0.0.1", cache)
        e.sock.close()
        got = {(f.src, f.dst, f.protocol, f.dst_port): f.bytes for f in dg.flows}
        for k, bps in expected().items():
            assert abs(got[k] - bps) <= rate * 2, (kind, k, got[k], bps)          # sampled counts scaled back
        assert dg.sampling == rate and dg.flows[0].in_if == 3 and dg.flows[0].out_if == 5
    e = FlowExporter("sflow5", ("127.0.0.1", 9), sampling=64)
    F.parse(e.datagram(1), "10.0.0.1", cache)
    dg = F.parse(e.datagram(2), "10.0.0.1", cache)
    e.sock.close()
    assert dg.kind == "sflow5" and dg.source_id == "10.10.0.2" and dg.sampling == 64 and dg.flows[0].vlan == 10
    by = {}
    for f in dg.flows:
        by[(f.src, f.dst, f.protocol, f.dst_port)] = by.get((f.src, f.dst, f.protocol, f.dst_port), 0) + f.bytes
    assert abs(by[("10.10.9.99", "10.10.2.5", 17, 554)] - 1_500_000) / 1_500_000 < 0.08
    c = {x.if_index: x for x in dg.counters}
    assert c[5].speed == 1_000_000_000 and c[5].status == 3 and c[11].in_errors == 2
    # IPFIX variable-length field and enterprise element are skipped correctly
    t = struct.pack(">HH", 300, 3) + struct.pack(">HH", 8, 4) + struct.pack(">HHI", 0x8000 | 12, 0xFFFF, 29305) + struct.pack(">HH", 1, 4)
    d = struct.pack(">HH", 300, 4 + 4 + 1 + 5 + 4) + bytes([10, 1, 2, 3]) + b"\x05hello" + struct.pack(">I", 4242)
    msg = struct.pack(">HHIII", 10, 16 + 4 + len(t) + len(d), 0, 1, 99) + struct.pack(">HH", 2, 4 + len(t)) + t + d
    dg = F.parse(msg, "10.0.0.9", F.TemplateCache())
    assert dg.flows[0].src == "10.1.2.3" and dg.flows[0].bytes == 4242
    for bad in (b"\x00\x05", struct.pack(">HH", 7, 0), struct.pack(">HHIII", 10, 400, 0, 0, 0)):
        with pytest.raises(F.FlowError):
            F.parse(bad, "10.0.0.1", F.TemplateCache())
    assert ALLOW["flow"] == frozenset({"RECEIVE"})


def test_collector_end_to_end_and_receive_only():
    async def run():
        port = free_udp()
        exps = []
        try:
            async with Harness(FlowConnector(), site=SITE) as h:
                h.config(cfg(port, POINTS))
                await asyncio.sleep(0.3)
                exps = [FlowExporter("ipfix", ("127.0.0.1", port), period_s=0.5, domain=7, sampling=4).start(),
                        FlowExporter("sflow5", ("127.0.0.1", port), period_s=0.5, agent="10.10.0.2", sampling=128).start(),
                        FlowExporter("netflow9", ("127.0.0.1", port), period_s=0.5, domain=99).start()]     # source 99: not configured
                await h.wait_for(lambda: len(h.mq.latest()) == len(POINTS), 10, "values")
                await asyncio.sleep(4)                                            # let the 10 s window fill a little
                v = {k.split(".")[-1]: x["v"] for k, x in h.mq.latest().items()}
                assert abs(v["router-bps"] - TOTAL_BPS) / TOTAL_BPS < 0.25, v
                assert abs(v["router-sql-bps"] - 8_000_000) / 8_000_000 < 0.25 and abs(v["router-ot-bps"] - 1_200_000) / 1_200_000 < 0.25
                assert abs(v["router-cloud-bps"] - 3_000_000) / 3_000_000 < 0.25 and v["router-conv"] == 5
                assert v["router-top"].startswith("10.10.9.99 → 10.10.2.5 udp/554") and v["router-top"].count(";") == 1
                assert abs(v["switch-bps"] - TOTAL_BPS) / TOTAL_BPS < 0.3 and v["switch-udp-pps"] > 500
                assert abs(v["switch-if5-out"] - (1_000_000 + 1_500_000) * 8) / 20e6 < 0.3 and v["switch-if11-err"] > 0 and v["switch-if5-status"] == "up"
                d = await h.admin("get_diagnostics")
                assert d["result"]["connector"]["dropped"] > 0                   # the unconfigured source is dropped
                top = (await h.admin("browse", {"path": ""}))["result"]["items"]
                assert any(i.get("device_entry", {}).get("source_id") == 99 for i in top)
                items = {i["path"]: i for i in (await h.admin("browse", {"path": "core-router"}))["result"]["items"]}
                assert items["core-router/service/udp/554"]["address"] == {"device": "core-router", "metric": "bits_per_s", "filter": {"protocol": "udp", "port": 554}}
                sw = {i["path"]: i for i in (await h.admin("browse", {"path": "plant-switch"}))["result"]["items"]}
                assert sw["plant-switch/if11/in_errors"]["address"] == {"device": "plant-switch", "interface": 11, "counter": "in_errors"}
                res = {x["id"]: x for x in (await h.admin("test_connection", {"config": cfg(port, POINTS)}))["result"]["devices"]}
                assert res["core-router"]["ok"] and "ipfix" in res["core-router"]["info"]["formats"] and res["core-router"]["info"]["sampling"] == 4
                got = (await h.admin("read_now", {"addresses": [{"address": {"device": "core-router", "metric": "conversations"}, "data_type": "int"}]}))["result"]["values"]
                assert got[0]["v"] == 5
                exps[1].stop()                                                    # the switch goes silent
                await h.wait_for(lambda: h.mq.latest()[f"{SITE}.flows.switch-bps"]["q"] == 24, 10, "switch silent")
                errs = await FlowConnector().validate(cfg(port, [("a", {"device": "nope", "metric": "bits_per_s"}, "float"),
                                                                 ("b", {"device": "core-router", "metric": "top_sources"}, "float"),
                                                                 ("c", {"device": "core-router", "metric": "bits_per_s", "filter": {"src": "10.1.1.300/24"}}, "float")]))
                assert any("unknown device" in e for e in errs) and any("is text" in e for e in errs) and any("not an address" in e for e in errs)
                assert h.schema_errors() == []
        finally:
            for e in exps:
                e.stop()
    asyncio.run(run())


@pytest.mark.skipif(not os.environ.get("OPCARE_FLOW_INTEROP") and importlib.util.find_spec("netflow") is None, reason="needs the netflow package (CI)")
def test_interop_python_netflow_decodes_the_same():
    import netflow
    for kind in ("netflow5", "netflow9", "ipfix"):
        e = FlowExporter(kind, ("127.0.0.1", 9), sampling=1)
        ds = [e.datagram(n) for n in (1, 2)]
        e.sock.close()
        cache, templates = F.TemplateCache(), {"netflow": {}, "ipfix": {}}
        for d in ds:
            ours = F.parse(d, "127.0.0.1", cache)
            theirs = netflow.parse_packet(d, templates)
        flows = [f.data for f in theirs.flows]
        key = lambda x: (x.get("IN_OCTETS") or x.get("IN_BYTES") or x.get("octetDeltaCount"), x.get("IN_PACKETS") or x.get("IN_PKTS") or x.get("packetDeltaCount"))  # noqa: E731
        assert sorted(key(x) for x in flows) == sorted((int(f.bytes), int(f.packets)) for f in ours.flows), kind
        ports = sorted(x.get("DST_PORT") or x.get("L4_DST_PORT") or x.get("destinationTransportPort") for x in flows)
        assert ports == sorted(f.dst_port for f in ours.flows)


@pytest.mark.skipif(not os.environ.get("OPCARE_FLOW_INTEROP") and shutil.which("tshark") is None, reason="needs tshark (CI)")
def test_interop_tshark_decodes_the_same():
    """Wireshark's dissectors (test-only) read the same datagrams: NetFlow v5 / v9, IPFIX and sFlow."""
    for kind, port, decode in (("netflow5", 2055, "cflow"), ("netflow9", 2055, "cflow"), ("ipfix", 4739, "cflow"), ("sflow5", 6343, "sflow")):
        e = FlowExporter(kind, ("127.0.0.1", 9), sampling=1 if kind != "sflow5" else 256)
        ds = [e.datagram(n) for n in (1, 2)]
        e.sock.close()
        with tempfile.NamedTemporaryFile(suffix=".pcap", delete=False) as f:
            f.write(pcap(ds, port))
        try:
            fields = ["cflow.octets", "cflow.packets", "cflow.dstport"] if decode == "cflow" else ["sflow.flow_sample.sampling_rate", "sflow_245.ifindex", "sflow_245.ifoutoct"]
            r = subprocess.run(["tshark", "-r", f.name, "-d", f"udp.port=={port},{decode}", "-T", "json", "-e", "frame.number", *sum((["-e", x] for x in fields), [])],
                               capture_output=True, text=True, timeout=60)
            assert r.returncode == 0, r.stderr
            rows = json.loads(r.stdout or "[]")
            got = [x["_source"]["layers"] for x in rows]
            last = got[-1]
            cache = F.TemplateCache()
            for d in ds:
                ours = F.parse(d, "127.0.0.1", cache)
            if decode == "cflow":
                assert sorted(int(x) for x in last["cflow.octets"]) == sorted(int(f.bytes) for f in ours.flows), kind
                assert sorted(int(x) for x in last["cflow.dstport"]) == sorted(f.dst_port for f in ours.flows), kind
            else:
                assert set(int(x) for x in last["sflow.flow_sample.sampling_rate"]) == {256}
                theirs = dict(zip((int(x) for x in last["sflow_245.ifindex"]), (int(x) for x in last["sflow_245.ifoutoct"])))
                assert theirs == {c.if_index: c.out_octets for c in ours.counters}
        finally:
            os.unlink(f.name)
