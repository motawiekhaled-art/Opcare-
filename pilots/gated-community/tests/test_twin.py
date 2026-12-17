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
                 + 12 + 5 * C.PILLARS          # inlet meter, sewage lift, irrigation main (Modbus); lighting pillars (Modbus)
                 + 2 * 7 + 6 * 2 + 1           # LV meters (Modbus), the clubhouse's two-way (export, 3.1)
                 + 6 + 2 * 4 + 6 * 2           # MV intake and substations (IEC 104)
                 + 57                          # BMS (BACnet), incl. building water meters and the roof weather station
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
    assert DESIGNED_TAGS == 3479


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
            tags = [t for t in await p.store.run(p.store.list_tags, None, None, 20000) if t["source_id"] not in ("calc", "manual")]   # device tags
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
    run(loop, check())


def test_gc3_every_equipment_from_a_template_and_conformant(pilot_run):
    """GC.3: every piece of equipment has a template; every role is bound or optional, every required attribute is set."""
    p, loop = pilot_run

    async def check():
        from daq_platform.assets import AssetService
        svc = AssetService(p.store)
        assets = await p.store.run(p.store.list_assets)
        equipment = [a for a in assets if a["kind"] == "equipment"]
        from pilot import asset_model
        assert len(equipment) == len(asset_model(p.twin)[1]) == 447
        assert all(a["template"] for a in equipment), [a["asset_id"] for a in equipment if not a["template"]][:10]
        problems, used = {}, {}
        for a in equipment:
            d = await svc.detail(a["asset_id"])
            c = d["conformance"]
            used[a["template"]] = used.get(a["template"], 0) + 1
            if not c["complete"]:
                problems[a["asset_id"]] = [r["role"] for r in c["roles"] if r["status"] not in ("bound", "optional")] + c["missing_attributes"]
        assert not problems, list(problems.items())[:10]
        assert len(used) >= 25, used                                 # the community uses (nearly) every built-in template
        tpl = {t["template_id"]: t for t in (await svc.templates.list())["templates"]}
        assert tpl["villa"]["used_by"] == 300 and tpl["power-meter"]["used_by"] >= 14
        d = await svc.detail("villa-a001")
        assert d["conformance"]["bound"] == 10 and d["attrs"]["Unit type"] in ("Large villa", "Standard villa", "Townhouse")
    run(loop, check())


def test_gc4_calculations_equal_hand_calculation(pilot_run):
    """GC.4: with every device reporting at the same moment, each calculated tag equals the hand formula on the
    platform's own input values, and the balances equal the physics: water loss = the network's real loss, network loss
    = 1.5 % of the transformers, leaking villas = the villas that leak."""
    p, loop = pilot_run

    async def check():
        twin = p.twin
        twin.pause()
        try:
            twin.publish_all()
            await asyncio.sleep(9)                                   # every source has read the snapshot (Modbus 2 s, BACnet / REST 5 s)
            v = twin.model.v
            tags = {t["tag_id"]: t for t in await p.store.run(p.store.list_tags, None, None, 20000)}
            g = lambda t: tags[f"gc.{t}"]["v"]                       # noqa: E731
            num = lambda t: float(g(t))                              # noqa: E731
            close = lambda a, b, tol=1e-6: abs(a - b) <= tol * max(1.0, abs(b))   # noqa: E731
            zone_kw = {z: sum(num(f"zone-{z}.{vl.id}.elec-kw") for vl in twin.community.zone(z)) for z in C.ZONES}
            zone_m3h = {z: sum(num(f"zone-{z}.{vl.id}.water-lpm") for vl in twin.community.zone(z)) * 0.06 for z in C.ZONES}
            for z in C.ZONES:
                assert close(num(f"zone-{z}.total.elec-kw"), zone_kw[z]) and close(num(f"zone-{z}.total.water-m3h"), zone_m3h[z]), z
            villas_m3h = sum(zone_m3h.values())
            metered = villas_m3h + num("clubhouse.water-meter.flow") + num("mosque.water-meter.flow") + num("school.water-meter.flow") + num("irrigation.main-meter.flow")
            assert close(num("water.metered-m3h"), metered)
            loss = num("ps1.outflow") - metered
            assert close(num("water.loss-m3h"), loss) and close(num("water.loss-pct"), loss / num("ps1.outflow") * 100)
            assert abs(loss - v["ps"]["loss"]) < 0.05, (loss, v["ps"]["loss"])                    # the meters close the balance
            assert close(num("ps1.tank-volume"), (num("ps1.tank-1.level") + num("ps1.tank-2.level")) / 100 * 2500)
            assert close(num("ps1.specific-energy"), num("ps1.station-power") / num("ps1.outflow"))
            for i in range(1, C.PUMPS + 1):
                pp = lambda s: num(f"ps1.p{i}.{s}")                 # noqa: E731
                want = pp("flow") / 3600 * (pp("discharge-pressure") - pp("suction-pressure")) * 1e5 / (pp("power") * 1000) * 100 if g(f"ps1.p{i}.running") and pp("power") > 0 else 0
                assert close(num(f"ps1.p{i}.efficiency"), want), i
                if want:
                    assert 20 < want < 85, want                       # a believable wire-to-water efficiency (low at night, far from the best flow)
            net = num("mv.intake.p-total") - num("ss1.t1-meter.p-total") - num("ss2.t2-meter.p-total")
            assert close(num("power.network-loss-kw"), net)
            assert abs(net - 0.015 * (num("ss1.t1-meter.p-total") + num("ss2.t2-meter.p-total"))) < 0.004 * num("mv.intake.p-total") + 0.5
            solar = (num("clubhouse.pv-club.ac-power") + num("school.pv-school.ac-power")) / 1000
            assert close(num("power.solar-kw"), solar) and close(num("power.solar-share"), solar / (num("mv.intake.p-total") + solar) * 100)
            leaking = sum(bool(g(f"zone-{vl.zone}.{vl.id}.water-leak")) for vl in twin.community.villas)
            assert g("community.leaking-villas") == leaking == sum(x["leak"] for x in v["villas"].values())
            for z in C.ZONES:                                         # the feeders agree with their villas (IEC 104 dead band 0.2 %)
                assert abs(num(f"ss{1 if z in C.T1_ZONES else 2}.feeder-{z}.p-total") - zone_kw[z]) <= 0.003 * zone_kw[z] + 0.05, z
            assert all(tags[f"gc.{c}"]["q"] == 192 for c in ("water.loss-m3h", "power.solar-share", "community.villas-kw"))
        finally:
            twin.resume()
    run(loop, check())


