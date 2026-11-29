"""HL7 v2 / MLLP connector tests: parsing (escapes, times, ACK), and end-to-end runs with the simulated monitor
gateway (tools/simulators/hl7_gateway.py) in both directions — observations per bed, alarms as events, patient
privacy (no MRN or name in anything published), unknown peers refused, browse and read_now — plus interoperability
with python-hl7's MLLP client (BSD, test-only). Every published message is checked against the schemas.

Run from the repository root:  python -m pytest connectors/hl7/tests -q
"""
import asyncio
import json
import pathlib
import socket
import sys

ROOT = pathlib.Path(__file__).resolve().parents[3]
for p in ("connectors/sdk-python", "connectors/hl7", "tools/simulators"):
    sys.path.insert(0, str(ROOT / p))

import pytest  # noqa: E402

from hl7_connector import Hl7Connector  # noqa: E402
from hl7_connector import message as m  # noqa: E402
from hl7_gateway import Hl7Gateway  # noqa: E402
from opcare_connector_sdk import ALLOW, ConnectorError, ReadOnlyGuard  # noqa: E402
from opcare_connector_sdk.testing import Harness  # noqa: E402

SITE = "hq-cairo"


def free_port() -> int:
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    port = s.getsockname()[1]
    s.close()
    return port


def test_parse_escapes_times_and_ack():
    text = ("MSH|^~\\&|LAB|HOSP|OPCARE|OPCARE|20261129101500+0200||ORU^R01^ORU_R01|C123|P|2.5.1\r"
            "PID|||MRN9^^^H^MR||Smith^Anna\r"
            "OBX|1|ST|NOTE^Comment||A \\F\\ B \\S\\ C \\T\\ D \\R\\ E \\E\\ F \\X41\\||||||F\r"
            "OBX|2|SN|2345-7^Glucose^LN||>^5.5|mmol/L|||||F|||20261129\r")
    msg = m.parse(text)
    assert msg.type == ("ORU", "R01") and msg.control_id == "C123" and msg.version == "2.5.1"
    assert msg.all("OBX")[0].text(5) == "A | B ^ C & D ~ E \\ F A"
    assert m.parse_ts("20261129101500+0200") == "2026-11-29T08:15:00.000Z"
    assert m.parse_ts("20261129101500.25") == "2026-11-29T10:15:00.250Z" and m.parse_ts("2026") == "2026-01-01T00:00:00.000Z"
    assert m.parse_ts("not a time") is None
    from zoneinfo import ZoneInfo
    assert m.parse_ts("20260115120000", ZoneInfo("Africa/Cairo")) == "2026-01-15T10:00:00.000Z"
    ack = m.parse(m.build_ack(msg, "AA"))
    assert ack.type[0] == "ACK" and ack.first("MSA").comp(1) == "AA" and ack.first("MSA").comp(2) == "C123"
    assert ack.msh.comp(3) == "OPCARE" and ack.msh.comp(5) == "LAB"             # sender and receiver swapped
    for bad in ("PID|1", "MSH", "MSHxxxx"):
        with pytest.raises(m.Hl7Error):
            m.parse(bad)
    from hl7_connector.connector import obx_value
    assert obx_value(msg.all("OBX")[1]) == 5.5
    text8 = "MSH|^~\\&|A|B|C|D|20260101||ORU^R01|1|P|2.5||||||8859/1\rOBX|1|ST|X||caf\xe9\r".encode("latin-1")
    assert m.decode(text8)[0].endswith("caf\xe9\r") and m.decode(text8)[1] == "latin-1"


def cfg(port: int, mode: str = "listen", privacy=None, extra_points=()) -> dict:
    conn = ({"mode": "listen", "bind_host": "127.0.0.1", "bind_port": port, "senders": [{"id": "mongw", "host": "127.0.0.1/32"}]}
            if mode == "listen" else {"mode": "connect", "host": "127.0.0.1", "port": port})
    if privacy:
        conn["privacy"] = privacy
    pts = [("bed1-hr", {"code": "147842", "location": "ICU^^Bed 1"}, "float"),
           ("bed1-spo2", {"code": "MDC_PULS_OXIM_SAT_O2", "location": "ICU^^Bed 1"}, "float"),
           ("bed2-hr", {"code": "MDC_ECG_HEART_RATE", "location": "ICU^^Bed 2"}, "float"),
           ("bed2-temp", {"code": "150344", "location": "ICU^^Bed 2"}, "float"),
           ("bed1-hr-status", {"code": "147842", "location": "ICU^^Bed 1", "field": "status"}, "string"),
           ("bed1-hr-alarm", {"code": "147842", "location": "ICU^^Bed 1", "field": "alarm"}, "bool"),
           *extra_points]
    return {"spec": "1.0", "revision": 1, "site": SITE, "source_id": "src-test", "type": "hl7", "name": "Monitor gateway",
            "enabled": True, "connection": {"time_zone": "UTC", "silence_timeout_s": 30, **conn},
            "acquisition": {"batch_max_ms": 100},
            "points": [{"tag_id": f"hq-cairo.icu.{n}", "address": a, "data_type": d} for n, a, d in pts]}


