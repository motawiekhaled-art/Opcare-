"""Surveillance connector tests: Mode S / ADS-B decoding against the published worked examples, CPR, Beast framing,
then tools/simulators/aircraft_sim.py over real TCP (Beast, AVR, SBS) and UDP (ASTERIX CAT021/048/062): aircraft
followed by address, callsign and track number, receiver statistics, an emergency event, a watch list, and proof
that nothing is ever sent to the receiver — every published message checked against the schemas.

In CI (job transport-interop) pyModeS (GPL, test-only) decodes the simulator's messages (OPCARE_PYMODES=1) and the
CroatiaControl ASTERIX decoder (GPL, test-only) checks our ASTERIX reading on its own recorded samples and on the
simulator's blocks (OPCARE_ASTERIX_DECODER=1).

Run from the repository root:  python -m pytest connectors/surveillance/tests -q
"""
import asyncio
import os
import pathlib
import socket
import sys
import time

ROOT = pathlib.Path(__file__).resolve().parents[3]
for p in ("connectors/sdk-python", "connectors/surveillance", "tools/simulators"):
    sys.path.insert(0, str(ROOT / p))

import pytest  # noqa: E402

from opcare_connector_sdk.testing import Harness  # noqa: E402
from surveillance_connector import SurveillanceConnector  # noqa: E402
from surveillance_connector import asterix as AX  # noqa: E402
from surveillance_connector import feeds as FD  # noqa: E402
from surveillance_connector import modes as MS  # noqa: E402
import aircraft_sim as S  # noqa: E402

SITE = "site-a"
d = bytes.fromhex


def free_udp() -> int:
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    s.bind(("127.0.0.1", 0))
    port = s.getsockname()[1]
    s.close()
    return port


def config(conn: dict, points: list, scan: int = 300) -> dict:
    return {"spec": "1.0", "revision": 1, "site": SITE, "source_id": "src-test", "type": "surveillance", "name": "ADS-B", "enabled": True,
            "connection": {"receiver": {"lat": S.AIRPORT[0], "lon": S.AIRPORT[1]}, "max_age_s": 10, "test_listen_s": 2, **conn},
            "acquisition": {"default_scan_ms": scan, "batch_max_ms": 100, "integrity_s": 0},
            "points": [{"tag_id": f"{SITE}.{t}", "address": a, "data_type": dt} for t, a, dt in points]}


def test_worked_examples():
    """The examples of 'The 1090 Megahertz Riddle' (Sun, 2021), decoded by hand there."""
    assert MS.decode(d("8D4840D6202CC371C32CE0576098"))["callsign"] == "KLM1023"
    e, o = MS.decode(d("8D40621D58C382D690C8AC2863A7")), MS.decode(d("8D40621D58C386435CC412692AD6"))
    assert e["altitude"] == 38000 and not e["odd"] and o["odd"]
    assert MS.cpr_global(e["cpr"], o["cpr"], odd_newest=False) == pytest.approx((52.2572, 3.91937), abs=1e-4)
    assert MS.cpr_local(e["cpr"], False, (52.258, 3.918)) == pytest.approx((52.2572, 3.91937), abs=1e-4)
    v = MS.decode(d("8D485020994409940838175B284F"))
    assert (round(v["ground_speed"]), v["track"], v["vertical_rate"]) == (159, 182.88, -832)
    a = MS.decode(d("8DA05F219B06B6AF189400CBC33F"))
    assert (a["heading"], a["airspeed"], a["airspeed_type"], a["vertical_rate"]) == (243.98, 375, "TAS", -2304)
    assert MS.decode(d("8D4840D6202CC371C32CE0576099")) is None             # one bit wrong: CRC fails
    assert MS.squawk(S.squawk_bits("7700")) == "7700" and MS.squawk(S.squawk_bits("1234")) == "1234"
    # our encoder against our decoder, everywhere on earth (CPR zones, hemispheres, the date line)
    for lat, lon in ((30.1219, 31.4056), (-33.94, 151.17), (64.13, -21.94), (1.36, 103.99), (-54.8, -68.3), (51.47, -0.45), (35.55, 139.78)):
        ev, od = S.airborne_position("ABCDEF", lat, lon, 12000, False), S.airborne_position("ABCDEF", lat, lon, 12000, True)
        got = MS.cpr_global(MS.decode(ev)["cpr"], MS.decode(od)["cpr"], True)
        assert got == pytest.approx((lat, lon), abs=2e-4), (lat, lon, got)
        assert MS.decode(ev)["altitude"] == 12000
    # Beast framing: escaping, a frame split across reads, junk
    msg = d("8D4840D6202CC371C32CE0576098")
    f = S.beast_frame(msg, 1234.5) + S.beast_frame(bytes.fromhex("8D1A1A1A") + msg[4:], 7.0)
    p = FD.BeastParser()
    got = p.feed(b"garbage" + f[:9]) + p.feed(f[9:])
    assert [m for _, _, m in got] == [msg, bytes.fromhex("8D1A1A1A") + msg[4:]]
    assert FD.avr("*8D4840D6202CC371C32CE0576098;") == msg and FD.avr("@0123456789AB8D4840D6202CC371C32CE0576098;") == msg
    sb = FD.sbs("MSG,3,1,1,4840D6,1,2026/12/08,10:00:00.000,2026/12/08,10:00:00.000,,37000,,,51.45735,-1.02826,,,0,0,0,0")
    assert (sb["icao"], sb["altitude"], sb["lat"], sb["on_ground"]) == ("4840D6", 37000, 51.45735, False)


