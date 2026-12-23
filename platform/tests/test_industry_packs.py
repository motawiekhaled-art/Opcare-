"""Industry packs (roadmap step 8.1): the Buildings & compounds pack through the HTTP API, on an empty platform.

The catalogue lists four building types with their questions; bad answers are refused with every error; the plan for each
type has the expected areas, equipment, rules, plans, screens, reports and energy indicators; applying makes them and a
second apply makes nothing; a rule the site already has for the same template role is kept, not duplicated; the
"assets per villa" indicator counts only the site's own villas; viewers and operators may not apply a pack.

Run from the repository root:  python -m pytest platform/tests/test_industry_packs.py -q
"""
import asyncio
import pathlib
import sys

ROOT = pathlib.Path(__file__).resolve().parents[2]
for p in ("platform", "edge", "connectors/sdk-python"):
    sys.path.insert(0, str(ROOT / p))

import uvicorn  # noqa: E402

from daq_platform.api import create_app  # noqa: E402
from daq_platform.bus import InMemoryBus  # noqa: E402
from daq_platform.industry import TYPES, IndustryPacks, alarm_rules, maintenance_plans, template_screens  # noqa: E402
from daq_platform.templates import load_packs  # noqa: E402
from daq_platform.services import Platform  # noqa: E402
from daq_platform.store import Store  # noqa: E402
from test_config_screens import VALIDATOR, free_port, http  # noqa: E402

TOKENS = {"t-view": {"user": "viewer", "role": "viewer"}, "t-op": {"user": "op", "role": "operator"},
          "t-eng": {"user": "eng", "role": "engineer"}, "t-admin": {"user": "boss", "role": "admin"}}


class Stack:
    async def __aenter__(self):
        self.bus, self.store = InMemoryBus(), Store("sqlite://:memory:")
        self.platform = Platform(self.store, self.bus, VALIDATOR, available_types={"modbus"})
        await self.platform.start()
        self.port = free_port()
        self.server = uvicorn.Server(uvicorn.Config(create_app(self.platform, TOKENS), host="127.0.0.1", port=self.port, log_level="error"))
        self.srv = asyncio.create_task(self.server.serve())
        while not self.server.started:
            await asyncio.sleep(0.05)
        self.base = f"http://127.0.0.1:{self.port}"
        return self

    async def __aexit__(self, *exc):
        self.server.should_exit = True
        await asyncio.gather(self.srv, return_exceptions=True)
        await self.platform.stop()
        self.store.close()

    async def call(self, method, path, token="t-eng", body=None):
        return await asyncio.to_thread(http, method, self.base + path, token, body)


def test_the_pack_only_uses_templates_and_roles_that_exist():
    packs = load_packs()
    for r in alarm_rules():
        tpl = packs[r["target"]["template"]]
        assert r["target"]["role"] in {x["role"] for x in tpl["roles"]}, r["rule_id"]
        assert r["name"] and r["name_ar"] and r["rule_id"].startswith("bld-")
    assert len({r["rule_id"] for r in alarm_rules()}) == len(alarm_rules()) >= 30
    for p in maintenance_plans():
        assert p["applies_to"]["template"] in packs and p["plan_id"].startswith("bld-") and p["name_ar"]
    for s in template_screens():
        assert s["template"] in packs
    for kind, t in TYPES.items():
        assert t["name"] and t["name_ar"] and t["questions"]
        for q in t["questions"]:
            assert q["label_ar"] and q["min"] <= q["default"] <= q["max"], (kind, q["key"])


def test_plans_for_each_building_type():
    ip = IndustryPacks(None, None)
    counts = {}
    for kind, site in (("compound", "gc"), ("tower", "tw1"), ("mall", "ml1"), ("hospital", "hs1")):
        pl = ip.plan(kind, {"site_id": site, "name": f"{kind} one"})
        ids = [x["asset_id"] for x in pl["hierarchy"] + pl["equipment"]]
        assert len(ids) == len(set(ids)) and all(i == site or i.startswith(site + "-") for i in ids)
        assert all(e["prefix"].startswith(site + ".") and e["prefix"].endswith(".") for e in pl["equipment"])
        assert {s["screen_id"] for s in pl["screens"]} >= {f"{site}-overview"} and [r["report_id"] for r in pl["reports"]] == [f"{site}-daily", f"{site}-monthly"]
        assert pl["enpis"] == []                                             # no main meter given
        counts[kind] = len(pl["equipment"])
    assert counts == {"compound": 349, "tower": 36, "mall": 224, "hospital": 84}, counts
    gc = ip.plan("compound", {"site_id": "gc", "name": "Gardens", "answers": {"neighbourhoods": 2, "villas_per_neighbourhood": 10}})
    assert sum(1 for e in gc["equipment"] if e["template"] == "villa") == 20
    assert {e["prefix"] for e in gc["equipment"] if e["asset_id"] == "gc-villa-a001"} == {"gc.zone-a.a001."}
    hs = ip.plan("hospital", {"site_id": "hs1", "name": "H", "main_meter_tag": "hs1.power.main.energy"})
    assert [e["enpi_id"] for e in hs["enpis"]] == ["hs1-kwh-per-m2", "hs1-kwh-per-bed"]


