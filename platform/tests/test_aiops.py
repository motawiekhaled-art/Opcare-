"""AI operations (roadmap step 9.3): rule-based drafts for alarm bursts, the shift handover, work orders and energy and
pump schedules; a person approves each; the model only rewrites, and its numbers must be in the facts; the assistant's
model falls back from the cloud to the site's own server (and back).

Run from the repository root:  python -m pytest platform/tests/test_aiops.py -q
"""
import asyncio
import pathlib
import sys
import time

ROOT = pathlib.Path(__file__).resolve().parents[2]
for p in ("platform", "edge", "connectors/sdk-python"):
    sys.path.insert(0, str(ROOT / p))

import pytest  # noqa: E402

from daq_platform.assistant import FallbackModel, ModelError  # noqa: E402
from daq_platform.services import ApiError  # noqa: E402
from test_industry_packs import Stack  # noqa: E402

SMALL = {"neighbourhoods": 1, "villas_per_neighbourhood": 4, "substations": 1, "perimeter_zones": 1, "light_pillars": 1}


async def compound(s):
    st, r = await s.call("POST", "/api/industry-packs/buildings/compound/apply", body={"site_id": "c1", "name": "Palm Gardens", "answers": SMALL})
    assert st == 200, r


async def bind(s, asset, role, tag, source="ps1-plc", unit=None):
    await s.store.run(s.store._x, "INSERT INTO tags (tag_id, site_id, source_id, data_type, unit) VALUES (?, 'c1', ?, 'float', ?) ON CONFLICT (tag_id) DO NOTHING",
                      (tag, source, unit))
    await s.store.run(s.store._x, "INSERT INTO asset_tags (asset_id, role, tag_id) VALUES (?, ?, ?)", (asset, role, tag))


class Fake:
    name = "fake"

    def __init__(self, text=None, fail=False):
        self.text, self.fail, self.calls = text, fail, []

    async def step(self, system, history, tools):
        self.calls.append((system, history, tools))
        if self.fail:
            raise ModelError("connection refused")
        return {"text": self.text(history) if callable(self.text) else self.text, "calls": []}


def test_a_burst_of_bad_readings_from_one_source_is_triaged_as_lost_communication():
    async def run():
        async with Stack() as s:
            await compound(s)
            al, ao = s.platform.alarms, s.platform.aiops
            al.register_external({"rule_id": "t.bq", "name": "Bad reading", "priority": "medium", "condition": {"type": "bad_quality"}})
            eq = ["c1-ps1-p1", "c1-ps1-p2", "c1-ps1-p3", "c1-ps1-tank-1", "c1-ps1-tank-2", "c1-ps1-station"]
            for i, a in enumerate(eq):
                await bind(s, a, "power" if i < 3 else "level", f"c1.ps1.{a}.v")
                await al.raise_external("t.bq", f"c1.ps1.{a}.v", a, True, f"No reading from {a}")
            assert await ao.find_burst()
            made = await ao.scan()
            tri = [d for d in made if d["kind"] == "triage"]
            assert len(tri) == 1, made
            d = tri[0]
            assert d["status"] == "draft" and d["facts"]["cause"] == {"kind": "communication", "source": "ps1-plc", "alarms": 6}, d["facts"]
            assert "Communication with source ps1-plc was lost" in d["text"] and "انقطع الاتصال بالمصدر ps1-plc" in d["text_ar"]
            assert d["model"] is None and d["text"] == d["rule_text"]                      # no model: the rule text
            assert set(d["asset_ids"]) == set(eq)
            # the same burst does not make a second draft
            assert [x for x in await ao.scan() if x["kind"] == "triage"] == []
            # nothing happens until a person approves: a viewer cannot, an operator can, once
            assert all(not a["acked"] for a in al.alarms.values())
            assert (await s.call("POST", f"/api/aiops/drafts/{d['draft_id']}/approve", "t-view", {"ack": True}))[0] == 403
            st, r = await s.call("POST", f"/api/aiops/drafts/{d['draft_id']}/approve", "t-op", {"ack": True})
            assert st == 200 and r["status"] == "approved" and r["decided_by"] == "op" and r["result"] == {"acknowledged": 6}, r
            assert all(a["acked"] for a in al.alarms.values())
            assert (await s.call("POST", f"/api/aiops/drafts/{d['draft_id']}/approve", "t-op", {}))[0] == 409
            st, lst = await s.call("GET", "/api/aiops/drafts?kind=triage", "t-view")
            assert [x["draft_id"] for x in lst["drafts"]] == [d["draft_id"]] and lst["settings"]["model_ready"] is False
    asyncio.run(run())


