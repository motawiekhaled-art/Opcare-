"""The host's updater (roadmap step 8.3): installs the update the admin chose under Admin → Updates, and rolls back if
the new version does not come up. Runs on the server as root, next to deploy/docker-compose.yml; standard library and
`cryptography` only (like deploy/offline.py).

    sudo python3 deploy/updater.py install      # a systemd timer runs "updater.py run" every minute
    sudo python3 deploy/updater.py run          # once: handle the waiting request, if any
    python3 deploy/updater.py status

The platform writes deploy/updates/request.json (bind-mounted into the container) and never touches Docker itself.
For each new request the updater:

  1. checks the release is Opcare's: the signed feed or the offline file's signed update.json, with its own copy of
     the release keys (it trusts no word of the platform), and the offline images' SHA-256;
  2. backs up the database (pg_dump) and the secrets (.env, secrets/, the broker's password file) into
     deploy/updates/backups/;
  3. gets the images: docker pull by digest (name@sha256:…), or docker load from the offline file;
  4. sets OPCARE_VERSION in deploy/.env and runs docker compose up -d (no build, no other pull);
  5. waits up to 5 minutes for the platform container to run the new image and report healthy;
  6. if it does not: puts the previous OPCARE_VERSION back, restores the database from the backup, starts the previous
     version and reports "rolled_back".

The result goes to deploy/updates/result.json; the platform shows it under Admin → Updates and in the audit trail.
"""
from __future__ import annotations

import argparse
import base64
import datetime
import hashlib
import json
import os
import pathlib
import re
import shutil
import subprocess
import sys
import tarfile
import tempfile
import time

HERE = pathlib.Path(__file__).resolve().parent

# A copy of platform/daq_platform/release_keys.py (checked equal by platform/tests/test_updates.py).
TRUSTED: dict[str, tuple[str, str]] = {
    "opcare-release-dev-1": ("iyPM7/OMDpplFklpfhqHI48PxiaT/3XkTXgtksmM1bo=", "development"),
    # "opcare-release-1": ("<the public key printed by keygen>", "production"),
}
VERSION_RE = re.compile(r"^(\d+)\.(\d+)\.(\d+)(?:-([0-9A-Za-z.]+))?$")
DIGEST_RE = re.compile(r"^[\w./:-]+@sha256:[0-9a-f]{64}$")
LOCAL = {"platform": "opcare/daq-platform", "edge": "opcare/edge-agent"}

UNIT = """[Unit]
Description=Opcare platform updater (installs the update chosen under Admin -> Updates)
After=docker.service
[Service]
Type=oneshot
ExecStart={python} {script} run
"""
TIMER = """[Unit]
Description=Run the Opcare updater every minute
[Timer]
OnBootSec=2min
OnUnitActiveSec=1min
[Install]
WantedBy=timers.target
"""


class Refused(Exception):
    pass


def pv(v: str) -> tuple:
    m = VERSION_RE.match(str(v or ""))
    if not m:
        raise Refused(f"not a version: {v!r}")
    a, b, c, pre = m.groups()
    return (int(a), int(b), int(c), (1,) if not pre else (0,) + tuple(int(x) if x.isdigit() else x for x in pre.split(".")))


