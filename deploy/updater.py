"""The host's updater (roadmap step 8.3): installs the update the admin chose under Admin → Updates, and rolls back if
the new version does not come up. Runs on the server as root; standard library and `cryptography` only.

    sudo python3 deploy/updater.py install      # copies itself to /usr/local/lib/opcare/, a systemd timer runs it every minute
    sudo python3 deploy/updater.py run          # once: finish an interrupted update, then handle the waiting request
    python3 deploy/updater.py status

Trust. The platform (a container, uid 10002) writes deploy/updates/request.json and reads result.json there; it never
touches Docker. The updater treats that folder as hostile: everything in it is opened without following links, must be
a regular file and is size-capped; offline update files are COPIED into the updater's own folder
(/var/lib/opcare-updater, root only, 0700) before anything is checked, and only the copy is ever used; result.json is
written as a new file renamed into place. Backups, the journal and what the updater remembers live in its own folder,
never in the shared one. Values from the request are validated; the version installed comes from Opcare's signature.

For each new request the updater:
  1. checks the release is Opcare's: the signed feed (with its own copy of the release keys, which must be production
     keys unless deploy/.env says OPCARE_ALLOW_DEV_UPDATES=1), no older than the newest feed it has seen, on this server's
     channel (OPCARE_UPDATE_CHANNEL in deploy/.env, stable by default), strictly newer than the version running, and
     upgrading from it; for an offline file, update.json signed the same way and images.tar matching its signed SHA-256,
     an uncompressed tar holding only opcare/daq-platform:<version> and opcare/edge-agent:<version>;
  2. backs up the database (pg_dump, checked with pg_restore --list) and the secrets into its own folder;
  3. gets the images: docker load of the checked copy, or docker pull by digest where deploy/.env says
     OPCARE_UPDATE_SOURCE=online (customer servers take offline files only, the default);
  4. writes its journal, sets OPCARE_VERSION in deploy/.env and runs docker compose up -d;
  5. waits up to 5 minutes for the platform (healthy) and the edge agent (running) on the new images;
  6. if they do not come up: the previous OPCARE_VERSION; if the schema changed, the backup restored into
     opcare_restore (TimescaleDB's pre/post restore) and swapped in only when that worked, the replaced database kept
     as opcare_failed_<time>; the previous version started; the result says whether the restore succeeded.
An update cut short (a reboot, a crash) is finished or rolled back at the next run, from the journal.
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
import secrets
import shutil
import stat
import subprocess
import sys
import tarfile
import time

HERE = pathlib.Path(__file__).resolve().parent

# A copy of platform/daq_platform/release_keys.py (checked equal by platform/tests/test_updates.py and the release).
TRUSTED: dict[str, tuple[str, str]] = {
    "opcare-release-dev-1": ("iyPM7/OMDpplFklpfhqHI48PxiaT/3XkTXgtksmM1bo=", "development"),
    # "opcare-release-1": ("<the public key printed by keygen>", "production"),
}
VERSION_RE = re.compile(r"^(\d{1,4})\.(\d{1,4})\.(\d{1,4})(?:-([0-9A-Za-z]{1,20}(?:\.[0-9A-Za-z]{1,20}){0,4}))?$")
DIGEST_RE = re.compile(r"^[\w./:-]{1,200}@sha256:[0-9a-f]{64}$")
FILE_RE = re.compile(r"^opcare-update-[0-9A-Za-z.\-]{1,40}\.tar$")
ID_RE = re.compile(r"^[\w.-]{1,64}$")
LOCAL = {"platform": "opcare/daq-platform", "edge": "opcare/edge-agent"}
STATE = pathlib.Path(os.environ.get("OPCARE_UPDATER_STATE", "/var/lib/opcare-updater"))
INSTALLED = pathlib.Path("/usr/local/lib/opcare/updater.py")
O_NOFOLLOW = getattr(os, "O_NOFOLLOW", 0)
O_DIRECTORY = getattr(os, "O_DIRECTORY", 0)

UNIT = """[Unit]
Description=Opcare platform updater (installs the update chosen under Admin -> Updates)
After=docker.service
[Service]
Type=oneshot
ExecStart={python} {script} --deploy {deploy} run
ProtectSystem=full
NoNewPrivileges=yes
PrivateTmp=yes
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


