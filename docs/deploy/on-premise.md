# On-premise server (Linux)

One server or VM at the customer runs:
- the platform;
- TimescaleDB;
- the MQTT broker, with TLS for gateways;
- the site's main edge agent.

This is the single-box installation of `docs/INSTALL.md`. Read that for HTTPS, backups and upgrades. This page adds
installing **with no internet**.

## Offline media (Opcare side, 20 minutes on a computer with internet)

```bash
git checkout v1.0.0
python deploy/offline.py bundle --out opcare-1.0.0-offline
```

The folder holds:
- **`images.tar`:** the platform, edge agent, TimescaleDB and Mosquitto images;
- **files:** `deploy/`, `docs/INSTALL.md`, `docs/deploy/` and the install-check tools;
- **checks:** `SHA256SUMS` and `MANIFEST.json`.

It comes to about 1.5 GB. Copy it to a USB disk.

## Install (30 minutes on the server)

You need Linux x86-64, Docker 24+ with Compose, and Python 3.10+ with `cryptography` (`apt install python3-cryptography`).

```bash
cd /media/usb/opcare-1.0.0-offline
python3 offline.py load                                  # checks every file against SHA256SUMS, then docker load
sudo python3 deploy/setup.py init --site plant-1 --hostname daq.plant.local --timezone Africa/Cairo
sudo docker compose -f deploy/docker-compose.yml up -d --no-build --pull never
sudo python3 deploy/setup.py licence plant-1.opcare-licence    # or later: Admin → Licence
```

Then open `https://daq.plant.local:8443` and sign in as `admin`. The password is in
`deploy/secrets/platform/admin_password`; change it at first sign-in.

**Proving the install:** `tools/deploy/verify_install.py` (see `docs/deploy/README.md`), or the longer
`tools/soak/install_check.py`, which adds restarts and no-loss checks.

**CI:** job `fresh-install-onprem-edge` does exactly this:
1. builds the media;
2. deletes every image;
3. loads the media and installs;
4. adds an edge gateway from its bundle;
5. verifies both, with the time taken.