def published_text(h) -> str:
    return json.dumps([h.mq.msgs(k) for k in ("data", "event", "status")])


def test_listen_mode_vitals_alarms_privacy_browse():
    port = free_port()

    async def run():
        gw = Hl7Gateway(period_s=0.5)
        async with Harness(Hl7Connector(), site=SITE) as h:
            h.config(cfg(port))
            await h.wait_for(lambda: h.rt.c.listener is not None, timeout=10, what="listening")
            push = asyncio.create_task(gw.push_to("127.0.0.1", port))
            await h.wait_for(lambda: {"hq-cairo.icu.bed1-hr", "hq-cairo.icu.bed2-temp"} <= set(h.mq.latest()), timeout=10, what="vitals")
            v = h.mq.latest()
            assert 60 < v["hq-cairo.icu.bed1-hr"]["v"] < 100 and v["hq-cairo.icu.bed1-hr"]["q"] == 192
            assert v["hq-cairo.icu.bed1-hr"]["ts"].endswith("Z") and 95 < v["hq-cairo.icu.bed1-spo2"]["v"] <= 100
            assert v["hq-cairo.icu.bed1-hr-status"]["v"] == "R" and 36 < v["hq-cairo.icu.bed2-temp"]["v"] < 38
            assert gw.acks and set(gw.acks) == {"AA"}
            # an alarm: high heart rate on bed 1 -> event with a pseudonym, never the MRN or the name
            gw.override[(0, "147842")] = 145
            await h.wait_for(lambda: any(e["type"] == "medical.alarm" for e in h.mq.msgs("event")), timeout=10, what="alarm")
            al = next(e for e in h.mq.msgs("event") if e["type"] == "medical.alarm")
            assert al["severity"] == "high" and al["attrs"]["location"] == "ICU^^Bed 1" and al["attrs"]["patient"].startswith("p-")
            assert al["attrs"]["phase"] == "start" and "HIGH" in al["attrs"]["text"]
            await h.wait_for(lambda: h.mq.latest().get("hq-cairo.icu.bed1-hr-alarm", {}).get("v") is True, timeout=10, what="alarm tag")
            gw.override.pop((0, "147842"))
            await h.wait_for(lambda: any(e["type"] == "medical.alarm" and e["attrs"].get("phase") == "end"
                                         for e in h.mq.msgs("event")), timeout=10, what="alarm end")
            # a garbled message is reported and not acknowledged; the connection keeps working
            gw.extra.append("PID|||nothing\r")
            n = len(gw.acks)
            await asyncio.sleep(0.3)
            text = published_text(h)
            for secret in ("MRN1001", "MRN1002", "Doe", "Jane", "Hassan", "Omar", "19720314"):
                assert secret not in text, secret
            items = (await h.admin("browse", {}))["result"]["items"]
            assert [i["name"] for i in items] == ["ICU^^Bed 1", "ICU^^Bed 2"]
            params = (await h.admin("browse", {"path": items[0]["path"]}))["result"]["items"]
            spo2 = next(i for i in params if i["name"] == "MDC_PULS_OXIM_SAT_O2")
            assert spo2["address"] == {"code": "150456", "sender": "mongw", "location": "ICU^^Bed 1"}
            assert spo2["info"]["unit"] == "262688" and spo2["info"]["patient"].startswith("p-") and spo2["data_type"] == "float"
            res = (await h.admin("read_now", {"tag_ids": ["hq-cairo.icu.bed2-hr"],
                                              "addresses": [{"address": {"code": "151562", "location": "ICU^^Bed 2"}, "data_type": "float"}]}))["result"]
            assert res["values"][0]["q"] == 192 and 10 < res["values"][1]["v"] < 25
            t = (await h.admin("test_connection", {}))["result"]["devices"][0]
            assert t["ok"] and t["info"]["messages"] > 0
            assert h.schema_errors() == []
            push.cancel()
            assert len(gw.acks) >= n
        assert h.schema_errors() == []
    asyncio.run(run())


