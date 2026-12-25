"""The v1.x update channel (roadmap step 8.3): signed feeds per channel, the desk that serves them, remote support's
hint, offline update files, the install request, and the host's updater with its backup and roll back.

Run from the repository root:  python -m pytest platform/tests/test_updates.py -q
"""
import asyncio
import io
import json
import pathlib
import os
import sys
import tarfile
import time

ROOT = pathlib.Path(__file__).resolve().parents[2]
for p in ("platform", "edge", "connectors/sdk-python", "tools/release", "deploy"):
    sys.path.insert(0, str(ROOT / p))

import pytest  # noqa: E402

import opcare_release as rel  # noqa: E402
import updater as upd_mod  # noqa: E402
from daq_platform import release_keys  # noqa: E402
from daq_platform.services import ApiError  # noqa: E402
from daq_platform.updates import newer, parse_version, verify_signed  # noqa: E402

D = "sha256:" + "a" * 64
IMG = {"platform_image": f"ghcr.io/opcare/daq-platform@{D}", "edge_image": f"ghcr.io/opcare/edge-agent@sha256:{'b' * 64}"}


def feed(channel, *versions, security=(), issued=None):
    f = None
    for v in versions:
        f = rel.add_to_feed(f, channel, rel.entry(v, summary=f"Opcare {v}", summary_ar=f"أوبكير {v}", security=v in security, **IMG))
    if issued:
        f["issued"] = issued
    return rel.sign(f, "feed")


def test_versions_keys_and_signatures(monkeypatch):
    assert newer("1.0.1", "1.0.0") and newer("1.1.0", "1.1.0-rc.2") and newer("1.1.0-rc.10", "1.1.0-rc.2") and not newer("1.0.0", "1.0.0")
    assert parse_version("2.0.0") > parse_version("1.99.99")
    with pytest.raises(ValueError):
        parse_version("v1.0")
    assert upd_mod.TRUSTED == release_keys.TRUSTED                       # the updater's copy of the keys
    doc = feed("stable", "1.0.1")
    monkeypatch.delenv("OPCARE_ALLOW_DEV_UPDATES", raising=False)
    with pytest.raises(ApiError) as e:
        verify_signed(doc)                                               # the development key: not on a customer's server
    assert "does not trust" in e.value.message
    with pytest.raises(upd_mod.Refused):
        upd_mod.verify(doc, "feed", allow_dev=False)
    monkeypatch.setenv("OPCARE_ALLOW_DEV_UPDATES", "1")
    f, kind = verify_signed(doc)
    assert kind == "development" and f["versions"][0]["version"] == "1.0.1" and upd_mod.verify(doc, "feed", True)
    bad = json.loads(json.dumps(doc))
    bad["feed"]["versions"][0]["images"]["platform"] = f"evil/image@sha256:{'c' * 64}"
    with pytest.raises(ApiError):
        verify_signed(bad)
    with pytest.raises(SystemExit):
        rel.add_to_feed(None, "stable", rel.entry("1.1.0-rc.1", **IMG))     # a preview is not stable
    with pytest.raises(ApiError):
        rel.entry("1.0.1", platform_image="ghcr.io/opcare/daq-platform:1.0.1", edge_image=IMG["edge_image"])   # not pinned
    with pytest.raises(SystemExit):
        rel.sign({"x": 1}, "feed", key_id="opcare-release-1")            # the production id without its key
    assert rel.check_keys("opcare-release-dev-1") == 1 and rel.check_keys("opcare-release-1") == 1   # no production key yet: no publishing


def test_check_keys_compares_the_secret_with_the_listed_key(monkeypatch):
    """A publishing run stops unless the signing secret is the private half of the production key both tables list."""
    import base64
    import daq_platform.release_keys as rk
    from cryptography.hazmat.primitives import serialization
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
    sys.path.insert(0, str(ROOT / "deploy"))
    import updater

    def pem(k):
        return k.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()).decode()
    good, other = Ed25519PrivateKey.generate(), Ed25519PrivateKey.generate()
    pub = base64.b64encode(good.public_key().public_bytes(serialization.Encoding.Raw, serialization.PublicFormat.Raw)).decode()
    table = {**rk.TRUSTED, "opcare-release-9": (pub, "production")}
    monkeypatch.setattr(rk, "TRUSTED", table)
    monkeypatch.setattr(updater, "TRUSTED", dict(table))
    monkeypatch.delenv("OPCARE_RELEASE_KEY", raising=False)
    assert rel.check_keys("opcare-release-9") == 1                     # no secret
    monkeypatch.setenv("OPCARE_RELEASE_KEY", pem(other))
    assert rel.check_keys("opcare-release-9") == 1                     # a secret, but not the listed key's
    monkeypatch.setenv("OPCARE_RELEASE_KEY", "not a key")
    assert rel.check_keys("opcare-release-9") == 1
    monkeypatch.setenv("OPCARE_RELEASE_KEY", pem(good))
    assert rel.check_keys("opcare-release-9") == 0