def test_power_loss_and_first_upstream_causes():
    async def run():
        async with Stack() as s:
            await compound(s)
            ao = s.platform.aiops
            t0 = int(time.time() * 1000) - 600_000

            def row(i, msg, asset, rule="t.x"):
                return {"id": i, "ts": t0 + i * 30_000, "ts_ms": t0 + i * 30_000, "alarm_id": f"{rule}|{i}", "rule_id": rule, "tag_id": None,
                        "asset_id": asset, "priority": "high", "event": "active", "message": msg}
            rows = [row(1, "Pump P-1 stopped", "c1-ps1-p1"), row(2, "Transformer T1 breaker tripped", "c1-ss1-t1"), row(3, "Pump P-2 stopped", "c1-ps1-p2"),
                    row(4, "Tank 1 level low", "c1-ps1-tank-1"), row(5, "Pump P-3 stopped", "c1-ps1-p3")]
            d = await ao.triage("op", rows=rows)
            assert d["facts"]["cause"]["kind"] == "power" and d["facts"]["cause"]["alarm"] == "Transformer T1 breaker tripped", d["facts"]
            assert "generator" in d["text"]
            rows = [row(1, "Station flow low", "c1-ps1-station"), row(2, "Pump P-1 stopped", "c1-ps1-p1"), row(3, "Pump P-2 stopped", "c1-ps1-p2"),
                    row(4, "Tank 1 level low", "c1-ps1-tank-1"), row(5, "Pump P-3 stopped", "c1-ps1-p3")]
            d = await ao.triage("op", rows=rows)
            c = d["facts"]["cause"]
            assert c["kind"] == "first" and c["asset_id"] == "c1-ps1-station" and c["alarm"] == "Station flow low", c
            with pytest.raises(ApiError) as e:                                            # no burst now
                await ao.triage("op")
            assert e.value.code == "NO_BURST"
    asyncio.run(run())


def test_the_shift_handover_is_written_to_the_logbook_when_approved():
    async def run():
        async with Stack() as s:
            await compound(s)
            al = s.platform.alarms
            await s.call("PUT", "/api/production/settings", "t-admin", {"areas": [{"area_id": "ops", "name": "Operations", "name_ar": "التشغيل",
                                                                                 "shifts": [{"name": "Day", "from": "07:00", "to": "19:00"},
                                                                                            {"name": "Night", "from": "19:00", "to": "07:00"}]}]})
            al.register_external({"rule_id": "t.p", "name": "Pump tripped", "priority": "high"})
            await al.raise_external("t.p", "p1", "c1-ps1-p1", True, "Booster pump P-1 tripped")
            st, w = await s.call("POST", "/api/work-orders", "t-eng", {"title": "Check P-1", "asset_id": "c1-ps1-p1"})
            assert st == 201, w
            st, d = await s.call("POST", "/api/aiops/drafts", "t-op", {"kind": "handover", "area": "ops"})
            assert st == 201, d
            f = d["facts"]
            assert f["alarms_came_on"] == 1 and f["alarms_active_now"] == 1 and f["unacknowledged"] == 1 and f["work_orders_opened"] == 1, f
            assert "Booster pump P-1 tripped" in d["text"] and "تسليم الوردية" in d["text_ar"]
            # the operator edits the text, then approves: it is now an entry of the shift's logbook
            st, d2 = await s.call("PATCH", f"/api/aiops/drafts/{d['draft_id']}", "t-op", {"text": d["text"] + "\nP-1 to be checked by the morning shift."})
            assert st == 200 and d2["edited_by"] == "op"
            st, r = await s.call("POST", f"/api/aiops/drafts/{d['draft_id']}/approve", "t-op", {})
            assert st == 200 and r["result"]["area"] == "ops", r
            v = await s.platform.production.shift_view("ops")
            assert any("P-1 to be checked by the morning shift." in e["text"] and e["author"] == "op" for e in v["entries"]), v["entries"]
            # a handover with no area: approved, nothing written
            st, d3 = await s.call("POST", "/api/aiops/drafts", "t-op", {"kind": "handover"})
            st, r = await s.call("POST", f"/api/aiops/drafts/{d3['draft_id']}/reject", "t-op", {"reason": "not needed"})
            assert r["status"] == "rejected" and r["result"]["reason"] == "not needed"
            assert (await s.call("POST", "/api/aiops/drafts", "t-view", {"kind": "handover"}))[0] == 403
            assert (await s.call("POST", "/api/aiops/drafts", "t-op", {"kind": "poem"}))[0] == 400
    asyncio.run(run())


