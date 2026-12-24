"""Hardening before customers (roadmap step 9.0): secrets sealed at rest, site keys rotated without losing a
heartbeat, renames that keep every binding, the support desk's status, and the restore drill.

Run from the repository root:  python -m pytest platform/tests/test_hardening.py -q
"""
import asyncio
import base64
import json
import pathlib
import sys
import time

ROOT = pathlib.Path(__file__).resolve().parents[2]
for p in ("platform", "edge", "connectors/sdk-python"):
    sys.path.insert(0, str(ROOT / p))

import pytest  # noqa: E402

from daq_platform.services import ApiError  # noqa: E402
from daq_platform.support import sign  # noqa: E402
from daq_platform.vault import Vault, VaultError, new_key  # noqa: E402

KEY = new_key()


def test_the_vault_seals_and_refuses_what_does_not_belong():
    v = Vault(base64.b64decode(KEY))
    s = v.seal("hunter2-site-key", "support_site:site-1")
    assert s.startswith("v1:") and "hunter2" not in s and v.open(s, "support_site:site-1") == "hunter2-site-key"
    assert v.seal(s, "support_site:site-1") == s                       # sealed once, never twice
    with pytest.raises(VaultError):
        v.open(s, "support_site:site-2")                               # copied to another record: does not open
    with pytest.raises(VaultError):
        Vault(base64.b64decode(new_key())).open(s, "support_site:site-1")   # another server's key
    with pytest.raises(VaultError):
        Vault(load=False).open(s, "support_site:site-1")               # sealed, but this run has no key
    plain = Vault(load=False)
    assert plain.plain and plain.seal("x", "p") == "x" and plain.open("legacy", "p") == "legacy"


def test_site_keys_are_sealed_and_rotate_without_a_lost_heartbeat(monkeypatch):
    monkeypatch.setenv("OPCARE_DATA_KEY", KEY)
    from test_industry_packs import Stack

    async def run():
        async with Stack() as s:
            sup = s.platform.support
            assert not sup.vault.plain
            st, reg = await s.call("POST", "/api/support/sites", "t-admin", {"name": "Opcare Gardens"})
            kid, key = reg["key_id"], reg["key"]
            raw = await s.store.run(s.store.get_record, "support_site", kid)
            assert raw["key"].startswith("v1:") and key not in json.dumps(raw)          # not in the database
            now = int(time.time() * 1000)

            async def beat(k, t):
                body = json.dumps({"health": {"t": t}}).encode()
                return await sup.desk_heartbeat(kid, sign(k, body, t, ""), body, str(t))
            assert (await beat(key, now - 5000))["ok"]
            # a new key: the old one keeps working until the site uses the new one
            assert (await s.call("POST", f"/api/support/sites/{kid}/rotate-key", "t-eng"))[0] == 403
            st, rot = await s.call("POST", f"/api/support/sites/{kid}/rotate-key", "t-admin")
            assert st == 200 and rot["key"] != key and rot["old_key_until"] > now
            st, d = await s.call("GET", "/api/support/sites", "t-admin")
            site = next(x for x in d["sites"] if x["key_id"] == kid)
            assert site["key_sealed"] and site["old_key_until"] and "key" not in site and rot["key"] not in json.dumps(d)
            assert (await beat(key, now - 4000))["ok"]                                   # the site has not changed yet
            assert (await beat(rot["key"], now - 3000))["ok"]                            # now it has
            with pytest.raises(ApiError) as e:
                await beat(key, now - 2000)                                              # the old key stopped
            assert e.value.status == 401
            # an old key whose 7 days have run out is refused even if the site never switched
            st, rot2 = await s.call("POST", f"/api/support/sites/{kid}/rotate-key", "t-admin")
            rec = await s.store.run(s.store.get_record, "support_site", kid)
            rec["old_key_until"] = now - 1
            await s.store.run(s.store.save_record, "support_site", kid, None, rec)
            with pytest.raises(ApiError):
                await beat(rot["key"], now - 1000)
            assert (await beat(rot2["key"], now - 500))["ok"]
            audit = await s.store.run(s.store.audit_log, 50)
            assert any(a.get("action") == "support.site-rotate-key" for a in audit)
            # keys written before 9.0, in plain, are sealed at the next start, and still work
            legacy_key = "legacy-key-0123456789abcdefghij"
            await s.store.run(s.store.save_record, "support_site", "site-legacy", None,
                              {"key_id": "site-legacy", "name": "Old site", "key": legacy_key, "created": now, "by": "x", "history": [], "bundles": []})
            assert await sup.seal_desk_keys() == 1
            rec = await s.store.run(s.store.get_record, "support_site", "site-legacy")
            assert rec["key"].startswith("v1:")
            body = b'{"health": {}}'
            assert (await sup.desk_heartbeat("site-legacy", sign(legacy_key, body, now, ""), body, str(now)))["ok"]
            # the site's own copy of its key (the link) is sealed too
            st, r = await s.call("PUT", "/api/support/link", "t-admin", {"url": s.base, "key_id": kid, "key": rot2["key"]})
            assert st == 200
            saved = await s.store.run(s.store.get_setting, "support.link")
            assert saved["key"].startswith("v1:") and rot2["key"] not in json.dumps(saved)
            await sup.load()
            assert sup.key == rot2["key"]
    asyncio.run(run())