@pytest.fixture
def env(tmp_path, monkeypatch):
    monkeypatch.setenv("OPCARE_ALLOW_DEV_UPDATES", "1")
    monkeypatch.setenv("OPCARE_UPDATES_DIR", str(tmp_path))
    monkeypatch.setenv("OPCARE_UPDATER", "compose")
    monkeypatch.setenv("OPCARE_UPDATE_SOURCE", "online")              # Opcare's own servers; customers' are offline only
    (tmp_path / "incoming").mkdir()
    return tmp_path


def test_feed_from_the_desk_install_request_and_result(env):
    from test_industry_packs import Stack

    async def run():
        async with Stack() as s:
            st, r = await s.call("GET", "/api/updates", "t-admin")
            assert st == 200 and r["current"] == "1.0.0" and r["available"] == [] and r["one_click"]
            assert (await s.call("GET", "/api/updates", "t-eng"))[0] == 403
            st, r = await s.call("POST", "/api/updates/check", "t-admin")
            assert st == 409                                                 # no address and no remote support
            # Opcare's desk (the same platform here) publishes the feeds
            stable, preview = feed("stable", "1.0.0", "1.0.1", security=("1.0.1",)), feed("preview", "1.0.0", "1.0.1", "1.1.0-rc.1")
            assert (await s.call("PUT", "/api/updates/feeds/stable", "t-eng", stable))[0] == 403
            st, r = await s.call("PUT", "/api/updates/feeds/stable", "t-admin", preview)
            assert st == 400                                                 # a preview feed on the stable channel
            tampered = json.loads(json.dumps(stable))
            tampered["feed"]["versions"][0]["summary"] = "changed"
            assert (await s.call("PUT", "/api/updates/feeds/stable", "t-admin", tampered))[0] == 400
            st, r = await s.call("PUT", "/api/updates/feeds/stable", "t-admin", stable)
            assert st == 200 and r["latest"] == "1.0.1" and r["kind"] == "development"
            assert (await s.call("PUT", "/api/updates/feeds/preview", "t-admin", preview))[0] == 200
            st, r = await s.call("PUT", "/api/updates/feeds/stable", "t-admin", feed("stable", "1.0.0", issued="2026-01-01T00:00:00Z"))
            assert st == 409                                                 # older than the published one
            st, r = await s.call("GET", "/api/updates/feeds/stable", None)    # public, no account
            assert st == 200 and r["feed"]["channel"] == "stable"
            # the site checks the feed
            st, r = await s.call("PUT", "/api/updates", "t-admin", {"feed_url": s.base + "/api/updates/feeds/stable"})
            assert st == 200
            st, r = await s.call("POST", "/api/updates/check", "t-admin")
            assert st == 200 and not r["error"] and [e["version"] for e in r["available"]] == ["1.0.1"] and r["available"][0]["security"]
            sec = [a for a in s.platform.alarms.alarms.values() if a["rule_id"] == "platform.security-update" and a["active"]]
            assert sec and "1.0.1" in sec[0]["message"]
            # an older feed replayed later is refused
            old = feed("stable", "1.0.0", issued="2026-01-01T00:00:00Z")
            with pytest.raises(ApiError) as e:
                await s.platform.updates.accept_feed(old)
            assert "before the one already seen" in e.value.message
            # the preview channel sees the candidate: it is the server's choice (deploy/.env), not a setting
            st, r = await s.call("PUT", "/api/updates", "t-admin", {"channel": "preview", "feed_url": s.base + "/api/updates/feeds/preview"})
            assert st == 409 and "OPCARE_UPDATE_CHANNEL=preview" in r["error"]["message"]
            s.platform.updates.server_channel = "preview"                  # as after OPCARE_UPDATE_CHANNEL=preview and a restart
            st, r = await s.call("PUT", "/api/updates", "t-admin", {"channel": "preview", "feed_url": s.base + "/api/updates/feeds/preview"})
            st, r = await s.call("POST", "/api/updates/check", "t-admin")
            assert [e["version"] for e in r["available"]] == ["1.1.0-rc.1", "1.0.1"]
            s.platform.updates.server_channel = "stable"
            st, r = await s.call("PUT", "/api/updates", "t-admin", {"channel": "stable", "feed_url": s.base + "/api/updates/feeds/stable"})
            st, r = await s.call("POST", "/api/updates/check", "t-admin")
            # install: the request for the host's updater, with the signed feed
            assert (await s.call("POST", "/api/updates/install", "t-admin", {"version": "1.1.0-rc.1"}))[0] == 404     # not on stable
            st, r = await s.call("POST", "/api/updates/install", "t-admin", {"version": "1.0.1"})
            assert st == 200 and r["request"]["version"] == "1.0.1" and r["history"][-1]["status"] == "requested"
            req = json.loads((env / "request.json").read_text())
            assert req["signed_feed"]["feed"]["channel"] == "stable" and req["from"] == "1.0.0"
            assert (await s.call("POST", "/api/updates/install", "t-admin", {"version": "1.0.1"}))[0] == 409          # already waiting
            # the updater's result
            (env / "result.json").write_text(json.dumps({"request_id": req["request_id"], "version": "1.0.1", "status": "done", "detail": "1.0.0 → 1.0.1"}))
            st, r = await s.call("GET", "/api/updates", "t-admin")
            assert r["history"][-1]["status"] == "done"
            st, audit = await s.call("GET", "/api/audit?limit=50", "t-admin")
            assert "updates.install" in str(audit) and "updates.done" in str(audit) and "updates.available" in str(audit)
    asyncio.run(run())


