"""GC.1 — the digital twin of the Gated Community pilot. The step's test: one command starts it; every source is Good
within 2 minutes; the tag count is as designed. Also: the model's balances hold over a day, values arrive at the
platform unchanged on every protocol, incidents reach the platform, and every tag belongs to an asset.

Run from the repository root:  python -m pytest pilots -q
"""
import asyncio
import math
import pathlib
import sys
import time

HERE = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(HERE))

import pytest  # noqa: E402

import community as C  # noqa: E402
from model import Model  # noqa: E402

DESIGNED_TAGS = (300 * 10                      # villas: 5 electricity (MQTT JSON) + 5 water / gas (Sparkplug B)
                 + 10 + 12 * C.PUMPS           # pump station (OPC UA)
                 + 10 + 5 * C.PILLARS          # inlet meter and sewage lift (Modbus), lighting pillars (Modbus)
                 + 2 * 7 + 6 * 2               # LV meters (Modbus)
                 + 6 + 2 * 4 + 6 * 2           # MV intake and substations (IEC 104)
                 + 50                          # BMS (BACnet)
                 + 4 * len(C.SOLAR)            # PV inverters (SunSpec)
                 + 3 * C.SOIL_SENSORS + 2 * C.IRRIGATION_ZONES + 3 * C.BINS   # LoRaWAN
                 + 7 * 2                       # gates (REST)
                 + 2 * C.PERIMETER_ZONES + 3   # perimeter (MQTT JSON)
                 + 3 * len(C.CAMERAS)          # cameras (ONVIF / RTSP)
                 + 3 * len(C.CHARGERS))        # EV chargers (OCPP)


def test_the_community_is_as_designed_and_repeatable():
    a, b = C.build(), C.build()
    assert [v.__dict__ for v in a.villas] == [v.__dict__ for v in b.villas]
    assert len(a.villas) == 300 and {v.zone for v in a.villas} == set(C.ZONES)
    assert 250 < sum(v.occupied for v in a.villas) < 300 and sum(v.leak_lpm > 0 for v in a.villas) >= 3
    assert DESIGNED_TAGS == 3469


def test_balances_hold_over_a_day():
    """The physics the later scenarios rely on: water out = demand + losses; MV = (T1 + T2) + 1.5 %; feeders = villas;
    pumps follow demand; lights only in the dark; irrigation only at night; the school only on school days."""
    t0 = 1797292800.0                                         # 2026-12-14 00:00 Cairo (a Monday)
    m1, m2 = Model(now=t0), Model(now=t0)
    seen = {"lights_day": False, "lights_night": False, "irr_day": False, "irr_night": False, "pumps": set(), "sewage": set(), "school": set()}
    for k in range(1, 24 * 12 + 1):
        t = t0 + k * 300
        v = m1.step(t)
        assert m2.step(t) == v                                # repeatable
        b = m1.balances()
        assert math.isclose(b["water_out_m3h"], b["water_demand_m3h"] + b["water_loss_m3h"], rel_tol=1e-6, abs_tol=0.02)
        assert b["water_demand_m3h"] >= b["villa_m3h"] - 0.05
        assert math.isclose(b["mv_kw"], (b["t1_kw"] + b["t2_kw"]) * 1.015, rel_tol=1e-3, abs_tol=0.05)
        assert math.isclose(b["zones_kw"], b["villas_kw"], rel_tol=1e-6, abs_tol=0.05)
        assert 2 <= v["ps"]["tank1"] <= 100 and 0.3 <= v["sewage"]["level"] <= 3.2
        running = [p for p in v["ps"]["pumps"] if p["running"]]
        assert 1 <= len(running) <= 3 and math.isclose(sum(p["flow"] for p in running), v["ps"]["outflow"], abs_tol=0.05)
        seen["pumps"].add(len(running))
        seen["sewage"].add(v["sewage"]["p1"] or v["sewage"]["p2"])
        h = v["local_hour"]
        day = 8 <= h < 16
        seen["lights_day" if day else "lights_night"] |= any(x["on"] for x in v["lighting"])
        seen["irr_day" if day else "irr_night"] |= any(z["open"] for z in v["irrigation"])
        seen["school"].add(v["school"]["occupied"])
    assert not seen["lights_day"] and seen["lights_night"] and not seen["irr_day"] and seen["irr_night"]
    assert seen["sewage"] == {True, False} and seen["school"] == {True, False} and len(seen["pumps"]) >= 2


