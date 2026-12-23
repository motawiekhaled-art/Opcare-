"""GC.24 – the Buildings & compounds pack sets up the compound from a few answers.

The twin runs with its 17 sources and 11 protocols but with NO asset model, alarm rules, screens or energy set-up from
the pilot. An engineer opens Assets → Industry packs, picks "Gated compound", gives the site id "gc" (the first part of
every tag name of the twin) and the 11 kV intake meter, and applies the pack with the default answers (6 neighbourhoods
of 50 villas, one pump station with 3 pumps, …). Within a minute the compound exists: 300 villas and the plant, each
bound to the twin's tags by name, with alarm rules, maintenance plans, screens, reports and the "electricity per villa"
indicator. Applying again makes nothing. When a booster pump trips on the twin, the pack's rule raises the alarm on that
pump. An office tower, a mall and a hospital are set up beside it as further sites. The customer's people may not apply
packs.

Run from the repository root:  python -m pytest pilots -q
"""
import asyncio
import pathlib
import sys
import time

HERE = pathlib.Path(__file__).resolve().parents[1]
ROOT = HERE.parents[1]
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(ROOT / "platform" / "tests"))
sys.path.insert(0, str(ROOT / "platform"))

PW = "Gc24-pack-2026"
METER = "gc.mv.intake.energy-import"


def test_the_compound_from_the_pack_alone():
    from pilot import Pilot
    from test_config_screens import http

    async def wait_for(check, what, seconds=60):
        t0 = time.time()
        while time.time() - t0 < seconds:
            got = await check()
            if got:
                return got
            await asyncio.sleep(0.5)
        raise AssertionError(f"no {what} within {seconds} s")

    async def run():
        async with Pilot(cameras=False, chargers=False, assets=False, login_hint=False) as p:
            call = lambda m, path, tok=None, body=None: asyncio.to_thread(http, m, p.base + path, tok, body)   # noqa: E731
            st, r = await call("POST", "/api/login", None, {"username": "admin", "password": p.admin_password})
            tok = r["token"]
            st, r = await call("GET", "/api/assets", tok)
            assert st == 200 and not (r.get("assets") if isinstance(r, dict) else r)          # the pilot made no assets
            assert not p.platform.alarms.rules

            body = {"site_id": "gc", "name": "Opcare Gardens", "name_ar": "حدائق أوبكير", "answers": {"ev_chargers": 0}, "main_meter_tag": METER}
            st, pv = await call("POST", "/api/industry-packs/buildings/compound/preview", tok, body)
            assert st == 200 and pv["areas"] == 15 and pv["equipment"] == 349 and pv["by_template"]["villa"] == 300 and not pv["exists"]
            t0 = time.time()
            st, r = await call("POST", "/api/industry-packs/buildings/compound/apply", tok, body)
            took = time.time() - t0
            assert st == 200, r
            m = r["made"]
            assert took < 60 and m["equipment"] == 349 and m["areas"] == 15
            assert m["tags_bound"] > 2000, m["tags_bound"]
            assert "bld-pump-trip" in m["rules"] and "bld-villa-leak" in m["rules"] and m["plans"]
            assert {"gc-overview", "gc-zone-a", "gc-ps1"} <= set(m["screens"]) and m["reports"] == ["gc-daily", "gc-monthly"]
            assert m["enpis"] == ["gc-kwh-per-villa"]

            # the equipment found its tags by name: a booster pump and a villa
            st, a = await call("GET", "/api/assets/gc-ps1-p1", tok)
            roles = {b["role"]: b["tag_id"] for b in a["tag_bindings"]}
            assert roles["fault"] == "gc.ps1.p1.fault" and roles["running"] == "gc.ps1.p1.running" and len(roles) >= 10, roles
            st, a = await call("GET", "/api/assets/gc-villa-a001", tok)
            assert a["tag_bindings"] and all(b["tag_id"].startswith("gc.zone-a.a001.") for b in a["tag_bindings"])
            assert await p.platform.performance._asset_count(p.platform.performance.enpis["gc-kwh-per-villa"]["denominator"][0]) == 300

            # applying again makes nothing
            st, again = await call("POST", "/api/industry-packs/buildings/compound/apply", tok, body)
            assert st == 200 and again["made"]["equipment"] == again["made"]["areas"] == 0
            assert not any(again["made"][x] for x in ("rules", "plans", "screens", "reports", "enpis"))

            # a booster pump trips on the twin: the pack's rule raises the alarm on that pump
            model = p.twin.model
            i = next(k for k, x in enumerate(model.v["ps"]["pumps"]) if x["running"])

            async def tripped():
                _, al = await call("GET", "/api/alarms?rule=bld-pump-trip&limit=20", tok)
                return [x for x in al["alarms"] if f"gc-ps1-p{i + 1}" in str(x)]
            model.incident("pump_trip", pump=i)
            try:
                al = await wait_for(tripped, "pump trip alarm from the pack's rule")
            finally:
                model.clear()
            assert al[0]["priority"] == "high"

            # further buildings beside the compound
            for kind, site, n in (("tower", "tw1", 36), ("mall", "ml1", 224), ("hospital", "hs1", 84)):
                st, r = await call("POST", f"/api/industry-packs/buildings/{kind}/apply", tok, {"site_id": site, "name": f"{kind.title()} one"})
                assert st == 200 and r["made"]["equipment"] == n and f"{site}-overview" in r["made"]["screens"], (kind, r)

            # the customer's people may not apply packs
            st, r = await call("PUT", "/api/tenants/gardens", tok, {"name": "Owners' association", "sites": ["gc"], "roots": ["gc"]})
            assert st == 200, r
            st, r = await call("POST", "/api/users", tok, {"username": "owners.admin", "name": "Owners admin", "password": PW, "tenant": "gardens",
                                                          "roles": [{"asset": "*", "role": "admin"}], "role": "viewer", "must_change_password": False})
            assert st == 201, r
            st, r = await call("POST", "/api/login", None, {"username": "owners.admin", "password": PW})
            cust = r["token"]
            st, _ = await call("GET", "/api/industry-packs", cust)
            assert st == 403
            st, _ = await call("POST", "/api/industry-packs/buildings/tower/apply", cust, {"site_id": "tw2", "name": "Theirs"})
            assert st == 403
            return took, m
    took, m = asyncio.run(run())
    print(f"\n  compound from the pack in {took:.1f} s: {m['equipment']} equipment, {m['tags_bound']} tags bound by name, "
          f"{len(m['rules'])} rules, {len(m['plans'])} plans, {len(m['screens'])} screens")