def test_remote_support_tells_the_site_the_latest_version(env):
    from test_industry_packs import Stack

    async def run():
        async with Stack() as s:
            st, r = await s.call("PUT", "/api/updates/feeds/stable", "t-admin", feed("stable", "1.0.0", "1.0.2"))
            st, reg = await s.call("POST", "/api/support/sites", "t-admin", {"name": "Opcare Gardens"})
            st, r = await s.call("PUT", "/api/support/link", "t-admin", {"enabled": True, "url": s.base, "key_id": reg["key_id"], "key": reg["key"]})
            st, r = await s.call("GET", "/api/updates", "t-admin")
            assert r["feed_url"] == s.base + "/api/updates/feeds/stable"     # the desk, through remote support
            st, r = await s.call("POST", "/api/support/link/send", "t-admin")
            assert st == 200 and r["ok"]
            st, r = await s.call("GET", "/api/updates", "t-admin")
            assert [e["version"] for e in r["available"]] == ["1.0.2"]      # checked at once on the desk's hint
            st, r = await s.call("POST", "/api/support/link/send", "t-admin")
            st, d = await s.call("GET", "/api/support/sites", "t-admin")
            assert d["sites"][0]["behind"] and d["sites"][0]["channel"] == "stable"
    asyncio.run(run())


def _images(tmp: pathlib.Path, version: str = "1.0.3", extra: tuple = ()) -> pathlib.Path:
    """A docker-save-like images.tar: manifest.json naming the images it carries."""
    p = tmp / f"images-{version}-{len(extra)}.tar"
    tags = [f"opcare/daq-platform:{version}", f"opcare/edge-agent:{version}", *extra]
    with tarfile.open(p, "w") as t:
        data = json.dumps([{"Config": "c.json", "RepoTags": [x], "Layers": []} for x in tags]).encode()
        info = tarfile.TarInfo("manifest.json")
        info.size = len(data)
        t.addfile(info, io.BytesIO(data))
    return p


def test_offline_update_files(env, tmp_path_factory):
    from test_industry_packs import Stack
    work = tmp_path_factory.mktemp("build")
    good = env / "incoming" / "opcare-update-1.0.3.tar"
    rel.package(_images(work), good, rel.entry("1.0.3", summary="Offline", **IMG))
    bad = env / "incoming" / "opcare-update-1.0.4.tar"
    rel.package(_images(work), bad, rel.entry("1.0.4", **IMG))
    with tarfile.open(bad) as t:                                          # a changed images.tar
        doc = t.extractfile("update.json").read()
    with tarfile.open(bad, "w") as t:
        info = tarfile.TarInfo("update.json")
        info.size = len(doc)
        t.addfile(info, io.BytesIO(doc))
        other = work / "other.tar"
        other.write_bytes(b"x" * 100)
        t.add(other, arcname="images.tar")

    async def run():
        async with Stack() as s:
            st, r = await s.call("GET", "/api/updates", "t-admin")
            files = {o["file"]: o for o in r["offline"]}
            assert files[good.name]["ok"] and files[good.name]["version"] == "1.0.3" and files[good.name]["upgrade"]
            assert not files[bad.name]["ok"] and "does not match" in files[bad.name]["error"]
            assert (await s.call("POST", "/api/updates/install", "t-admin", {"file": bad.name}))[0] == 400
            st, r = await s.call("POST", "/api/updates/install", "t-admin", {"file": good.name})
            assert st == 200 and json.loads((env / "request.json").read_text())["file"] == good.name
    asyncio.run(run())


