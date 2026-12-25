"""GC.26 – the v1.x update channel on the twin: Opcare publishes, the compound learns of it, the admin installs, the
updater backs up, installs or rolls back.

The twin's platform is both the compound's server and Opcare's support desk. Opcare publishes the stable feed
(1.0.0 and 1.0.1) and the preview feed (with 1.1.0-rc.1), signed with the development release key (the twin trusts it;
a customer's server never does). A changed feed is refused. The compound turns on remote support: at its first
heartbeat the desk names 1.0.1 and the compound checks the feed at once; the desk sees the site is behind. The admin
installs 1.0.1: the request waits for the host's updater, which checks the signature itself, backs up, pulls by digest,
restarts and finds the new version healthy (Docker is simulated: tests/test_updates.py FakeHost); the platform records
"Installed". A security release 1.0.2 raises the alarm "Security update available" on the compound; its install does
not come up healthy, and the updater rolls back to the previous version and the backup. An offline update file copied
into the incoming folder is checked and installable. The owners' association's administrator may not see updates.

Run from the repository root:  python -m pytest pilots -q
"""
import asyncio
import json
import os
import pathlib
import sys
import time

HERE = pathlib.Path(__file__).resolve().parents[1]
ROOT = HERE.parents[1]
for p in (HERE, ROOT / "platform" / "tests", ROOT / "platform", ROOT / "tools" / "release", ROOT / "deploy"):
    sys.path.insert(0, str(p))

PW = "Gc26-updates-2026"