def pv(v) -> tuple:
    m = VERSION_RE.match(v) if isinstance(v, str) else None
    if not m:
        raise Refused(f"not a version: {str(v)[:40]!r}")
    a, b, c, pre = m.groups()
    # pre-release parts as (0, number, "") or (1, 0, text): numbers and words never meet in a comparison
    parts = tuple((0, int(x), "") if x.isdigit() else (1, 0, x) for x in pre.split(".")) if pre else ()
    return (int(a), int(b), int(c), (1,) if not pre else (0,) + parts)


def canonical(doc) -> bytes:
    return json.dumps(doc, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode()


def signed_bytes(what: str, doc) -> bytes:
    """What the signature covers: the kind of document and the document (a feed cannot pass for an update file)."""
    return canonical({"kind": what, "doc": doc})


def verify(doc: dict, what: str, allow_dev: bool) -> dict:
    from cryptography.exceptions import InvalidSignature
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey
    if not isinstance(doc, dict) or not isinstance(doc.get(what), dict):
        raise Refused(f"not a signed {what}")
    key = TRUSTED.get(str(doc.get("key_id")))
    if not key or (key[1] == "development" and not allow_dev):
        raise Refused(f"signed with a key this server does not trust ({str(doc.get('key_id'))[:40]})")
    try:
        Ed25519PublicKey.from_public_bytes(base64.b64decode(key[0])).verify(base64.b64decode(str(doc.get("signature") or "")), signed_bytes(what, doc[what]))
    except (InvalidSignature, ValueError, TypeError):
        raise Refused(f"the {what}'s signature does not match") from None
    return doc[what]


# ---------------------------------------------------------------- files in the shared (hostile) folder
def open_dir(path: pathlib.Path, dir_fd: int | None = None) -> int:
    return os.open(str(path), os.O_RDONLY | O_DIRECTORY | O_NOFOLLOW, dir_fd=dir_fd)


def open_regular(dir_fd: int, name: str) -> int:
    """A regular file in the shared folder, opened without following a link; anything else is refused."""
    fd = os.open(name, os.O_RDONLY | O_NOFOLLOW | getattr(os, "O_NONBLOCK", 0), dir_fd=dir_fd)
    if not stat.S_ISREG(os.fstat(fd).st_mode):
        os.close(fd)
        raise Refused(f"{name} is not a regular file")
    return fd


def read_small(dir_fd: int, name: str, cap: int = 4 * 1024 * 1024) -> bytes:
    fd = open_regular(dir_fd, name)
    with os.fdopen(fd, "rb") as f:
        data = f.read(cap + 1)
    if len(data) > cap:
        raise Refused(f"{name} is too large")
    return data


def write_replace(dir_fd: int, name: str, data: bytes, mode: int = 0o644) -> None:
    """A new file, renamed into place: never writes through a link or into a file someone else prepared."""
    tmp = f".{name}.{os.getpid()}.tmp"
    try:
        os.unlink(tmp, dir_fd=dir_fd)                       # removes a planted link itself, never its target
    except FileNotFoundError:
        pass
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL | O_NOFOLLOW, mode, dir_fd=dir_fd)
    with os.fdopen(fd, "wb") as f:
        f.write(data)
        f.flush()
        os.fsync(f.fileno())
    os.replace(tmp, name, src_dir_fd=dir_fd, dst_dir_fd=dir_fd)


def private_file(path: pathlib.Path):
    """A new file in the updater's own folder, 0600, refused if anything is already there."""
    return os.fdopen(os.open(str(path), os.O_WRONLY | os.O_CREAT | os.O_EXCL | O_NOFOLLOW, 0o600), "wb")


