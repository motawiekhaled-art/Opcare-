"""AIS connector tests: sentence parsing (checksums, multi-sentence messages, fill bits), the six-bit decoder for types
1-5, 18, 19, 21, 24 (checked against pyais, MIT, test-only, both ways when installed), and the connector end to end
against tools/simulators/marine_sim.py's AIS feed over TCP and UDP: vessels as devices, the receiver device, vessels
heard in browse, unreachable vessels, read-only.

Run from the repository root:  python -m pytest connectors/ais/tests -q
"""
import asyncio
import datetime as dt
import pathlib
import socket
import sys

ROOT = pathlib.Path(__file__).resolve().parents[3]
for p in ("connectors/sdk-python", "connectors/ais", "tools/simulators"):
    sys.path.insert(0, str(ROOT / p))

import pytest  # noqa: E402

from opcare_connector_sdk import ALLOW  # noqa: E402
from opcare_connector_sdk.testing import Harness  # noqa: E402
from ais_connector import AisConnector  # noqa: E402
from ais_connector import ais as A  # noqa: E402
from marine_sim import AisFeed  # noqa: E402

SITE = "hq-cairo"
DEVICES = [{"id": "receiver", "kind": "receiver"}, {"id": "pioneer", "name": "MT Opcare Pioneer", "mmsi": 622123456},
           {"id": "breeze", "mmsi": 622999001}, {"id": "atlas", "mmsi": 538007788}, {"id": "gone", "mmsi": 211000001, "silence_s": 5}]
POINTS = [("vessels", {"device": "receiver", "field": "vessels"}, "int"), ("pioneer-lat", {"device": "pioneer", "field": "latitude"}, "float"),
          ("pioneer-lon", {"device": "pioneer", "field": "longitude"}, "float"), ("pioneer-sog", {"device": "pioneer", "field": "sog"}, "float"),
          ("pioneer-dest", {"device": "pioneer", "field": "destination"}, "string"), ("pioneer-draught", {"device": "pioneer", "field": "draught"}, "float"),
          ("pioneer-type", {"device": "pioneer", "field": "ship_type"}, "string"), ("breeze-name", {"device": "breeze", "field": "name"}, "string"),
          ("breeze-sog", {"device": "breeze", "field": "sog"}, "float"), ("atlas-status", {"device": "atlas", "field": "nav_status"}, "string"),
          ("gone-lat", {"device": "gone", "field": "latitude"}, "float")]


def cfg(conn, points=POINTS, devices=DEVICES):
    return {"spec": "1.0", "revision": 1, "site": SITE, "source_id": "src-test", "type": "ais", "name": "Port Said AIS", "enabled": True,
            "connection": {"devices": devices, "test_listen_s": 3, **conn}, "acquisition": {"batch_max_ms": 100, "integrity_s": 0},
            "points": [{"tag_id": f"{SITE}.ais.{n}", "address": a, "data_type": dt} for n, a, dt in points]}


def test_sentences_and_decoding():
    asm = A.SentenceAssembler()
    # a published example sentence (class A position report)
    r = asm.feed("!AIVDM,1,1,,B,15M67FC000G?ufbE`FepT@3n00Sa,0*5C")
    assert r.msg_type == 1 and r.mmsi == 366053209 and r.fields["sog"] == 0 and abs(r.fields["latitude"] - 37.80) < 0.01
    assert asm.feed("!AIVDM,1,1,,B,15M67FC000G?ufbE`FepT@3n00Sa,0*5D") is None and asm.stats["bad_checksum"] == 1
    bits = A.encode_static(622123456, 9876543, "SUFG2", "OPCARE PIONEER", 80, 150, 30, 15, 15, (12, 7, 14, 30), 9.8, "PORT SAID EAST")
    s1, s2 = A.sentences(bits, seq=3)
    assert asm.feed(s2) is None and asm.stats["broken"] == 1                        # second part first: dropped
    assert asm.feed(s1) is None
    r = asm.feed(s2)
    assert r.fields == {"class": "A", "imo": 9876543, "callsign": "SUFG2", "name": "OPCARE PIONEER", "ship_type": "tanker", "length": 180,
                        "beam": 30, "eta": "12-07 14:30", "draught": 9.8, "destination": "PORT SAID EAST"}
    r = asm.feed(A.sentences(A.encode_position(622123456, 0, 181, 102.3, 360, 511, 5, 3), talker="AIVDO")[0])
    assert r.own and r.fields == {"class": "A", "nav_status": "moored", "rot": 0.0, "latitude": 0.0}      # SOG 102.3 (1023), 181°, COG 360, heading 511: not available
    r = asm.feed(A.sentences(A.encode_aton(992626012, 25, "PSE BUOY 12", 31.271, 32.32, off=True))[0])
    assert r.fields["aid_type"] == "starboard hand mark" and r.fields["off_position"] is True and r.fields["name"] == "PSE BUOY 12"
    r = asm.feed(A.sentences(A.encode_base_station(2622001, 31.2589, 32.3049, dt.datetime(2026, 12, 6, 10, 11, 12)))[0])
    assert r.fields["utc"] == "2026-12-06T10:11:12Z"
    assert asm.feed("$GPGGA,123519,4807.038,N,01131.000,E,1,08,0.9,545.4,M,46.9,M,,*47") is None
    pyais = pytest.importorskip("pyais")
    for b in (A.encode_position(636091234, -33.9, 18.4, 13.2, 91.5, 92, 0, 1), A.encode_class_b(622999001, 31.25, 32.31, 6.1, 90.0, 88), bits,
              A.encode_static_b(622999001, 1, ship_type=37, callsign="SU1234", dims=(8, 4, 2, 2))):
        lines = A.sentences(b, seq=1)
        theirs = pyais.decode(*[s.encode() for s in lines]).asdict()
        a2 = A.SentenceAssembler()
        ours = [a2.feed(s) for s in lines][-1]
        for ok, tk in (("latitude", "lat"), ("longitude", "lon"), ("sog", "speed"), ("cog", "course"), ("heading", "heading"),
                       ("name", "shipname"), ("callsign", "callsign"), ("destination", "destination"), ("draught", "draught")):
            if ok in ours.fields:
                assert ours.fields[ok] == pytest.approx(theirs[tk], abs=1e-4) if isinstance(theirs[tk], float) else ours.fields[ok] == theirs[tk], (ok, theirs[tk])
    # and the other way: pyais encodes, we decode
    enc = pyais.encode_dict({"type": 1, "mmsi": 211234567, "lat": 54.1234, "lon": 10.5678, "speed": 7.4, "course": 211.0, "heading": 210, "status": 1})
    r = A.SentenceAssembler().feed(enc[0])
    assert r.mmsi == 211234567 and r.fields["nav_status"] == "at anchor" and r.fields["latitude"] == pytest.approx(54.1234, abs=1e-5) and r.fields["sog"] == 7.4


