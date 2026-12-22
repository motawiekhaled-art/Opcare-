"""A ready bundle for an edge gateway of an Opcare cloud installation (roadmap 7.2): the same folder
`deploy/setup.py add-edge --bundle` makes on-premise, from the Helm release's secrets.

    python deploy/helm/edge_bundle.py --release opcare -n opcare zq-edge-01 [--broker mqtts://mqtt.example.com:8883] [--site zqa]

The gateway must be listed in the release's values (edgeGateways: [{id, site}]), which gives it its broker account and
its site-only ACL. Needs kubectl with access to the namespace. Copy the zip to the gateway and run `docker compose up -d`.
"""
from __future__ import annotations

import argparse
import base64
import json
import pathlib
import shutil
import subprocess
import sys

HERE = pathlib.Path(__file__).resolve().parent


def kubectl(*args: str) -> str:
    return subprocess.run(["kubectl", *args], check=True, capture_output=True, text=True).stdout


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("edge_id")
    ap.add_argument("--release", default="opcare")
    ap.add_argument("-n", "--namespace", default="opcare")
    ap.add_argument("--broker", help="default: mqtts://<broker.hostname>:<tlsPort> from the release's values")
    ap.add_argument("--site", help="default: the site the release's values give this gateway")
    ap.add_argument("--version", default="1.0.0")
    ap.add_argument("--out", default=".")
    a = ap.parse_args()
    values = json.loads(subprocess.run(["helm", "get", "values", a.release, "-n", a.namespace, "-a", "-o", "json"], check=True,
                                       capture_output=True, text=True).stdout)
    gw = next((g for g in values.get("edgeGateways") or [] if g["id"] == a.edge_id), None)
    if not gw:
        sys.exit(f"{a.edge_id} is not in the release's edgeGateways: add it (helm upgrade ... --set ...) first")
    sec = json.loads(kubectl("get", "secret", f"{a.release}-secrets", "-n", a.namespace, "-o", "json"))["data"]
    tls = json.loads(kubectl("get", "secret", f"{a.release}-broker-tls", "-n", a.namespace, "-o", "json"))["data"]
    broker = a.broker or f"mqtts://{values['broker']['hostname']}:{values['broker']['service']['tlsPort']}"
    node = pathlib.Path(a.out) / a.edge_id
    node.mkdir(parents=True, exist_ok=False)
    (node / "mqtt_password").write_text(base64.b64decode(sec[f"mqtt_edge-{a.edge_id}"]).decode() + "\n")
    (node / "site-ca.pem").write_bytes(base64.b64decode(tls["ca.pem"]))
    (node / ".env").write_text(f"BROKER={broker}\nSITE={a.site or gw['site']}\nEDGE_ID={a.edge_id}\nOPCARE_VERSION={a.version}\nCONNECTORS=all\nLOG_LEVEL=info\n")
    shutil.copy(HERE.parent / "edge" / "docker-compose.yml", node / "docker-compose.yml")
    shutil.copy(HERE.parent / "edge" / "install.sh", node / "install.sh")
    (node / "install.sh").chmod(0o755)
    (node / "device-secrets").mkdir()
    (node / "mqtt_password").chmod(0o600)
    print(f"bundle {shutil.make_archive(str(node), 'zip', node)}: on the gateway, unzip and run `sudo ./install.sh` (connects to {broker})")


if __name__ == "__main__":
    main()
