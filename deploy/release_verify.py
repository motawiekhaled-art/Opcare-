"""Checking that Opcare release files and images are the ones Opcare's release workflow made (Gate 7; IEC 62443-3-3
SR 3.4, IEC 62443-4-1 SUM-4).

Releases are signed with Sigstore cosign, keyless: the release workflow of the Opcare repository signs with a
short-lived certificate tied to its own identity, recorded in the public transparency log. There is no signing key to
steal or lose. A signature is accepted only when its certificate names that workflow:

    issuer    https://token.actions.githubusercontent.com
    identity  https://github.com/motawiekhaled-art/Opcare-/.github/workflows/release.yml@refs/tags/v<version>
              (or @refs/heads/main for a release made from the workflow's "Run workflow" button)

    python deploy/release_verify.py image ghcr.io/motawiekhaled-art/opcare-daq-platform:1.0.0
    python deploy/release_verify.py blob SHA256SUMS --bundle SHA256SUMS.sigstore.json [--offline]

Needs cosign (https://github.com/sigstore/cosign/releases, one file). offline.py load uses the blob check by itself
when the bundle and cosign are there.
"""
from __future__ import annotations

import argparse
import shutil
import subprocess
import sys

ISSUER = "https://token.actions.githubusercontent.com"
IDENTITY = r"^https://github\.com/motawiekhaled-art/Opcare-/\.github/workflows/release\.yml@refs/(tags/v[0-9][0-9.]*|heads/main)$"
REGISTRY = "ghcr.io/motawiekhaled-art"


def cosign() -> str | None:
    return shutil.which("cosign")


def _run(args: list[str]) -> tuple[bool, str]:
    exe = cosign()
    if not exe:
        return False, "cosign is not installed: https://github.com/sigstore/cosign/releases"
    p = subprocess.run([exe, *args, "--certificate-identity-regexp", IDENTITY, "--certificate-oidc-issuer", ISSUER],
                       capture_output=True, text=True)
    return p.returncode == 0, (p.stderr or p.stdout).strip()[-600:]


def verify_image(ref: str) -> tuple[bool, str]:
    return _run(["verify", ref])


def verify_blob(path: str, bundle: str, offline: bool = False) -> tuple[bool, str]:
    return _run(["verify-blob", path, "--bundle", bundle, *(["--offline"] if offline else [])])


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    i = sub.add_parser("image")
    i.add_argument("ref")
    b = sub.add_parser("blob")
    b.add_argument("path")
    b.add_argument("--bundle", required=True)
    b.add_argument("--offline", action="store_true", help="use the transparency-log proof inside the bundle, no network")
    a = ap.parse_args(argv)
    ok, msg = verify_image(a.ref) if a.cmd == "image" else verify_blob(a.path, a.bundle, a.offline)
    print(("SIGNED by Opcare's release workflow" if ok else "NOT VERIFIED") + (f"\n{msg}" if msg else ""))
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
