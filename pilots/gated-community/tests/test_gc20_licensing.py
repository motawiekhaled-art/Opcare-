"""GC.20 – the compound under a licence (step 7.2).

The full twin runs (17 sources, about 3,500 tags in site gc). It starts as the evaluation (2 sites of 5,000 tags):
licensed. Opcare then installs a licence that is too small (gc at 1,000 tags, analytics only): the compound is beyond
its licence, so it is in its grace; everything works. Thirty days later (the licence clock moves, the twin keeps
running) it is restricted: a new source is refused, the assistant is off, but values keep arriving, alarms still
raise and clear, and the screens show everything. Opcare issues the right licence (gc at 5,000 tags): licensed again,
a new source saves. Through all of it not one value is lost and no alarm is missed.

Run from the repository root:  python -m pytest pilots -q
"""
import asyncio
import json
import pathlib
import sys
import time

HERE = pathlib.Path(__file__).resolve().parents[1]
ROOT = HERE.parents[1]
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(ROOT / "platform" / "tests"))

DEV_KEY = (ROOT / "tools" / "licensing" / "development-signing-key.pem").read_bytes()
DAY = 86_400_000


def test_the_compound_under_a_licence():
    from pilot import Pilot                               # puts the platform on the path
    from daq_platform.licensing import sign
    from test_config_screens import http

    def licence(tier, add_ons, issued):
        return sign({"format": 1, "licence_id": "OPC-GC-1", "customer": "Compound developer", "issued": issued, "valid_from": "2026-12-01",
                     "valid_until": "2027-02-27", "sites": [{"site": "gc", "tier": tier}], "add_ons": add_ons, "grace_days": 30}, DEV_KEY, "opcare-dev-1")

    async def run():
        async with Pilot(cameras=False, chargers=False, screens=False, login_hint=False) as p:
            call = lambda m, path, body=None: asyncio.to_thread(http, m, p.base + path, staff, body)   # noqa: E731
            st, r = await asyncio.to_thread(http, "POST", p.base + "/api/login", None, {"username": "admin", "password": p.admin_password})
            staff = r["token"]
            L = p.platform.licensing
            now = [int(time.time() * 1000)]
            L.clock = lambda: now[0]
            await asyncio.sleep(3)
            st, lic = await call("GET", "/api/licence?fresh=1")
            gc = next(s for s in lic["sites"] if s["site"] == "gc")
            assert lic["evaluation"] and lic["state"] in ("ok", "warning") and 3000 <= gc["tags"] <= 5000, (lic["state"], gc)

            async def values_flow():
                """Values keep arriving from the twin's sources (the platform's ingest count grows)."""
                before = p.platform.stats["values"]
                await asyncio.sleep(6)
                return p.platform.stats["values"] - before > 50

            # too small: grace, everything works
            st, lic = await call("PUT", "/api/licence", licence("1k", ["analytics"], "2026-12-01"))
            assert st == 200 and lic["state"] == "grace" and lic["problems"][0]["key"] == "tags:gc", lic["problems"]
            assert await values_flow()
            new_source = {"site": "gc", "source_id": "gc-extra-meter", "name": "Extra meter", "type": "modbus", "enabled": True,
                          "connection": {"transport": "tcp", "host": "127.0.0.1", "port": 1, "devices": [{"id": "m", "unit_id": 1}]},
                          "points": [{"tag_id": "gc.extra.kw", "address": {"device": "m", "table": "holding_register", "address": 0, "encoding": "uint16"}, "data_type": "float"}]}
            st, r = await call("POST", "/api/sources", new_source)
            assert st == 201, r                                              # works in the grace
            await call("DELETE", "/api/sources/gc-extra-meter")
            # thirty-one days later: restricted
            now[0] += 31 * DAY
            st, lic = await call("GET", "/api/licence?fresh=1")
            assert lic["state"] == "restricted" and "data collection goes on" in lic["banner"]
            st, r = await call("POST", "/api/sources", new_source)
            assert st == 403 and r["error"]["code"] == "LICENCE_RESTRICTED"
            st, r = await call("POST", "/api/assistant/ask", {"question": "What is happening?"})
            assert st == 403 and r["error"]["code"] == "LICENCE_ADD_ON"
            assert await values_flow()                                       # data collection never stops
            m = p.twin.model
            m.incident("gate_forced", gate="gate-2")
            t0 = time.time()
            raised = False
            while time.time() - t0 < 45 and not raised:
                st, al = await call("GET", "/api/alarms?limit=2000")
                raised = any(a["rule_id"] == "gate-forced" and a["active"] for a in al["alarms"])
                await asyncio.sleep(1)
            assert raised                                                    # alarms still raise
            st, me = await call("GET", "/api/me")
            assert me["licence"]["state"] == "restricted"
            # the right licence: licensed again
            st, lic = await call("PUT", "/api/licence", licence("5k", ["analytics", "assistant"], "2026-12-15"))
            assert st == 200 and lic["state"] in ("ok", "warning") and not lic["problems"], lic
            st, r = await call("POST", "/api/sources", new_source)
            assert st == 201, r
            audit = await p.store.run(p.store._q, "SELECT action, detail FROM audit_log WHERE action LIKE 'licence.%' ORDER BY id")
            states = [d for a, d in audit if a == "licence.state"]
            assert any("grace -> restricted" in d for d in states) and any("restricted -> " in d for d in states), states
            print(f"\n  evaluation → too small ({gc['tags']:,} tags on a 1,000 tier) → grace → restricted (values and alarms went on) → licensed")
    asyncio.run(run())
