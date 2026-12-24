"""Offline installation media for on-premise servers without internet (roadmap step 7.2).

On a computer with internet and Docker, in the repository at the release tag:

    python deploy/offline.py bundle --out opcare-1.0.0-offline
        builds the platform and edge images, pulls TimescaleDB and Mosquitto, and writes
        opcare-1.0.0-offline/  images.tar (all four images), the deploy/ folder, docs/INSTALL.md and docs/deploy/,
                               tools/soak (install check), SHA256SUMS and MANIFEST.json

Carry the folder to the server (USB disk), then on the server (Docker 24+, Python 3.10+ with `cryptography`):

    python offline.py load                      # in the bundle: checks SHA256SUMS (and its Sigstore signature when cosign
                                                # is installed; --require-signature insists), then docker load
    python deploy/setup.py init --site plant-1 --hostname daq.plant.local
    docker compose -f deploy/docker-compose.yml up -d --no-build --pull never

Nothing is downloaded on the server. The broker's passwords are hashed with the loaded Mosquitto image.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import pathlib
import shutil
import subprocess
import sys
import time

HERE = pathlib.Path(__file__).resolve().parent
ROOT = HERE.parent
VERSION = "1.0.0"
BASE_IMAGES = ["timescale/timescaledb:latest-pg16", "eclipse-mosquitto:2"]


def sh(*cmd: str) -> None:
    print("+", " ".join(cmd), flush=True)
    subprocess.run(cmd, check=True)


def sha256(path: pathlib.Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def bundle(a) -> None:
    out = pathlib.Path(a.out).resolve()
    if out.exists():
        sys.exit(f"{out} exists")
    t0 = time.time()
    own = [f"opcare/daq-platform:{VERSION}", f"opcare/edge-agent:{VERSION}"]
    if not a.no_build:
        sh("docker", "build", "-f", str(ROOT / "platform" / "Dockerfile"), "-t", own[0], str(ROOT))
        sh("docker", "build", "-f", str(ROOT / "edge" / "Dockerfile"), "-t", own[1], str(ROOT))
    for img in BASE_IMAGES:
        sh("docker", "pull", img)
    out.mkdir(parents=True)
    sh("docker", "save", "-o", str(out / "images.tar"), *own, *BASE_IMAGES)
    # for the offline UPDATE file (step 8.3): Opcare's two images only, never the database's or the broker's, so an
    # update can never replace them (deploy/updater.py refuses any other image); kept beside the media, not inside it
    sh("docker", "save", "-o", str(out.parent / f"{out.name}-update-images.tar"), *own)
    for rel in ("deploy", "docs/INSTALL.md", "docs/deploy", "docs/manuals", "tools/soak", "docs/connector-spec/schemas"):
        src = ROOT / rel
        if not src.exists():
            continue
        dst = out / rel
        if src.is_dir():
            shutil.copytree(src, dst, ignore=shutil.ignore_patterns("secrets", ".env", "__pycache__", "passwd", "*.zip", "helm", "windows", "updates"))
        else:
            dst.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy(src, dst)
    shutil.copy(__file__, out / "offline.py")
    files = sorted(p for p in out.rglob("*") if p.is_file() and p.name not in ("SHA256SUMS", "SHA256SUMS.sigstore.json", "MANIFEST.json"))
    (out / "SHA256SUMS").write_text("".join(f"{sha256(p)}  {p.relative_to(out).as_posix()}\n" for p in files))
    (out / "MANIFEST.json").write_text(json.dumps({"version": VERSION, "images": own + BASE_IMAGES, "made": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
                                                    "size_mb": round(sum(p.stat().st_size for p in files) / 1e6)}, indent=1))
    print(f"offline bundle {out}: {round(sum(p.stat().st_size for p in files) / 1e6)} MB in {time.time() - t0:.0f} s")


def load(a) -> None:
    where = pathlib.Path(a.bundle).resolve()
    bad = []
    for line in (where / "SHA256SUMS").read_text().splitlines():
        digest, rel = line.split("  ", 1)
        p = where / rel
        if not p.is_file() or sha256(p) != digest:
            bad.append(rel)
    if bad:
        sys.exit(f"the bundle is damaged or changed: {', '.join(bad[:10])}")
    print("SHA256SUMS: every file intact")
    sig = where / "SHA256SUMS.sigstore.json"                 # a release bundle: SHA256SUMS is signed by Opcare's release workflow
    sys.path.insert(0, str(where / "deploy"))
    import release_verify
    if sig.is_file() and release_verify.cosign():
        ok, msg = release_verify.verify_blob(str(where / "SHA256SUMS"), str(sig), offline=True)
        if not ok:
            sys.exit(f"SHA256SUMS is not signed by Opcare's release workflow: {msg}")
        print("SHA256SUMS: signed by Opcare's release workflow (Sigstore)")
    elif a.require_signature:
        sys.exit("the signature could not be checked: " + ("no SHA256SUMS.sigstore.json in the bundle" if not sig.is_file() else "cosign is not installed"))
    else:
        print("note: signature not checked (" + ("not a signed release bundle" if not sig.is_file() else "cosign is not installed") +
              "); use --require-signature to insist")
    sh("docker", "load", "-i", str(where / "images.tar"))
    m = json.loads((where / "MANIFEST.json").read_text())
    print(f"loaded {', '.join(m['images'])}\nnext: python deploy/setup.py init --site <site> --hostname <name>, then "
          "docker compose -f deploy/docker-compose.yml up -d --no-build --pull never")


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    b = sub.add_parser("bundle")
    b.add_argument("--out", default=f"opcare-{VERSION}-offline")
    b.add_argument("--no-build", action="store_true", help="the opcare images are built already")
    lo = sub.add_parser("load")
    lo.add_argument("bundle", nargs="?", default=str(HERE))
    lo.add_argument("--require-signature", action="store_true", help="refuse a bundle whose SHA256SUMS signature cannot be checked")
    a = ap.parse_args()
    bundle(a) if a.cmd == "bundle" else load(a)


if __name__ == "__main__":
    main()
