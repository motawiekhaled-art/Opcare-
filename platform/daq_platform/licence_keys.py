"""The public keys whose licences the platform accepts (roadmap step 7.2).

    key id -> (Ed25519 public key, base64 of the 32 raw bytes; kind)

kind "production": Opcare's own signing key. Its private half is made and kept by Opcare only, offline
(python tools/licensing/opcare_licence.py keygen), never in this repository. Add the public key it prints here.

kind "development": its private key IS in this repository (tools/licensing/development-signing-key.pem), for tests,
demos and the CI. Its licences work, but the platform always shows "Development licence — not for customer use" and
refuses any that runs longer than 90 days.
"""

TRUSTED: dict[str, tuple[str, str]] = {
    "opcare-dev-1": ("rKtgWdB0ow2tf8oqeJeyFxp+isphbQ9O0W6bcuCXWTQ=", "development"),
    # "opcare-1": ("<the public key printed by keygen>", "production"),
}

DEV_MAX_DAYS = 90