def test_a_standing_high_alarm_gets_a_work_order_draft():
    async def run():
        async with Stack() as s:
            await compound(s)
            al, ao = s.platform.alarms, s.platform.aiops
            al.register_external({"rule_id": "t.press", "name": "Pressure low", "priority": "high"})
            await al.raise_external("t.press", "hdr", "c1-ps1-station", True, "Header pressure low")
            aid = "t.press|hdr"
            assert [d for d in await ao.scan() if d["kind"] == "work_order"] == []        # not standing yet
            al.alarms[aid]["activated_ms"] -= 45 * 60_000
            made = [d for d in await ao.scan() if d["kind"] == "work_order"]
            assert len(made) == 1
            d = made[0]
            assert d["title"].startswith("Check the pressure and its cause") and d["facts"]["trade"] == "mechanical" and d["facts"]["active_minutes"] >= 45
            assert "فحص الضغط وسببه" in d["text_ar"] and d["wo"]["priority"] == "high"
            assert [x for x in await ao.scan() if x["kind"] == "work_order"] == []          # one draft per alarm
            st, r = await s.call("POST", f"/api/aiops/drafts/{d['draft_id']}/approve", "t-op", {"assignee": "tech.ali"})
            assert st == 200, r
            st, wo = await s.call("GET", f"/api/work-orders/{r['result']['work_order']}", "t-eng")
            assert wo["alarm_id"] == aid and wo["assignee"] == "tech.ali" and wo["asset_id"] == "c1-ps1-station" and wo["link"] == {"ai_draft": d["draft_id"]}, wo
            # a work order is open for it now: no new draft, and asking for one is refused
            assert (await s.call("POST", "/api/aiops/drafts", "t-op", {"kind": "work_order", "alarm_id": aid}))[0] == 409
            assert (await s.call("POST", "/api/aiops/drafts", "t-op", {"kind": "work_order", "alarm_id": "nope"}))[0] == 404
    asyncio.run(run())


def test_the_pump_schedule_moves_energy_out_of_the_peak_and_an_engineer_approves_it():
    async def run():
        async with Stack() as s:
            await compound(s)
            ao = s.platform.aiops
            assert (await s.call("POST", "/api/aiops/drafts", "t-eng", {"kind": "schedule"}))[0] == 409          # no TOU tariff
            s.platform.energy.tariffs["tou-test"] = {"tariff_id": "tou-test", "name": "TOU test", "utility": "electricity", "currency": "EGP",
                                                     "classes": [{"up_to": None, "price": 2.30}],
                                                     "tou": {"periods": [{"name": "Peak", "from": "17:00", "to": "22:00", "price": 3.45}],
                                                             "default_name": "Off-peak", "default_price": 2.30}}
            assert (await s.call("POST", "/api/aiops/drafts", "t-eng", {"kind": "schedule"}))[0] == 409          # no power data
            await bind(s, "c1-ps1-p1", "power", "c1.ps1.p1.kw", unit="kW")
            now = int(time.time() * 1000)
            end = now - now % 3600_000
            rows = [("c1.ps1.p1.kw", b, 1, 30.0, 30.0, 30.0, b, 30.0, b, 30.0) for b in range(end - 8 * 86_400_000, end, 3600_000)]
            await s.store.run(lambda: s.store._x("""INSERT INTO rollup_1h (tag_id, bucket_ms, n, sum, min, max, first_ts, first_v, last_ts, last_v)
                                                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""", many=rows))
            assert (await s.call("POST", "/api/aiops/drafts", "t-op", {"kind": "schedule"}))[0] == 403            # an engineer asks
            st, d = await s.call("POST", "/api/aiops/drafts", "t-eng", {"kind": "schedule"})
            assert st == 201, d
            it = d["items"][0]
            # 5 peak hours at 30 kW = 150 kWh a day; 80 % moves = 120 kWh; 120 x (3.45 - 2.30) x 30 = 4,140 EGP a month
            assert it["peak_kwh_day"] == 150.0 and it["move_kwh_day"] == 120.0 and it["saving_month"] == 4140, it
            assert d["facts"]["saving_month_total"] == 4140 and "4,140 EGP a month" in d["text"] and "does not write to the equipment" in d["text"]
            assert (await s.call("POST", f"/api/aiops/drafts/{d['draft_id']}/approve", "t-op", {}))[0] == 403
            st, r = await s.call("POST", f"/api/aiops/drafts/{d['draft_id']}/approve", "t-eng", {})
            assert st == 200 and r["result"]["work_order"], r
            await ao.stop()
    asyncio.run(run())


