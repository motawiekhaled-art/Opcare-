# Deploying Opcare DAQ (roadmap step 7.2)

Four ways to install. Each one is installed from nothing and checked by CI on every change (`tools/deploy/verify_install.py`):
- **sign-in:** the platform answers and the first admin signs in;
- **live data:** a device delivers good values through the edge agent;
- **licence:** the evaluation runs, and a licence file installs;
- **timing:** the minutes from nothing to verified are recorded.

The target is a fresh install in under a day. A day here means a working day on site, including the customer's own
steps: network, firewall, certificates, the first devices. The software part takes minutes.

| Target | For | Runbook | CI job (minutes, nothing → verified) |
|---|---|---|---|
| **Edge gateway** | a small computer at each site (x86-64 or ARM64) running the connectors, with store-and-forward to a server or the cloud | [edge.md](edge.md) | `fresh-install-onprem-edge`, `edge-arm64` |
| **On-premise server** | one Linux server or VM at the customer: platform, TimescaleDB, broker, the main edge agent; works with no internet (offline media) | [on-premise.md](on-premise.md) | `fresh-install-onprem-edge` |
| **Cloud** | Opcare-hosted or the customer's Kubernetes (Helm): several customers, their gateways connect over TLS | [cloud.md](cloud.md) | `fresh-install-cloud` |
| **Windows Server** | customers whose IT runs Windows only: the same platform as Windows services, Mosquitto as the broker | [windows.md](windows.md) | `fresh-install-windows` |

Licences are the same file for every target: [licensing.md](licensing.md).

## Choosing a target

- **One site, the customer's own network, OT rules:** on-premise server, from the offline media. Add edge gateways
  for remote areas or other buildings.
- **Many sites, or the customer wants Opcare to run it:** cloud, with one edge gateway per site.
- **IT will not run Linux or Docker:** Windows Server. It uses SQLite by default; give it a PostgreSQL server
  (`-DbUrl`) beyond about 20,000 tags.
- **A machine builder or a single plant cell:** one edge gateway, reporting to Opcare's cloud.

## The day of a fresh install

| When | Who | What |
|---|---|---|
| before | customer IT | a server or VM, or a Kubernetes namespace (sizes below); DNS name; firewall: 8443 in from people, 8883 in from gateways |
| 09:00 | Opcare engineer | install (on-premise: load the media, `setup.py init`, `docker compose up`; Windows: `install.ps1`; cloud: `helm install`) — 10–30 minutes |
| 09:30 | Opcare engineer | sign in, change the admin password, install the licence (Admin → Licence), add people |
| 10:00 | both | the first sources from the questionnaire's inventory (one per protocol), "Test connection", values arriving |
| 11:00 | both | edge gateways: `add-edge --bundle`, copy, `docker compose up -d`, sources with the gateway's edge id |
| 13:00 | both | the rest of the sources, assets, alarms; HTTPS certificate trusted in browsers (site CA or the customer's own) |
| 16:00 | both | `tools/soak/install_check.py`-style checks on site, backups set up, handover |

## Sizes

| Tags | On-premise / Windows server | Cloud (per customer) | Edge gateway |
|---|---|---|---|
| up to 5,000 | 2 vCPU, 4 GB, 100 GB SSD | platform 0.5 CPU / 1 GB | 2 cores, 2 GB, 16 GB (ARM64 fine) |
| up to 20,000 | 4 vCPU, 8 GB, 250 GB SSD | 1 CPU / 2 GB | 4 cores, 4 GB, 32 GB |
| up to 100,000 | 8 vCPU, 16 GB, 1 TB SSD (PostgreSQL + TimescaleDB) | 2 CPU / 4 GB, managed PostgreSQL | per 20,000 tags one gateway |
| 1,000,000 (50 sites) | 16 vCPU, 32 GB, PostgreSQL + TimescaleDB on its own server | see `docs/scale/scale-test-1m-tags.md` | — |
