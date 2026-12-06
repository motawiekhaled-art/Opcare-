"""Teltonika connector tests: the AVL codec against the example packets of Teltonika's protocol documentation (Codec 8
and 8E, CRC-16/IBM), encode / decode round trips, and the connector end to end with tools/simulators/teltonika_sim.py
trackers: IMEI accept / refuse, records with their own time, IO scaling, events, buffered records after an outage,
allowed networks, browse, test_connection, read-only (only the IMEI reply and record counts are ever sent).

Run from the repository root:  python -m pytest connectors/teltonika/tests -q
"""
import asyncio
import pathlib
import socket
import struct
import sys
import time

ROOT = pathlib.Path(__file__).resolve().parents[3]
for p in ("connectors/sdk-python", "connectors/teltonika", "tools/simulators"):
    sys.path.insert(0, str(ROOT / p))

import pytest  # noqa: E402

from opcare_connector_sdk import ALLOW  # noqa: E402
from opcare_connector_sdk.testing import Harness  # noqa: E402
from teltonika_connector import TeltonikaConnector  # noqa: E402
from teltonika_connector import avl as T  # noqa: E402
from teltonika_sim import Tracker  # noqa: E402

SITE = "hq-cairo"
TRUCK, VAN, STRANGER = "356307042441013", "356307042441021", "356307042449999"
DOC8 = "000000000000003608010000016B40D8EA30010000000000000000000000000000000105021503010101425E0F01F10000601A014E0000000000000000010000C7CF"
DOC8E = ("000000000000004A8E010000016B412CEE000100000000000000000000000000000000010005000100010100010011001D00010010015E2C880002000B00000000"
         "3544C87A000E000000001DD7E06A00000100002994")


def free_port():
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    p = s.getsockname()[1]
    s.close()
    return p


def cfg(port, points, devices=None, **conn):
    devices = devices or [{"id": "truck-07", "name": "Truck 07", "imei": TRUCK}, {"id": "van-12", "imei": VAN, "silence_s": 3}]
    return {"spec": "1.0", "revision": 1, "site": SITE, "source_id": "src-test", "type": "teltonika", "name": "Fleet", "enabled": True,
            "connection": {"bind_address": "127.0.0.1", "bind_port": port, "devices": devices, "test_listen_s": 5, **conn},
            "acquisition": {"batch_max_ms": 100, "integrity_s": 0},
            "points": [{"tag_id": f"{SITE}.fleet.{n}", "address": a, "data_type": dt} for n, a, dt in points]}


POINTS = [("truck-lat", {"device": "truck-07", "field": "latitude"}, "float"), ("truck-speed", {"device": "truck-07", "field": "speed"}, "int"),
          ("truck-ignition", {"device": "truck-07", "io": 239}, "bool"), ("truck-volts", {"device": "truck-07", "io": 66}, "float"),
          ("truck-odometer", {"device": "truck-07", "io": 16}, "float"), ("truck-fuel", {"device": "truck-07", "io": 89}, "float"),
          ("truck-vin", {"device": "truck-07", "io": 256}, "string"), ("van-temp", {"device": "van-12", "io": 72}, "float"),
          ("van-rpm", {"device": "van-12", "io": 85}, "int")]


def test_codec_against_the_documented_examples():
    codec, recs = T.parse_packet(bytes.fromhex(DOC8))
    assert codec == 8 and len(recs) == 1
    r = recs[0]
    assert r.time_ms == 1560161086000 and r.priority == 1 and r.latitude is None and r.event_io == 1
    assert r.io == {21: 3, 1: 1, 66: 0x5E0F, 241: 0x601A, 78: 0} and T.io_value(66, r.io[66], r.sizes[66]) == 24.079
    codec, recs = T.parse_packet(bytes.fromhex(DOC8E))
    assert codec == 0x8E and recs[0].time_ms == 1560166592000 and recs[0].io[16] == 0x15E2C88 and recs[0].sizes[11] == 8
    bad = bytearray(bytes.fromhex(DOC8))
    bad[20] ^= 1
    with pytest.raises(T.AvlError, match="CRC"):
        T.parse_packet(bytes(bad))
    rec = T.Record(1765000000123, 1, 31.2357123, 30.0444456, 74, 270, 11, 63, 247, {247: (1, 1), 72: ((-55) & 0xFFFF, 2), 16: (123456789, 4), 256: b"VIN"})
    _, (back,) = T.parse_packet(T.encode_packet([rec], T.CODEC8E))
    assert (back.latitude, back.longitude, back.angle, back.speed, back.event_io) == (30.0444456, 31.2357123, 270, 63, 247)
    assert T.io_value(72, back.io[72], back.sizes[72]) == -5.5 and T.io_value(16, back.io[16], 4) == 123456.789 and back.io[256] == b"VIN"
    assert T.parse_imei(T.encode_imei(TRUCK) + b"\x00") == (TRUCK, 17) and T.parse_imei(b"\x00") == (None, 0)
    assert T.packet_length(b"\x00\x00\x00\x00\x00\x00\x00\x36") == 66