class FakeHost(upd_mod.Host):
    """Docker on paper: images and containers in dicts; 'healthy' only if the version is in good."""

    def __init__(self, deploy, good=("1.0.0", "1.0.1", "1.0.3"), restore_fails=False, schema=None, migrates=True, rename_fails=False):
        super().__init__(deploy)
        self.rename_fails = rename_fails
        self.cmds, self.good, self.running, self.restore_fails = [], set(good), "1.0.0", restore_fails
        self.schema, self.migrates = schema, migrates                  # schema None: the version cannot be read
        self.images = {"opcare/daq-platform:1.0.0": "id-p-1.0.0", "opcare/edge-agent:1.0.0": "id-e-1.0.0"}
        self.loaded_from = None

    def run(self, *cmd, out=None, stdin=None, check=True):
        import subprocess
        self.cmds.append(" ".join(cmd))
        c = list(cmd)
        if "pg_dump" in c and out is not None:
            out.write(b"PGDMP fake dump")
            return ""
        if "pg_restore" in c and "--list" in c:
            return "; Archive created\n1; TABLE public samples\n"
        if "-tAc" in c:
            return "" if self.schema is None else f"{self.schema}\n"
        if self.rename_fails and any("RENAME" in x for x in c):
            raise subprocess.CalledProcessError(1, c)
        if self.restore_fails and ("pg_restore" in c or "psql" in c):
            raise subprocess.CalledProcessError(1, c)
        if c[:2] == ["docker", "pull"]:
            return ""
        if c[:2] == ["docker", "tag"]:
            kind = "p" if "daq-platform" in c[3] else "e"
            self.images[c[3]] = f"id-{kind}-{c[3].split(':')[-1]}"
            return ""
        if c[:2] == ["docker", "load"]:
            self.loaded_from = c[-1]
            with tarfile.open(c[-1]) as t:
                tags = [x for m in json.loads(t.extractfile("manifest.json").read()) for x in m["RepoTags"]]
            for x in tags:
                self.images[x] = f"id-{'p' if 'daq-platform' in x else 'e'}-{x.split(':')[-1]}"
            return "".join(f"Loaded image: {x}\n" for x in tags)
        if c[:3] == ["docker", "image", "inspect"]:
            return self.images.get(c[-1], "")
        if "up" in c:
            env = dict(line.split("=", 1) for line in (self.deploy / ".env").read_text().splitlines() if "=" in line)
            if self.schema is not None and self.migrates and env["OPCARE_VERSION"] != self.running and env["OPCARE_VERSION"] > self.running:
                self.schema += 1                                       # the new version migrates the database
            self.running = env["OPCARE_VERSION"]
            return ""
        if "ps" in c:
            return f"cid-{c[-1]}\n"
        if c[:2] == ["docker", "inspect"]:
            kind = "p" if c[-1] == "cid-platform" else "e"
            return f"id-{kind}-{self.running} true {'healthy' if self.running in self.good else 'starting'}"
        return ""

    def sleep(self, s):
        pass


def _deploy(tmp: pathlib.Path, env: str = "SITE=gc\nOPCARE_VERSION=1.0.0\nOPCARE_ALLOW_DEV_UPDATES=1\n") -> pathlib.Path:
    env += "" if "OPCARE_UPDATE_SOURCE" in env else "OPCARE_UPDATE_SOURCE=online\n"
    d = tmp / "deploy"
    (d / "updates" / "incoming").mkdir(parents=True)
    (d / "secrets").mkdir()
    (d / "secrets" / "x").write_text("secret")
    (d / ".env").write_text(env)
    return d


def _req(d, version, signed=None, file=None, rid=None, **more):
    r = {"request_id": rid or f"r-{version}", "version": version, "from": "1.0.0", "file": file, "signed_feed": signed, "requested_by": "admin", **more}
    (d / "updates" / "request.json").write_text(json.dumps(r))
    return r


def _u(d, host, tmp):
    return upd_mod.Updater(d, host, wait_s=1, state=tmp / "state")


POSIX_ONLY = pytest.mark.skipif(sys.platform == "win32" or not {os.open, os.stat} <= os.supports_dir_fd,
                                reason="the host's updater runs on Linux servers (root, O_NOFOLLOW, dir_fd)")