def canonical(doc) -> bytes:
    return json.dumps(doc, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode()


def verify(doc: dict, what: str, allow_dev: bool) -> dict:
    from cryptography.exceptions import InvalidSignature
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey
    key = TRUSTED.get(str((doc or {}).get("key_id")))
    if not key or (key[1] == "development" and not allow_dev):
        raise Refused(f"signed with a key this server does not trust ({(doc or {}).get('key_id')})")
    try:
        Ed25519PublicKey.from_public_bytes(base64.b64decode(key[0])).verify(base64.b64decode(str(doc.get("signature") or "")), canonical(doc[what]))
    except (InvalidSignature, ValueError, KeyError, TypeError):
        raise Refused(f"the {what}'s signature does not match") from None
    return doc[what]


class Host:
    """What the updater does to the server: commands and files. Tests replace it."""

    def __init__(self, deploy: pathlib.Path):
        self.deploy = deploy
        self.compose = ["docker", "compose", "-f", str(deploy / "docker-compose.yml")]

    def run(self, *cmd: str, out: pathlib.Path | None = None, stdin: pathlib.Path | None = None, check: bool = True) -> str:
        if out:
            with open(out, "wb") as f:
                subprocess.run(cmd, check=check, stdout=f)
            return ""
        if stdin:
            with open(stdin, "rb") as f:
                subprocess.run(cmd, check=check, stdin=f)
            return ""
        return subprocess.run(cmd, check=check, capture_output=True, text=True).stdout

    def sleep(self, s: float) -> None:
        time.sleep(s)


class Updater:
    def __init__(self, deploy: pathlib.Path = HERE, host: Host | None = None, wait_s: int = 300):
        self.deploy = deploy
        self.dir = deploy / "updates"
        self.host = host or Host(deploy)
        self.wait_s = wait_s
        self.log: list[str] = []

    def say(self, text: str) -> None:
        line = f"{datetime.datetime.now(datetime.timezone.utc).strftime('%H:%M:%S')} {text}"
        self.log.append(line)
        print(line, flush=True)

    # -- .env
    def env(self) -> dict:
        f = self.deploy / ".env"
        out = {}
        if f.exists():
            for line in f.read_text().splitlines():
                if "=" in line and not line.lstrip().startswith("#"):
                    k, v = line.split("=", 1)
                    out[k.strip()] = v.strip()
        return out

    def set_version(self, v: str) -> None:
        f = self.deploy / ".env"
        lines = f.read_text().splitlines() if f.exists() else []
        lines = [ln for ln in lines if not ln.startswith("OPCARE_VERSION=")] + [f"OPCARE_VERSION={v}"]
        tmp = f.with_suffix(".tmp")
        tmp.write_text("\n".join(lines) + "\n")
        os.chmod(tmp, 0o600)
        tmp.replace(f)

    # -- the request
    def pending(self) -> dict | None:
        try:
            req = json.loads((self.dir / "request.json").read_text())
        except (OSError, ValueError):
            return None
        try:
            res = json.loads((self.dir / "result.json").read_text())
            if res.get("request_id") == req.get("request_id"):
                return None
        except (OSError, ValueError):
            pass
        return req

    def check(self, req: dict, allow_dev: bool, current: str) -> tuple[dict, pathlib.Path | None]:
        """The signed release entry for the request, and the offline file (or None)."""
        version = req.get("version")
        if req.get("file"):
            f = self.dir / "incoming" / pathlib.Path(str(req["file"])).name
            with tarfile.open(f) as t:
                entry = verify(json.loads(t.extractfile("update.json").read(1 << 20)), "update", allow_dev)
                h = hashlib.sha256()
                src = t.extractfile("images.tar")
                for chunk in iter(lambda: src.read(1 << 20), b""):
                    h.update(chunk)
            if h.hexdigest() != (entry.get("offline") or {}).get("images_sha256"):
                raise Refused("images.tar does not match the signed SHA-256")
        else:
            feed = verify(req.get("signed_feed") or {}, "feed", allow_dev)
            entry = next((e for e in feed.get("versions") or [] if e.get("version") == version), None)
            if not entry:
                raise Refused(f"{version} is not in the signed feed")
            f = None
        if entry.get("version") != version:
            raise Refused(f"the signed release is {entry.get('version')}, the request {version}")
        for k in ("platform", "edge"):
            if not DIGEST_RE.match(str((entry.get("images") or {}).get(k) or "")):
                raise Refused(f"the {k} image is not pinned by digest")
        if pv(version) <= pv(current) and not req.get("reinstall"):
            raise Refused(f"{version} is not newer than {current}")
        if pv(entry.get("min_from") or "1.0.0") > pv(current):
            raise Refused(f"{version} upgrades from {entry.get('min_from')} or later; this server runs {current}")
        return entry, f

    def backup(self, current: str) -> pathlib.Path:
        b = self.dir / "backups"
        b.mkdir(parents=True, exist_ok=True)
        stamp = time.strftime("%Y%m%d-%H%M%S", time.gmtime())
        dump = b / f"opcare-{current}-{stamp}.dump"
        self.host.run(*self.host.compose, "exec", "-T", "db", "pg_dump", "-U", "opcare", "-Fc", "opcare", out=dump)
        if not dump.exists() or dump.stat().st_size == 0:
            raise Refused("the database backup is empty")
        sec = b / f"opcare-secrets-{current}-{stamp}.tgz"
        with tarfile.open(sec, "w:gz") as t:
            for name in (".env", "secrets", "mosquitto/passwd"):
                if (self.deploy / name).exists():
                    t.add(self.deploy / name, arcname=name)
        os.chmod(sec, 0o600)
        self.say(f"backed up the database ({dump.stat().st_size:,} bytes) and the secrets")
        return dump

    def images(self, entry: dict, f: pathlib.Path | None) -> None:
        v = entry["version"]
        if f:
            with tempfile.TemporaryDirectory(dir=self.dir) as tmp, tarfile.open(f) as t:
                try:
                    t.extract("images.tar", tmp, filter="data")
                except TypeError:                         # Python before 3.12: one fixed, known member name
                    t.extract("images.tar", tmp)  # nosec B202 – only images.tar, after its signed SHA-256 matched
                self.host.run("docker", "load", "-i", str(pathlib.Path(tmp) / "images.tar"))
            self.say(f"loaded the images of {v} from {f.name}")
        else:
            for k, ref in entry["images"].items():
                self.host.run("docker", "pull", ref)
                self.host.run("docker", "tag", ref, f"{LOCAL[k]}:{v}")
            self.say(f"pulled the images of {v} by digest")

    def healthy_on(self, version: str) -> bool:
        want = self.host.run("docker", "image", "inspect", "-f", "{{.Id}}", f"{LOCAL['platform']}:{version}", check=False).strip()
        t0 = time.monotonic()
        while time.monotonic() - t0 < self.wait_s:
            cid = self.host.run(*self.host.compose, "ps", "-q", "platform", check=False).strip()
            if cid:
                got = self.host.run("docker", "inspect", "-f", "{{.Image}} {{if .State.Health}}{{.State.Health.Status}}{{end}}", cid, check=False).split()
                if got and want and got[0] == want and got[-1] == "healthy":
                    return True
            self.host.sleep(5)
        return False

    def up(self) -> None:
        self.host.run(*self.host.compose, "up", "-d", "--no-build", "--pull", "never")

    def handle(self, req: dict) -> dict:
        env = self.env()
        current = env.get("OPCARE_VERSION") or req.get("from") or "1.0.0"
        allow_dev = env.get("OPCARE_ALLOW_DEV_UPDATES") == "1"
        res = {"request_id": req.get("request_id"), "version": req.get("version"), "from": current, "started": _now()}
        dump = None
        try:
            self.say(f"update {current} → {req.get('version')} requested by {req.get('requested_by')}")
            entry, f = self.check(req, allow_dev, current)
            dump = self.backup(current)
            self.images(entry, f)
            self.set_version(entry["version"])
            self.up()
            if self.healthy_on(entry["version"]):
                self.say(f"{entry['version']} is running and healthy")
                res.update(status="done", detail=f"{current} → {entry['version']}")
            else:
                self.say(f"{entry['version']} did not come up healthy in {self.wait_s} s: rolling back")
                self.rollback(current, dump)
                res.update(status="rolled_back", detail=f"{entry['version']} did not come up healthy; back on {current}")
        except Refused as e:
            self.say(f"refused: {e}")
            res.update(status="refused", detail=str(e))
        except (subprocess.CalledProcessError, OSError, tarfile.TarError, KeyError, ValueError) as e:
            self.say(f"failed: {e}")
            if dump:
                self.rollback(current, dump)
                res.update(status="rolled_back", detail=f"failed ({e}); back on {current}")
            else:
                res.update(status="failed", detail=str(e)[:300])
        res.update(finished=_now(), log=self.log[-100:])
        tmp = self.dir / "result.json.tmp"
        tmp.write_text(json.dumps(res, indent=1))
        tmp.replace(self.dir / "result.json")
        return res

    def rollback(self, previous: str, dump: pathlib.Path | None) -> None:
        self.set_version(previous)
        try:
            self.host.run(*self.host.compose, "stop", "platform", "edge", check=False)
            if dump:
                self.host.run(*self.host.compose, "exec", "-T", "db", "pg_restore", "-U", "opcare", "-d", "opcare", "--clean", "--if-exists",
                              stdin=dump, check=False)
                self.say("restored the database from the backup")
            self.up()
            ok = self.healthy_on(previous)
            self.say(f"rolled back to {previous}" + ("" if ok else " (not healthy yet: check docker compose ps)"))
        except (subprocess.CalledProcessError, OSError) as e:
            self.say(f"roll back needs a hand: {e}")


def _now() -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())