def test_trackers_records_events_and_read_only():
    async def run():
        port = free_port()
        async with Harness(TeltonikaConnector(), site=SITE) as h:
            h.config(cfg(port, POINTS))
            await asyncio.sleep(0.3)
            truck = Tracker(TRUCK, T.CODEC8E, "ring-road", period_s=0.2).start("127.0.0.1", port)
            van = Tracker(VAN, T.CODEC8, "depot", period_s=0.2).start("127.0.0.1", port)
            stranger = Tracker(STRANGER, T.CODEC8, period_s=0.2).start("127.0.0.1", port)
            try:
                await h.wait_for(lambda: len(h.mq.latest()) == len(POINTS), 10, "values")
                v = {k.split(".")[-1]: x for k, x in h.mq.latest().items()}
                assert 29.98 < v["truck-lat"]["v"] < 30.11 and 50 < v["truck-speed"]["v"] < 75 and v["truck-ignition"]["v"] is True
                assert 27.5 < v["truck-volts"]["v"] < 28.1 and v["truck-odometer"]["v"] > 123456 and v["truck-vin"]["v"] == "4F50434152452D56494E2D30303031"
                assert v["van-temp"]["v"] == -3.5 and v["van-rpm"]["v"] == 0
                # values carry the record's own time, and every record is published (records, spec 7.2 rule 6)
                await h.wait_for(lambda: len([m for m in h.mq.values() if m["t"].endswith("truck-lat")]) >= 4, 5, "more records")
                lats = [m for m in h.mq.values() if m["t"].endswith("truck-lat")]
                assert len(lats) >= 4 and all(abs(time.time() - _epoch(m["ts"])) < 15 for m in lats)
                truck.events.append(247)
                await h.wait_for(lambda: any(e["type"] == "teltonika.crash" for e in h.mq.msgs("event")), 5, "crash event")
                crash = next(e for e in h.mq.msgs("event") if e["type"] == "teltonika.crash")
                assert crash["severity"] == "high" and crash["device"] == "truck-07" and "latitude" in crash["attrs"]
                assert stranger.refused and stranger.replies == [b"\x00"]
                top = (await h.admin("browse", {"path": ""}))["result"]["items"]
                assert any(i.get("device_entry", {}).get("imei") == STRANGER for i in top)
                fields = {i["path"]: i for i in (await h.admin("browse", {"path": "truck-07"}))["result"]["items"]}
                assert fields["truck-07/io66"]["name"] == "External voltage (IO 66)" and fields["truck-07/io66"]["info"]["unit"] == "V"
                res = {d["id"]: d for d in (await h.admin("test_connection", {"config": cfg(port, POINTS)}))["result"]["devices"]}
                assert res["truck-07"]["ok"] and res["truck-07"]["info"]["satellites"] == 11
                got = (await h.admin("read_now", {"addresses": [{"address": {"device": "van-12", "io": 72}}]}))["result"]["values"]
                assert got[0]["v"] == -3.5
                # an outage: the van stops; it becomes unreachable, then its buffered records arrive with their own times
                van.stop()
                await h.wait_for(lambda: h.mq.latest()[f"{SITE}.fleet.van-temp"]["q"] == 24, 8, "van unreachable")
                van2 = Tracker(VAN, T.CODEC8, "depot", period_s=0.2, per_packet=6)
                van2.memory = [van2.record(time.time() - 120 + k) for k in range(5)]
                van2.start("127.0.0.1", port)
                await h.wait_for(lambda: h.mq.latest()[f"{SITE}.fleet.van-temp"]["q"] == 192, 8, "van back")
                old = [m for m in h.mq.values() if m["t"].endswith("van-temp") and time.time() - _epoch(m["ts"]) > 100]
                assert len(old) >= 5
                van2.stop()
                assert h.schema_errors() == []
            finally:
                for t in (truck, van, stranger):
                    t.stop()
            # the connector never sent anything but the IMEI reply and 4-byte record counts
            for t in (truck, van):
                assert t.replies[0] == b"\x01" and all(len(x) == 4 for x in t.replies[1:]) and t.acked == t.sent_records
    asyncio.run(run())


def _epoch(ts: str) -> float:
    import datetime as dt
    return dt.datetime.strptime(ts, "%Y-%m-%dT%H:%M:%S.%fZ").replace(tzinfo=dt.timezone.utc).timestamp()


def test_test_before_saving_allowed_networks_validation_guard():
    async def run():
        port = free_port()
        async with Harness(TeltonikaConnector(), site=SITE) as h:
            truck = Tracker(TRUCK, T.CODEC8, period_s=0.2)
            async def later():
                await asyncio.sleep(0.5)
                truck.start("127.0.0.1", port)
            asyncio.create_task(later())
            res = {d["id"]: d for d in (await h.admin("test_connection", {"config": cfg(port, POINTS)}, timeout_ms=15000))["result"]["devices"]}
            truck.stop()
            assert res["truck-07"]["ok"] and not res["van-12"]["ok"] and "has not connected yet" in res["van-12"]["error"]["message"]
            # a tracker outside the allowed networks is closed before its IMEI is read
            port2 = free_port()
            h.config(cfg(port2, POINTS[:1], allowed_networks=["10.64.0.0/10"]))
            await asyncio.sleep(0.3)
            r, w = await asyncio.open_connection("127.0.0.1", port2)
            w.write(T.encode_imei(TRUCK))
            try:
                assert await asyncio.wait_for(r.read(10), 3) == b""
            except ConnectionResetError:
                pass
            w.close()
        errs = await TeltonikaConnector().validate(cfg(1, [("a", {"device": "truck-07"}, "float"), ("b", {"device": "nope", "io": 1}, "int")],
                                                         devices=[{"id": "truck-07", "imei": TRUCK}, {"id": "dup", "imei": TRUCK}], allowed_networks=["10.1.1"]))
        assert any("either field" in e for e in errs) and any("unknown device" in e for e in errs) and any("also truck-07" in e for e in errs)
        assert any("not an address" in e for e in errs)
        assert ALLOW["teltonika"] == frozenset({"IMEI_REPLY", "RECORDS_ACK"})
    asyncio.run(run())