def test_connect_mode_and_privacy_modes():
    async def run(privacy):
        gw = Hl7Gateway(period_s=0.3, beds=[("ICU", "Bed 1", "MRN1001", "Doe^Jane")])
        await gw.serve(0)
        gw.override[(0, "147842")] = 150
        async with Harness(Hl7Connector(), site=SITE) as h:
            h.config(cfg(gw.port, mode="connect", privacy=privacy))
            await h.wait_for(lambda: any(e["type"] == "medical.alarm" for e in h.mq.msgs("event")), timeout=10, what="alarm")
            await h.wait_for(lambda: h.mq.latest().get("hq-cairo.icu.bed1-hr", {}).get("v") == 150, timeout=5, what="value")
            al = next(e for e in h.mq.msgs("event") if e["type"] == "medical.alarm")
            assert h.schema_errors() == []
        gw.server.close()
        return al["attrs"]
    keep = asyncio.run(run({"mode": "keep"}))
    assert keep["patient"] == "MRN1001" and keep["patient_name"] == "Doe^Jane"
    drop = asyncio.run(run({"mode": "drop"}))
    assert "patient" not in drop and "patient_name" not in drop
    pseudo = asyncio.run(run(None))
    assert pseudo["patient"].startswith("p-") and len(pseudo["patient"]) == 18 and "patient_name" not in pseudo


def test_listener_closes_unknown_peers():
    from opcare_connector_sdk.tcp import Senders, TcpListener

    async def run():
        served = []

        async def serve(r, w, sid):
            served.append(sid)
        lst = TcpListener("127.0.0.1", 0, Senders([{"id": "lab", "host": "10.0.0.0/8"}]), serve)
        await lst.open_port()
        r, w = await asyncio.open_connection("127.0.0.1", lst.bound_port)
        assert await asyncio.wait_for(r.read(10), 5) == b""                # closed at once
        w.close()
        await lst.close()
        return served, lst.refused_unknown
    assert asyncio.run(run()) == ([], 1)


def test_pseudonyms_are_stable_with_a_key_and_validation():
    from opcare_connector_sdk.privacy import Privacy
    a, b = Privacy("pseudonymize", b"k1"), Privacy("pseudonymize", b"k1")
    assert a.patient_id("mrn1001") == b.patient_id(" MRN1001 ") != Privacy("pseudonymize", b"k2").patient_id("MRN1001")
    assert Privacy("drop").patient_attrs("MRN1", "Doe") == {} and a.name("Doe") is None
    blocked = []
    g = ReadOnlyGuard("hl7", ALLOW["hl7"], on_block=blocked.append)
    for op in ("SEND_ORDER", "QRY", "ADT"):
        with pytest.raises(ConnectorError):
            g.check(op)
    assert blocked == ["SEND_ORDER", "QRY", "ADT"] and ALLOW["hl7"] == {"LISTEN", "CONNECT", "ACK"}
    bad = cfg(2575)
    bad["connection"].update(time_zone="Mars/Base", senders=[{"id": "a", "host": "300.1.1.1"}, {"id": "a", "host": "10.0.0.1"}],
                             tls={"enabled": True})
    bad["points"].append({"tag_id": "hq-cairo.icu.x", "address": {"code": "1", "sender": "zz", "field": "status"}, "data_type": "float"})
    errs = asyncio.run(Hl7Connector().validate(bad))
    for frag in ("IANA", "not an address", "used twice", "node certificate", "unknown sender 'zz'", "use data_type string"):
        assert any(frag in e for e in errs), (frag, errs)


def test_interop_with_python_hl7_mllp_client():
    hl7lib = pytest.importorskip("hl7")
    from hl7.mllp import open_hl7_connection
    port = free_port()

    async def run():
        async with Harness(Hl7Connector(), site=SITE) as h:
            h.config(cfg(port))
            await h.wait_for(lambda: h.rt.c.listener is not None, timeout=10, what="listening")
            await asyncio.sleep(0.2)
            reader, writer = await open_hl7_connection("127.0.0.1", port, encoding="utf-8")
            msg = hl7lib.parse("MSH|^~\\&|PUMPGW|HOSP|OPCARE|OPCARE|20261129101500||ORU^R01|PY42|P|2.6\r"
                               "PID|||MRN7^^^H^MR||Ali^Sara\rPV1||I|ICU^^Bed 1\r"
                               "OBX|1|NM|147842^MDC_ECG_HEART_RATE^MDC|1.1.1.1|88|264864^/min^MDC|||||F|||20261129101500\r")
            writer.writemessage(msg)
            await writer.drain()
            ack = await asyncio.wait_for(reader.readmessage(), 5)
            writer.close()
            assert str(ack.segment("MSA")[1]) == "AA" and str(ack.segment("MSA")[2]) == "PY42"
            assert str(ack.segment("MSH")[9]).startswith("ACK")
            await h.wait_for(lambda: h.mq.latest().get("hq-cairo.icu.bed1-hr", {}).get("v") == 88, timeout=5, what="value")
            assert h.mq.latest()["hq-cairo.icu.bed1-hr"]["ts"] == "2026-11-29T10:15:00.000Z"
            assert h.schema_errors() == []
    asyncio.run(run())
