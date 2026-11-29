"""LonWorks connector tests: CN/IP header, LonTalk request/response and SNVT unit tests, and end-to-end runs against
tools/simulators/lon_router.py (an IP-852 router with three nodes) over real UDP, with every published message
checked against the schemas.

There is no free, permissively licensed LonWorks stack to test against, so the simulator's LonTalk handling is
written separately from the connector's, from the same published layouts. The first site with an i.LON /
SmartServer / L-IP router is the independent check (see connectors/lon/README.md).

Run from the repository root:  python -m pytest connectors/lon/tests -q
"""
import asyncio
import pathlib
import struct
import sys

ROOT = pathlib.Path(__file__).resolve().parents[3]
for p in ("connectors/sdk-python", "connectors/lon", "tools/simulators"):
    sys.path.insert(0, str(ROOT / p))

import pytest  # noqa: E402

from lon_connector import LonConnector  # noqa: E402
from lon_connector import lontalk as L  # noqa: E402
from lon_connector import snvt as S  # noqa: E402
from lon_router import LonRouter  # noqa: E402
from opcare_connector_sdk import ALLOW, ConnectorError, ReadOnlyGuard  # noqa: E402
from opcare_connector_sdk.testing import Harness  # noqa: E402

SITE = "hq-cairo"


def cfg(port: int, domain: str = "4f", points=None, devices=None) -> dict:
    pts = points or [("ahu", "supply-temp", 0, "SNVT_temp_p", "float", None), ("ahu", "fan", 2, "SNVT_switch", "float", None),
                     ("ahu", "fan-on", 2, "SNVT_switch", "bool", "on"), ("ahu", "hvac-mode", 3, "SNVT_hvac_mode", "enum", None),
                     ("ahu", "valve", 5, "SNVT_lev_percent", "float", None), ("meter", "power", 0, "SNVT_power_kilo", "float", None),
                     ("meter", "energy", 1, "SNVT_elec_kwh_l", "float", None), ("meter", "voltage", 2, "SNVT_volt", "float", None),
                     ("light", "lamp", 0, "SNVT_switch", "float", None), ("light", "lux", 1, "SNVT_lux", "float", None)]
    return {"spec": "1.0", "revision": 1, "site": SITE, "source_id": "src-test", "type": "lon", "name": "Building B LON", "enabled": True,
            "connection": {"bind_port": 0, "routers": [{"id": "lip-1", "host": "127.0.0.1", "port": port}],
                           "domain": {"id": domain, "subnet": 1, "node": 126}, "response_timeout_ms": 300, "retries": 1,
                           "devices": devices or [{"id": "ahu", "subnet": 1, "node": 10, "name": "AHU-1"}, {"id": "meter", "subnet": 1, "node": 20},
                                                  {"id": "light", "neuron_id": "04a1b2c3d4e5"}]},
            "acquisition": {"batch_max_ms": 100, "integrity_s": 0, "default_scan_ms": 1000},
            "points": [{"tag_id": f"{SITE}.lon.{t}", "address": {"device": d, "index": i, "type": typ, **({"field": f} if f else {})},
                        "data_type": dt} for d, t, i, typ, dt, f in pts]}


