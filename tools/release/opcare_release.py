"""Opcare's release tool (roadmap step 8.3): the signed update feeds and offline update files. Runs at Opcare.

    python tools/release/opcare_release.py keygen --out ~/opcare-keys/opcare-release-1.pem
        makes Opcare's release signing key (keep the .pem offline and backed up, or put it in the OPCARE_RELEASE_KEY
        secret of the Release workflow); put the printed public key in platform/daq_platform/release_keys.py and
        deploy/updater.py as "opcare-release-1": (<key>, "production"), or let trust do it:

    python tools/release/opcare_release.py trust --public-key <the printed public key> [--key-id opcare-release-1]
        puts the public key in both key tables; commit the two files in a pull request

    python tools/release/opcare_release.py feed --channel stable --in stable.json --out stable.json \
        --key ~/opcare-keys/opcare-release-1.pem --key-id opcare-release-1 \
        --version 1.0.1 --summary "Fixes …" --summary-ar "يصلح …" [--security] [--min-from 1.0.0] \
        --platform-image ghcr.io/motawiekhaled-art/opcare-daq-platform@sha256:… \
        --edge-image ghcr.io/motawiekhaled-art/opcare-edge-agent@sha256:… \
        [--images-sha256 <of the offline images.tar>] [--support-until 2027-12-31]
        adds (or replaces) the version in the channel's feed, sets "issued" to now and signs it. Publish it on the
        support desk (Admin → Remote support → Release feeds) or any https address.

    python tools/release/opcare_release.py package --images opcare-1.0.1-offline/images.tar --out opcare-update-1.0.1.tar \
        --key … --key-id … --version 1.0.1 --platform-image … --edge-image … [--summary …]
        the offline update file for closed sites: update.json (signed) and images.tar

    python tools/release/opcare_release.py verify stable.json | opcare-update-1.0.1.tar

The development key (tools/release/development-release-key.pem, key id opcare-release-dev-1) is for tests and the
twin: installations trust it only with OPCARE_ALLOW_DEV_UPDATES=1.
"""
from __future__ import annotations

import argparse
import base64
import hashlib
import io
import json
import os
import pathlib
import sys
import tarfile
import time
from datetime import date

ROOT = pathlib.Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "platform"))
sys.path.insert(0, str(ROOT / "connectors" / "sdk-python"))

from daq_platform.updates import check_entry, check_feed, parse_version, signed_bytes, verify_signed  # noqa: E402

DEV_KEY = pathlib.Path(__file__).with_name("development-release-key.pem")
DEV_KEY_ID = "opcare-release-dev-1"


def _key(path: str | None):
    from cryptography.hazmat.primitives import serialization
    pem = pathlib.Path(path).expanduser().read_bytes() if path else (os.environ["OPCARE_RELEASE_KEY"].encode() if os.environ.get("OPCARE_RELEASE_KEY") else DEV_KEY.read_bytes())
    return serialization.load_pem_private_key(pem, password=None)


def sign(doc: dict, what: str, key_pem: bytes | None = None, key_path: str | None = None, key_id: str = DEV_KEY_ID) -> dict:
    from cryptography.hazmat.primitives import serialization
    if not key_pem and not key_path and not os.environ.get("OPCARE_RELEASE_KEY") and key_id != DEV_KEY_ID:
        raise SystemExit(f"--key-id {key_id} needs its key: --key <file> or the OPCARE_RELEASE_KEY environment variable")
    k = serialization.load_pem_private_key(key_pem, password=None) if key_pem else _key(key_path)
    return {what: doc, "key_id": key_id, "signature": base64.b64encode(k.sign(signed_bytes(what, doc))).decode()}


def entry(version: str, platform_image: str, edge_image: str, summary: str = "", summary_ar: str = "", security: bool = False,
          min_from: str = "1.0.0", notes_url: str | None = None, images_sha256: str | None = None, support_until: str | None = None,
          published: str | None = None) -> dict:
    v = parse_version(version)
    e = {"version": version, "published": published or time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()), "min_from": min_from,
         "security": bool(security), "summary": summary, "summary_ar": summary_ar,
         "notes_url": notes_url or f"https://github.com/motawiekhaled-art/Opcare-/blob/v{version}/docs/release/{version.split('-')[0]}.md",
         "images": {"platform": platform_image, "edge": edge_image},
         "support_until": support_until or date(date.today().year + 1, date.today().month, min(date.today().day, 28)).isoformat()}
    if images_sha256:
        e["offline"] = {"file": f"opcare-update-{version}.tar", "images_sha256": images_sha256}
    if v[3] != (1,):
        e["preview"] = True
    check_entry(e)
    return e


