"""Set up an Opcare single-box installation (deploy/docker-compose.yml), see docs/INSTALL.md.

    python deploy/setup.py init --site plant-1 [--hostname daq.plant.local] [--http-port 8080]
    python deploy/setup.py add-edge edge-02        # account and files for a further edge node (TLS on port 8883)
    python deploy/setup.py show                    # where the files are, the first admin's password
    python deploy/setup.py https                   # an installation from before step 5.3: give the platform its HTTPS certificate
    python deploy/setup.py add-edge edge-02 --bundle [--with-image]   # a ready folder (and zip) for an edge gateway (7.2)
    python deploy/setup.py licence zq.opcare-licence                  # install the licence file Opcare sent (7.2)

`init` writes, next to this file:
  .env                      site id, database password, ports, version (read by docker compose)
  secrets/platform/         the platform's MQTT password, the first admin's password, its HTTPS certificate (https.pem/.key)
                            and the data key that seals secrets kept in the database (data_key)
  secrets/edge/             the main edge agent's MQTT password
  secrets/tls/              the site CA and the broker's TLS certificate (for edge nodes on other computers)
  mosquitto/passwd          the broker's password file (hashed with mosquitto_passwd from the broker image)

It never overwrites an existing installation (use --force to start again; the database volume is kept).
Needs Python 3.10+ with `cryptography`, and Docker. Run it with sudo on Linux so the files can be given to the
containers' users only.
"""
from __future__ import annotations

import argparse
import datetime
import ipaddress
import os
import pathlib
import secrets
import shutil
import socket
import subprocess
import sys

HERE = pathlib.Path(__file__).resolve().parent
SECRETS = HERE / "secrets"
VERSION = "1.0.0"
OPCARE_UID, MOSQUITTO_UID = 10002, 1883
BROKER_IMAGE = "eclipse-mosquitto:2"


def password(n: int = 24) -> str:
    return secrets.token_urlsafe(n)


def data_key() -> str:
    """32 random bytes, base64: the key that seals secrets kept in the database (daq_platform/vault.py)."""
    import base64
    return base64.b64encode(secrets.token_bytes(32)).decode()


def write_secret(path: pathlib.Path, text: str, uid: int = OPCARE_UID) -> None:
    """A file only the container's user can read (as root); without root, readable so the container can open it."""
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text + "\n" if not text.endswith("\n") else text)
    if hasattr(os, "geteuid") and os.geteuid() == 0:
        os.chown(path, uid, uid)
        os.chmod(path, 0o400)
        os.chown(path.parent, uid, uid)
        os.chmod(path.parent, 0o700)
    else:
        os.chmod(path, 0o644)


def tls_files(hostname: str) -> None:
    from cryptography import x509
    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.asymmetric import ec
    from cryptography.x509.oid import NameOID

    now = datetime.datetime.now(datetime.timezone.utc)
    ca_key = ec.generate_private_key(ec.SECP256R1())
    ca_name = x509.Name([x509.NameAttribute(NameOID.ORGANIZATION_NAME, "Opcare Smart Services"),
                         x509.NameAttribute(NameOID.COMMON_NAME, f"Opcare site CA {hostname}")])
    ca = (x509.CertificateBuilder().subject_name(ca_name).issuer_name(ca_name).public_key(ca_key.public_key())
          .serial_number(x509.random_serial_number()).not_valid_before(now - datetime.timedelta(minutes=5))
          .not_valid_after(now + datetime.timedelta(days=3650))
          .add_extension(x509.BasicConstraints(ca=True, path_length=0), critical=True)
          .add_extension(x509.KeyUsage(False, False, False, False, False, True, True, False, False), critical=True)
          .sign(ca_key, hashes.SHA256()))
    key = ec.generate_private_key(ec.SECP256R1())
    sans: list = [x509.DNSName(hostname), x509.DNSName("localhost"), x509.IPAddress(ipaddress.ip_address("127.0.0.1"))]
    try:
        sans.append(x509.IPAddress(ipaddress.ip_address(socket.gethostbyname(hostname))))
    except (OSError, ValueError):
        pass
    cert = (x509.CertificateBuilder().subject_name(x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, hostname)]))
            .issuer_name(ca_name).public_key(key.public_key()).serial_number(x509.random_serial_number())
            .not_valid_before(now - datetime.timedelta(minutes=5)).not_valid_after(now + datetime.timedelta(days=825))
            .add_extension(x509.SubjectAlternativeName(sans), critical=False)
            .add_extension(x509.ExtendedKeyUsage([x509.oid.ExtendedKeyUsageOID.SERVER_AUTH]), critical=False)
            .sign(ca_key, hashes.SHA256()))
    pem = serialization.Encoding.PEM
    tls = SECRETS / "tls"
    tls.mkdir(parents=True, exist_ok=True)
    (tls / "ca.pem").write_bytes(ca.public_bytes(pem))
    (tls / "server.pem").write_bytes(cert.public_bytes(pem))
    write_secret(tls / "server.key", key.private_bytes(pem, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()).decode(),
                 uid=MOSQUITTO_UID)
    platform_https(cert.public_bytes(pem).decode(),
                   key.private_bytes(pem, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()).decode())
    os.chmod(tls, 0o755)
    (SECRETS / "ca-key.pem").write_bytes(ca_key.private_bytes(pem, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()))
    os.chmod(SECRETS / "ca-key.pem", 0o600)


