"""NETCONF connector tests (spec 15.54): framing (1.0 and 1.1), paths and subtree filters, a simulated edge router over
SSH — interface counters and rates, states, optics, get-config, aggregates, notifications (a link goes down and up),
browse, wrong password, pinned host keys, and proof that only read RPCs reach the device.

Independent implementations, when present (CI): ncclient talks to our simulated device (OPCARE_NCCLIENT=1); yanglint
validates the simulator's data against the published ietf-interfaces / ietf-system YANG modules (OPCARE_YANG_MODELS=
folder); the connector reads a Netopeer2 server (OPCARE_NETOPEER2=host:port, user / password in
OPCARE_NETOPEER2_USER / _PASSWORD).

Run from the repository root:  python -m pytest connectors/netconf/tests -q
"""
import asyncio
import os
import pathlib
import shutil
import subprocess
import sys
import tempfile
import threading

ROOT = pathlib.Path(__file__).resolve().parents[3]
for p in ("connectors/sdk-python", "connectors/netconf", "tools/simulators"):
    sys.path.insert(0, str(ROOT / p))

import pytest  # noqa: E402

import netconf_device as S  # noqa: E402
from netconf_connector import NetconfConnector  # noqa: E402
from netconf_connector import proto as P  # noqa: E402
from opcare_connector_sdk.testing import Harness  # noqa: E402

SITE = "site-a"


def config(devices: list[dict], points: list, extra: dict | None = None, scan: int = 1000) -> dict:
    return {"spec": "1.0", "revision": 1, "site": SITE, "source_id": "src-test", "type": "netconf", "name": "NETCONF", "enabled": True,
            "connection": {"devices": devices, "username": "netconf", "password_ref": "nc-pw", "timeout_ms": 5000, **(extra or {})},
            "acquisition": {"default_scan_ms": scan, "batch_max_ms": 100, "integrity_s": 0},
            "points": [{"tag_id": f"{SITE}.{t}", "address": a, "data_type": dt} for t, a, dt in points]}


def test_framing_paths_and_filters():
    f = P.Framer()
    assert f.feed(b"<a/>]]>]]><b/>]]>") == [b"<a/>"] and f.feed(b"]]>") == [b"<b/>"]
    f = P.Framer()
    f.chunked = True
    msg = b"\n#3\n<a/\n#1\n>\n##\n"
    assert f.feed(msg[:7]) == [] and f.feed(msg[7:]) == [b"<a/>"]
    with pytest.raises(P.NetconfError):
        f.feed(b"\nXX3\n")
    f = P.Framer()                                                     # a hello and a chunked RPC in one read (as on Windows)
    assert f.feed(P.frame(b"<hello/>", False) + P.frame(b"<rpc/>", True)) == [b"<hello/>"]
    f.chunked = True
    assert f.feed(b"") == [b"<rpc/>"]
    caps = [P.BASE11, "urn:ietf:params:xml:ns:yang:ietf-interfaces?module=ietf-interfaces&revision=2018-02-20"]
    got, sid = P.parse_hello(P.hello(caps, 7))
    assert got == caps and sid == 7 and P.modules(got)["ietf-interfaces"] == ("urn:ietf:params:xml:ns:yang:ietf-interfaces", "2018-02-20")
    r = {"ietf-interfaces": S.IF, "opt": S.OPT}.__getitem__
    st = P.parse_path("/ietf-interfaces:interfaces/interface[name='ge-0/0/1']/statistics/in-octets", r)
    assert [(s.name, s.keys) for s in st][:2] == [("interfaces", []), ("interface", [(S.IF, "name", "ge-0/0/1")])]
    flt = P.filter_xml([st, P.parse_path("/opt:optics/transceiver[port=\"ge-0/0/0\"]/rx-power-dbm", r)])
    data = S.apply_filter(S.Router().data(), P.safe_xml(f"<filter>{flt}</filter>".encode()))
    assert [n.text for n in P.select(data, st)] and len(list(data)) == 2
    assert len(P.select(data, P.parse_path("/ietf-interfaces:interfaces/interface/statistics/in-octets", r))) == 1    # only ge-0/0/1 was asked for
    for bad in ("interfaces/interface", "/ietf-interfaces:interfaces/interface[name]", "/:x"):
        with pytest.raises(P.NetconfError):
            P.parse_path(bad, r)
    with pytest.raises(P.NetconfError):
        P.safe_xml(b'<!DOCTYPE x [<!ENTITY a "b">]><x>&a;</x>')


