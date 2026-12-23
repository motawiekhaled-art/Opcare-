"""The public keys whose release feeds and update files the platform and the updater accept (roadmap step 8.3).

    key id -> (Ed25519 public key, base64 of the 32 raw bytes; kind)

kind "production": Opcare's release signing key. Its private half is made and kept by Opcare only
(python tools/release/opcare_release.py keygen), never in this repository; it signs in the Release workflow (the
OPCARE_RELEASE_KEY secret) or offline. Add the public key it prints here, in a pull request.

kind "development": its private key IS in this repository (tools/release/development-release-key.pem), for tests,
demos and the twin. Anyone could sign with it, so it is trusted ONLY where OPCARE_ALLOW_DEV_UPDATES=1 is set (the
pilot twin, the CI, demos) — never on a customer's installation.

deploy/updater.py carries a copy of this table (it runs on the host, without the platform's code); a test checks they
are equal.
"""
import os

TRUSTED: dict[str, tuple[str, str]] = {
    "opcare-release-dev-1": ("iyPM7/OMDpplFklpfhqHI48PxiaT/3XkTXgtksmM1bo=", "development"),
    # "opcare-release-1": ("<the public key printed by keygen>", "production"),
}


def trusted(key_id: str) -> tuple[str, str] | None:
    k = TRUSTED.get(str(key_id))
    if k and k[1] == "development" and os.environ.get("OPCARE_ALLOW_DEV_UPDATES") != "1":
        return None
    return k