def platform_https(cert_pem: str, key_pem: str) -> None:
    """The platform serves HTTPS with the same site certificate as the broker (its own copy, readable by its user)."""
    write_secret(SECRETS / "platform" / "https.pem", cert_pem)
    write_secret(SECRETS / "platform" / "https.key", key_pem)


def https(a) -> None:
    if not (HERE / ".env").exists():
        sys.exit("run `setup.py init` first")
    tls = SECRETS / "tls"
    platform_https((tls / "server.pem").read_text(), (tls / "server.key").read_text())
    print("HTTPS certificate written to", SECRETS / "platform", "- restart: docker compose -f deploy/docker-compose.yml up -d")


def mosquitto_passwd(users: dict[str, str]) -> None:
    """Hash the broker accounts with the broker image's own mosquitto_passwd."""
    if not shutil.which("docker"):
        sys.exit("Docker is needed (it hashes the broker passwords and runs the installation)")
    target = HERE / "mosquitto" / "passwd"
    work = HERE / "mosquitto" / ".passwd.tmp"
    work.write_text("".join(f"{u}:{p}\n" for u, p in users.items()))
    os.chmod(work, 0o666)
    try:
        subprocess.run(["docker", "run", "--rm", "--user", "0", "-v", f"{HERE / 'mosquitto'}:/w", BROKER_IMAGE,
                        "sh", "-c", "mosquitto_passwd -U /w/.passwd.tmp && chmod 644 /w/.passwd.tmp"], check=True)
        os.replace(work, target)
    finally:
        work.unlink(missing_ok=True)
    if hasattr(os, "geteuid") and os.geteuid() == 0:
        os.chown(target, MOSQUITTO_UID, MOSQUITTO_UID)
        os.chmod(target, 0o600)


def accounts() -> dict[str, str]:
    """Every broker account and its password, from the secrets folder."""
    out = {"platform": (SECRETS / "platform" / "mqtt_password").read_text().strip(),
           "edge": (SECRETS / "edge" / "mqtt_password").read_text().strip()}
    for f in sorted((SECRETS / "edge-nodes").glob("*/mqtt_password")):
        out[f"edge-{f.parent.name}"] = f.read_text().strip()
    return out