def test_router_through_the_connector():
    async def run():
        dev = await S.NetconfDevice(flap_every=8).start()
        D = "edge-rtr-07"
        IFP = "/ietf-interfaces:interfaces/interface"
        pts = [("uplink-in", {"device": D, "path": f"{IFP}[name='ge-0/0/0']/statistics/in-octets"}, "float"),
               ("uplink-in-rate", {"device": D, "path": f"{IFP}[name='ge-0/0/0']/statistics/in-octets", "rate": True}, "float"),
               ("cust-a-oper", {"device": D, "path": f"{IFP}[name='ge-0/0/2']/oper-status"}, "string"),
               ("cust-a-up", {"device": D, "path": f"{IFP}[name='ge-0/0/2']/oper-status"}, "bool"),
               ("ports-up", {"device": D, "path": f"{IFP}/oper-status", "aggregate": "count"}, "int"),
               ("total-in", {"device": D, "path": f"{IFP}/statistics/in-octets", "aggregate": "sum"}, "float"),
               ("rx-ge0", {"device": D, "path": "/opcare-optics:optics/transceiver[port='ge-0/0/0']/rx-power-dbm"}, "float"),
               ("os", {"device": D, "path": "/ietf-system:system-state/platform/os-release"}, "string"),
               ("hostname", {"device": D, "path": "/ietf-system:system/hostname", "datastore": "running"}, "string"),
               ("ambiguous", {"device": D, "path": f"{IFP}/speed"}, "float"),
               ("missing", {"device": D, "path": f"{IFP}[name='xe-9/9/9']/speed"}, "float"),
               ("bad-module", {"device": D, "path": "/no-such-module:x"}, "float")]
        cfg = config([{"id": D, "host": "127.0.0.1", "port": dev.port, "host_key_fingerprint": dev.fingerprint}], pts, {"notifications": True})
        probe = NetconfConnector()
        probe.secret = lambda ref: "Netconf@2026"
        first = (await probe.test_connection(cfg))["devices"][0]
        assert first["ok"], first                                                        # a clear error before the long wait
        async with Harness(NetconfConnector(), site=SITE, secrets={"nc-pw": "Netconf@2026\n"}) as h:
            h.config(cfg)
            await h.wait_for(lambda: len(h.mq.latest()) == len(pts) and h.mq.latest()[f"{SITE}.uplink-in-rate"]["q"] == 192, timeout=12, what="values and a rate")
            v = {k.split(".", 1)[1]: x for k, x in h.mq.latest().items()}
            assert v["uplink-in"]["v"] > 10 ** 12 and 1.5e8 < v["uplink-in-rate"]["v"] < 2.1e8
            assert v["ports-up"]["v"] == 4 and v["total-in"]["v"] > 10 ** 13
            assert -4 < v["rx-ge0"]["v"] < -3 and v["os"]["v"] == "24.4R1" and v["hostname"]["v"] == "edge-rtr-07"
            assert v["ambiguous"]["f"] == ["AMBIGUOUS_4_NODES"] and v["missing"]["f"] == ["NODE_NOT_FOUND"] and v["bad-module"]["f"] == ["UNKNOWN_MODULE"]
            assert v["cust-a-oper"]["v"] in ("up", "down")
            # the customer link flaps: the value follows and the notifications arrive as events
            await h.wait_for(lambda: any(e["type"] == "netconf.notification" and e["attrs"]["notification"] == "link-down" for e in h.mq.msgs("event")),
                             timeout=12, what="link-down notification")
            down = next(e for e in h.mq.msgs("event") if e["type"] == "netconf.notification" and e["attrs"]["notification"] == "link-down")
            assert down["severity"] == "high" and down["attrs"]["port"] == "ge-0/0/2" and "perceived-severity=major" in down["message"]
            await h.wait_for(lambda: any(e["type"] == "netconf.notification" and e["attrs"]["notification"] == "link-up" for e in h.mq.msgs("event")),
                             timeout=12, what="link-up notification")
            # browse: modules with data, then into lists by key
            mods = {i["name"]: i for i in (await h.admin("browse", {"path": D}))["result"]["items"]}
            assert set(mods) == {"ietf-interfaces", "ietf-system", "opcare-optics"}
            top = (await h.admin("browse", {"path": mods["ietf-interfaces"]["path"]}))["result"]["items"]
            assert [i["name"] for i in top] == ["interfaces"]
            ifs = {i["name"]: i for i in (await h.admin("browse", {"path": top[0]["path"]}))["result"]["items"]}
            assert ifs["interface ge-0/0/1"]["path"] == f"{D}|/ietf-interfaces:interfaces/interface[name='ge-0/0/1']"
            leaves = {i["name"]: i for i in (await h.admin("browse", {"path": ifs["interface ge-0/0/1"]["path"]}))["result"]["items"]}
            stats = {i["name"]: i for i in (await h.admin("browse", {"path": leaves["statistics"]["path"]}))["result"]["items"]}
            assert stats["in-octets (rate /s)"]["address"] == {"device": D, "path": f"{IFP}[name='ge-0/0/1']/statistics/in-octets", "rate": True}
            t = (await h.admin("test_connection"))["result"]["devices"][0]
            assert t["ok"] and t["info"]["netconf"] == "1.1" and t["info"]["modules"] == 5 and t["info"]["points_found"] == "9 of 12"
            r = (await h.admin("read_now", {"addresses": [{"address": {"device": D, "path": f"{IFP}[name='ge-0/0/3']/enabled"}, "data_type": "bool"}]}))["result"]
            assert r["values"][0]["v"] is False
            assert h.schema_errors() == []
        assert dev.writes == [] and set(dev.rpcs) <= {"get", "get-config", "create-subscription", "close-session"}
        assert dev.sessions_opened == dev.sessions_closed
        dev.stop()
    asyncio.run(run())