# ===================================================================== unit tests
def test_cnip_and_lontalk_frames():
    me = L.Domain(bytes.fromhex("4f"), 1, 126)
    req = L.request(me, L.Target(1, 10), 5, L.nv_fetch(3))
    # L2 (delta backlog 1) | NPDU: SPDU, format 2, 1-byte domain | src 1, 0x80|126 | dst 1, 0x80|10 | domain | REQUEST tx 5 | 0x73 3
    assert req == bytes([0x01, 0x19, 1, 0xFE, 1, 0x8A, 0x4F, 0x05, 0x73, 0x03])
    nid = L.request(L.Domain(b"", 3, 7), L.Target(neuron_id=bytes.fromhex("04a1b2c3d4e5")), 1, L.query_status())
    assert nid == bytes([0x01, 0x1C, 3, 0x87, 0x00]) + bytes.fromhex("04a1b2c3d4e5") + bytes([0x01, 0x51])
    assert L.nv_fetch(300) == bytes([0x73, 0xFF, 0x01, 0x2C])
    pkt = L.cnip_packet(req, 0x01020304, 9)
    h = L.parse_cnip(pkt)
    assert len(pkt) == 30 and pkt[:4] == bytes([0, 30, 1, 1]) and (h.session, h.seq, h.payload) == (0x01020304, 9, req)
    resp = bytes([0x00, 0x19, 1, 0x8A, 1, 0xFE, 0x4F, 0x25, 0x33, 0x03, 0x06, 0x72])
    f = L.parse_frame(resp)
    assert (f.src_subnet, f.src_node, f.dst_subnet, f.dst_node, f.domain, f.spdu_type, f.trans) == (1, 10, 1, 126, b"\x4f", 2, 5)
    assert L.parse_nv_fetch(f.apdu, 3) == bytes([0x06, 0x72])
    with pytest.raises(L.LonError, match="no network variable 9"):
        L.parse_nv_fetch(bytes([0x13]), 9)
    with pytest.raises(L.LonError):
        L.parse_nv_fetch(bytes([0x33, 0x04, 0x00]), 3)              # an answer for another variable
    with pytest.raises(L.LonError):
        L.parse_cnip(bytes(10))
    st = L.parse_query_status(bytes([0x31]) + struct.pack(">HHHHH", 1, 2, 3, 4, 5) + bytes([0x01, 0x0E, 16, 0, 0x18]))
    assert st["online"] and st["node_state"] == "configured, online" and st["transaction_timeouts"] == 2 and st["model_number"] == 0x18
    with pytest.raises(L.LonError):
        L.Domain(bytes(2), 1, 1).length_code                        # domains are 0, 1, 3 or 6 bytes
    g = ReadOnlyGuard("lon", ALLOW["lon"])
    for request in ("NV_UPDATE", "WRITE_MEMORY", "UPDATE_DOMAIN", "SET_NODE_MODE", "WINK", "UPDATE_NV_CNFG"):
        with pytest.raises(ConnectorError):
            g.check(request)


def test_snvt_decoding():
    assert S.decode("SNVT_temp_p", struct.pack(">h", 2150)) == 21.5 and S.decode("SNVT_temp_p", struct.pack(">h", -1025)) == -10.25
    with pytest.raises(ValueError, match="invalid"):
        S.decode("SNVT_temp_p", b"\x7f\xff")
    assert S.decode("SNVT_temp", struct.pack(">H", 2955)) == 21.5                     # (R - 2740) * 0.1
    assert S.decode("SNVT_switch", bytes([200, 1])) == 100.0 and S.decode("SNVT_switch", bytes([60, 0]), "on") is False
    with pytest.raises(ValueError):
        S.decode("SNVT_switch", bytes([0, 0xFF]))                                      # state -1: invalid
    assert S.decode("SNVT_lev_percent", struct.pack(">h", 7000)) == 35.0
    assert S.decode("SNVT_elec_kwh_l", struct.pack(">i", 9824005)) == 982400.5
    assert S.decode("SNVT_temp_f", struct.pack(">f", 21.25)) == 21.25 and S.decode("raw:s16", b"\xff\xfe") == -2
    assert S.decode("SNVT_time_stamp", struct.pack(">H", 2026) + bytes([11, 29, 14, 5, 9])) == "2026-11-29T14:05:09"
    with pytest.raises(ValueError, match="2 byte"):
        S.decode("SNVT_temp_p", b"\x01")
    assert [n for n, _ in S.candidates(bytes([0x08, 0x66]))][:3] == ["SNVT_temp_p", "SNVT_switch", "SNVT_lev_percent"]