def test_incidents_change_the_model():
    m = Model(now=1797292800.0 + 20 * 3600)
    m.incident("pump_trip", pump=0)
    m.incident("power_cut", zone="c")
    m.incident("intruder", zone=3)
    v = m.step(m.t + 60)
    assert v["ps"]["pumps"][0]["fault"] and not v["ps"]["pumps"][0]["running"] and any(p["running"] for p in v["ps"]["pumps"][1:])
    assert all(not x["supply"] and x["kw"] == 0 for k, x in v["villas"].items() if k.startswith("c"))
    assert v["feeders"]["c"]["p"] == 0 and v["perimeter"][3]["alarm"]
    m.clear()
    v = m.step(m.t + 60)
    assert not v["ps"]["pumps"][0]["fault"] and v["feeders"]["c"]["p"] > 0 and not v["perimeter"][3]["alarm"]


# ===================================================================== the whole pilot
@pytest.fixture(scope="module")
def pilot_run():
    """One pilot for the end-to-end tests below (it takes a few seconds to start)."""
    from pilot import Pilot
    loop = asyncio.new_event_loop()
    t0 = time.time()
    p = loop.run_until_complete(Pilot().start())
    p.started_in, p.t0 = time.time() - t0, t0
    yield p, loop
    loop.run_until_complete(p.stop())
    loop.close()


def run(loop, coro):
    return loop.run_until_complete(coro)


def test_one_command_every_source_good_within_two_minutes(pilot_run):
    p, loop = pilot_run
    assert p.started_in < 30
    cfgs = p.twin.sources()
    assert len(cfgs) == 17 and p.twin.tag_count() == DESIGNED_TAGS
    assert {c["type"] for c in cfgs} == {"mqtt", "opcua", "modbus", "iec104", "bacnet", "sunspec", "lorawan", "rest", "camera", "ocpp"}

    async def wait():
        deadline = time.time() + 120
        while True:
            tags = await p.store.run(p.store.list_tags, None, None, 20000)
            bad = [t["tag_id"] for t in tags if t["q"] != 192]
            if len(tags) == DESIGNED_TAGS and not bad:
                return time.time()
            assert time.time() < deadline, f"{len(bad)} of {len(tags)} tags not Good after 2 min, e.g. {bad[:8]}"
            await asyncio.sleep(2)
    done = run(loop, wait())
    srcs = run(loop, p.store.run(p.store.list_sources))
    assert len(srcs) == 17
    print(f"\n  started in {p.started_in:.1f} s; all {DESIGNED_TAGS:,} tags Good {done - p.t0:.0f} s after the command")


