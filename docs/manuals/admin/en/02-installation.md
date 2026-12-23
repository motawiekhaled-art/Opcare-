# Installation

There are four ways to install. Each is tested from nothing on every change of the product. The software part takes
minutes. The day on site is mostly the customer's network, firewall and certificates.

| Target | Choose it when | Runbook |
|---|---|---|
| **On-premise server** | one site on the customer's own network, OT rules, possibly no internet | `docs/deploy/on-premise.md` |
| **Edge gateway** | a small computer at each remote site or building, reporting to a server or the cloud | `docs/deploy/edge.md` |
| **Cloud (Kubernetes, Helm)** | many sites or customers, or Opcare runs it | `docs/deploy/cloud.md` |
| **Windows Server** | the customer's IT runs Windows only | `docs/deploy/windows.md` |

## Sizes

| Tags | Server | Edge gateway |
|---|---|---|
| up to 5,000 | 2 vCPU, 4 GB, 100 GB SSD | 2 cores, 2 GB, 16 GB (ARM64 fine) |
| up to 20,000 | 4 vCPU, 8 GB, 250 GB SSD | 4 cores, 4 GB, 32 GB |
| up to 100,000 | 8 vCPU, 16 GB, 1 TB SSD, PostgreSQL + TimescaleDB | one gateway per 20,000 tags |

## On-premise in short

```bash
python3 deploy/setup.py init            # passwords, secrets, the site's HTTPS certificate
sudo docker compose -f deploy/docker-compose.yml up -d
```

Without internet, use the offline media (`deploy/offline.py`): one archive with every image, copied on a USB disk.

Then open `https://<server>:8443`, sign in as `admin` with the password `setup.py init` printed, and change it.

## Edge gateways

On the server: `python3 deploy/setup.py add-edge <name> --bundle` makes one archive for that gateway: its own
broker account (allowed to publish only for its own site), the broker's certificate, and `install.sh`. Copy it to
the gateway and run `sudo ./install.sh`. The gateway appears under Sources with its edge id.

## Firewall

| From | To | Port |
|---|---|---|
| people's browsers and phones | platform | 8443 (HTTPS) |
| edge gateways | broker | 8883 (MQTT over TLS) |
| edge agent | field devices | the protocol's own port (502 Modbus, 4840 OPC UA, 47808 BACnet, 2404 IEC 104 …) |

Nothing needs to come in from the internet. The platform computer needs no interface on the field network when
edge gateways are used.

## Checking the installation

`python3 tools/deploy/verify_install.py --url https://<server>:8443 ...` signs in, checks that live data arrives
through the edge agent, and checks the licence. Run it at the end of the day and keep the result with the handover.