# ===================================================================== end to end with the simulator
def test_values_addressing_browse_and_read_only():
    async def run():
        r = await LonRouter().start()
        try:
            async with Harness(LonConnector(), site=SITE) as h:
                res = (await h.admin("test_connection", {"config": cfg(r.port)}))["result"]["devices"]
                assert [d["ok"] for d in res] == [True, True, True] and res[2]["info"]["responded_from"] == "subnet 2 node 5"
                h.config(cfg(r.port))
                await h.wait_for(lambda: len([v for v in h.mq.latest().values() if v["q"] == 192]) == 10, 5, "all values")
                got = {k.split(".")[-1]: v["v"] for k, v in h.mq.latest().items()}
                assert 15 < got["supply-temp"] < 18 and got["fan"] in (60.0, 80.0) and got["fan-on"] is True and got["hvac-mode"] in (1, 3)
                assert 20 <= got["valve"] <= 50 and 40 < got["power"] < 55 and got["energy"] >= 982400 and 228 < got["voltage"] < 232
                assert got["lamp"] in (0.0, 100.0) and 330 < got["lux"] < 510                   # Neuron ID addressing
                items = (await h.admin("browse", {}))["result"]["items"]
                assert [i["path"] for i in items] == ["ahu", "meter", "light"] and items[0]["info"]["node_state"] == "configured, online"
                nvs = (await h.admin("browse", {"path": "meter"}))["result"]["items"]
                assert [i["address"]["index"] for i in nvs] == [0, 1, 2, 3, 4] and nvs[1]["info"]["bytes"] == 4
                assert nvs[0]["address"]["type"] == "raw:s16" and any(c.startswith("SNVT_power") for c in nvs[0]["info"]["candidates"])
                rn = (await h.admin("read_now", {"addresses": [{"address": {"device": "meter", "index": 3, "type": "SNVT_freq_hz"}, "data_type": "float"},
                                                                {"address": {"device": "meter", "index": 9, "type": "SNVT_lux"}, "data_type": "float"}]}))["result"]["values"]
                assert rn[0]["v"] == 50.0 and rn[1]["q"] == 4
                assert h.schema_errors() == []
            assert {code for _, code in r.received} == {0x73, 0x51}                             # NV fetch and query status only
        finally:
            r.stop()
    asyncio.run(run())


def test_missing_variable_wrong_type_offline_node_and_foreign_domain():
    async def run():
        r = await LonRouter().start()
        try:
            pts = [("ahu", "supply-temp", 0, "SNVT_temp_p", "float", None), ("ahu", "nope", 17, "SNVT_temp_p", "float", None),
                   ("meter", "energy-wrong", 1, "SNVT_temp_p", "float", None), ("light", "lux", 1, "SNVT_lux", "float", None)]
            async with Harness(LonConnector(), site=SITE) as h:
                h.config(cfg(r.port, points=pts))
                await h.wait_for(lambda: len(h.mq.latest()) == 4, 5, "values")
                last = h.mq.latest()
                assert last[f"{SITE}.lon.nope"]["q"] == 4 and last[f"{SITE}.lon.nope"]["f"] == ["NV_NOT_FOUND"]
                assert last[f"{SITE}.lon.energy-wrong"]["q"] == 4 and last[f"{SITE}.lon.energy-wrong"]["f"] == ["TYPE_SIZE"]
                r.offline.add("light-3-12")
                await h.wait_for(lambda: h.mq.latest()[f"{SITE}.lon.lux"]["q"] == 24, 6, "offline node: no communication")
                assert h.mq.latest()[f"{SITE}.lon.supply-temp"]["q"] == 192                      # the other nodes carry on
                r.offline.clear()
                await h.wait_for(lambda: h.mq.latest()[f"{SITE}.lon.lux"]["q"] == 192, 8, "node back")
                assert h.schema_errors() == []
            async with Harness(LonConnector(), site=SITE) as h:                                 # another domain: nobody answers
                res = (await h.admin("test_connection", {"config": cfg(r.port, domain="aabbcc")}))["result"]["devices"]
                assert not any(d["ok"] for d in res) and res[0]["error"]["code"] == "CONN_TIMEOUT"
        finally:
            r.stop()
    asyncio.run(run())


def test_validation():
    async def run():
        c = LonConnector()
        bad = cfg(1628, points=[("ahu", "x", 0, "SNVT_nope", "float", None), ("ahu", "y", 2, "SNVT_switch", "float", "colour"),
                                ("ghost", "z", 0, "SNVT_temp_p", "float", None), ("ahu", "t", 9, "SNVT_time_stamp", "float", None)],
                  devices=[{"id": "ahu", "subnet": 1, "node": 126}, {"id": "ahu2", "subnet": 1, "node": 126}])
        errs = " | ".join(await c.validate(bad))
        for text in ("SNVT_nope is not supported", "no field 'colour'", "unknown device 'ghost'", "is text", "edge node's own address",
                     "same subnet/node"):
            assert text in errs, (text, errs)
        assert await c.validate(cfg(1628)) == []
    asyncio.run(run())
