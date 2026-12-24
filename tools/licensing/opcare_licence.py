"""Opcare's licence tool (roadmap step 7.2). Runs at Opcare, never at a customer.

    python tools/licensing/opcare_licence.py keygen --out ~/opcare-keys/opcare-1.pem
        makes Opcare's signing key (keep the .pem offline and backed up; put the printed public key in
        platform/daq_platform/licence_keys.py as "opcare-1": (<key>, "production"))

    python tools/licensing/opcare_licence.py issue --key ~/opcare-keys/opcare-1.pem --key-id opcare-1 \
        --id OPC-2027-0042 --customer "Zq Developments" --until 2027-12-31 \
        --site gc=20k --any-sites 2x5k --add-on analytics --add-on sso \
        [--installation <id from Admin → Licence>] [--deployment on-premise] \
        [--renewal-url https://licences.opcareservices.com/api/licence/renew] --out zq-2027.opcare-licence

    python tools/licensing/opcare_licence.py show zq-2027.opcare-licence      # check the signature and print it

The development key (tools/licensing/development-signing-key.pem, key id opcare-dev-1) makes licences for tests and
demos: the platform marks them "not for customer use" and refuses any longer than 90 days.
"""
from __future__ import annotations

import argparse
import base64
import json
import pathlib
import sys
from datetime import date

ROOT = pathlib.Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "platform"))
sys.path.insert(0, str(ROOT / "connectors" / "sdk-python"))

from daq_platform.licensing import ADD_ONS, TIERS, sign, verify  # noqa: E402

DEV_KEY = pathlib.Path(__file__).with_name("development-signing-key.pem")


def build(a) -> dict:
    sites = []
    for s in a.site or []:
        name, _, tier = s.partition("=")
        sites.append({"site": name, "tier": tier})
    for s in a.any_sites or []:
        n, _, tier = s.partition("x")
        sites.append({"site": "*", "count": int(n), "tier": tier})
    for s in sites:
        if s["tier"] not in TIERS:
            sys.exit(f"tier {s['tier']}: one of {', '.join(TIERS)}")
    for x in a.add_on or []:
        if x not in ADD_ONS:
            sys.exit(f"add-on {x}: one of {', '.join(ADD_ONS)}")
    lic = {"format": 1, "licence_id": a.id, "customer": a.customer, "issued": a.issued or date.today().isoformat(),
           "valid_from": a.start or date.today().isoformat(), "valid_until": a.until, "sites": sites, "add_ons": sorted(set(a.add_on or [])),
           "grace_days": a.grace_days}
    if a.installation:
        lic["installation_id"] = a.installation
    if a.deployment:
        lic["deployment"] = a.deployment
    if getattr(a, "resident_villas", None) is not None:              # the residents' app, per villa per year (9.2)
        if "residents" not in lic["add_ons"]:
            sys.exit("--resident-villas needs --add-on residents")
        lic["resident_villas"] = a.resident_villas
    if a.renewal_url:
        lic["renewal"] = {"url": a.renewal_url, "every_days": a.renewal_days}
    return lic


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    k = sub.add_parser("keygen")
    k.add_argument("--out", required=True)
    i = sub.add_parser("issue")
    i.add_argument("--key", default=str(DEV_KEY))
    i.add_argument("--key-id", default="opcare-dev-1")
    i.add_argument("--id", required=True)
    i.add_argument("--customer", required=True)
    i.add_argument("--issued")
    i.add_argument("--start")
    i.add_argument("--until", required=True)
    i.add_argument("--site", action="append", help="SITE=TIER, e.g. gc=20k")
    i.add_argument("--any-sites", action="append", help="NxTIER, e.g. 2x5k: any 2 further sites")
    i.add_argument("--add-on", action="append")
    i.add_argument("--resident-villas", type=int, help="villas that may have resident accounts (with --add-on residents)")
    i.add_argument("--installation")
    i.add_argument("--deployment", choices=["edge", "on-premise", "cloud", "windows"])
    i.add_argument("--renewal-url")
    i.add_argument("--renewal-days", type=int, default=7)
    i.add_argument("--grace-days", type=int, default=30)
    i.add_argument("--out", required=True)
    s = sub.add_parser("show")
    s.add_argument("file")
    a = ap.parse_args()
    if a.cmd == "keygen":
        from cryptography.hazmat.primitives import serialization
        from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
        out = pathlib.Path(a.out).expanduser()
        if out.exists():
            sys.exit(f"{out} exists: never overwrite a signing key")
        key = Ed25519PrivateKey.generate()
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_bytes(key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()))
        out.chmod(0o600)
        pub = base64.b64encode(key.public_key().public_bytes(serialization.Encoding.Raw, serialization.PublicFormat.Raw)).decode()
        print(f"signing key: {out} (keep it offline and backed up)\npublic key for licence_keys.py: {pub}")
    elif a.cmd == "issue":
        file = sign(build(a), pathlib.Path(a.key).expanduser().read_bytes(), a.key_id)
        verify(file)
        pathlib.Path(a.out).write_text(json.dumps(file, indent=1, ensure_ascii=False))
        print(f"{a.out}: {file['licence']['licence_id']} for {a.customer}, until {a.until}")
    else:
        lic, kind = verify(json.loads(pathlib.Path(a.file).read_text()))
        print(json.dumps({"signed_with": kind, **lic}, indent=1, ensure_ascii=False))


if __name__ == "__main__":
    main()