def test_a_rename_keeps_every_binding_or_undoes_itself(monkeypatch):
    """Review L10: a renamed tag takes its bindings along (none is left on a name that no longer exists), and when
    the equipment's bindings cannot be saved, its renames are put back in the source: all or nothing."""
    from test_industry_packs import Stack
    from test_site_kit import _source
    from daq_platform import assets as assets_mod

    async def run():
        async with Stack() as s:
            st, r = await s.call("POST", "/api/industry-packs/buildings/tower/apply", body={"site_id": "tw1", "name": "Nile Tower", "answers": {"floors": 2}})
            assert st == 200, r
            await _source(s, "tw-plc", [("tw1.plc.ch1-run", "bool"), ("tw1.plc.ch2-run", "bool"), ("tw1.plc.ch2-trip", "bool")])
            st, l = await s.call("POST", "/api/site-kit/tag-lists", body={"site": "tw1", "source_id": "tw-plc", "name": "From the source"})
            rows = {r["tag_id"]: r["i"] for r in l["rows"]}
            lid = l["list_id"]
            # the contractor's tag is first mapped to the wrong role, then renamed for the right one
            st, r = await s.call("POST", f"/api/site-kit/tag-lists/{lid}/apply",
                                 body={"rows": [{"i": rows["tw1.plc.ch1-run"], "asset_id": "tw1-chiller-1", "role": "alarm", "mode": "map"}]})
            assert r["applied"] == 1, r
            st, r = await s.call("POST", f"/api/site-kit/tag-lists/{lid}/apply",
                                 body={"rows": [{"i": rows["tw1.plc.ch1-run"], "asset_id": "tw1-chiller-1", "role": "running", "mode": "rename"}]})
            assert r["applied"] == 1 and r["renamed"] == 1, r
            st, a = await s.call("GET", "/api/assets/tw1-chiller-1")
            tags = {b["tag_id"] for b in a["tag_bindings"]}
            assert "tw1.plc.ch1-run" not in tags                         # nothing points at the old name any more
            st, cfg = await s.call("GET", "/api/sources/tw-plc")
            assert "tw1.plc.ch1-run" not in json.dumps(cfg)
            # the bindings of chiller 2 cannot be saved: its rename is undone, chiller 1's stays
            real = assets_mod.AssetService.update

            async def failing(self, aid, body, user):
                if aid == "tw1-chiller-2":
                    raise ApiError(422, "ASSET_INVALID", "simulated failure")
                return await real(self, aid, body, user)
            monkeypatch.setattr(assets_mod.AssetService, "update", failing)
            st, r = await s.call("POST", f"/api/site-kit/tag-lists/{lid}/apply",
                                 body={"rows": [{"i": rows["tw1.plc.ch2-run"], "asset_id": "tw1-chiller-2", "role": "running", "mode": "rename"}]})
            assert r["applied"] == 0 and r["renamed"] == 0 and "undone" in r["failed"][0]["why"], r
            st, cfg = await s.call("GET", "/api/sources/tw-plc")
            assert "tw1.plc.ch2-run" in json.dumps(cfg)                  # the source has its old name back
            monkeypatch.setattr(assets_mod.AssetService, "update", real)
    asyncio.run(run())