def test_the_update_channel(tmp_path, monkeypatch):
    deploy = tmp_path / "deploy"
    (deploy / "updates" / "incoming").mkdir(parents=True)
    (deploy / "secrets").mkdir()
    (deploy / ".env").write_text("SITE=gc\nOPCARE_VERSION=1.0.0\nOPCARE_ALLOW_DEV_UPDATES=1\nOPCARE_UPDATE_SOURCE=online\n")
    monkeypatch.setenv("OPCARE_ALLOW_DEV_UPDATES", "1")
    # this scenario takes updates online too (a server with a registry token); customer servers default to offline
    # files only (test_updates.py::test_customer_servers_take_offline_files_only)
    monkeypatch.setenv("OPCARE_UPDATE_SOURCE", "online")
    monkeypatch.setenv("OPCARE_UPDATES_DIR", str(deploy / "updates"))
    monkeypatch.setenv("OPCARE_UPDATER", "compose")

    import opcare_release as rel
    import updater as upd_mod
    from pilot import Pilot
    from test_config_screens import http
    from test_updates import IMG, FakeHost, _images, feed

    async def wait_for(check, what, seconds=30):
        t0 = time.time()
        while time.time() - t0 < seconds:
            got = await check()
            if got:
                return got
            await asyncio.sleep(0.3)
        raise AssertionError(f"no {what} within {seconds} s")

    async def run():
        async with Pilot(cameras=False, chargers=False, login_hint=False) as p:
            call = lambda m, path, tok=None, body=None: asyncio.to_thread(http, m, p.base + path, tok, body)   # noqa: E731
            st, r = await call("POST", "/api/login", None, {"username": "admin", "password": p.admin_password})
            tok = r["token"]
            # Opcare publishes
            stable = feed("stable", "1.0.0", "1.0.1")
            assert (await call("PUT", "/api/updates/feeds/stable", tok, stable))[0] == 200
            assert (await call("PUT", "/api/updates/feeds/preview", tok, feed("preview", "1.0.0", "1.0.1", "1.1.0-rc.1")))[0] == 200
            changed = json.loads(json.dumps(stable))
            changed["feed"]["versions"][0]["images"]["platform"] = f"someone/else@sha256:{'f' * 64}"
            st, r = await call("PUT", "/api/updates/feeds/stable", tok, changed)
            assert st == 400 and "signature" in r["error"]["message"]
            # the compound's link to the desk: the first heartbeat brings 1.0.1
            st, reg = await call("POST", "/api/support/sites", tok, {"name": "Opcare Gardens", "customer": "The developer"})
            st, r = await call("PUT", "/api/support/link", tok, {"enabled": True, "url": p.base, "key_id": reg["key_id"], "key": reg["key"]})
            assert st == 200
            st, r = await call("POST", "/api/support/link/send", tok)
            assert st == 200 and r["ok"]
            st, u = await call("GET", "/api/updates", tok)
            assert u["current"] == "1.0.0" and [e["version"] for e in u["available"]] == ["1.0.1"] and u["development_feed"] and u["one_click"]
            st, r = await call("POST", "/api/support/link/send", tok)
            st, d = await call("GET", "/api/support/sites", tok)
            assert d["sites"][0]["behind"] and d["sites"][0]["channel"] == "stable"

            # install 1.0.1: the request, the host's updater, the result
            st, u = await call("POST", "/api/updates/install", tok, {"version": "1.0.1"})
            assert st == 200 and u["request"]["version"] == "1.0.1"
            host = FakeHost(deploy)
            res = upd_mod.Updater(deploy, host, wait_s=1, state=tmp_path / "state").run_once()
            assert res["status"] == "done", res
            assert any(c.startswith("docker pull ghcr.io/opcare/daq-platform@sha256:") for c in host.cmds)
            assert any(b.suffix == ".dump" for b in (tmp_path / "state" / "backups").iterdir())      # the updater's own folder
            assert not (deploy / "updates" / "backups").exists()

            async def recorded(status):
                _, u = await call("GET", "/api/updates", tok)
                return u if u["history"] and u["history"][-1]["status"] == status else None
            u = await wait_for(lambda: recorded("done"), "the update recorded as installed")
            assert u["history"][-1]["version"] == "1.0.1"

            # a security release: the alarm, then an install that does not come up
            (deploy / ".env").write_text("SITE=gc\nOPCARE_VERSION=1.0.1\nOPCARE_ALLOW_DEV_UPDATES=1\nOPCARE_UPDATE_SOURCE=online\n")
            monkeypatch.setenv("OPCARE_VERSION_OVERRIDE", "1.0.1")
            p.platform.updates.current = "1.0.1"                             # what the restarted platform would report
            assert (await call("PUT", "/api/updates/feeds/stable", tok, feed("stable", "1.0.0", "1.0.1", "1.0.2", security=("1.0.2",))))[0] == 200
            st, r = await call("POST", "/api/support/link/send", tok)
            st, u = await call("GET", "/api/updates", tok)
            assert [e["version"] for e in u["available"]] == ["1.0.2"] and u["available"][0]["security"]
            st, al = await call("GET", "/api/alarms?limit=50", tok)
            assert any(a["rule_id"] == "platform.security-update" and "1.0.2" in a["message"] for a in al["alarms"])
            st, u = await call("POST", "/api/updates/install", tok, {"version": "1.0.2"})
            assert st == 200
            host = FakeHost(deploy, good=("1.0.0", "1.0.1"))
            host.running = "1.0.1"
            host.images.update({"opcare/daq-platform:1.0.1": "id-p-1.0.1", "opcare/edge-agent:1.0.1": "id-e-1.0.1"})
            res = upd_mod.Updater(deploy, host, wait_s=1, state=tmp_path / "state").run_once()
            assert res["status"] == "rolled_back" and "OPCARE_VERSION=1.0.1" in (deploy / ".env").read_text() and host.running == "1.0.1"
            u = await wait_for(lambda: recorded("rolled_back"), "the roll back recorded")
            assert "did not come up healthy" in u["history"][-1]["detail"] and any("timescaledb_pre_restore" in c for c in host.cmds)

            # an offline update file for a closed site
            rel.package(_images(tmp_path), deploy / "updates" / "incoming" / "opcare-update-1.0.3.tar", rel.entry("1.0.3", summary="Offline", **IMG))
            st, u = await call("GET", "/api/updates", tok)
            o = next(x for x in u["offline"] if x["file"] == "opcare-update-1.0.3.tar")
            assert o["ok"] and o["version"] == "1.0.3" and o["upgrade"]

            # the customer's people may not see updates
            st, r = await call("PUT", "/api/tenants/gardens", tok, {"name": "Owners' association", "sites": ["gc"], "roots": ["gc"]})
            st, r = await call("POST", "/api/users", tok, {"username": "owners.admin", "name": "Owners admin", "password": PW, "tenant": "gardens",
                                                          "roles": [{"asset": "*", "role": "admin"}], "role": "viewer", "must_change_password": False})
            assert st == 201, r
            st, r = await call("POST", "/api/login", None, {"username": "owners.admin", "password": PW})
            for m, path in (("GET", "/api/updates"), ("POST", "/api/updates/check"), ("POST", "/api/updates/install")):
                assert (await call(m, path, r["token"], {} if m == "POST" else None))[0] == 403, path
    asyncio.run(run())
