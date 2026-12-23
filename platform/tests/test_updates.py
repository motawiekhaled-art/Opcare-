"""The v1.x update channel (roadmap step 8.3): signed feeds per channel, the desk that serves them, remote support's
hint, offline update files, the install request, and the host's updater with its backup and roll back.

Run from the repository root:  python -m pytest platform/tests/test_updates.py -q
"""
import asyncio
import io
import json
import pathlib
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


@pytest.fixture
def env(tmp_path, monkeypatch):
    monkeypatch.setenv("OPCARE_ALLOW_DEV_UPDATES", "1")
    monkeypatch.setenv("OPCARE_UPDATES_DIR", str(tmp_path))
    monkeypatch.setenv("OPCARE_UPDATER", "compose")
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
            # the preview channel sees the candidate
            st, r = await s.call("PUT", "/api/updates", "t-admin", {"channel": "preview", "feed_url": s.base + "/api/updates/feeds/preview"})
            st, r = await s.call("POST", "/api/updates/check", "t-admin")
            assert [e["version"] for e in r["available"]] == ["1.1.0-rc.1", "1.0.1"]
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


def _images(tmp: pathlib.Path) -> pathlib.Path:
    p = tmp / "images.tar"
    with tarfile.open(p, "w") as t:
        data = b'{"fake": "image layers"}'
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
    """Docker on paper: images and containers in dicts; 'healthy' only if the image is in good."""

    def __init__(self, deploy, good=("1.0.0", "1.0.1", "1.0.3")):
        super().__init__(deploy)
        self.cmds, self.good, self.images, self.running = [], set(good), {"opcare/daq-platform:1.0.0": "id-1.0.0"}, "1.0.0"

    def run(self, *cmd, out=None, stdin=None, check=True):
        self.cmds.append(" ".join(cmd))
        c = list(cmd)
        if "pg_dump" in c and out:
            out.write_bytes(b"PGDMP fake dump")
            return ""
        if c[:2] == ["docker", "pull"]:
            return ""
        if c[:2] == ["docker", "tag"]:
            self.images[c[3]] = f"id-{c[3].split(':')[-1]}"
            return ""
        if c[:2] == ["docker", "load"]:
            for v in ("1.0.3",):
                self.images[f"opcare/daq-platform:{v}"] = f"id-{v}"
            return ""
        if c[:3] == ["docker", "image", "inspect"]:
            return self.images.get(c[-1], "")
        if "up" in c:
            env = dict(line.split("=", 1) for line in (self.deploy / ".env").read_text().splitlines() if "=" in line)
            self.running = env["OPCARE_VERSION"]
            return ""
        if "ps" in c:
            return "cid\n"
        if c[:2] == ["docker", "inspect"]:
            return f"id-{self.running} {'healthy' if self.running in self.good else 'starting'}"
        return ""

    def sleep(self, s):
        pass


def _deploy(tmp: pathlib.Path) -> pathlib.Path:
    d = tmp / "deploy"
    (d / "updates" / "incoming").mkdir(parents=True)
    (d / "secrets").mkdir()
    (d / "secrets" / "x").write_text("secret")
    (d / ".env").write_text("SITE=gc\nOPCARE_VERSION=1.0.0\nOPCARE_ALLOW_DEV_UPDATES=1\n")
    return d


def _req(d, version, signed=None, file=None):
    r = {"request_id": f"r-{version}", "version": version, "from": "1.0.0", "file": file, "signed_feed": signed, "requested_by": "admin"}
    (d / "updates" / "request.json").write_text(json.dumps(r))
    return r


def test_the_hosts_updater_installs_rolls_back_and_refuses(tmp_path):
    # installs by digest
    d = _deploy(tmp_path / "a")
    host = FakeHost(d)
    u = upd_mod.Updater(d, host, wait_s=1)
    _req(d, "1.0.1", feed("stable", "1.0.0", "1.0.1"))
    res = u.handle(u.pending())
    assert res["status"] == "done", res
    assert "OPCARE_VERSION=1.0.1" in (d / ".env").read_text() and host.running == "1.0.1"
    assert any(c.startswith(f"docker pull ghcr.io/opcare/daq-platform@{D}") for c in host.cmds)
    backups = sorted(p.name for p in (d / "updates" / "backups").iterdir())
    assert any(b.endswith(".dump") for b in backups) and any("secrets" in b for b in backups)
    assert u.pending() is None                                           # handled once
    # a version that does not come up: rolled back to 1.0.0 and the backup
    d = _deploy(tmp_path / "b")
    host = FakeHost(d, good=("1.0.0",))
    u = upd_mod.Updater(d, host, wait_s=1)
    _req(d, "1.0.2", feed("stable", "1.0.0", "1.0.2"))
    res = u.handle(u.pending())
    assert res["status"] == "rolled_back" and host.running == "1.0.0" and "OPCARE_VERSION=1.0.0" in (d / ".env").read_text()
    assert any("pg_restore" in c for c in host.cmds)
    # refused: a changed feed, not newer, the development key on a customer's server
    d = _deploy(tmp_path / "c")
    host = FakeHost(d)
    u = upd_mod.Updater(d, host, wait_s=1)
    bad = feed("stable", "1.0.0", "1.0.1")
    bad["feed"]["versions"][0]["images"]["platform"] = f"evil/x@sha256:{'e' * 64}"
    _req(d, "1.0.1", bad)
    assert u.handle(u.pending())["status"] == "refused" and not any(c.startswith("docker pull") for c in host.cmds)
    _req(d, "1.0.0", feed("stable", "1.0.0"))
    (d / "updates" / "request.json").write_text(json.dumps({**json.loads((d / "updates" / "request.json").read_text()), "request_id": "r2"}))
    assert "not newer" in u.handle(u.pending())["detail"]
    (d / ".env").write_text("SITE=gc\nOPCARE_VERSION=1.0.0\n")
    _req(d, "1.0.1", feed("stable", "1.0.0", "1.0.1"))
    (d / "updates" / "request.json").write_text(json.dumps({**json.loads((d / "updates" / "request.json").read_text()), "request_id": "r3"}))
    assert "does not trust" in u.handle(u.pending())["detail"]
    # offline: images loaded from the file
    d = _deploy(tmp_path / "e")
    host = FakeHost(d)
    rel.package(_images(tmp_path), d / "updates" / "incoming" / "opcare-update-1.0.3.tar", rel.entry("1.0.3", **IMG))
    u = upd_mod.Updater(d, host, wait_s=1)
    _req(d, "1.0.3", file="opcare-update-1.0.3.tar")
    res = u.handle(u.pending())
    assert res["status"] == "done" and any(c.startswith("docker load") for c in host.cmds) and not any(c.startswith("docker pull") for c in host.cmds)
