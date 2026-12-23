# Installing Opcare DAQ 1.0

One computer runs everything: the database, the MQTT broker, the central platform and the site's main edge agent with
every connector. Further edge nodes (another building, the OPC Classic bridge on a Windows server) connect to it over
TLS. Everything is in `deploy/`.

Other ways to install (roadmap 7.2) — edge gateways, offline media, the cloud (Helm), Windows Server — and licences:
`docs/deploy/README.md`.

## 1. What you need

| | Minimum | Recommended |
|---|---|---|
| Computer | 4 CPU cores, 8 GB RAM, 100 GB SSD | 8 cores, 16 GB, 500 GB SSD (history grows about 1 GB per 1,000 tags per month at 1 s, before compression) |
| Operating system | Ubuntu 22.04 / 24.04, Debian 12, RHEL 9 (64-bit) | Ubuntu 24.04 LTS |
| Software | Docker Engine 24+ with the compose plugin, Python 3.10+ with `cryptography`, git | |
| Network | The plant networks the devices are on (the edge agent uses the host's network) | A separate OT interface; port 8080 (or your HTTPS proxy) for browsers; 8883 for further edge nodes |

Windows or macOS computers run the same with Docker Desktop, but listeners, multicast and broadcast discovery
(UDP, HL7, SRT, GigE Vision, BACnet, KNX routing …) need a Linux host, because Docker Desktop does not give
containers the host's network.

## 2. Install

```bash
git clone https://github.com/motawiekhaled-art/Opcare-.git opcare && cd opcare
git checkout v1.0.0
sudo apt-get install -y python3-cryptography          # or: pip install cryptography
sudo python3 deploy/setup.py init --site plant-1 --hostname daq.plant.local --timezone Africa/Cairo
sudo docker compose -f deploy/docker-compose.yml up -d --build
```

- `--site`: the site id used in every tag (`plant-1.…`); lower-case letters, digits and dashes.
- `--hostname`: the name browsers and edge nodes use for this computer (it goes into the broker's TLS certificate).
- `--timezone`: the site's time zone (IANA name). Daily history, weekly and monthly totals use its local days. Set it
  before the first values arrive: daily summaries already kept are not recalculated if it changes.
- `setup.py` writes `deploy/.env`, `deploy/secrets/` and the broker's password file. Run it with sudo so these files
  belong to the containers' users only. Keep `deploy/secrets/` backed up and private.

The first start builds the images (5–10 minutes). Check it:

```bash
sudo docker compose -f deploy/docker-compose.yml ps          # db, broker, platform (healthy), edge: running
sudo python3 deploy/setup.py show                            # the first admin's password
```

Open `https://daq.plant.local:8443` (install the site CA `deploy/secrets/tls/ca.pem` in the browsers, or see section 4), sign in as `admin` with that password, and change it (top right). Then add users in
**Admin** and your first source with **+ New source**.

## 3. Prove the installation (install check)

Before connecting real devices, run the release check. It starts two simulated devices on this computer, creates two
sources, and proves values arrive without loss and come back after the broker, the platform, the edge agent and the
whole installation restart:

```bash
python3 tools/soak/devices.py &                              # Modbus device on 15020, UDP sender to 15514
sudo python3 tools/soak/install_check.py --report install-check.md
kill %1
```

Every line must say PASS. Then delete the two `soak-…` sources in the screen.

## 4. HTTPS and access from other computers

Since step 5.3 the platform serves HTTPS itself on port 8443 (TLS 1.2 or newer), with a certificate that
`setup.py init` issues from the site CA. Plain HTTP on 8080 is bound to the platform computer only. To use the
company's certificate instead, replace `deploy/secrets/platform/https.pem` and `https.key` and restart. A reverse
proxy in a DMZ may still publish it (forward to `https://<platform>:8443`, keep `/api/live` unbuffered).

**Installations from before step 5.3:** run `sudo python3 deploy/setup.py https` once, then
`docker compose -f deploy/docker-compose.yml up -d`. If `.env` set `HTTP_PORT=127.0.0.1:8080`, change it to
`HTTP_PORT=8080` (the binding to 127.0.0.1 is now in the compose file).

Security settings (idle sign-out, sign-in notice, limits) and the site checklist are in
[docs/security/hardening.md](security/hardening.md); the zones and firewall rules in
[docs/security/zones-and-conduits.md](security/zones-and-conduits.md). Before handing over, run the automated
penetration test against the installation (`security/README.md`).

## 5. Further edge nodes

On this computer:

```bash
sudo python3 deploy/setup.py add-edge edge-02 --hostname daq.plant.local
sudo docker compose -f deploy/docker-compose.yml restart broker
```

Copy the folder it prints (`deploy/secrets/edge-nodes/edge-02/`: password and site CA) to the other computer and run
the command it prints there (Python 3.10+, `pip install paho-mqtt jsonschema referencing cryptography`, the
repository at the same version). On Windows, `bridges/opc-classic/install-bridge.ps1` installs it as a service.
Sources run on that node when their configuration says `"edge_id": "edge-02"`.

Device passwords typed on the screens are stored on the main computer only. For sources on a further edge node put
the secret files in its `--secrets-dir` (the file name is the `*_ref` value).

## 6. Upgrade

```bash
cd opcare && git fetch && git checkout v1.0.1                # the new release
sudo docker compose -f deploy/docker-compose.yml up -d --build
```

Configuration, history, users and secrets are kept (database and volumes). The database schema updates itself at
start. Read the release notes first; take a backup (below) before every upgrade.

## 7. Backup and restore

```bash
sudo docker compose -f deploy/docker-compose.yml exec -T db pg_dump -U opcare -Fc opcare > opcare-$(date +%F).dump
sudo tar czf opcare-secrets-$(date +%F).tgz deploy/.env deploy/secrets deploy/mosquitto/passwd
sudo docker run --rm -v opcare_devicesecrets:/s -v "$PWD":/b alpine tar czf /b/opcare-device-secrets-$(date +%F).tgz -C /s .
```

Restore on a new computer: copy the repository at the same version, unpack the secrets archive into `deploy/`,
`up -d`, then `pg_restore -U opcare -d opcare --clean` the dump into the `db` container and unpack the device secrets
into the `opcare_devicesecrets` volume.

## 8. Day-to-day

| Task | Command (from the repository folder) |
|---|---|
| Status | `sudo docker compose -f deploy/docker-compose.yml ps` |
| Logs | `sudo docker compose -f deploy/docker-compose.yml logs -f --tail 100 edge` (or `platform`, `broker`, `db`) |
| Restart one part | `sudo docker compose -f deploy/docker-compose.yml restart edge` |
| Stop / start everything | `… down` / `… up -d` (data is kept) |
| Remove everything, data included | `… down -v` and delete `deploy/.env`, `deploy/secrets` |

Everything restarts by itself after a power cut (`restart: unless-stopped`).

## 9. What 1.0 does not do yet

- One installation is one site. Several sites report to one platform in a later release (multi-site).
- Each source runs inside the one edge agent container; a container per source (isolation, per-connector updates)
  comes with the production edge agent.
- PROFINET discovery needs raw sockets: run the edge container as root (`user: "0"` in a compose override) if you use it.
- Device passwords are not sent to further edge nodes; put them there by hand (section 5).
- TimescaleDB's compression and retention are under the Timescale License (free to use on your own servers). Plain
  PostgreSQL also works (`DB_IMAGE=postgres:16` in `deploy/.env`), without compression.