def test_asterix_round_trip():
    sts = S.Sky(t0=1_800_000_000).states(1_800_000_060)
    blob = S.asterix_datagram(sts, 1_800_000_060)
    recs = [AX.interpret(c, r) for c, r in AX.records(blob)]
    assert [r["cat"] for r in recs] == [21] * 5 + [48] * 5 + [62] * 5
    for r21, r62, s in zip(recs[:5], recs[10:], sts):
        assert r21["icao"] == s["icao"] and r21["callsign"] == s["callsign"] and r21["altitude"] == s["altitude"]
        assert (r21["lat"], r21["lon"]) == pytest.approx((s["lat"], s["lon"]), abs=1e-6)
        assert (r62["lat"], r62["lon"]) == pytest.approx((s["lat"], s["lon"]), abs=1e-5) and r62["icao"] == s["icao"]
        assert r21["ground_speed"] == pytest.approx(s["ground_speed"], abs=0.3) and r62["ground_speed"] == pytest.approx(s["ground_speed"], abs=1)
        assert r21["squawk"] == s["squawk"]
    assert recs[4]["emergency"] == "general"
    r48 = recs[5]
    assert r48["callsign"] == sts[0]["callsign"] and r48["sac"] == 25 and r48["sic"] == 10 and r48["range_nm"] > 0
    with pytest.raises(Exception):
        AX.records(b"\x15\x00\x50\x80")                                        # block length beyond the datagram