def init(a) -> None:
    try:
        from zoneinfo import ZoneInfo
        ZoneInfo(a.timezone)
    except Exception:
        sys.exit(f"--timezone {a.timezone}: not a known time zone (e.g. Africa/Cairo, Europe/London, UTC)")
    if (HERE / ".env").exists() and not a.force:
        sys.exit(f"{HERE / '.env'} exists: this computer is set up already (use --force to start again)")
    if a.force and SECRETS.exists():
        shutil.rmtree(SECRETS)
    db = password()
    (HERE / ".env").write_text(f"SITE={a.site}\nEDGE_ID={a.edge_id}\nDB_PASSWORD={db}\nHTTP_PORT={a.http_port}\n"
                               f"HTTPS_PORT={a.https_port}\nMQTT_TLS_PORT={a.mqtt_tls_port}\nOPCARE_VERSION={VERSION}\nADMIN_USER={a.admin}\nTIMEZONE={a.timezone}\n")
    os.chmod(HERE / ".env", 0o600)
    admin = password(12) + "7"
    write_secret(SECRETS / "platform" / "admin_password", admin)
    write_secret(SECRETS / "platform" / "mqtt_password", password())
    write_secret(SECRETS / "platform" / "data_key", data_key())   # secrets kept in the database are sealed with it (9.0)
    write_secret(SECRETS / "edge" / "mqtt_password", password())
    tls_files(a.hostname)
    mosquitto_passwd(accounts())
    for d in (HERE / "updates", HERE / "updates" / "incoming"):          # requests for the host's updater (step 8.3)
        d.mkdir(parents=True, exist_ok=True)
        if hasattr(os, "chown") and os.geteuid() == 0:
            os.chown(d, OPCARE_UID, OPCARE_UID)
    print(f"Set up site '{a.site}' (edge node '{a.edge_id}') in {HERE}.")
    print(f"First admin: user '{a.admin}', password in {SECRETS / 'platform' / 'admin_password'}")
    print("Next: docker compose -f deploy/docker-compose.yml up -d --build   then open https://"
          f"{a.hostname}:{a.https_port}  (browsers trust it once the site CA {SECRETS / 'tls' / 'ca.pem'} is installed; "
          f"on this computer also http://127.0.0.1:{a.http_port})")
    print("One-click updates (Admin → Updates): sudo python3 deploy/updater.py install")


def add_edge(a) -> None:
    if not (HERE / ".env").exists():
        sys.exit("run `setup.py init` first")
    node = SECRETS / "edge-nodes" / a.edge_id
    if node.exists():
        sys.exit(f"edge node '{a.edge_id}' exists already ({node})")
    pw = password()
    node.mkdir(parents=True)
    (node / "mqtt_password").write_text(pw + "\n")
    shutil.copy(SECRETS / "tls" / "ca.pem", node / "site-ca.pem")
    os.chmod(node / "mqtt_password", 0o600)
    mosquitto_passwd(accounts())
    env = dict(line.split("=", 1) for line in (HERE / ".env").read_text().split() if "=" in line)
    if getattr(a, "bundle", False):                    # roadmap 7.2: a folder to copy to an edge gateway, ready for docker compose
        broker = f"mqtts://{a.hostname}:{env.get('MQTT_TLS_PORT', '8883')}"
        (node / ".env").write_text(f"BROKER={broker}\nSITE={env['SITE']}\nEDGE_ID={a.edge_id}\nOPCARE_VERSION={env.get('OPCARE_VERSION', VERSION)}\n"
                                   f"CONNECTORS=all\nLOG_LEVEL=info\n")
        shutil.copy(HERE / "edge" / "docker-compose.yml", node / "docker-compose.yml")
        shutil.copy(HERE / "edge" / "install.sh", node / "install.sh")
        os.chmod(node / "install.sh", 0o755)
        (node / "device-secrets").mkdir(exist_ok=True)
        if getattr(a, "with_image", False):
            subprocess.run(["docker", "save", "-o", str(node / "opcare-edge.tar"), f"opcare/edge-agent:{env.get('OPCARE_VERSION', VERSION)}"], check=True)
        archive = shutil.make_archive(str(node), "zip", node)
        print(f"Edge gateway '{a.edge_id}': bundle {archive}\n"
              f"  on the gateway (Docker 24+, x86-64 or ARM64): unzip it, then in that folder: sudo ./install.sh\n"
              f"  it connects to {broker} (open port {env.get('MQTT_TLS_PORT', '8883')} from the gateway to this computer)\n"
              "Then restart the broker here: docker compose -f deploy/docker-compose.yml restart broker")
        return
    print(f"Edge node '{a.edge_id}': copy {node} to that computer and run there\n"
          f"  python -m edge_agent.bridge --broker mqtts://{a.hostname}:{env.get('MQTT_TLS_PORT', '8883')} --site {env['SITE']} "
          f"--edge-id {a.edge_id} --username edge-{a.edge_id} --password-file mqtt_password --ca-file site-ca.pem --connectors all\n"
          "Then restart the broker here: docker compose -f deploy/docker-compose.yml restart broker\n"
          f"Sources with \"edge_id\": \"{a.edge_id}\" run on that node.")


def show(a) -> None:
    if not (HERE / ".env").exists():
        sys.exit("not set up yet: run `setup.py init`")
    print((HERE / ".env").read_text().replace((HERE / ".env").read_text().split("DB_PASSWORD=")[1].split()[0], "********"))
    print("first admin password:", (SECRETS / "platform" / "admin_password").read_text().strip())
    print("site CA (give it to further edge nodes):", SECRETS / "tls" / "ca.pem")