def test_vessels_receiver_and_browse_over_tcp():
    async def run():
        feed = await AisFeed(interval_s=0.3).start()
        try:
            conn = {"mode": "client", "host": "127.0.0.1", "port": feed.port}
            async with Harness(AisConnector(), site=SITE) as h:
                res = {d["id"]: d for d in (await h.admin("test_connection", {"config": cfg(conn)}, timeout_ms=10000))["result"]["devices"]}
                assert res["receiver"]["ok"] and res["receiver"]["info"]["vessels"] == 7 and res["pioneer"]["info"]["name"] == "OPCARE PIONEER"
                assert not res["gone"]["ok"] and "not heard" in res["gone"]["error"]["message"]
                top = (await h.admin("browse", {"config": cfg(conn), "path": "", "listen_s": 3}))["result"]["items"]
                heard = {i["path"]: i for i in top if i["path"].startswith("heard:")}
                assert heard["heard:636091234"]["device_entry"] == {"id": "mmsi-636091234", "name": "NILE STAR", "kind": "vessel", "mmsi": 636091234}
                assert heard["heard:992626012"]["info"]["class"] == "aid to navigation"
                h.config(cfg(conn))
                await h.wait_for(lambda: len(h.mq.latest()) == len(POINTS) - 1 and h.mq.latest()[f"{SITE}.ais.vessels"]["v"] >= 7, 10, "values")
                v = {k.split(".")[-1]: x for k, x in h.mq.latest().items()}
                assert 31.2 < v["pioneer-lat"]["v"] < 31.4 and v["pioneer-sog"]["v"] == 11.5 and v["pioneer-dest"]["v"] == "PORT SAID EAST"
                assert v["pioneer-draught"]["v"] == 9.8 and v["pioneer-type"]["v"] == "tanker" and v["breeze-name"]["v"] == "SEA BREEZE"
                assert v["atlas-status"]["v"] == "moored"
                await h.wait_for(lambda: h.mq.latest().get(f"{SITE}.ais.gone-lat", {}).get("q") == 24, 8, "vessel out of range")
                pio = {i["address"]["field"]: i for i in (await h.admin("browse", {"config": cfg(conn), "path": "pioneer", "listen_s": 3}))["result"]["items"]}
                assert pio["callsign"]["info"]["sample"] == "SUFG2" and pio["latitude"]["info"]["unit"] == "°"
                assert h.schema_errors() == []
            assert feed.received == b""                                       # nothing was ever sent to the receiver
        finally:
            feed.stop()
    asyncio.run(run())


def test_udp_allowed_senders_validation_and_guard():
    async def run():
        u = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        u.bind(("127.0.0.1", 0))
        local = u.getsockname()[1]
        u.close()
        feed = await AisFeed(interval_s=0.3).start(udp_to=("127.0.0.1", local))
        try:
            conn = {"mode": "udp", "bind_address": "127.0.0.1", "bind_port": local, "allowed_senders": ["10.9.9.9"]}
            async with Harness(AisConnector(), site=SITE) as h:
                r = await h.admin("test_connection", {"config": cfg(conn)}, timeout_ms=10000)
                assert "result" in r, r
                res = {d["id"]: d for d in r["result"]["devices"]}
                assert not res["receiver"]["ok"] and "refused from 127.0.0.1" in res["receiver"]["error"]["message"]
                conn["allowed_senders"] = ["127.0.0.1"]
                h.config(cfg(conn, POINTS[:3]))
                await h.wait_for(lambda: len(h.mq.latest()) == 3, 10, "values over UDP")
        finally:
            feed.stop()
        errs = await AisConnector().validate(cfg({"mode": "udp", "bind_port": 10110}, [("x", {"device": "pioneer", "field": "name"}, "float"),
                                                                                       ("y", {"device": "receiver", "field": "latitude"}, "float")],
                                                 devices=DEVICES + [{"id": "dup", "mmsi": 622123456}]))
        assert any("allowed_senders" in e for e in errs) and any("is text" in e for e in errs) and any("not a receiver field" in e for e in errs)
        assert any("also pioneer" in e for e in errs)
        assert ALLOW["ais"] == frozenset({"CONNECT", "RECEIVE"})
    asyncio.run(run())