def test_beast_avr_sbs_receivers():
    async def run():
        sky = await S.Sky().start(period_s=0.2)
        sky.corrupt_every = 1
        pts = [("msr777-alt", {"aircraft": "010203", "field": "altitude"}, "float"),
               ("msr777-lat", {"aircraft": "010203", "field": "lat"}, "float"),
               ("msr777-cs", {"aircraft": "010203", "field": "callsign"}, "string"),
               ("ryr-speed", {"callsign": "RYR4KA", "field": "ground_speed"}, "float"),
               ("ryr-vr", {"callsign": "RYR4KA", "field": "vertical_rate"}, "float"),
               ("msr92-squawk", {"aircraft": "01020A", "field": "squawk"}, "string"),
               ("msr92-emergency", {"aircraft": "01020A", "field": "emergency"}, "string"),
               ("msr777-dist", {"aircraft": "010203", "field": "distance"}, "float"),
               ("ghost", {"aircraft": "ABCDEF", "field": "altitude"}, "float"),
               ("aircraft", {"summary": "aircraft"}, "int"),
               ("emergencies", {"summary": "emergencies"}, "int"),
               ("range", {"summary": "max_range_km"}, "float")]
        for kind in ("beast", "avr", "sbs"):
            async with Harness(SurveillanceConnector(), site=SITE) as h:
                h.config(config({"input": kind, "host": "127.0.0.1", "port": sky.ports[kind], "watch": ["QTR*"]}, pts))
                await h.wait_for(lambda: all(h.mq.latest().get(f"{SITE}.{t}", {}).get("q") == 192 for t, _, _ in pts if t != "ghost"),
                                 timeout=10, what=f"{kind}: values")
                v = {k.split(".", 1)[1]: x for k, x in h.mq.latest().items()}
                st = {s["icao"]: s for s in sky.states()}
                assert abs(v["msr777-alt"]["v"] - st["010203"]["altitude"]) <= 300, kind
                assert abs(v["msr777-lat"]["v"] - st["010203"]["lat"]) < 0.05
                assert v["msr777-cs"]["v"] == "MSR777" and v["ryr-speed"]["v"] == pytest.approx(320, abs=1.5) and v["ryr-vr"]["v"] < 0
                assert v["msr92-squawk"]["v"] == "7700" and v["msr92-emergency"]["v"] != "none"
                assert 10 < v["msr777-dist"]["v"] < 60 and v["aircraft"]["v"] == 5 and v["emergencies"]["v"] == 1 and v["range"]["v"] > 50
                assert v["ghost"]["q"] == 0 and v["ghost"]["f"] == ["NOT_IN_VIEW"]
                ev = h.mq.msgs("event")
                em = [e for e in ev if e["type"] == "surveillance.emergency"]
                assert len(em) == 1 and em[0]["severity"] == "critical" and em[0]["attrs"]["callsign"] == "MSR92"
                assert [e["attrs"]["callsign"] for e in ev if e["type"] == "surveillance.watch"] == ["QTR1302"]
                diag = (await h.admin("get_diagnostics"))["result"]["connector"]
                if kind != "sbs":
                    assert diag["bad_crc"] > 0 and diag["positions"] > 0          # corrupted frames dropped, CPR positions decoded
                items = {i["path"]: i for i in (await h.admin("browse", {"path": ""}))["result"]["items"]}
                assert "010203" in items and items["#summary-aircraft"]["address"] == {"summary": "aircraft"}
                ac = {i["name"]: i for i in (await h.admin("browse", {"path": "010203"}))["result"]["items"]}
                assert ac["altitude"]["address"] == {"aircraft": "010203", "field": "altitude"} and ac["altitude"]["info"]["unit"] == "ft"
                t = (await h.admin("test_connection"))["result"]["devices"][0]
                assert t["ok"] and t["info"]["aircraft"] == 5, t
                assert h.schema_errors() == []
        assert sky.received == []                                              # nothing was ever sent to the receiver
        sky.stop()
    asyncio.run(run())


def test_browse_before_the_source_runs_lists_what_was_heard():
    """A new source (configuration screens): browse listens briefly with its own table and lists the aircraft heard."""
    async def run():
        sky = await S.Sky().start(beast=0, avr=None, sbs=None, period_s=0.3)
        try:
            cfg = {"source_id": "src-test", "site": "city", "type": "surveillance", "name": "x", "enabled": True,
                   "connection": {"input": "beast", "host": "127.0.0.1", "port": sky.ports["beast"], "test_listen_s": 2},
                   "acquisition": {"default_scan_ms": 1000}, "points": []}
            c = SurveillanceConnector()
            res = await c.browse({"config": cfg, "path": ""})
            heard = {i["path"] for i in res["items"] if i["kind"] == "folder"}
            assert {f[0] for f in S.FLEET} <= heard, heard
            res = await c.browse({"config": cfg, "path": "010203"})
            assert any(i["address"] == {"aircraft": "010203", "field": "altitude"} for i in res["items"]), res
            assert not c.aircraft                                       # the probe's table, not the connector's
        finally:
            sky.stop()
    asyncio.run(run())


def test_asterix_over_udp_and_track_end():
    async def run():
        port = free_udp()
        sky = await S.Sky().start(beast=None, avr=None, sbs=None, asterix=("127.0.0.1", port), period_s=0.2)
        pts = [("emirates-alt", {"callsign": "UAE923", "field": "altitude"}, "float"),
               ("qtr-lat", {"aircraft": "06A1C7", "field": "lat"}, "float"),
               ("system-track", {"track": "25/100/4003", "field": "callsign"}, "string"),
               ("aircraft", {"summary": "aircraft"}, "int")]
        cfg = config({"input": "asterix", "bind_host": "127.0.0.1", "port": port, "radar": {"lat": S.RADAR[0], "lon": S.RADAR[1]}}, pts)
        async with Harness(SurveillanceConnector(), site=SITE) as h:
            h.config(cfg)
            await h.wait_for(lambda: all(h.mq.latest().get(f"{SITE}.{t}", {}).get("q") == 192 for t, _, _ in pts), timeout=8, what="asterix values")
            v = {k.split(".", 1)[1]: x for k, x in h.mq.latest().items()}
            st = {s["icao"]: s for s in sky.states()}
            assert v["emirates-alt"]["v"] == st["896143"]["altitude"]
            assert abs(v["qtr-lat"]["v"] - st["06A1C7"]["lat"]) < 0.01
            assert v["system-track"]["v"] == "UAE923" and v["aircraft"]["v"] == 5
            # a system track ends (CAT062 TSE): it is dropped at once
            sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
            sky.stop()
            await asyncio.sleep(0.3)
            sock.sendto(AX.encode(62, [{"sac": 25, "sic": 100, "track_number": 4003, "tod": 1.0, "lat": 30.0, "lon": 31.0, "icao": "896143",
                                         "ended": True}]), ("127.0.0.1", port))
            await h.wait_for(lambda: h.mq.latest()[f"{SITE}.system-track"]["q"] == 0, timeout=5, what="track ended")
            assert h.schema_errors() == []
            sock.close()
    asyncio.run(run())


