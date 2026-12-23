# Zones and conduits — Opcare Data Acquisition Platform

Roadmap step 5.3. This design follows IEC 62443-3-2 (zones and conduits) and is the system under consideration for
the SL 2 gap assessment in [iec62443-3-3-gap-assessment.md](iec62443-3-3-gap-assessment.md). It applies to a
multi-node site. The single-box installation (`deploy/`) puts Z2 and Z3 on one computer, which is SR 5.1's main open
item. The broker ACL and port bindings that the platform enforces itself are tested by the automated penetration
test (`security/pentest`, checks PT-xx).

```mermaid
flowchart TB
  subgraph Z5["Z5 Enterprise and internet · untrusted · SL-T 1"]
    office["Office browsers"]; phones["Technicians' phones"]; providers["SMS / e-mail / WhatsApp providers"]
  end
  subgraph Z4["Z4 DMZ · SL-T 2"]
    proxy["HTTPS publishing / reverse proxy"]; jump["Remote-access jump host (MFA, per-session approval)"]
  end
  subgraph Z3["Z3 Operations · platform computer · SL-T 2"]
    platform["Central platform (HTTPS 8443)"]; broker["Site broker (MQTT/TLS 8883, ACL)"]; db["PostgreSQL + TimescaleDB"]
  end
  subgraph Z2["Z2 Edge · SL-T 2"]
    edge["Edge agent · read-only connector images"]; ctl["Control images (Modbus, OPC UA, IEC 104, DNP3)"]
  end
  subgraph Z1["Z1 Field · SL-T per site risk assessment"]
    devices["PLCs, RTUs, meters, BMS, cameras, gateways"]
  end
  office -- C5 HTTPS --> proxy --> platform
  phones -- C5 HTTPS --> proxy
  jump -- C5 --> platform
  platform -- C6 outbound --> providers
  platform -- "C8 outbound HTTPS, signed" --> proxy
  providers -- "C6 signed webhooks" --> proxy
  edge -- "C3 MQTT/TLS, edge account" --> broker
  ctl -- "C3 MQTT/TLS" --> broker
  platform -- C4 --> db
  platform -- "C2 MQTT (platform account)" --> broker
  edge -- "C1 read requests only" --> devices
  ctl -- "C1w listed points only" --> devices
```

## Zones

| Zone | Purpose (Purdue level) | Assets | SL-T | Notes |
|---|---|---|---|---|
| **Z1 Field** | Process and building control (L0–L1) | PLCs, RTUs, protection relays, meters, BMS controllers, cameras, wireless gateways (LoRaWAN, Zigbee, BLE) | from the site risk assessment (SL 2 typical) | Owned by the site. Many devices have no authentication at all (Modbus, BACnet), so they must only be reachable from Z2. |
| **Z2 Edge** | Data acquisition and, where enabled, control (L2) | Edge agents with the read-only connector images, the separate control images, the local buffer | 2 | Edge agents start every connection: no inbound port except the listeners a source needs (syslog, SNMP traps, HL7…), and those are only open to Z1. |
| **Z3 Operations** | Site operations (L3) | Central platform, site MQTT broker, database, device-secrets volume | 2 | The only zone that holds configuration, history, users and secrets. |
| **Z4 DMZ** | Boundary to the enterprise (L3.5) | HTTPS publishing (reverse proxy), remote-access jump host, inbound webhook relay | 2 | Nothing from Z5 reaches Z3 directly. |
| **Z5 Enterprise / internet** | Business users and outside services | Office browsers, technicians' phones, notification providers | 1 (untrusted) | Treated as untrusted (SR 1.13). |

## Conduits