def licence(a) -> None:
    """Install a licence file Opcare sent (roadmap 7.2), through the platform on this computer."""
    import json
    import urllib.error
    import urllib.request
    env = dict(line.split("=", 1) for line in (HERE / ".env").read_text().split() if "=" in line)
    base = f"http://127.0.0.1:{env.get('HTTP_PORT', '8080')}"
    doc = json.loads(pathlib.Path(a.file).read_text())

    def call(method, path, body, token=None):
        req = urllib.request.Request(base + path, method=method, data=json.dumps(body).encode(),
                                     headers={"Content-Type": "application/json", **({"Authorization": f"Bearer {token}"} if token else {})})
        try:
            with urllib.request.urlopen(req, timeout=30) as r:
                return json.loads(r.read())
        except urllib.error.HTTPError as e:
            sys.exit(f"the platform refused: {json.loads(e.read()).get('error', {}).get('message', e.code)}")
    pw = a.password or (SECRETS / "platform" / "admin_password").read_text().strip()
    token = call("POST", "/api/login", {"username": env.get("ADMIN_USER", "admin"), "password": pw})["token"]
    st = call("PUT", "/api/licence", doc, token)
    print(f"Licence {st['licence']['licence_id']} for {st['licence']['customer']} installed, until {st['licence']['valid_until']}: {st['state']}")


def main(argv=None) -> None:
    ap = argparse.ArgumentParser(prog="setup.py", description="Opcare single-box installation")
    sub = ap.add_subparsers(dest="cmd", required=True)
    i = sub.add_parser("init")
    i.add_argument("--site", required=True, help="site id, e.g. plant-1 (lower case letters, digits and dashes)")
    i.add_argument("--edge-id", default="edge-01")
    i.add_argument("--hostname", default=socket.getfqdn(), help="the name edge nodes and browsers use for this computer")
    i.add_argument("--http-port", type=int, default=8080, help="plain HTTP, on this computer only")
    i.add_argument("--https-port", type=int, default=8443, help="HTTPS for other computers")
    i.add_argument("--mqtt-tls-port", type=int, default=8883)
    i.add_argument("--admin", default="admin")
    i.add_argument("--timezone", default="UTC", help="IANA time zone daily history and reports use, e.g. Africa/Cairo")
    i.add_argument("--force", action="store_true")
    e = sub.add_parser("add-edge")
    e.add_argument("--bundle", action="store_true", help="also write a ready edge gateway bundle (docker compose) and zip it")
    e.add_argument("--with-image", action="store_true", help="put the edge image in the bundle (offline gateways)")
    e.add_argument("edge_id")
    e.add_argument("--hostname", default=socket.getfqdn())
    sub.add_parser("show")
    sub.add_parser("https")
    vi = sub.add_parser("verify-images", help="check the release images' Sigstore signatures (needs cosign and internet)")
    vi.add_argument("--version", default=VERSION)
    li = sub.add_parser("licence", help="install a licence file Opcare sent")
    li.add_argument("file")
    li.add_argument("--password", help="the first admin's password, if it was changed")
    a = ap.parse_args(argv)
    if a.cmd == "init":
        import re
        if not re.fullmatch(r"[a-z0-9][a-z0-9-]{0,62}", a.site) or not re.fullmatch(r"[a-z0-9][a-z0-9-]{0,62}", a.edge_id):
            ap.error("site and edge id: lower case letters, digits and dashes")
        init(a)
    elif a.cmd == "add-edge":
        add_edge(a)
    elif a.cmd == "https":
        https(a)
    elif a.cmd == "licence":
        licence(a)
    elif a.cmd == "verify-images":
        sys.path.insert(0, str(HERE))
        import release_verify
        refs = [f"{release_verify.REGISTRY}/opcare-{n}:{a.version}" for n in ("daq-platform", "edge-agent")]
        bad = []
        for ref in refs:
            ok, msg = release_verify.verify_image(ref)
            print(("signed  " if ok else "FAILED  ") + ref + ("" if ok else f"\n  {msg}"))
            bad += [] if ok else [ref]
        sys.exit(1 if bad else 0)
    else:
        show(a)


if __name__ == "__main__":
    main()
