"""GC.25 – the real pilot site kit on the twin: the contractor's names, commissioning, go-live, remote support, Gate 8.

The twin runs without the pilot's asset model. The pump station's integrator named its tags after the PLC's OPC UA
nodes ("PS1.Pump2.Trip" → gc.ps-plc.ps1-pump2-trip), so the Buildings & compounds pack cannot bind them by name:
Commissioning shows the three booster pumps, the tanks and the station incomplete. The engineer imports the source's
points into Tag mapping: every pump point finds its pump and its value. Pumps 1 and 2 keep the integrator's names
(map); pump 3's points are renamed to the pack's names (rename). The clubhouse BMS export (a CSV whose point names no
source acquires yet) still finds its chillers and air handling units. All 349 pieces of equipment are then complete;
a pump trip on the twin raises the pack's alarm on that pump through the mapped or renamed tag. Go-live is refused
while checks fail and accepted with the customer's agreed exceptions; Gate 8 starts, on track. The site sends its
health to Opcare's desk (the same platform here); Opcare asks for a bundle, the site's admin sends it. A replayed month
on the hospital beside the compound passes Gate 8 and is signed with the customer's name. The owners' association's
administrator may not use the kit.

Run from the repository root:  python -m pytest pilots -q
"""
import asyncio
import io
import json
import pathlib
import re
import sys
import time
import zipfile

HERE = pathlib.Path(__file__).resolve().parents[1]
ROOT = HERE.parents[1]
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(ROOT / "platform" / "tests"))
sys.path.insert(0, str(ROOT / "platform"))

PW = "Gc25-kit-2026"
BMS = ("Device;Object Name;Description;Units;Object Type\n"
       "club;CH-01 Run Status;Chiller 1 running;;binary-input\n"
       "club;CH-02 CHWS Temp;Chiller 2 chilled water supply temperature;degC;analog-input\n"
       "club;AHU-03 Supply Air Temp;Air handling unit 3 supply air temperature;degC;analog-input\n")