@POSIX_ONLY
def test_the_hosts_updater_installs_and_rolls_back(tmp_path):
    # installs by digest; backups go to the updater's own folder, never the shared one
    d = _deploy(tmp_path / "a")
    host = FakeHost(d)
    u = _u(d, host, tmp_path / "a")
    _req(d, "1.0.1", feed("stable", "1.0.0", "1.0.1"))
    res = u.run_once()
    assert res["status"] == "done", res
    assert "OPCARE_VERSION=1.0.1" in (d / ".env").read_text() and host.running == "1.0.1"
    assert any(c.startswith(f"docker pull ghcr.io/opcare/daq-platform@{D}") for c in host.cmds)
    backups = sorted((tmp_path / "a" / "state" / "backups").iterdir())
    assert any(b.suffix == ".dump" for b in backups) and all(oct(b.stat().st_mode)[-3:] == "600" for b in backups)
    assert not (d / "updates" / "backups").exists()
    assert json.loads((d / "updates" / "result.json").read_text())["status"] == "done"
    assert u.run_once() is None                                         # handled once
    # a version that does not come up: rolled back, the database restored into a fresh database
    d = _deploy(tmp_path / "b")
    host = FakeHost(d, good=("1.0.0",))
    _req(d, "1.0.2", feed("stable", "1.0.0", "1.0.2"))
    res = _u(d, host, tmp_path / "b").run_once()
    assert res["status"] == "rolled_back" and host.running == "1.0.0" and "OPCARE_VERSION=1.0.0" in (d / ".env").read_text()
    assert any("timescaledb_pre_restore" in c for c in host.cmds) and any("pg_restore" in c and "--exit-on-error" in c for c in host.cmds)
    # ... and when the restore itself fails, the result says so
    d = _deploy(tmp_path / "c")
    host = FakeHost(d, good=("1.0.0",), restore_fails=True)
    _req(d, "1.0.2", feed("stable", "1.0.0", "1.0.2"))
    res = _u(d, host, tmp_path / "c").run_once()
    assert res["status"] == "rollback_failed" and "restore" in res["detail"]
    # offline: the file is copied into the updater's folder first, and only the copy is loaded
    d = _deploy(tmp_path / "e")
    host = FakeHost(d)
    rel.package(_images(tmp_path), d / "updates" / "incoming" / "opcare-update-1.0.3.tar", rel.entry("1.0.3", **IMG))
    _req(d, "1.0.3", file="opcare-update-1.0.3.tar")
    res = _u(d, host, tmp_path / "e").run_once()
    assert res["status"] == "done" and host.loaded_from.startswith(str(tmp_path / "e" / "state" / "work"))
    # an update cut short (the process died after the switch): finished or rolled back at the next run
    d = _deploy(tmp_path / "f")
    host = FakeHost(d, good=("1.0.0",))
    u = _u(d, host, tmp_path / "f")
    u.prepare()
    dump = tmp_path / "f" / "state" / "backups" / "x.dump"
    dump.write_bytes(b"PGDMP")
    u.journal({"request_id": "r-cut", "version": "1.0.2", "from": "1.0.0", "dump": str(dump), "started": "now"})
    u.set_version("1.0.2")
    res = u.run_once()
    assert res["status"] == "rolled_back" and "cut short" in res["detail"] and "OPCARE_VERSION=1.0.0" in (d / ".env").read_text()