class Host:
    """What the updater does to the server: commands. Tests replace it."""

    def __init__(self, deploy: pathlib.Path):
        self.deploy = deploy
        self.compose = ["docker", "compose", "-f", str(deploy / "docker-compose.yml")]

    def run(self, *cmd: str, out=None, stdin: pathlib.Path | None = None, check: bool = True) -> str:
        if out is not None:
            subprocess.run(cmd, check=check, stdout=out)
            return ""
        if stdin:
            with open(stdin, "rb") as f:
                return subprocess.run(cmd, check=check, stdin=f, capture_output=True, text=True).stdout
        return subprocess.run(cmd, check=check, capture_output=True, text=True).stdout

    def sleep(self, s: float) -> None:
        time.sleep(s)


class Updater:
    def __init__(self, deploy: pathlib.Path = HERE, host: Host | None = None, wait_s: int = 300, state: pathlib.Path | None = None):
        self.deploy = deploy
        self.dir = deploy / "updates"
        self.state = state or STATE
        self.host = host or Host(deploy)
        self.wait_s = wait_s
        self.log: list[str] = []

    def say(self, text: str) -> None:
        line = f"{datetime.datetime.now(datetime.timezone.utc).strftime('%H:%M:%S')} {text}"
        self.log.append(line)
        print(line, flush=True)

    # -- its own folder
    def prepare(self) -> None:
        for d in (self.state, self.state / "backups", self.state / "work"):
            d.mkdir(mode=0o700, parents=True, exist_ok=True)
            st = os.lstat(d)
            if stat.S_ISLNK(st.st_mode) or not stat.S_ISDIR(st.st_mode):
                raise SystemExit(f"{d} must be a directory")
            os.chmod(d, 0o700)
            if hasattr(os, "geteuid") and os.geteuid() == 0 and st.st_uid != 0:
                raise SystemExit(f"{d} must belong to root")

    def remembered(self) -> dict:
        try:
            return json.loads((self.state / "state.json").read_text())
        except (OSError, ValueError):
            return {}

    def remember(self, **kv) -> None:
        st = {**self.remembered(), **kv}
        tmp = self.state / "state.json.tmp"
        tmp.unlink(missing_ok=True)
        with private_file(tmp) as f:
            f.write(json.dumps(st, indent=1).encode())
        os.replace(tmp, self.state / "state.json")

    # -- deploy/.env (root's; the container never sees it)
    def env(self) -> dict:
        out = {}
        f = self.deploy / ".env"
        if f.exists():
            for line in f.read_text().splitlines():
                if "=" in line and not line.lstrip().startswith("#"):
                    k, v = line.split("=", 1)
                    out[k.strip()] = v.strip()
        return out

    def set_version(self, v: str) -> None:
        pv(v)
        f = self.deploy / ".env"
        lines = f.read_text().splitlines() if f.exists() else []
        lines = [ln for ln in lines if not ln.startswith("OPCARE_VERSION=")] + [f"OPCARE_VERSION={v}"]
        tmp = f.with_name(".env.updater.tmp")
        tmp.unlink(missing_ok=True)
        with private_file(tmp) as fh:
            fh.write(("\n".join(lines) + "\n").encode())
        os.replace(tmp, f)

    # -- the request
    def pending(self) -> dict | None:
        try:
            fd = open_dir(self.dir)
        except OSError:
            return None
        try:
            try:
                req = json.loads(read_small(fd, "request.json", 4 * 1024 * 1024))
            except (OSError, ValueError, Refused):
                return None
            if not isinstance(req, dict) or not ID_RE.match(str(req.get("request_id") or "")):
                return None
            if req["request_id"] in self.remembered().get("handled", []):
                return None
            return req
        finally:
            os.close(fd)

    def check(self, req: dict, allow_dev: bool, current: str, channel: str) -> tuple[dict, pathlib.Path | None]:
        """The signed release entry for the request, and the checked copy of the offline images (or None)."""
        version = req.get("version")
        pv(version)
        work = self.state / "work"
        images = None
        if req.get("file") is not None:
            name = req["file"]
            if not isinstance(name, str) or not FILE_RE.match(name):
                raise Refused("not an update file name")
            copy = work / f"{req['request_id']}.tar"
            self.copy_in(name, copy)
            with tarfile.open(copy, "r:") as t:                 # uncompressed only: nothing inside can be larger than the file
                entry = verify(json.loads(t.extractfile("update.json").read(1 << 20)), "update", allow_dev)
                member = t.getmember("images.tar")
                if not member.isfile() or member.issparse() or member.size > copy.stat().st_size:
                    raise Refused("images.tar is not a plain file inside the update file")
                images = work / f"{req['request_id']}-images.tar"
                h = hashlib.sha256()
                images.unlink(missing_ok=True)
                with t.extractfile(member) as src, private_file(images) as dst:
                    for chunk in iter(lambda: src.read(1 << 20), b""):
                        h.update(chunk)
                        dst.write(chunk)
            copy.unlink()
            if h.hexdigest() != (entry.get("offline") or {}).get("images_sha256"):
                raise Refused("images.tar does not match the signed SHA-256")
            self.only_opcare(images, str(entry.get("version")))
        else:
            feed = verify(req.get("signed_feed") or {}, "feed", allow_dev)
            if feed.get("channel") != channel:
                raise Refused(f"the feed is for the {feed.get('channel')} channel, this server follows {channel}")
            seen = self.remembered().get("issued", {})
            last = seen.get(channel)
            if last and str(feed.get("issued") or "") < last:
                raise Refused(f"the feed was issued {feed.get('issued')}, before one already seen ({last})")
            # remembered as soon as it is verified, used or not: an older feed (one listing a version withdrawn since)
            # is refused from then on, also on a server that has never installed through the updater
            self.remember(issued={**seen, channel: str(feed.get("issued") or "")})
            entry = next((e for e in feed.get("versions") or [] if isinstance(e, dict) and e.get("version") == version), None)
            if not entry:
                raise Refused(f"{version} is not in the signed feed")
            req["_issued"] = feed.get("issued")
        if entry.get("version") != version:
            raise Refused(f"the signed release is {entry.get('version')}, the request {version}")
        if channel == "stable" and pv(version)[3] != (1,):
            raise Refused(f"{version} is a preview: this server follows the stable channel")
        for k in ("platform", "edge"):
            if not DIGEST_RE.match(str((entry.get("images") or {}).get(k) or "")):
                raise Refused(f"the {k} image is not pinned by digest")
        if pv(version) <= pv(current):
            raise Refused(f"{version} is not newer than {current}: going back to an older release is refused")
        if pv(entry.get("min_from") or "1.0.0") > pv(current):
            raise Refused(f"{version} upgrades from {entry.get('min_from')} or later; this server runs {current}")
        return entry, images

    def copy_in(self, name: str, dest: pathlib.Path, cap: int = 16 * 1024 ** 3) -> None:
        """The offline file copied out of the shared folder (no link followed) into the updater's own folder."""
        dfd = open_dir(self.dir)
        try:
            ifd = open_dir(pathlib.Path("incoming"), dir_fd=dfd)
            try:
                fd = open_regular(ifd, name)
            finally:
                os.close(ifd)
        finally:
            os.close(dfd)
        n = 0
        dest.unlink(missing_ok=True)
        with os.fdopen(fd, "rb") as src, private_file(dest) as dst:
            for chunk in iter(lambda: src.read(1 << 20), b""):
                n += len(chunk)
                if n > cap:
                    raise Refused("the update file is too large")
                dst.write(chunk)

    def only_opcare(self, images: pathlib.Path, version: str) -> None:
        """images.tar (docker save) may carry only Opcare's two images of this version: an update never replaces the
        database's or the broker's image, nor any other."""
        allowed = {f"{LOCAL['platform']}:{version}", f"{LOCAL['edge']}:{version}"}
        tags = set()
        with tarfile.open(images) as t:
            names = t.getnames()
            if "manifest.json" in names:
                for m in json.loads(t.extractfile("manifest.json").read(1 << 20)):
                    tags |= set(m.get("RepoTags") or [])
            if "repositories" in names:                          # the legacy file docker load also applies
                for repo, tagmap in (json.loads(t.extractfile("repositories").read(1 << 20)) or {}).items():
                    tags |= {f"{repo}:{tag}" for tag in (tagmap or {})}
            if "index.json" in names:
                for m in json.loads(t.extractfile("index.json").read(1 << 20)).get("manifests", []):
                    a = m.get("annotations") or {}
                    for k in ("io.containerd.image.name", "org.opencontainers.image.ref.name"):
                        v = a.get(k)
                        if v and ":" in v:
                            tags.add(v[len("docker.io/"):] if v.startswith("docker.io/") else v)
        if not tags or not tags <= allowed:
            raise Refused(f"the update's images must be {sorted(allowed)} only, not {sorted(tags - allowed) or 'untagged'}")

    def backup(self, current: str) -> pathlib.Path:
        b = self.state / "backups"
        stamp = time.strftime("%Y%m%d-%H%M%S", time.gmtime())
        dump = b / f"opcare-{current}-{stamp}.dump"
        with private_file(dump) as f:
            self.host.run(*self.host.compose, "exec", "-T", "db", "pg_dump", "-U", "opcare", "-Fc", "opcare", out=f)
        if dump.stat().st_size == 0:
            raise Refused("the database backup is empty")
        listing = self.host.run(*self.host.compose, "exec", "-T", "db", "pg_restore", "--list", stdin=dump)
        if not listing.strip():
            raise Refused("the database backup cannot be read back (pg_restore --list)")
        sec = b / f"opcare-secrets-{current}-{stamp}.tgz"
        with private_file(sec) as f, tarfile.open(fileobj=f, mode="w:gz") as t:
            for name in (".env", "secrets", "mosquitto/passwd"):
                if (self.deploy / name).exists():
                    t.add(self.deploy / name, arcname=name)
        self.say(f"backed up the database ({dump.stat().st_size:,} bytes, readable) and the secrets into {b}")
        return dump

    def images(self, entry: dict, images: pathlib.Path | None) -> None:
        v = entry["version"]
        if images:
            out = self.host.run("docker", "load", "-i", str(images))
            loaded = {ln.split(":", 1)[1].strip() for ln in out.splitlines() if ln.startswith("Loaded image:")}
            if loaded - {f"{LOCAL['platform']}:{v}", f"{LOCAL['edge']}:{v}"}:
                raise Refused(f"docker loaded unexpected images: {sorted(loaded)}")
            images.unlink(missing_ok=True)
            self.say(f"loaded the images of {v} from the checked copy of the offline file")
        else:
            for k, ref in entry["images"].items():
                if k not in LOCAL:
                    continue
                self.host.run("docker", "pull", ref)
                self.host.run("docker", "tag", ref, f"{LOCAL[k]}:{v}")
            self.say(f"pulled the images of {v} by digest")

    def healthy_on(self, version: str) -> bool:
        want = {k: self.host.run("docker", "image", "inspect", "-f", "{{.Id}}", f"{LOCAL[k]}:{version}", check=False).strip() for k in LOCAL}
        t0 = time.monotonic()
        while time.monotonic() - t0 < self.wait_s:
            if self._on("platform", want["platform"], healthy=True) and self._on("edge", want["edge"], healthy=False, optional=True):
                return True
            self.host.sleep(5)
        return False

    def _on(self, service: str, image_id: str, healthy: bool, optional: bool = False) -> bool:
        cid = self.host.run(*self.host.compose, "ps", "-q", service, check=False).strip()
        if not cid:
            return optional
        got = self.host.run("docker", "inspect", "-f", "{{.Image}} {{.State.Running}} {{if .State.Health}}{{.State.Health.Status}}{{end}}", cid, check=False).split()
        if not got or not image_id or got[0] != image_id or (len(got) > 1 and got[1] != "true"):
            return False
        return got[-1] == "healthy" if healthy else True

    def up(self) -> None:
        self.host.run(*self.host.compose, "up", "-d", "--no-build", "--pull", "never")

    # -- journal: an update cut short is finished or rolled back
    def journal(self, doc: dict | None) -> None:
        j = self.state / "journal.json"
        if doc is None:
            j.unlink(missing_ok=True)
            return
        tmp = self.state / "journal.json.tmp"
        tmp.unlink(missing_ok=True)
        with private_file(tmp) as f:
            f.write(json.dumps(doc).encode())
        os.replace(tmp, j)

    def recover(self) -> dict | None:
        try:
            j = json.loads((self.state / "journal.json").read_text())
        except (OSError, ValueError):
            return None
        self.say(f"an update to {j.get('version')} was cut short: checking it")
        res = {"request_id": j.get("request_id"), "version": j.get("version"), "from": j.get("from"), "started": j.get("started")}
        if self.healthy_on(j["version"]):
            res.update(status="done", detail=f"{j['from']} → {j['version']} (finished after an interruption)")
        else:
            ok = self.rollback(j["from"], pathlib.Path(j["dump"]) if j.get("dump") else None, j.get("schema"))
            res.update(status="rolled_back" if ok else "rollback_failed",
                       detail=f"cut short; back on {j['from']}" + ("" if ok else f" but the database restore failed: restore {j.get('dump')} by hand"))
        self.finish(res)
        return res

    def finish(self, res: dict) -> None:
        res.update(finished=_now(), log=self.log[-100:])
        try:
            fd = open_dir(self.dir)
            try:
                write_replace(fd, "result.json", json.dumps(res, indent=1).encode())
            finally:
                os.close(fd)
        except OSError as e:
            self.say(f"cannot write the result: {e}")
        handled = (self.remembered().get("handled", []) + [res.get("request_id")])[-50:]
        self.remember(handled=handled)
        self.journal(None)

    def handle(self, req: dict) -> dict:
        env = self.env()
        res = {"request_id": req.get("request_id"), "version": str(req.get("version"))[:40], "started": _now()}
        dump = schema = None
        current = env.get("OPCARE_VERSION")
        try:
            if not current:
                raise Refused("OPCARE_VERSION is not set in deploy/.env")
            res["from"] = current
            allow_dev = env.get("OPCARE_ALLOW_DEV_UPDATES") == "1"
            channel = env.get("OPCARE_UPDATE_CHANNEL", "stable")
            if channel not in ("stable", "preview"):
                raise Refused(f"OPCARE_UPDATE_CHANNEL must be stable or preview, not {channel}")
            self.say(f"update {current} → {res['version']} requested by {str(req.get('requested_by'))[:60]}")
            if req.get("file") is None and env.get("OPCARE_UPDATE_SOURCE", "offline") != "online":
                raise Refused("this server takes updates from offline files only (OPCARE_UPDATE_SOURCE=offline in deploy/.env)")
            entry, images = self.check(req, allow_dev, current, channel)
            schema = self.schema()
            dump = self.backup(current)
            self.images(entry, images)
            self.data_key()
            self.journal({"request_id": req["request_id"], "version": entry["version"], "from": current, "dump": str(dump), "schema": schema,
                          "started": res["started"]})
            self.set_version(entry["version"])
            self.up()
            if self.healthy_on(entry["version"]):
                self.say(f"{entry['version']} is running and healthy")
                res.update(status="done", detail=f"{current} → {entry['version']}")
                if req.get("_issued"):
                    self.remember(issued={**self.remembered().get("issued", {}), channel: req["_issued"]})
            else:
                self.say(f"{entry['version']} did not come up healthy in {self.wait_s} s: rolling back")
                ok = self.rollback(current, dump, schema)
                res.update(status="rolled_back" if ok else "rollback_failed",
                           detail=f"{entry['version']} did not come up healthy; back on {current}" + ("" if ok else f", but the database restore failed: restore {dump} by hand"))
        except Refused as e:
            self.say(f"refused: {e}")
            res.update(status="refused", detail=str(e))
        except Exception as e:                              # noqa: BLE001 – whatever happens, the server goes back
            self.say(f"failed: {type(e).__name__}: {e}")
            if dump and current and self.env().get("OPCARE_VERSION") != current:
                ok = self.rollback(current, dump, schema)
                res.update(status="rolled_back" if ok else "rollback_failed", detail=f"failed ({e}); back on {current}")
            else:
                res.update(status="failed", detail=f"{type(e).__name__}: {str(e)[:300]}")
        for p in (self.state / "work").glob(f"{req.get('request_id')}*"):
            p.unlink(missing_ok=True)
        self.finish(res)
        return res

    def data_key(self) -> None:
        """Servers installed before 9.0 get the data key that seals secrets in the database (setup.py writes it on new
        ones): 32 random bytes, readable only by the platform container's user. An existing key is never touched."""
        d = self.deploy / "secrets" / "platform"
        p = d / "data_key"
        if not d.is_dir() or p.exists() or p.is_symlink():
            return
        fd = os.open(p, os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0), 0o400)
        with os.fdopen(fd, "w") as f:
            f.write(base64.b64encode(secrets.token_bytes(32)).decode() + "\n")
        if hasattr(os, "geteuid") and os.geteuid() == 0:
            os.chown(p, 10002, 10002)                          # the platform container's user (deploy/setup.py OPCARE_UID)
        self.say("made the data key that seals secrets in the database (secrets/platform/data_key)")

    def schema(self) -> int | None:
        """The platform's database schema version, or None if it cannot be read."""
        try:
            out = self.host.run(*self.host.compose, "exec", "-T", "db", "psql", "-U", "opcare", "-d", "opcare", "-tAc",
                                "SELECT version FROM schema_version")
            return int(str(out).strip().splitlines()[0])
        except (subprocess.CalledProcessError, OSError, ValueError, IndexError):
            return None

    def swap(self, kept: str) -> None:
        """opcare_restore becomes opcare, opcare becomes kept, in ONE transaction: either both renames happen or
        neither, so there is never a moment (a failure, a power cut) without an opcare database. Nobody may be
        connected to either database for a rename: new connections are refused first, then the rest (TimescaleDB's
        workers included) ended; if the swap fails, opcare takes connections again, unchanged."""
        c = self.host.compose

        def sql(q: str, check: bool = True) -> None:
            self.host.run(*c, "exec", "-T", "db", "psql", "-U", "opcare", "-d", "postgres", "-v", "ON_ERROR_STOP=1", "-c", q, check=check)
        try:
            sql("ALTER DATABASE opcare WITH ALLOW_CONNECTIONS false; ALTER DATABASE opcare_restore WITH ALLOW_CONNECTIONS false;")
            sql("SELECT pg_terminate_backend(pid) FROM pg_stat_activity WHERE datname IN ('opcare', 'opcare_restore') AND pid <> pg_backend_pid();")
            sql(f"BEGIN; ALTER DATABASE opcare RENAME TO {kept}; ALTER DATABASE opcare_restore RENAME TO opcare; "
                f"ALTER DATABASE opcare WITH ALLOW_CONNECTIONS true; ALTER DATABASE {kept} WITH ALLOW_CONNECTIONS true; COMMIT;")
        except subprocess.CalledProcessError:
            sql("ALTER DATABASE opcare WITH ALLOW_CONNECTIONS true;", check=False)
            raise
        self._kept = kept

    def rollback(self, previous: str, dump: pathlib.Path | None, schema: int | None = None) -> bool:
        """The previous version, and the database as it was before the update. True if all of it worked.

        The live database is never dropped before a restore has worked: the backup is restored into opcare_restore,
        and only then swapped in by two renames in one transaction (swap), the database the new version left kept as
        opcare_failed_<time> for the admin to remove; TimescaleDB leaves restore mode after the swap. If the new version never changed the schema, the database is left as it is (no restore, no
        hours of downtime on a large site)."""
        ok = True
        self.set_version(previous)
        c = self.host.compose

        def sql(db: str, q: str) -> None:
            self.host.run(*c, "exec", "-T", "db", "psql", "-U", "opcare", "-d", db, "-v", "ON_ERROR_STOP=1", "-c", q)

        try:
            self.host.run(*c, "stop", "platform", "edge", check=False)
            if dump and schema is not None and self.schema() == schema:
                self.say(f"the database schema did not change (version {schema}): kept the database, no restore needed")
                self.host.run(*c, "exec", "-T", "db", "psql", "-U", "opcare", "-d", "opcare", "-c", "SELECT timescaledb_post_restore();", check=False)
            elif dump:
                sql("postgres", "DROP DATABASE IF EXISTS opcare_restore WITH (FORCE)")
                sql("postgres", "CREATE DATABASE opcare_restore OWNER opcare")
                try:
                    # restored with TimescaleDB in restore mode, which stays on until after the swap: no background
                    # worker in opcare_restore to block its rename
                    sql("opcare_restore", "CREATE EXTENSION IF NOT EXISTS timescaledb; SELECT timescaledb_pre_restore();")
                    self.host.run(*c, "exec", "-T", "db", "pg_restore", "-U", "opcare", "-d", "opcare_restore", "--no-owner", "--exit-on-error", stdin=dump)
                except subprocess.CalledProcessError:
                    self.host.run(*c, "exec", "-T", "db", "psql", "-U", "opcare", "-d", "postgres", "-c",
                                  "DROP DATABASE IF EXISTS opcare_restore WITH (FORCE)", check=False)
                    raise
                self.swap(f"opcare_failed_{time.strftime('%Y%m%d%H%M%S', time.gmtime())}")
                sql("opcare", "SELECT timescaledb_post_restore();")
                self.say(f"restored the database from {dump.name}; the database the new version left is kept as {self._kept} until an admin drops it")
        except subprocess.CalledProcessError as e:
            ok = False
            self.say(f"the database restore failed ({e}); the database opcare was left as the new version left it: restore {dump} by hand "
                     "(admin manual, chapter 10)")
        try:
            self.up()
            if not self.healthy_on(previous):
                ok = False
                self.say(f"{previous} is not healthy yet: check docker compose ps")
            else:
                self.say(f"rolled back to {previous}")
        except (subprocess.CalledProcessError, OSError) as e:
            ok = False
            self.say(f"starting {previous} failed: {e}")
        return ok

    def run_once(self) -> dict | None:
        self.prepare()
        res = self.recover()
        req = self.pending()
        return self.handle(req) if req else res