def test_gc4_a_year_of_history():
    """GC.4: a year of the community (hourly, ~1,000 tags) generated by the model and written like live values; history
    queries answer what a hand calculation from the raw values says, the meters agree with each other, and year-long
    queries take under 2 s. OPCARE_PILOT_HISTORY_DAYS shortens it for a quick local run."""
    import os
    from pilot import Pilot
    from daq_platform.history import HistoryService
    days = float(os.environ.get("OPCARE_PILOT_HISTORY_DAYS", "365"))

    async def scenario():
        async with Pilot(history_days=days, cameras=False, chargers=False, calcs=False) as p:
            h = p.history
            assert h["tags"] > 1000 and h["values"] >= h["tags"] * (days * 24 - 1), h
            print(f"\n  history: {h['values']:,} values for {h['tags']:,} tags in {h['seconds']} s")
            hs = HistoryService(p.store)
            end = time.time()
            frm = end - days * 86400
            iso = lambda s: time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(s))   # noqa: E731
            year = {"from": iso(frm), "to": iso(end)}
            villas = [f"gc.zone-{vl.zone}.{vl.id}.elec-kwh" for vl in p.twin.community.villas]
            feeders = [f"gc.ss{1 if z in C.T1_ZONES else 2}.feeder-{z}.energy-import" for z in C.ZONES]

            async def timed(name, q):
                t0 = time.perf_counter()
                res = await hs.query({**year, **q})
                took = time.perf_counter() - t0
                print(f"  {name}: {took * 1000:.0f} ms ({res['source']}, {sum(len(s['points']) for s in res['series']):,} values)")
                assert took < 2.0, f"{name} took {took:.2f} s"
                return res
            monthly = await timed("300 villas, monthly consumption", {"tags": ",".join(villas), "interval": "1mo", "agg": "delta"})
            fmonthly = await timed("6 feeders, monthly energy", {"tags": ",".join(feeders), "interval": "1mo", "agg": "delta"})
            await timed("1 tag, hourly (a year of points)", {"tags": "gc.mv.intake.p-total", "interval": "1h", "agg": "avg,min,max", "max_points": 10000})
            plant = [t for t in (await p.store.run(p.store.list_tags, None, None, 20000)) if not t["tag_id"].startswith("gc.zone-")][:100]
            await timed("100 plant tags, daily", {"tags": ",".join(t["tag_id"] for t in plant), "interval": "1d"})
            await timed("pump station, auto", {"tags": "gc.ps1.outflow,gc.ps1.station-power,gc.ps1.tank-1.level"})

            # the villas' meters add up to the feeders' meters, month by month
            months = [pt["t"] for pt in monthly["series"][0]["points"]]
            for m in months[1:]:                                      # whole months (the first may start mid-month)
                vsum = sum(next(pt["delta"] for pt in s["points"] if pt["t"] == m) for s in monthly["series"])
                fsum = sum(next(pt["delta"] for pt in s["points"] if pt["t"] == m) for s in fmonthly["series"])
                assert abs(vsum - fsum) <= 0.0005 * fsum + 6, (m, vsum, fsum)

            # a villa's daily consumption equals the hand calculation from its raw readings
            tag = villas[17]
            daily = (await hs.query({**year, "tags": tag, "interval": "1d", "agg": "delta,last"}))["series"][0]["points"]
            raw = (await hs.query({**year, "tags": tag, "interval": "raw", "limit": 100000}))["series"][0]["points"]
            from zoneinfo import ZoneInfo
            from datetime import datetime
            day_last = {}
            for pt in raw:
                d = datetime.fromisoformat(pt["t"].replace("Z", "+00:00")).astimezone(ZoneInfo(C.TZ)).date()
                day_last[d] = pt["v"]
            ordered = sorted(day_last)
            for i, pt in enumerate(daily[1:], start=1):
                d = ordered[i]
                assert abs(pt["delta"] - (day_last[d] - day_last[ordered[i - 1]])) < 1e-6, (d, pt)

            # water in = water out + what the tanks gained: the inlet meter against the pump station's outflow
            wq = {**year, "interval": "1mo"}
            inlet = (await hs.query({**wq, "tags": "gc.water.inlet.total", "agg": "delta"}))["series"][0]["points"]
            out = (await hs.query({**wq, "tags": "gc.ps1.outflow", "agg": "sum,count"}))["series"][0]["points"]
            for a, b in list(zip(inlet, out))[1:-1]:
                pumped = b["sum"]                                     # hourly averages x 1 h
                assert abs(a["delta"] - pumped) <= 0.02 * pumped + 2 * 2500, (a["t"], a["delta"], pumped)
    asyncio.run(scenario())