@POSIX_ONLY
def test_the_hosts_updater_refuses_what_the_review_proved(tmp_path):
    import os
    # a downgrade, even with "reinstall" in the request; a preview on a stable server; an older feed than one used
    d = _deploy(tmp_path / "a", "SITE=gc\nOPCARE_VERSION=1.0.5\nOPCARE_ALLOW_DEV_UPDATES=1\n")
    host = FakeHost(d)
    u = _u(d, host, tmp_path / "a")
    _req(d, "1.0.1", feed("stable", "1.0.0", "1.0.1"), reinstall=True)
    assert "older release is refused" in u.run_once()["detail"]
    _req(d, "1.1.0-rc.1", feed("preview", "1.0.5", "1.1.0-rc.1"), rid="r2")
    assert "preview channel" in u.run_once()["detail"]
    new = feed("stable", "1.0.5", "1.0.6", issued="2027-03-01T00:00:00Z")
    _req(d, "1.0.6", new, rid="r3")
    host.good.add("1.0.6")
    assert u.run_once()["status"] == "done"
    _req(d, "1.0.7", feed("stable", "1.0.5", "1.0.7", issued="2027-01-01T00:00:00Z"), rid="r4")
    assert "before one already seen" in u.run_once()["detail"]
    # the development key on a customer's server
    d = _deploy(tmp_path / "b", "SITE=gc\nOPCARE_VERSION=1.0.0\n")
    _req(d, "1.0.1", feed("stable", "1.0.0", "1.0.1"))
    assert "does not trust" in _u(d, FakeHost(d), tmp_path / "b").run_once()["detail"]
    # an update file that would replace the database's image
    d = _deploy(tmp_path / "c")
    host = FakeHost(d)
    rel.package(_images(tmp_path, "1.0.3", ("timescale/timescaledb:latest-pg16",)), d / "updates" / "incoming" / "opcare-update-1.0.3.tar",
                rel.entry("1.0.3", **IMG))
    _req(d, "1.0.3", file="opcare-update-1.0.3.tar")
    res = _u(d, host, tmp_path / "c").run_once()
    assert res["status"] == "refused" and "timescaledb" in res["detail"] and host.loaded_from is None
    # links planted in the shared folder: the result's temporary file, request.json, incoming/
    d = _deploy(tmp_path / "d")
    victim = tmp_path / "victim.txt"
    victim.write_text("precious")
    upd = d / "updates"
    for name in (".result.json.%d.tmp" % os.getpid(), "result.json.tmp"):
        os.symlink(victim, upd / name)
    _req(d, "1.0.1", feed("stable", "1.0.0", "1.0.1"))
    res = _u(d, FakeHost(d), tmp_path / "d").run_once()
    assert res["status"] == "done" and victim.read_text() == "precious" and not (upd / "result.json").is_symlink()
    (upd / "request.json").unlink()
    secret = tmp_path / "secret.json"
    secret.write_text(json.dumps({"request_id": "r-link", "version": "1.0.2"}))
    os.symlink(secret, upd / "request.json")
    assert _u(d, FakeHost(d), tmp_path / "d").pending() is None
    d = _deploy(tmp_path / "e")
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    rel.package(_images(tmp_path), elsewhere / "opcare-update-1.0.3.tar", rel.entry("1.0.3", **IMG))
    (d / "updates" / "incoming").rmdir()
    os.symlink(elsewhere, d / "updates" / "incoming")
    _req(d, "1.0.3", file="opcare-update-1.0.3.tar")
    host = FakeHost(d)
    res = _u(d, host, tmp_path / "e").run_once()
    assert res["status"] == "failed" and host.loaded_from is None
    # a strange request does not crash the updater
    d = _deploy(tmp_path / "g")
    (d / "updates" / "request.json").write_text(json.dumps({"request_id": "r-x", "version": ["1"], "file": {"a": 1}}))
    assert _u(d, FakeHost(d), tmp_path / "g").run_once()["status"] in ("refused", "failed")