def add_to_feed(feed: dict | None, channel: str, e: dict) -> dict:
    feed = dict(feed or {"channel": channel, "versions": []})
    if feed.get("channel") != channel:
        raise SystemExit(f"the feed is for {feed.get('channel')}, not {channel}")
    if channel == "stable" and e.get("preview"):
        raise SystemExit(f"{e['version']} is a preview: publish it on the preview channel")
    feed["versions"] = sorted([x for x in feed.get("versions", []) if x["version"] != e["version"]] + [e], key=lambda x: parse_version(x["version"]), reverse=True)
    feed["issued"] = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
    check_feed(feed)
    return feed


def package(images: pathlib.Path, out: pathlib.Path, e: dict, key_pem: bytes | None = None, key_path: str | None = None, key_id: str = DEV_KEY_ID) -> dict:
    h = hashlib.sha256()
    with open(images, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    e = {**e, "offline": {"file": out.name, "images_sha256": h.hexdigest()}}
    doc = sign(e, "update", key_pem, key_path, key_id)
    data = json.dumps(doc, indent=1).encode()
    with tarfile.open(out, "w") as t:
        info = tarfile.TarInfo("update.json")
        info.size, info.mtime = len(data), int(time.time())
        t.addfile(info, io.BytesIO(data))
        t.add(images, arcname="images.tar")
    return doc


def check_keys(key_id: str) -> int:
    """0 when key_id is a production key in release_keys.py and in deploy/updater.py (and the tables are equal)."""
    from daq_platform.release_keys import TRUSTED
    sys.path.insert(0, str(ROOT / "deploy"))
    import updater
    problems = []
    if TRUSTED != updater.TRUSTED:
        problems.append("platform/daq_platform/release_keys.py and deploy/updater.py trust different keys")
    if TRUSTED.get(key_id, ("", ""))[1] != "production":
        problems.append(f"{key_id} is not a production key in release_keys.py: sites would refuse this release's updates")
    elif os.environ.get("OPCARE_RELEASE_KEY"):
        # the signing secret must be the private half of the listed key, or every site would refuse the signatures
        from cryptography.hazmat.primitives import serialization
        try:
            pub = _key(None).public_key().public_bytes(serialization.Encoding.Raw, serialization.PublicFormat.Raw)
        except (ValueError, TypeError) as e:
            problems.append(f"the OPCARE_RELEASE_KEY secret is not a readable private key: {e}")
        else:
            if base64.b64encode(pub).decode() != TRUSTED[key_id][0]:
                problems.append(f"the OPCARE_RELEASE_KEY secret is not the private key of {key_id} in release_keys.py")
    else:
        problems.append("the OPCARE_RELEASE_KEY secret is not set")
    for p in problems:
        print(f"::error::{p}")
    return 1 if problems else 0


def trust(public_key: str, key_id: str, root: pathlib.Path | None = None) -> int:
    """Opcare's production public key into platform/daq_platform/release_keys.py and deploy/updater.py (the two tables
    a test keeps equal), in place of the commented line. Only the public half: the private key never comes here."""
    import re
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey
    pk = public_key.strip()
    if "PRIVATE" in pk or "-----" in pk:
        print("that is a private key: give only the 'public key' line keygen printed, and keep the .pem offline")
        return 2
    try:
        raw = base64.b64decode(pk, validate=True)
        Ed25519PublicKey.from_public_bytes(raw)
    except Exception:                                          # noqa: BLE001
        print("not an Ed25519 public key (base64 of 32 bytes): copy the 'public key' line keygen printed")
        return 2
    if not re.fullmatch(r"opcare-release-[0-9a-z-]+", key_id) or "dev" in key_id:
        print("key id: opcare-release-<n>, not a development id")
        return 2
    root = root or pathlib.Path(__file__).resolve().parents[2]
    line = f'    "{key_id}": ("{pk}", "production"),'
    for f in (root / "platform/daq_platform/release_keys.py", root / "deploy/updater.py"):
        text = f.read_text()
        if f'"{key_id}"' in text and "# " + f'"{key_id}"' not in text:
            print(f"{f.relative_to(root)}: {key_id} is already trusted")
            return 2
        if pk in text:
            print(f"{f.relative_to(root)}: this key is already trusted")
            return 2
        new, n = re.subn(r'^    # "opcare-release-1": \("<the public key printed by keygen>", "production"\),$', line, text, count=1, flags=re.M)
        if not n:
            new, n = re.subn(r'^(TRUSTED: dict\[str, tuple\[str, str\]\] = \{\n)', lambda m: m.group(1) + line + "\n", text, count=1, flags=re.M)
        if not n:
            print(f"{f.relative_to(root)}: the key table was not found")
            return 2
        f.write_text(new)
        print(f"{f.relative_to(root)}: {key_id} trusted")
    return 0


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    k = sub.add_parser("keygen")
    k.add_argument("--out", required=True)
    for name in ("feed", "package"):
        p = sub.add_parser(name)
        p.add_argument("--key")
        p.add_argument("--key-id", default=DEV_KEY_ID)
        p.add_argument("--version", required=True)
        p.add_argument("--platform-image", required=True)
        p.add_argument("--edge-image", required=True)
        p.add_argument("--summary", default="")
        p.add_argument("--summary-ar", default="")
        p.add_argument("--security", action="store_true")
        p.add_argument("--min-from", default="1.0.0")
        p.add_argument("--notes-url")
        p.add_argument("--support-until")
        p.add_argument("--out", required=True)
        if name == "feed":
            p.add_argument("--channel", choices=("stable", "preview"), required=True)
            p.add_argument("--in", dest="inp")
            p.add_argument("--images-sha256")
        else:
            p.add_argument("--images", required=True)
    v = sub.add_parser("verify")
    v.add_argument("file")
    tr = sub.add_parser("trust", help="put Opcare's production public key in both key tables (platform and updater)")
    tr.add_argument("--public-key", required=True, help="the 'public key' line keygen printed (base64 of 32 bytes)")
    tr.add_argument("--key-id", default="opcare-release-1")
    ck = sub.add_parser("check-keys", help="a publishing release: the production key is trusted by the platform and the updater")
    ck.add_argument("--key-id", required=True)
    a = ap.parse_args()
    if a.cmd == "keygen":
        from cryptography.hazmat.primitives import serialization
        from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
        key = Ed25519PrivateKey.generate()
        out = pathlib.Path(a.out).expanduser()
        if out.exists():
            raise SystemExit(f"{out} exists: never overwrite a signing key")
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_bytes(key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()))
        os.chmod(out, 0o600)
        pub = key.public_key().public_bytes(serialization.Encoding.Raw, serialization.PublicFormat.Raw)
        print(f"private key: {out} (keep it offline, backed up)\npublic key:  {base64.b64encode(pub).decode()}")
        return
    if a.cmd == "trust":
        sys.exit(trust(a.public_key, a.key_id))
    if a.cmd == "check-keys":
        sys.exit(check_keys(a.key_id))
    if a.cmd == "verify":
        os.environ.setdefault("OPCARE_ALLOW_DEV_UPDATES", "1")
        f = pathlib.Path(a.file)
        if f.suffix == ".tar":
            with tarfile.open(f) as t:
                doc = json.loads(t.extractfile("update.json").read())
            body, kind = verify_signed(doc, "update")
        else:
            doc = json.loads(f.read_text())
            body, kind = verify_signed(doc, "feed")
        print(f"signature OK ({kind} key {doc['key_id']})")
        print(json.dumps(body, indent=1, ensure_ascii=False))
        return
    e = entry(a.version, a.platform_image, a.edge_image, a.summary, a.summary_ar, a.security, a.min_from, a.notes_url,
              getattr(a, "images_sha256", None), a.support_until)
    if a.cmd == "feed":
        old = None
        if a.inp and pathlib.Path(a.inp).exists():
            os.environ.setdefault("OPCARE_ALLOW_DEV_UPDATES", "1" if a.key_id == DEV_KEY_ID else "0")
            old, _ = verify_signed(json.loads(pathlib.Path(a.inp).read_text()), "feed")
        doc = sign(add_to_feed(old, a.channel, e), "feed", key_path=a.key, key_id=a.key_id)
        pathlib.Path(a.out).write_text(json.dumps(doc, indent=1, ensure_ascii=False))
        print(f"{a.out}: {a.channel} feed, {len(doc['feed']['versions'])} version(s), latest {doc['feed']['versions'][0]['version']}")
    else:
        package(pathlib.Path(a.images), pathlib.Path(a.out), e, key_path=a.key, key_id=a.key_id)
        print(f"{a.out}: offline update {a.version}")


if __name__ == "__main__":
    main()
