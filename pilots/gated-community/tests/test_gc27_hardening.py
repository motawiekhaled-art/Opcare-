"""GC.27 – hardening before customers (roadmap step 9.0) on the twin.

The twin's platform is both the compound's server and Opcare's support desk, with a data key (as setup.py writes on a
real server). The compound links to the desk: the site key is sealed in the desk's database and in the compound's own
settings, never stored in plain. Opcare gives the compound a new key while it keeps sending: heartbeats go on with the
old key until the compound's admin enters the new one, then the old key stops. The desk's status shows every site,
which are silent and which versions they run. (Renames that keep every binding: platform/tests/test_hardening.py, on a
tower whose contractor named the tags his own way; the twin's tags already carry the pack's names.)

Run from the repository root:  python -m pytest pilots -q
"""
import asyncio
import json
import pathlib
import sys

HERE = pathlib.Path(__file__).resolve().parents[1]
ROOT = HERE.parents[1]
for p in (HERE, ROOT / "platform" / "tests", ROOT / "platform"):
    sys.path.insert(0, str(p))


def test_hardening_on_the_twin(monkeypatch):
    from daq_platform.vault import new_key
    monkeypatch.setenv("OPCARE_DATA_KEY", new_key())
    from pilot import Pilot
    from test_config_screens import http

    async def run():
        async with Pilot(cameras=False, chargers=False, login_hint=False) as p:
            call = lambda m, path, tok=None, body=None: asyncio.to_thread(http, m, p.base + path, tok, body)   # noqa: E731
            st, r = await call("POST", "/api/login", None, {"username": "admin", "password": p.admin_password})
            tok = r["token"]
            # the link: the key sealed on both sides
            st, reg = await call("POST", "/api/support/sites", tok, {"name": "Opcare Gardens", "customer": "The developer"})
            kid, key = reg["key_id"], reg["key"]
            st, r = await call("PUT", "/api/support/link", tok, {"enabled": True, "url": p.base, "key_id": kid, "key": key})
            assert st == 200
            st, r = await call("POST", "/api/support/link/send", tok)
            assert st == 200 and r["ok"], r
            desk_rec = await p.store.run(p.store.get_record, "support_site", kid)
            link = await p.store.run(p.store.get_setting, "support.link")
            assert key not in json.dumps(desk_rec) and key not in json.dumps(link)
            assert desk_rec["key"].startswith("v1:") and link["key"].startswith("v1:")
            # a new key while the compound keeps sending
            st, rot = await call("POST", f"/api/support/sites/{kid}/rotate-key", tok)
            assert st == 200 and rot["key"] != key
            st, r = await call("POST", "/api/support/link/send", tok)
            assert r["ok"], r                                                     # still on the old key: accepted
            st, r = await call("PUT", "/api/support/link", tok, {"key": rot["key"]})
            st, r = await call("POST", "/api/support/link/send", tok)
            assert r["ok"], r                                                     # the new key
            rec = await p.store.run(p.store.get_record, "support_site", kid)
            assert "old_key" not in rec                                           # the old key stopped once the new one arrived
            # the desk at a glance
            st, ds = await call("GET", "/api/support/desk-status", tok)
            assert st == 200 and ds["sites"] == 1 and ds["ok"] and ds["by_state"].get("silent", 0) == 0
            assert ds["data_key"] and ds["keys_in_plain"] == 0 and any("Opcare Gardens" in names for names in ds["versions"].values())
    asyncio.run(run())