@pytest.mark.skipif(sys.platform == "win32", reason="the drill runs on the Linux server, as root")
def test_the_restore_drill_compares_and_never_touches_the_live_database(tmp_path):
    sys.path.insert(0, str(ROOT / "deploy"))
    import restore_drill
    import updater

    class Host(updater.Host):
        def __init__(self, deploy, restored):
            super().__init__(deploy)
            self.cmds, self.restored = [], restored

        def run(self, *cmd, out=None, stdin=None, check=True):
            c = " ".join(cmd)
            self.cmds.append(c)
            if "pg_dump" in c:
                out.write(b"PGDMP fake")
                return ""
            if "--list" in c:
                return "1; TABLE readings\n"
            if "-tAc" in c and ("count(*)" in c or "SELECT version" in c):
                db = cmd[cmd.index("-d") + 1]
                table = "schema_version" if "schema_version" in c else c.rsplit("FROM ", 1)[1].strip()
                live = {"schema_version": 17, "users": 3, "assets": 40, "audit_log": 25, "alarm_events": 4, "readings": 600}
                return f"{(live if db == 'opcare' else self.restored)[table]}\n"
            return ""

    full = {"schema_version": 17, "users": 3, "assets": 40, "audit_log": 25, "alarm_events": 4, "readings": 600}
    h = Host(tmp_path, full)
    res = restore_drill.Drill(tmp_path, h, state=tmp_path / "s1").run()
    assert res["passed"], res
    writes = [c for c in h.cmds if "pg_restore -U" in c or "DROP DATABASE" in c or "CREATE DATABASE" in c]
    assert writes and all("opcare_drill" in c for c in writes)                    # never the live database
    assert h.cmds[-1].endswith("DROP DATABASE IF EXISTS opcare_drill WITH (FORCE)")
    res = restore_drill.Drill(tmp_path, Host(tmp_path, {**full, "readings": 10, "schema_version": 16}), state=tmp_path / "s2").run()
    assert not res["passed"] and any("readings" in p for p in res["problems"]) and any("schema" in p for p in res["problems"])


def test_the_windows_service_stops_a_child_started_while_it_was_stopping(tmp_path, monkeypatch):
    """deploy/windows/opcare_service.py: a stop that comes while the runner is starting (or restarting) its child must
    still end that child, so the service stops within the time Windows allows (the CI restart timed out on this)."""
    import importlib.util
    import threading
    monkeypatch.setenv("PROGRAMDATA", str(tmp_path))
    spec = importlib.util.spec_from_file_location("opcare_service_t", ROOT / "deploy" / "windows" / "opcare_service.py")
    svc = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(svc)
    started = threading.Event()
    real_popen = svc.subprocess.Popen

    def slow_popen(*a, **k):                         # the stop arrives exactly while the child is being started
        started.set()
        time.sleep(0.3)
        return real_popen([sys.executable, "-c", "import time; time.sleep(60)"], stdout=k.get("stdout"), stderr=k.get("stderr"),
                          creationflags=k.get("creationflags", 0))      # its own group: Ctrl+Break reaches it alone
    monkeypatch.setattr(svc, "command", lambda which: (["x"], {}))
    monkeypatch.setattr(svc.subprocess, "Popen", slow_popen)
    r = svc.Runner("edge")
    t = threading.Thread(target=r.run, daemon=True)
    t.start()
    assert started.wait(5)
    t0 = time.time()
    r.stop()
    t.join(25)
    assert not t.is_alive() and time.time() - t0 < 25
    assert r.proc is None or r.proc.poll() is not None