| Conduit | Between | Protocols, ports, direction | Countermeasures (what the platform enforces is in bold) | Evidence |
|---|---|---|---|---|
| **C1** field read | Z2 → Z1 | Field protocols of the sources (Modbus TCP 502, BACnet/IP 47808, OPC UA 4840, IEC 104 2404, DNP3 20000, SNMP 161, ONVIF/RTSP…). Edge initiates the connection; listeners (syslog 514, traps 162, HL7…) are inbound from Z1 only | **Read-only connector images can send no write request (spec 12, image manifest)**; firewall: only the edge node's address may reach device ports; secure protocol variants where devices support them (OPC UA SignAndEncrypt, IEC 104 with TLS) | `readonly_manifest.py`, `test_readonly_images.py` |
| **C1w** field control | Z2 → Z1 | Write services of Modbus (FC5/6/15/16), OPC UA (Write/Call), IEC 104 (single/double commands, set points), DNP3 (select/operate) | **Only the separate control images write; only points listed in the control document; only commands that are granted, reasoned, interlocked and, for critical points, approved by a second person; readback** | `test_commands.py`, `pilots/control-rig` FAT |
| **C2** on-box | Z2 ↔ Z3 (single box) | MQTT 1883 and HTTP 8080, **bound to 127.0.0.1** | **Not reachable from the network**; broker accounts and ACL as on C3 | `docker-compose.yml`, install check |
| **C3** edge to broker | Z2 → Z3 | MQTT over TLS 8883 (TLS 1.2+), edge starts the connection | **Per-node account and password; the broker checks the ACL, deny by default: edge accounts may publish data, events, status and admin replies, and may only read configuration, control documents and admin requests. They can never configure or command another node**; edge checks the broker certificate against the site CA. Next: per-node client certificates | PT-30…PT-34 |
| **C4** database | Z3 internal | PostgreSQL 5432 on the internal container network | **Not published**; own password | `docker-compose.yml` |
| **C5** people | Z5/Z4 → Z3 | HTTPS 8443 (TLS 1.2+, HSTS) through the DMZ; remote support only through the jump host | **Named accounts and roles; lock-out and address throttling; idle and 12-hour session limits; strict CSP and security headers; body limit; tokens never in URLs or cookies**; site: MFA and per-session approval on the jump host | PT-01…PT-13, PT-20 |
| **C6** notifications | Z3 → Z5, Z5 → Z4 → Z3 | Outbound SMTP/HTTPS to providers; inbound replies (SMS, WhatsApp) as webhooks | **Outbound only; inbound webhooks need the provider's signature** | PT-01b |
| **C8** remote support (step 8.2) | Z3 → Z5 (Opcare's support desk) | Outbound HTTPS 443: the site's health every few minutes, and a support bundle when the site's admin agrees | **Outbound only, nothing connects into the site; every request signed with the site's key (HMAC-SHA256), the desk refuses unknown keys and bad signatures; bundles replace passwords, secrets, keys, tokens and certificates by `***`, carry no history and no contact details, at most 10 MB; off by default, turned on and off by the site's admin, audited** | `test_site_kit.py`, GC.25 |
| **C9** updates (step 8.3) | Z3 → Z5 (Opcare's desk or feed address; the image registry) | Outbound HTTPS 443: the signed release feed every 6 hours; the host's updater pulls the images | **Outbound only; the feed and offline update files are signed with Opcare's release key (Ed25519) and checked by the platform and again by the updater on the host; images pinned by digest; an older feed is refused; the development key is trusted only with OPCARE_ALLOW_DEV_UPDATES=1; the platform container never runs Docker (it writes a request file the host's updater reads); backup before and automatic roll back after a failed start; every install audited** | `test_updates.py`, GC.26 |
| **C7** time and updates | Z3/Z2 → site services | NTP from the site time source; container images through the site's proxy or offline | Site: NTP on every computer; image signing is an open item (SR 3.4) | — |

## Firewall rules (deny by default)

| # | From | To | Port | Purpose |
|---|---|---|---|---|
| 1 | Edge nodes (Z2) | Devices (Z1) | device ports of their sources only | C1, C1w |
| 2 | Devices (Z1) | Edge nodes (Z2) | listener ports of configured sources only | C1 inbound listeners |
| 3 | Edge nodes (Z2) | Platform computer (Z3) | TCP 8883 | C3 |
| 4 | DMZ proxy (Z4) | Platform computer (Z3) | TCP 8443 | C5 |
| 5 | Jump host (Z4) | Platform computer (Z3) | TCP 8443 (and SSH for administrators, if the site allows it) | C5 remote support |
| 6 | Platform computer (Z3) | DMZ relay / providers | TCP 443, 587 | C6 outbound |
| 7 | Providers (Z5) | DMZ relay (Z4) | TCP 443 | C6 webhooks, forwarded to rule 4 |
| 8 | All | Site NTP server | UDP 123 | C7 |
| 9 | Platform computer (Z3) | DMZ relay / Opcare's support desk | TCP 443 | C8 remote support, outbound only (optional) |
| 10 | Platform computer (Z3) | Opcare's feed address and ghcr.io | TCP 443 | C9 updates, outbound only (optional; offline update files otherwise) |
| — | anything else | — | — | denied and logged |

## Single-box installations

`deploy/` runs the edge agent with host networking on the same computer as the platform, so Z2 and Z3 share a host.
That is acceptable for a pilot or a small site at SL 1. For SL 2:

1. Give the platform computer **no interface on the field network**. Run the edge agent on its own node
   (`setup.py add-edge`) with one interface towards Z1 and one towards Z3, and put a firewall between them.
2. Publish only 8443 and 8883 (already the default), and only to Z4 and Z2.
3. Keep the control images on the edge node that is closest to the devices, and enable them only for the listed
   points.