def test_the_model_rewrites_only_with_the_facts_numbers():
    async def run():
        async with Stack() as s:
            await compound(s)
            al, ao, asst = s.platform.alarms, s.platform.aiops, s.platform.assistant
            al.register_external({"rule_id": "t.p", "name": "Pump tripped", "priority": "high"})
            await al.raise_external("t.p", "p1", "c1-ps1-p1", True, "Booster pump P-1 tripped")
            good = Fake(lambda h: "Shift handover\nOne alarm came on and 1 is still active; 1 work order is open now.")
            asst.model_override = good
            d = await ao.handover("op")
            assert d["model"] == "fake" and d["text"].startswith("Shift handover\nOne alarm") and d["rule_text"] != d["text"] and d["model_note"] is None
            assert good.calls[0][2] == [] and "FACTS" in good.calls[0][1][0]["text"]       # no tools, the facts given
            asst.model_override = Fake("Shift handover: 37 alarms came on.")
            d = await ao.handover("op")
            assert d["model"] is None and d["text"] == d["rule_text"] and "37" in d["model_note"], d["model_note"]
            asst.model_override = Fake(fail=True)
            d = await ao.handover("op")
            assert d["text"] == d["rule_text"] and "could not be reached" in d["model_note"]
            # turned off: no call
            off = Fake("x")
            asst.model_override = off
            st, r = await s.call("PUT", "/api/aiops/settings", "t-admin", {"polish": False})
            assert st == 200 and r["polish"] is False
            await ao.handover("op")
            assert off.calls == []
            assert (await s.call("PUT", "/api/aiops/settings", "t-op", {"polish": True}))[0] == 403
    asyncio.run(run())


def test_the_model_falls_back_from_the_cloud_to_the_sites_server():
    async def run():
        main, back = Fake(fail=True), Fake("from the site's server")
        main.name, back.name = "claude", "local"
        m = FallbackModel(main, back)
        r = await m.step("s", [{"role": "user", "text": "q"}], [])
        assert r["text"] == "from the site's server" and m.used == "local" and len(main.calls) == 1
        main.fail, main.text = False, "from the cloud"
        r = await m.step("s", [{"role": "user", "text": "q"}], [])
        assert r["text"] == "from the cloud" and m.used == "claude"
        back.fail, main.fail = True, True
        with pytest.raises(ModelError):
            await m.step("s", [], [])
        async with Stack() as s:
            asst = s.platform.assistant
            s.platform.read_secret = lambda k: "sk-test" if k == "claude-key" else None
            st, r = await s.call("PUT", "/api/assistant/settings", "t-admin", {"enabled": True, "provider": "anthropic", "api_key_secret": "claude-key",
                                                                              "fallback": {"provider": "openai", "base_url": "http://10.0.0.5:8000/v1", "model": "qwen"}})
            assert st == 200 and r["ready"] and "fallback" in r["model_name"] and r["fallback"]["base_url"] == "http://10.0.0.5:8000/v1", r
            assert isinstance(asst.model(), FallbackModel)
            assert (await s.call("PUT", "/api/assistant/settings", "t-admin", {"fallback": {"provider": "x"}}))[0] == 400
            assert (await s.call("PUT", "/api/assistant/settings", "t-admin", {"fallback": {"provider": "openai", "base_url": "ftp://x"}}))[0] == 400
            st, r = await s.call("PUT", "/api/assistant/settings", "t-admin", {"fallback": None})
            assert "fallback" not in r and not isinstance(asst.model(), FallbackModel)
            # the cloud key missing (a closed site): the site's server alone
            await s.call("PUT", "/api/assistant/settings", "t-admin", {"api_key_secret": "", "fallback": {"provider": "openai", "base_url": "http://10.0.0.5:8000/v1", "model": "qwen"}})
            m = asst.model()
            assert m is not None and not isinstance(m, FallbackModel) and m.name == "openai:qwen", getattr(m, "name", None)
    asyncio.run(run())


def test_customer_accounts_do_not_reach_ai_operations():
    async def run():
        async with Stack() as s:
            st, r = await s.call("GET", "/api/aiops/drafts", None)
            assert st == 401
    asyncio.run(run())