def main(argv=None) -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("run")
    sub.add_parser("status")
    sub.add_parser("install")
    a = ap.parse_args(argv)
    u = Updater()
    if a.cmd == "status":
        for n in ("request.json", "result.json"):
            p = u.dir / n
            print(f"{n}: {p.read_text() if p.exists() else '(none)'}")
        return
    if a.cmd == "install":
        if shutil.which("systemctl") is None:
            raise SystemExit("systemd not found: run 'updater.py run' every minute from cron or the site's scheduler")
        u.dir.mkdir(exist_ok=True)
        (u.dir / "incoming").mkdir(exist_ok=True)
        for d in (u.dir, u.dir / "incoming"):
            os.chown(d, 10002, 10002)                      # the platform container's user (deploy/setup.py OPCARE_UID) writes requests
        pathlib.Path("/etc/systemd/system/opcare-updater.service").write_text(UNIT.format(python=sys.executable, script=pathlib.Path(__file__).resolve()))
        pathlib.Path("/etc/systemd/system/opcare-updater.timer").write_text(TIMER)
        subprocess.run(["systemctl", "daemon-reload"], check=True)
        subprocess.run(["systemctl", "enable", "--now", "opcare-updater.timer"], check=True)
        print("the updater runs every minute (systemctl status opcare-updater.timer)")
        return
    req = u.pending()
    if req:
        res = u.handle(req)
        print(json.dumps({k: v for k, v in res.items() if k != "log"}))


if __name__ == "__main__":
    main()