def test_the_pilot_site_kit():
    from pilot import Pilot
    from test_config_screens import http
    from test_site_kit import DAY, MINUTE, replay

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
            # the integrator's names
            st, cfg = await call("GET", "/api/sources/gc-pump-station", tok)
            cfg = cfg.get("config", cfg)
            for pt in cfg["points"]:
                pt["tag_id"] = "gc.ps-plc." + re.sub(r"[^a-z0-9]+", "-", pt["address"]["node_id"].split(";s=")[1].lower()).strip("-")
            st, r = await call("PUT", "/api/sources/gc-pump-station", tok, cfg)
            assert st == 200, r
            st, r = await call("POST", "/api/industry-packs/buildings/compound/apply", tok,
                               {"site_id": "gc", "name": "Opcare Gardens", "name_ar": "حدائق أوبكير", "answers": {"ev_chargers": 0}})
            assert st == 200, r
            st, c = await call("GET", "/api/site-kit/commissioning/gc", tok)
            eq = next(x for x in c["checks"] if x["id"] == "equipment")
            assert not eq["passed"] and any(i.startswith("gc-ps1-p1:") for i in eq["items"]), eq

            # Tag mapping from the source's points
            st, l = await call("POST", "/api/site-kit/tag-lists", tok, {"site": "gc", "source_id": "gc-pump-station", "name": "PS1 PLC (OPC UA)"})
            assert st == 201 and l["counts"]["rows"] == 46 and l["counts"]["none"] == 0, l.get("counts")
            pumps = [r for r in l["rows"] if re.match(r"PS1\.Pump(\d)\.", r["name"])]
            for r in pumps:
                n = re.match(r"PS1\.Pump(\d)\.", r["name"]).group(1)
                assert r["suggestion"]["asset_id"] == f"gc-ps1-p{n}" and r["suggestion"]["role"] and r["suggestion"]["confidence"] == "high", r
            assert {r["suggestion"]["asset_id"] for r in l["rows"] if re.match(r"PS1\.Tank\d", r["name"])} == {"gc-ps1-tank-1", "gc-ps1-tank-2"}
            assert next(r for r in l["rows"] if r["name"] == "PS1.Tanks.LowLevel")["suggestion"]["asset_id"] == "gc-ps1-station"
            todo = [{"i": r["i"], "asset_id": r["suggestion"]["asset_id"], "role": r["suggestion"]["role"],
                     "mode": "rename" if r["suggestion"]["asset_id"] == "gc-ps1-p3" else "map"} for r in l["rows"] if r["suggestion"].get("role")]
            st, res = await call("POST", f"/api/site-kit/tag-lists/{l['list_id']}/apply", tok, {"rows": todo})
            assert st == 200 and not res["failed"] and res["renamed"] == 12 and res["applied"] == len(todo), res
            st, a = await call("GET", "/api/assets/gc-ps1-p3", tok)
            p3 = {b["role"]: b["tag_id"] for b in a["tag_bindings"]}
            assert p3["fault"] == "gc.ps1.p3.fault" and p3["running"] == "gc.ps1.p3.running"
            st, a = await call("GET", "/api/assets/gc-ps1-p1", tok)
            assert {b["role"]: b["tag_id"] for b in a["tag_bindings"]}["fault"] == "gc.ps-plc.ps1-pump1-trip"
            # the clubhouse BMS export: not acquired yet, but its equipment is found
            st, l2 = await call("POST", "/api/site-kit/tag-lists", tok, {"site": "gc", "format": "csv", "content": BMS, "name": "Clubhouse BMS export"})
            assert st == 201 and l2["counts"]["acquired"] == 0
            got = {r["name"]: (r["suggestion"]["asset_id"], r["suggestion"]["role"]) for r in l2["rows"]}
            assert got["CH-01 Run Status"][1] == "running" and got["CH-01 Run Status"][0].endswith("1") and "ch" in got["CH-01 Run Status"][0]
            assert got["AHU-03 Supply Air Temp"][1] == "supply_air_temperature" and got["AHU-03 Supply Air Temp"][0].endswith("3")
            st, r = await call("POST", f"/api/site-kit/tag-lists/{l2['list_id']}/apply", tok, {"accept": "medium"})
            assert st == 200 and r["applied"] == 0 and all("not acquired" in f["why"] for f in r["failed"])

            async def complete():
                _, c = await call("GET", "/api/site-kit/commissioning/gc", tok)
                return c if next(x for x in c["checks"] if x["id"] == "equipment")["passed"] else None
            c = await wait_for(complete, "every piece of equipment complete")
            assert next(x for x in c["checks"] if x["id"] == "equipment")["detail"] == "349 of 349 complete"

            # a pump trip on the twin raises the pack's alarm through the mapped or renamed tag
            model = p.twin.model
            i = next(k for k, x in enumerate(model.v["ps"]["pumps"]) if x["running"])

            async def renamed_live():
                v = await p.platform.store.run(p.platform.store.latest_of, [p3["running"], p3["fault"]])
                return len(v) == 2
            await wait_for(renamed_live, "values on pump 3's renamed tags", 90)

            async def tripped():
                _, al = await call("GET", "/api/alarms?rule=bld-pump-trip&limit=20", tok)
                return [x for x in al["alarms"] if x.get("asset_id") == f"gc-ps1-p{i + 1}" and x["active"]]
            model.incident("pump_trip", pump=i)
            try:
                al = await wait_for(tripped, "the pack's pump trip alarm")
            finally:
                model.clear()
            assert al[0]["tag_id"] == (p3["fault"] if i == 2 else f"gc.ps-plc.ps1-pump{i + 1}-trip")
            j = 0 if i == 2 else 2                          # and a pump of the other kind (mapped / renamed)
            await asyncio.sleep(3)

            async def tripped_j():
                _, al = await call("GET", "/api/alarms?rule=bld-pump-trip&limit=20", tok)
                return [x for x in al["alarms"] if x.get("asset_id") == f"gc-ps1-p{j + 1}" and x["active"]]
            model.incident("pump_trip", pump=j)
            try:
                al = await wait_for(tripped_j, "the pack's pump trip alarm on the other pump")
            finally:
                model.clear()
            assert al[0]["tag_id"] == (p3["fault"] if j == 2 else f"gc.ps-plc.ps1-pump{j + 1}-trip")

            # commissioning: refused while checks fail, live with the agreed exceptions
            for item in ("survey", "network", "backup", "training", "phones", "handover"):
                st, c = await call("POST", "/api/site-kit/commissioning/gc/mark", tok, {"item": item, "note": "GC.25"})
            assert all(m["done"] for m in c["manual"]) and "bld-pump-trip" not in next(x for x in c["checks"] if x["id"] == "alarms")["items"]
            st, r = await call("POST", "/api/site-kit/commissioning/gc/go-live", tok, {})
            assert st == 409 and "not ready" in r["error"]["message"]
            st, c = await call("POST", "/api/site-kit/commissioning/gc/go-live", tok,
                               {"exceptions": "Licence, rotas and the remaining rule tests follow with the customer's order (agreed with the developer)."})
            assert st == 200 and c["went_live"] and c["went_live"]["blockers"]
            st, g = await call("GET", "/api/site-kit/gate8/gc", tok)
            assert g["status"] in ("on_track", "at_risk") and len(g["criteria"]) == 6 and not next(x for x in g["criteria"] if x["id"] == "live")["passed"]

            # remote support: the site's link to Opcare's desk (the same platform here)
            st, reg = await call("POST", "/api/support/sites", tok, {"name": "Opcare Gardens", "customer": "The developer"})
            assert st == 201
            st, r = await call("PUT", "/api/support/link", tok, {"enabled": True, "url": p.base, "key_id": reg["key_id"], "key": reg["key"], "bundles": "ask"})
            assert st == 200
            st, r = await call("POST", "/api/support/link/send", tok)
            assert st == 200 and r["ok"]
            st, d = await call("GET", "/api/support/sites", tok)
            h = d["sites"][0]["last"]["health"]
            assert h["sources"]["enabled"] >= 10 and {"site": "gc"}.items() <= next(x for x in h["sites"] if x["site"] == "gc").items()
            st, req = await call("POST", f"/api/support/sites/{reg['key_id']}/request-bundle", tok, {"note": "pump 3 tripped twice"})
            st, r = await call("POST", "/api/support/link/send", tok)
            assert r["pending"]["note"] == "pump 3 tripped twice"
            st, r = await call("POST", "/api/support/link/bundle", tok)
            assert st == 200 and r["pending"] is None
            st, d = await call("GET", "/api/support/sites", tok)
            bid = d["sites"][0]["bundles"][0]["bundle_id"]
            import urllib.request
            data = await asyncio.to_thread(lambda: urllib.request.urlopen(urllib.request.Request(
                p.base + f"/api/support/sites/{reg['key_id']}/bundles/{bid}", headers={"Authorization": f"Bearer {tok}"})).read())
            srcs = json.loads(zipfile.ZipFile(io.BytesIO(data)).read("sources.json"))
            assert len(srcs) >= 10 and "gc.ps1.p3.fault" in json.dumps(srcs)

            # Gate 8 over a replayed month, on the hospital beside the compound
            st, r = await call("POST", "/api/industry-packs/buildings/hospital/apply", tok, {"site_id": "hs1", "name": "Dar Al Shifa Hospital"})
            assert st == 200
            eq = [a["asset_id"] for a in await p.platform.store.run(p.platform.store.list_assets) if a.get("template") and a["asset_id"].startswith("hs1-")]
            f = int(time.time() * 1000) - 31 * DAY
            f -= f % MINUTE
            await p.platform.store.run(p.platform.store._x, "DELETE FROM uptime_minutes WHERE minute_ms < ?", (int(time.time() * 1000) - 2 * 3600_000,))
            await p.platform.store.run(replay, p.platform.store, p.platform.sitekit, "hs1", eq, f)
            await p.platform.sitekit.go_live("hs1", {"exceptions": "replayed month for GC.25", "at": f}, "platform")
            st, g = await call("GET", "/api/site-kit/gate8/hs1", tok)
            assert g["status"] == "ready", g["criteria"]
            st, g = await call("POST", "/api/site-kit/gate8/hs1/sign", tok, {"name": "Khaled", "customer": "Dr. Hany, Dar Al Shifa Hospital"})
            assert st == 200 and g["status"] == "passed"

            # the customer's people may not use the kit
            st, r = await call("PUT", "/api/tenants/gardens", tok, {"name": "Owners' association", "sites": ["gc"], "roots": ["gc"]})
            st, r = await call("POST", "/api/users", tok, {"username": "owners.admin", "name": "Owners admin", "password": PW, "tenant": "gardens",
                                                          "roles": [{"asset": "*", "role": "admin"}], "role": "viewer", "must_change_password": False})
            assert st == 201, r
            st, r = await call("POST", "/api/login", None, {"username": "owners.admin", "password": PW})
            cust = r["token"]
            for m, path in (("GET", "/api/site-kit/tag-lists"), ("GET", "/api/site-kit/commissioning/gc"), ("GET", "/api/site-kit/gate8/gc"),
                            ("GET", "/api/support/sites"), ("GET", "/api/support/link")):
                assert (await call(m, path, cust))[0] == 403, path
            return res, i
    res, i = asyncio.run(run())
    print(f"\n  tag mapping: {res['applied']} points applied ({res['renamed']} renamed); pump {i + 1} trip raised the pack's alarm; "
          "go-live with agreed exceptions; support bundle received; Gate 8 signed on the replayed hospital month")