@POSIX_ONLY
def test_the_hosts_updater_after_the_recheck(tmp_path):
    """The reviewer's re-check: the live database is never dropped before a restore has worked (N1), a rollback
    without a schema change keeps the database (N1), an older feed is refused once a newer one was seen (H1), and
    update files are uncompressed tars whose images, legacy tags included, are Opcare's only (N2, N5)."""
    import io
    # the restore fails: the live database was never dropped or renamed, only the scratch one
    d = _deploy(tmp_path / "a")
    host = FakeHost(d, good=("1.0.0",), restore_fails=True)
    _req(d, "1.0.2", feed("stable", "1.0.0", "1.0.2"))
    res = _u(d, host, tmp_path / "a").run_once()
    assert res["status"] == "rollback_failed" and "left as the new version left it" in " ".join(res["log"])
    assert not any("DROP DATABASE IF EXISTS opcare " in c or "DROP DATABASE IF EXISTS opcare WITH" in c or "RENAME" in c for c in host.cmds)
    # the restore works: into opcare_restore, then swapped in; the replaced database is kept
    d = _deploy(tmp_path / "b")
    host = FakeHost(d, good=("1.0.0",), schema=17)
    _req(d, "1.0.2", feed("stable", "1.0.0", "1.0.2"))
    res = _u(d, host, tmp_path / "b").run_once()
    assert res["status"] == "rolled_back", res
    assert any("-d opcare_restore" in c and "pg_restore" in c for c in host.cmds)
    swap = next(c for c in host.cmds if "RENAME" in c)
    assert swap.split(" -c ", 1)[1].startswith("BEGIN; ALTER DATABASE opcare RENAME TO opcare_failed_") and "opcare_restore RENAME TO opcare;" in swap
    assert swap.rstrip().endswith("COMMIT;")                                 # both renames in one transaction, never one alone
    assert any("pg_terminate_backend" in c for c in host.cmds) and any("ALLOW_CONNECTIONS false" in c for c in host.cmds)
    post = [i for i, c in enumerate(host.cmds) if "timescaledb_post_restore" in c]
    assert post and post[0] > host.cmds.index(swap)                          # restore mode ends after the swap
    # the swap itself fails: opcare is unchanged and takes connections again
    d = _deploy(tmp_path / "b2")
    host = FakeHost(d, good=("1.0.0",), schema=17, rename_fails=True)
    _req(d, "1.0.2", feed("stable", "1.0.0", "1.0.2"))
    res = _u(d, host, tmp_path / "b2").run_once()
    assert res["status"] == "rollback_failed" and host.cmds[host.cmds.index(next(c for c in host.cmds if "RENAME" in c)) + 1].endswith(
        "ALTER DATABASE opcare WITH ALLOW_CONNECTIONS true;")
    assert not any("DROP DATABASE IF EXISTS opcare WITH" in c for c in host.cmds)
    # a version that failed before touching the schema: no restore at all
    d = _deploy(tmp_path / "c")
    host = FakeHost(d, good=("1.0.0",), schema=17, migrates=False)
    _req(d, "1.0.2", feed("stable", "1.0.0", "1.0.2"))
    res = _u(d, host, tmp_path / "c").run_once()
    assert res["status"] == "rolled_back" and not any("pg_restore -U" in c for c in host.cmds) and "no restore needed" in " ".join(res["log"])
    # H1: a newer feed seen (even one whose install was refused) makes an older one unusable on a fresh server
    d = _deploy(tmp_path / "d")
    u = _u(d, FakeHost(d), tmp_path / "d")
    _req(d, "1.0.0", feed("stable", "1.0.0", "1.0.1", issued="2027-03-01T00:00:00Z"), rid="r1")   # same version: refused
    assert u.run_once()["status"] == "refused"
    _req(d, "1.0.1", feed("stable", "1.0.0", "1.0.1", issued="2027-01-01T00:00:00Z"), rid="r2")
    assert "before one already seen" in u.run_once()["detail"]
    # N2: a compressed update file is refused before anything is unpacked
    d = _deploy(tmp_path / "e")
    plain = tmp_path / "plain.tar"
    rel.package(_images(tmp_path), plain, rel.entry("1.0.3", **IMG))
    with tarfile.open(plain) as src, tarfile.open(d / "updates" / "incoming" / "opcare-update-1.0.3.tar", "w:gz") as dst:
        for m in src.getmembers():
            dst.addfile(m, src.extractfile(m))
    _req(d, "1.0.3", file="opcare-update-1.0.3.tar")
    host = FakeHost(d)
    res = _u(d, host, tmp_path / "e").run_once()
    assert res["status"] in ("refused", "failed") and host.loaded_from is None
    assert not list((tmp_path / "e" / "state" / "work").glob("*-images.tar"))
    # N5: a legacy 'repositories' file naming another image is refused before docker load
    imgs = _images(tmp_path, "1.0.3")
    with tarfile.open(imgs, "a") as t:
        data = json.dumps({"timescale/timescaledb": {"latest-pg16": "abc"}}).encode()
        info = tarfile.TarInfo("repositories")
        info.size = len(data)
        t.addfile(info, io.BytesIO(data))
    d = _deploy(tmp_path / "f")
    rel.package(imgs, d / "updates" / "incoming" / "opcare-update-1.0.3.tar", rel.entry("1.0.3", **IMG))
    _req(d, "1.0.3", file="opcare-update-1.0.3.tar")
    host = FakeHost(d)
    res = _u(d, host, tmp_path / "f").run_once()
    assert res["status"] == "refused" and "timescaledb" in res["detail"] and host.loaded_from is None


def test_the_channel_is_the_servers_where_the_updater_installs(monkeypatch):
    """N6: the platform follows OPCARE_UPDATE_CHANNEL from deploy/.env, so the admin cannot pick a channel the
    host's updater would refuse; without the host's updater (tests, development) it stays a setting."""
    import asyncio
    from daq_platform.updates import Updates
    monkeypatch.setenv("OPCARE_UPDATER", "compose")
    monkeypatch.setenv("OPCARE_UPDATE_CHANNEL", "stable")
    u = Updates(None, None)
    assert u.server_channel == "stable" and u.settings["channel"] == "stable"
    with pytest.raises(ApiError) as e:
        asyncio.run(u.save({"channel": "preview"}, "admin"))
    assert e.value.status == 409 and "OPCARE_UPDATE_CHANNEL=preview" in e.value.message
    monkeypatch.setenv("OPCARE_UPDATER", "")
    assert Updates(None, None).server_channel is None
    compose = (ROOT / "deploy" / "docker-compose.yml").read_text()
    assert "OPCARE_UPDATE_CHANNEL: ${OPCARE_UPDATE_CHANNEL:-stable}" in compose


