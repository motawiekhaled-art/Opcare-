r"""The settings of an Opcare Windows Server installation (called by install.ps1, with the installation's Python).

    python winsetup.py --site plant-1 --hostname daq.plant.local --mosquitto "C:\Program Files\mosquitto" --app C:\Opcare\app \
        [--db sqlite:///C:/ProgramData/Opcare/daq.db | postgresql://opcare@dbserver/opcare] [--db-password-file ...] [--licence file]

Writes under C:\ProgramData\Opcare (readable by Administrators and SYSTEM only):
  secrets\platform\  admin_password, mqtt_password, https.pem / https.key      secrets\edge\  mqtt_password
  secrets\tls\       the site CA and the broker's certificate (give ca.pem to edge gateways)
  server.json        what the services run with
and the broker's mosquitto.conf, acl and passwd (hashed with the installed mosquitto_passwd.exe).
It never overwrites an existing installation's secrets (it keeps them: running it again is an upgrade).
"""
from __future__ import annotations

import argparse
import json
import os
import pathlib
import secrets
import shutil
import subprocess
import sys

HERE = pathlib.Path(__file__).resolve().parent
HOME = pathlib.Path(os.environ.get("PROGRAMDATA", "C:\\ProgramData")) / "Opcare"
sys.path.insert(0, str(HERE.parent))                   # deploy/setup.py: the same certificates as the Linux installation
import setup as linux  # noqa: E402


def keep_or_make(path: pathlib.Path, n: int = 24, suffix: str = "") -> str:
    if path.exists():
        return path.read_text().strip()
    path.parent.mkdir(parents=True, exist_ok=True)
    value = secrets.token_urlsafe(n) + suffix
    path.write_text(value + "\n")
    return value


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--site", required=True)
    ap.add_argument("--edge-id", default="edge-01")
    ap.add_argument("--hostname", required=True)
    ap.add_argument("--mosquitto", required=True)
    ap.add_argument("--app", required=True)
    ap.add_argument("--schemas", required=True)
    ap.add_argument("--python", default=sys.executable)
    ap.add_argument("--db", default=None)
    ap.add_argument("--db-password-file")
    ap.add_argument("--licence")
    ap.add_argument("--timezone", default="UTC")
    ap.add_argument("--admin", default="admin")
    a = ap.parse_args()
    sec = HOME / "secrets"
    linux.SECRETS = sec                                 # setup.py writes its certificates here
    admin = keep_or_make(sec / "platform" / "admin_password", 12, "7")
    mqtt_platform = keep_or_make(sec / "platform" / "mqtt_password")
    mqtt_edge = keep_or_make(sec / "edge" / "mqtt_password")
    if not (sec / "tls" / "ca.pem").exists():
        linux.tls_files(a.hostname)
    edge_nodes = {f"edge-{f.parent.name}": f.read_text().strip() for f in sorted((sec / "edge-nodes").glob("*/mqtt_password"))}
    mosq = pathlib.Path(a.mosquitto)
    (HOME / "logs").mkdir(parents=True, exist_ok=True)
    (mosq / "mosquitto.conf").write_text(f"""# Opcare site broker (written by deploy/windows/winsetup.py)
per_listener_settings false
allow_anonymous false
password_file {HOME / 'broker-config' / 'passwd'}
acl_file {HOME / 'broker-config' / 'acl'}
persistence true
persistence_location {HOME / 'broker'}\\
max_queued_messages 100000
log_dest file {HOME / 'logs' / 'mosquitto.log'}
log_type error
log_type warning
log_type notice

listener 1883 127.0.0.1

listener 8883
cafile {sec / 'tls' / 'ca.pem'}
certfile {sec / 'tls' / 'server.pem'}
keyfile {sec / 'tls' / 'server.key'}
tls_version tlsv1.2
""")
    bc = HOME / "broker-config"                      # no spaces: Mosquitto splits its settings on them
    for d in (HOME / "broker", HOME / "logs", bc):
        d.mkdir(parents=True, exist_ok=True)
    shutil.copy(HERE.parent / "mosquitto" / "acl", bc / "acl")
    (bc / "passwd").write_text("".join(f"{u}:{p}\n" for u, p in {"platform": mqtt_platform, "edge": mqtt_edge, **edge_nodes}.items()))
    subprocess.run([str(mosq / "mosquitto_passwd.exe"), "-U", str(bc / "passwd")], check=True)
    db = a.db or f"sqlite:///{(HOME / 'daq.db').as_posix()}"
    env = {"OPCARE_DB_URL": db, "OPCARE_MQTT_URL": "mqtt://127.0.0.1:1883", "OPCARE_MQTT_USERNAME": "platform",
           "OPCARE_MQTT_PASSWORD_FILE": str(sec / "platform" / "mqtt_password"), "OPCARE_ADMIN_USER": a.admin,
           "OPCARE_ADMIN_PASSWORD_FILE": str(sec / "platform" / "admin_password"), "OPCARE_SCHEMA_DIR": a.schemas,
           "OPCARE_SECRETS_DIR": str(sec / "devices"), "OPCARE_TIMEZONE": a.timezone, "OPCARE_HTTP_HOST": "127.0.0.1",
           "OPCARE_HTTPS_CERT": str(sec / "platform" / "https.pem"), "OPCARE_HTTPS_KEY": str(sec / "platform" / "https.key")}
    if a.db_password_file:
        env["PGPASSFILE_OPCARE"] = a.db_password_file
        env["PGPASSWORD"] = pathlib.Path(a.db_password_file).read_text().strip()
    if a.licence:
        shutil.copy(a.licence, HOME / "licence.opcare-licence")
        env["OPCARE_LICENCE_FILE"] = str(HOME / "licence.opcare-licence")
    (sec / "devices").mkdir(parents=True, exist_ok=True)
    cfg = {"python": a.python, "app": a.app, "env": env,
           "edge": {"broker": "mqtt://127.0.0.1:1883", "site": a.site, "edge_id": a.edge_id, "password_file": str(sec / "edge" / "mqtt_password"),
                    "data_dir": str(HOME / "edge-data"), "secrets_dir": str(sec / "devices")}}
    (HOME / "server.json").write_text(json.dumps(cfg, indent=1))
    print(f"Opcare settings written to {HOME}. First admin: '{a.admin}', password in {sec / 'platform' / 'admin_password'}")
    print(f"admin_password_set={bool(admin)}")


if __name__ == "__main__":
    main()