def test_errors_and_base10():
    async def run():
        dev = await S.NetconfDevice(base11=False).start()
        c = NetconfConnector()
        c.secret = lambda ref: {"nc-pw": "Netconf@2026", "bad": "nope"}[ref]
        res = await c.test_connection(config([{"id": "a", "host": "127.0.0.1", "port": dev.port},
                                              {"id": "b", "host": "127.0.0.1", "port": dev.port, "password_ref": "bad"},
                                              {"id": "c", "host": "127.0.0.1", "port": dev.port, "host_key_fingerprint": "SHA256:" + "A" * 43},
                                              {"id": "d", "host": "127.0.0.1", "port": 9}], []))
        d = res["devices"]
        assert d[0]["ok"] and d[0]["info"]["netconf"] == "1.0" and d[0]["info"]["host_key"] == dev.fingerprint
        assert [x["error"]["code"] for x in d[1:]] == ["AUTH_FAILED", "TLS_FAILED", "CONN_REFUSED"]
        # the guard: edit-config is never sent
        from opcare_connector_sdk import ConnectorError
        s = __import__("netconf_connector.connector", fromlist=["NcSession"]).NcSession(c, config([], [])["connection"], {"id": "a", "host": "127.0.0.1", "port": dev.port})
        await s.open()
        with pytest.raises(ConnectorError):
            await s.rpc("edit-config", "<edit-config/>")
        await s.close()
        assert dev.writes == []
        dev.stop()
    asyncio.run(run())