@pytest.mark.skipif(not os.environ.get("OPCARE_PYMODES"), reason="needs pyModeS 3 (GPL, test-only; OPCARE_PYMODES=1, CI)")
def test_simulator_messages_decoded_by_pymodes():
    import pyModeS as pms
    for s in S.Sky().states():
        ms = [m.hex() for m in S.messages(s, True)]
        ident, ev, od, vel = (pms.decode(m) for m in ms[:4])
        assert ident["crc_valid"] and ident["callsign"] == s["callsign"]
        assert ev["altitude"] == s["altitude"]
        pos = pms.decode([ms[1], ms[2]], timestamps=[0, 1])[1]
        assert (pos["latitude"], pos["longitude"]) == pytest.approx((s["lat"], s["lon"]), abs=2e-4)
        assert vel["groundspeed"] == pytest.approx(s["ground_speed"], abs=1.5) and vel["track"] == pytest.approx(s["track"], abs=0.5)
        if s["emergency"]:
            st = pms.decode(ms[4])
            assert st["squawk"] == s["squawk"] and st["emergency_state"] == 1
        for m in ms:                                                         # and ours agrees with pyModeS on every field both decode
            ours, theirs = MS.decode(bytes.fromhex(m)), pms.decode(m)
            assert ours["icao"] == theirs["icao"] and ours["tc"] == theirs["typecode"]


@pytest.mark.skipif(not os.environ.get("OPCARE_ASTERIX_DECODER"), reason="needs the CroatiaControl asterix decoder (GPL, test-only; CI)")
def test_asterix_against_the_croatiacontrol_decoder():
    import asterix
    samples = pathlib.Path(asterix.__file__).parent / "sample_data"
    for name in ("cat048.raw", "cat062cat065.raw", "cat034.raw"):
        data = (samples / name).read_bytes()
        ours = [AX.interpret(c, r) for c, r in AX.records(data)]
        theirs = [r for r in asterix.parse(data) if r["category"] in (21, 48, 62)]
        assert len(ours) == len(theirs), name
        for o, t in zip(ours, theirs):
            assert o["cat"] == t["category"] and (o["sac"], o["sic"]) == (t["I010"]["SAC"]["val"], t["I010"]["SIC"]["val"])
            tn = t.get("I161", {}).get("Tn", {}).get("val") if o["cat"] == 48 else t.get("I040", {}).get("TrkN", {}).get("val")
            assert o.get("track_number") == tn
            if "I105" in t:
                assert (o["lat"], o["lon"]) == pytest.approx((t["I105"]["Lat"]["val"], t["I105"]["Lon"]["val"]), abs=1e-6)
            if "I040" in t and o["cat"] == 48:
                assert o["range_nm"] == pytest.approx(t["I040"]["RHO"]["val"], abs=1e-3)
            if "I240" in t:
                assert o["callsign"] == t["I240"]["TId"]["val"].strip()
    # and their decoder reads the blocks our encoder writes
    sts = S.Sky().states()
    blob = S.asterix_datagram(sts, time.time())
    theirs = asterix.parse(blob)
    assert [r["category"] for r in theirs] == [21] * 5 + [48] * 5 + [62] * 5
    for r, s in zip(theirs[:5], sts):
        assert r["I080"]["TAddr"]["val"].upper() == s["icao"] and r["I170"]["TId"]["val"].strip() == s["callsign"]
        assert r["I131"]["Lat"]["val"] == pytest.approx(s["lat"], abs=1e-6) and r["I145"]["FL"]["val"] * 100 == pytest.approx(s["altitude"], abs=25)
    for r, s in zip(theirs[10:], sts):
        assert r["I105"]["Lat"]["val"] == pytest.approx(s["lat"], abs=1e-5) and r["I380"]["ADR"]["ADR"]["val"].upper() == s["icao"]