def test_values_arrive_unchanged_on_every_protocol(pilot_run):
    p, loop = pilot_run

    async def check():
        await asyncio.sleep(12)                              # one full AMI / Modbus / BACnet cycle after the last test
        tags = {t["tag_id"]: t for t in await p.store.run(p.store.list_tags, None, None, 20000)}
        v = p.twin.model.v
        vl = p.twin.community.villas[17]
        cases = [  # (tag, model value, tolerance, protocol)
            (f"gc.zone-{vl.zone}.{vl.id}.elec-kwh", v["villas"][vl.id]["kwh"], 0.05, "MQTT JSON"),
            (f"gc.zone-{vl.zone}.{vl.id}.water-m3", v["villas"][vl.id]["water_m3"], 0.05, "Sparkplug B"),
            ("gc.ps1.tank-1.level", v["ps"]["tank1"], 0.05, "OPC UA"),
            ("gc.water.inlet.total", v["bulk"]["total"], 1.0, "Modbus (scaled uint32)"),
            ("gc.ss1.t1-meter.energy-import", v["tx"]["t1"]["kwh"], 1.0, "Modbus meter"),
            ("gc.mv.intake.voltage", v["mv"]["v"], 0.1, "IEC 104"),
            ("gc.clubhouse.pool.water-temp", v["club"]["pool"]["temp"], 0.5, "BACnet"),
            ("gc.clubhouse.pv-club.cabinet-temp", v["solar"]["pv-club"]["tcab"], 0.6, "SunSpec"),
            ("gc.waste.bin-05.fill", v["bins"][4]["fill"], 1.0, "LoRaWAN"),
            ("gc.gate-1.entries-today", v["gates"]["gate-1"]["entries_today"], 3, "REST"),
        ]
        for tag, want, tol, proto in cases:
            got = tags[tag]
            assert got["q"] == 192 and abs(got["v"] - want) <= tol, (proto, tag, got["v"], want)
        assert tags["gc.mv.intake.breaker"]["v"] == 2 and tags["gc.perimeter.panel.armed"]["v"] is True
        assert tags["gc.cctv.cam-gate-1.online"]["v"] is True and tags["gc.ev.ev-ac-1.status"]["v"] in ("Available", "Preparing", "Charging", "Finishing", "Occupied")
    run(loop, check())


def test_incidents_reach_the_platform(pilot_run):
    p, loop = pilot_run
    m = p.twin.model

    async def latest(tag):
        return (await p.store.run(p.store.latest_of, [tag]))[tag][0] if hasattr(p.store, "latest_of") else \
            next(t["v"] for t in await p.store.run(p.store.list_tags, None, tag, 5) if t["tag_id"] == tag)

    async def until(tag, want, seconds=20):
        deadline = time.time() + seconds
        while time.time() < deadline:
            if await latest(tag) == want:
                return
            await asyncio.sleep(0.5)
        raise AssertionError(f"{tag} did not become {want!r}: {await latest(tag)!r}")

    async def scenario():
        running = next(i for i, x in enumerate(m.v["ps"]["pumps"]) if x["running"])
        m.incident("pump_trip", pump=running)
        await until(f"gc.ps1.p{running + 1}.fault", True)                     # OPC UA
        m.incident("fire_alarm")
        await until("gc.clubhouse.fire-panel.alarm", True)                     # BACnet
        m.incident("intruder", zone=2)
        await until("gc.perimeter.zone-3.alarm", True)                         # MQTT
        m.incident("gate_forced", gate="gate-2")
        await until("gc.gate-2.barrier", "forced")                             # REST
        vl = p.twin.community.zone("c")[0]
        m.incident("power_cut", zone="c")
        await until(f"gc.zone-c.{vl.id}.elec-supply", False)                   # MQTT (AMI)
        m.clear()
        await until("gc.clubhouse.fire-panel.alarm", False)
        await until(f"gc.zone-c.{vl.id}.elec-supply", True)
    run(loop, scenario())


def test_every_tag_belongs_to_an_asset(pilot_run):
    p, loop = pilot_run

    async def check():
        assets = await p.store.run(p.store.list_assets)
        bound = await p.store.run(p.store.asset_tags, None)
        tags = {c["tag_id"] for cfg in p.twin.sources() for c in cfg["points"]}
        on_assets = {b["tag_id"] for lst in bound.values() for b in lst}
        assert tags == on_assets, sorted(tags - on_assets)[:10]
        kinds = {a["kind"] for a in assets}
        assert kinds == {"site", "area", "unit", "equipment"} and sum(a["kind"] == "equipment" and a["asset_id"].startswith("villa-") for a in assets) == 300
        from daq_platform.assets import AssetService
        svc = AssetService(p.store)
        for aid in ("ps1-p1", "ps1-p2", "ps1-p3", "ss1-t1-meter", "ss2-t2-meter", "club-ch1"):
            d = await svc.detail(aid)
            assert all(r["status"] in ("bound", "optional") for r in d["conformance"]["roles"]), (aid, d["conformance"])
        d = await svc.detail("ps1-p1")
        assert d["conformance"]["complete"] and d["conformance"]["bound"] == 12
    run(loop, check())