@pytest.mark.skipif(not os.environ.get("OPCARE_NCCLIENT"), reason="needs ncclient (OPCARE_NCCLIENT=1, CI)")
def test_simulator_against_ncclient():
    from ncclient import manager
    from ncclient.operations import RPCError
    loop = asyncio.new_event_loop()
    dev = loop.run_until_complete(S.NetconfDevice().start())
    th = threading.Thread(target=loop.run_forever, daemon=True)
    th.start()
    try:
        with manager.connect(host="127.0.0.1", port=dev.port, username="netconf", password="Netconf@2026", hostkey_verify=False,
                             allow_agent=False, look_for_keys=False, timeout=10) as m:
            assert ":base:1.1" in m.server_capabilities and any("module=ietf-interfaces" in c for c in m.server_capabilities)
            r = m.get(filter=("subtree", f'<interfaces xmlns="{S.IF}"><interface><name>ge-0/0/1</name><oper-status/></interface></interfaces>'))
            assert r.data_ele.xpath("//*[local-name()='oper-status']")[0].text == "up"
            assert len(r.data_ele.xpath("//*[local-name()='interface']")) == 1
            cfg = m.get_config(source="running").data_ele
            assert cfg.xpath("//*[local-name()='hostname']")[0].text == "edge-rtr-07" and not cfg.xpath("//*[local-name()='statistics']")
            with pytest.raises(RPCError):
                m.edit_config(target="running", config=f'<config xmlns="{P.NC}"><system xmlns="{S.SYS}"><hostname>x</hostname></system></config>')
        assert dev.writes == ["edit-config"]
    finally:
        loop.call_soon_threadsafe(loop.stop)
        th.join(2)


@pytest.mark.skipif(not os.environ.get("OPCARE_YANG_MODELS") or not shutil.which("yanglint"), reason="needs yanglint and the YANG modules (CI)")
def test_simulator_data_against_the_yang_modules():
    d = pathlib.Path(os.environ["OPCARE_YANG_MODELS"])
    data = S.Router().data()
    for e in [x for x in data if x.tag.startswith(f"{{{S.OPT}}}")]:                 # our own module has no published YANG
        data.remove(e)
    import xml.etree.ElementTree as ET
    with tempfile.TemporaryDirectory() as t:
        f = pathlib.Path(t) / "data.xml"
        body = "".join(ET.tostring(x, encoding="unicode") for x in data)
        f.write_text(body)
        mods = [str(max(d.rglob(f"{m}@*.yang"))) for m in ("ietf-interfaces", "iana-if-type", "ietf-system")]          # the latest revisions
        r = subprocess.run(["yanglint", "-p", str(d), "-t", "data", *mods, str(f)], capture_output=True, text=True)
        if r.returncode and "-t" in r.stderr:
            r = subprocess.run(["yanglint", "-p", str(d), "-t", "get", *mods, str(f)], capture_output=True, text=True)
        assert r.returncode == 0, r.stdout + r.stderr


@pytest.mark.skipif(not os.environ.get("OPCARE_NETOPEER2"), reason="needs a Netopeer2 server (OPCARE_NETOPEER2=host:port, CI)")
def test_netopeer2_server():
    async def run():
        host, port = os.environ["OPCARE_NETOPEER2"].rsplit(":", 1)
        c = NetconfConnector()
        c.secret = lambda ref: os.environ.get("OPCARE_NETOPEER2_PASSWORD", "netconf")
        pts = [("sessions", {"device": "np", "path": "/ietf-netconf-monitoring:netconf-state/sessions/session/session-id", "aggregate": "count"}, "int"),
               ("schemas", {"device": "np", "path": "/ietf-netconf-monitoring:netconf-state/schemas/schema/identifier", "aggregate": "count"}, "int")]
        cfg = config([{"id": "np", "host": host, "port": int(port), "username": os.environ.get("OPCARE_NETOPEER2_USER", "netconf")}], pts)
        res = await c.test_connection(cfg)
        d = res["devices"][0]
        assert d["ok"], d
        assert d["info"]["netconf"] == "1.1" and d["info"]["modules"] > 10 and d["info"]["points_found"] == "2 of 2"
        b = await c.browse({"config": cfg, "path": "np"})
        assert any(i["name"] == "ietf-netconf-monitoring" for i in b["items"])
    asyncio.run(run())