def _now() -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())


def main(argv=None) -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--deploy", default=str(HERE), help="the deploy folder (docker-compose.yml, .env, updates/)")
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("run")
    sub.add_parser("status")
    sub.add_parser("install")
    a = ap.parse_args(argv)
    deploy = pathlib.Path(a.deploy).resolve()
    u = Updater(deploy)
    if a.cmd == "status":
        for n in ("request.json", "result.json"):
            p = u.dir / n
            print(f"{n}: {p.read_text() if p.is_file() and not p.is_symlink() else '(none)'}")
        print(f"state: {u.remembered()}")
        return
    if a.cmd == "install":
        if shutil.which("systemctl") is None:
            raise SystemExit("systemd not found: run 'updater.py --deploy <folder> run' every minute from cron or the site's scheduler")
        if os.geteuid() != 0:
            raise SystemExit("run as root (sudo)")
        u.prepare()
        for d in (u.dir, u.dir / "incoming"):
            d.mkdir(exist_ok=True)
            os.chown(d, 10002, 10002)                      # the platform container's user (deploy/setup.py OPCARE_UID) writes requests
        INSTALLED.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy(pathlib.Path(__file__).resolve(), INSTALLED)    # root's copy: the checkout may belong to someone else
        os.chown(INSTALLED, 0, 0)
        os.chmod(INSTALLED, 0o755)
        pathlib.Path("/etc/systemd/system/opcare-updater.service").write_text(UNIT.format(python=sys.executable, script=INSTALLED, deploy=deploy))
        pathlib.Path("/etc/systemd/system/opcare-updater.timer").write_text(TIMER)
        subprocess.run(["systemctl", "daemon-reload"], check=True)
        subprocess.run(["systemctl", "enable", "--now", "opcare-updater.timer"], check=True)
        print(f"the updater runs every minute from {INSTALLED} (systemctl status opcare-updater.timer); "
              "run 'install' again after an update that changes deploy/updater.py")
        return
    res = u.run_once()
    if res:
        print(json.dumps({k: v for k, v in res.items() if k != "log"}))


if __name__ == "__main__":
    main()