@POSIX_ONLY
def test_customer_servers_take_offline_files_only(tmp_path, monkeypatch):
    """The decision for 1.0.0: Opcare's images stay private and customer servers carry no registry token, so a
    server takes signed offline update files only unless deploy/.env says OPCARE_UPDATE_SOURCE=online."""
    import asyncio
    from daq_platform.updates import Updates
    # the updater: a request from the feed is refused, an offline file is installed
    d = _deploy(tmp_path / "a", "SITE=gc\nOPCARE_VERSION=1.0.0\nOPCARE_ALLOW_DEV_UPDATES=1\nOPCARE_UPDATE_SOURCE=offline\n")
    host = FakeHost(d)
    u = _u(d, host, tmp_path / "a")
    _req(d, "1.0.1", feed("stable", "1.0.0", "1.0.1"))
    res = u.run_once()
    assert res["status"] == "refused" and "offline files only" in res["detail"] and not any("docker pull" in c for c in host.cmds)
    rel.package(_images(tmp_path), d / "updates" / "incoming" / "opcare-update-1.0.3.tar", rel.entry("1.0.3", **IMG))
    _req(d, "1.0.3", file="opcare-update-1.0.3.tar", rid="r-off")
    assert u.run_once()["status"] == "done"
    d = _deploy(tmp_path / "b", "SITE=gc\nOPCARE_VERSION=1.0.0\nOPCARE_ALLOW_DEV_UPDATES=1\nOPCARE_UPDATE_SOURCE=\n")
    (d / ".env").write_text("SITE=gc\nOPCARE_VERSION=1.0.0\nOPCARE_ALLOW_DEV_UPDATES=1\n")       # nothing said: offline
    _req(d, "1.0.1", feed("stable", "1.0.0", "1.0.1"))
    assert "offline files only" in _u(d, FakeHost(d), tmp_path / "b").run_once()["detail"]
    # the platform: offline by default where the host's updater runs; the feed's releases are shown, not installed
    monkeypatch.setenv("OPCARE_UPDATER", "compose")
    monkeypatch.delenv("OPCARE_UPDATE_SOURCE", raising=False)
    up = Updates(None, None)
    assert up.source == "offline"
    up.dir = tmp_path / "a" / "deploy" / "updates"
    with pytest.raises(ApiError) as e:
        asyncio.run(up.install({"version": "1.0.1"}, "admin"))
    assert e.value.status == 409 and "opcare-update-1.0.1.tar" in e.value.message
    assert "OPCARE_UPDATE_SOURCE: ${OPCARE_UPDATE_SOURCE:-offline}" in (ROOT / "deploy" / "docker-compose.yml").read_text()


def test_trust_puts_only_a_public_production_key_in_both_tables(tmp_path):
    """tools/release/opcare_release.py trust: Opcare's public key into the platform's and the updater's key tables."""
    import base64
    import importlib.util
    import shutil
    from cryptography.hazmat.primitives import serialization
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
    root = pathlib.Path(__file__).resolve().parents[2]
    for rel in ("platform/daq_platform/release_keys.py", "deploy/updater.py"):
        (tmp_path / rel).parent.mkdir(parents=True, exist_ok=True)
        shutil.copy(root / rel, tmp_path / rel)
    spec = importlib.util.spec_from_file_location("opcare_release", root / "tools/release/opcare_release.py")
    rel = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(rel)
    key = Ed25519PrivateKey.generate()
    pub = base64.b64encode(key.public_key().public_bytes(serialization.Encoding.Raw, serialization.PublicFormat.Raw)).decode()
    pem = key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()).decode()
    assert rel.trust(pem, "opcare-release-1", tmp_path) == 2                       # never the private key
    assert rel.trust("bm90IGEga2V5", "opcare-release-1", tmp_path) == 2            # not 32 bytes
    assert rel.trust(pub, "opcare-release-dev-2", tmp_path) == 2                   # not a development id
    assert rel.trust(pub, "opcare-release-1", tmp_path) == 0
    assert rel.trust(pub, "opcare-release-1", tmp_path) == 2                       # once
    tables = []
    for f in ("platform/daq_platform/release_keys.py", "deploy/updater.py"):
        text = (tmp_path / f).read_text()
        assert f'"opcare-release-1": ("{pub}", "production"),' in text and "<the public key printed by keygen>" not in text
        ns = {}
        start = text.index("TRUSTED: dict")
        exec(text[start:text.index("}\n", start) + 2], ns)                           # noqa: S102 — our own file
        tables.append(ns["TRUSTED"])
    assert tables[0] == tables[1] and tables[0]["opcare-release-1"] == (pub, "production")