def test_bad_answers_are_refused_with_every_error():
    async def run():
        async with Stack() as s:
            st, r = await s.call("GET", "/api/industry-packs")
            assert st == 200 and [t["type"] for t in r["packs"][0]["types"]] == ["compound", "tower", "mall", "hospital"]
            st, r = await s.call("POST", "/api/industry-packs/buildings/compound/preview",
                                 body={"site_id": "Bad Site", "name": "", "answers": {"neighbourhoods": 99, "villas_per_neighbourhood": "many"}})
            assert st == 422 and r["error"]["code"] == "PACK_INVALID"
            errs = " | ".join(r["error"]["details"])
            for word in ("site_id", "name", "answers/neighbourhoods", "answers/villas_per_neighbourhood"):
                assert word in errs, errs
            st, r = await s.call("POST", "/api/industry-packs/buildings/castle/preview", body={"site_id": "x", "name": "x"})
            assert st == 404
            st, r = await s.call("POST", "/api/industry-packs/hotels/tower/preview", body={"site_id": "x", "name": "x"})
            assert st == 404
            for tok in ("t-view", "t-op"):
                st, _ = await s.call("POST", "/api/industry-packs/buildings/tower/apply", tok, {"site_id": "tw1", "name": "Tower"})
                assert st == 403
            st, _ = await s.call("GET", "/api/industry-packs", "t-view")
            assert st == 403
    asyncio.run(run())


def test_apply_is_idempotent_and_keeps_rules_the_site_already_has():
    async def run():
        async with Stack() as s:
            # a rule the customer already made on chillers' supply temperature: the pack keeps it, does not add a second one
            mine = next(r for r in alarm_rules() if r["target"]["template"] == "water-chiller")
            st, r = await s.call("POST", "/api/alarm-rules", body={**mine, "rule_id": "my-chiller", "name": "My chiller rule"})
            assert st in (200, 201), r
            body = {"site_id": "tw1", "name": "Nile Tower", "name_ar": "برج النيل", "answers": {"floors": 4}, "main_meter_tag": "tw1.power.main.energy"}
            st, pv = await s.call("POST", "/api/industry-packs/buildings/tower/preview", body=body)
            assert st == 200 and pv["exists"] is False and pv["assets_existing"] == 0 and pv["equipment"] > 0
            st, r = await s.call("POST", "/api/industry-packs/buildings/tower/apply", body=body)
            assert st == 200, r
            m, k = r["made"], r["kept"]
            assert m["equipment"] == pv["equipment"] and m["areas"] == pv["areas"] and k["equipment"] == 0
            assert "my-chiller" in k["rules"] and mine["rule_id"] not in m["rules"]
            assert m["enpis"] == ["tw1-kwh-per-m2"] and set(m["reports"]) == {"tw1-daily", "tw1-monthly"} and "tw1-overview" in m["screens"]
            st, a = await s.call("GET", "/api/assets/tw1")
            assert st == 200 and a["name_ar"] == "برج النيل"
            st, again = await s.call("POST", "/api/industry-packs/buildings/tower/apply", body=body)
            assert st == 200
            assert again["made"]["equipment"] == again["made"]["areas"] == 0
            assert not any(again["made"][x] for x in ("rules", "plans", "screens", "reports", "enpis"))
            st, pv = await s.call("POST", "/api/industry-packs/buildings/tower/preview", body=body)
            assert pv["exists"] is True and pv["assets_existing"] == pv["equipment"] + pv["areas"] + 1
            st, audit = await s.call("GET", "/api/audit?limit=50", "t-admin")
            assert st == 200 and "pack.apply" in str(audit)
    asyncio.run(run())


def test_villas_are_counted_per_site():
    async def run():
        async with Stack() as s:
            for site, n in (("ca", 3), ("cb", 5)):
                st, r = await s.call("POST", "/api/industry-packs/buildings/compound/apply", body={
                    "site_id": site, "name": site, "main_meter_tag": f"{site}.power.main.energy",
                    "answers": {"neighbourhoods": 1, "villas_per_neighbourhood": n}})
                assert st == 200 and f"{site}-kwh-per-villa" in r["made"]["enpis"], r
            perf = s.platform.performance
            for site, n in (("ca", 3), ("cb", 5)):
                src = perf.enpis[f"{site}-kwh-per-villa"]["denominator"][0]
                assert src["kind"] == "asset_count" and src["parent"] == site
                assert await perf._asset_count(src) == n
    asyncio.run(run())
