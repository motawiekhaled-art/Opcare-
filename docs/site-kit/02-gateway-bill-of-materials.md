# Edge gateway bill of materials

One gateway per site collects every source of the site (about 60 connector types), keeps values during network
outages (store-and-forward) and sends them to the platform over TLS. Two equal choices; the software is the same
image (`linux/amd64` and `linux/arm64`, CI job `edge-arm64`). Install it with [docs/deploy/edge.md](../deploy/edge.md).

Prices are not listed here: they change with the distributor and go into the offer (the build-offer step).
Models are examples that meet the specification; any equivalent will do.

## Choice A: industrial x86-64 mini-PC (recommended for compounds, towers, malls, hospitals)

| # | Item | Specification | Examples | Qty |
|---|---|---|---|---|
| A1 | Fanless industrial PC | x86-64 (Intel Atom x6000 / Celeron J / Core i3), 8 GB RAM, 128 GB industrial SSD (TLC/pSLC), 2 × Gigabit Ethernet, 0–50 °C, 12–24 V DC | OnLogic Helix HX310 / CL250, Advantech UNO-2271G V2 / ARK-1124, Siemens SIMATIC IPC127E | 1 |
| A2 | DIN-rail power supply | 24 V DC, 60 W, with a spare | Mean Well HDR-60-24, Phoenix Contact QUINT | 1 |
| A3 | Small UPS or DC UPS | 30 minutes for the gateway and the switch | APC Back-UPS 700, Phoenix QUINT-UPS + battery | 1 |
| A4 | Managed industrial switch | 8 ports, VLANs (OT network on its own VLAN) | Moxa EDS-308, Hirschmann SPIDER | 1 |
| A5 | 4G router (only without the site's internet) | LTE Cat 4, outbound connections only, SIM with a fixed data plan | Teltonika RUT241 / RUT956 | 0–1 |
| A6 | Serial adapter (only for RS-485 Modbus devices) | USB or Ethernet to RS-485, isolated | Moxa NPort 5150, Waveshare isolated USB-RS485 | 0–2 |
| A7 | Cabinet parts | DIN rail, MCB, surge protector, patch cords, labels | — | 1 set |

Disk: 128 GB keeps about 30 days of store-and-forward for 20,000 tags; take 256 GB above that.

## Choice B: ARM64 gateway (small sites, a few hundred tags, low power)

| # | Item | Specification | Examples | Qty |
|---|---|---|---|---|
| B1 | Industrial ARM64 controller | ARM Cortex-A72 / A53, 4 GB RAM, 32–64 GB eMMC, 2 × Ethernet, DIN rail, 24 V DC | Kunbus Revolution Pi Connect 4, Moxa UC-8200, Siemens SIMATIC IOT2050 Advanced | 1 |
| B2 | DIN-rail power supply | 24 V DC, 30 W | Mean Well HDR-30-24 | 1 |
| B3 | DC UPS | 30 minutes | Phoenix QUINT-UPS, Mean Well DRC-40 | 1 |
| B4–B7 | As A4–A7 | | | |

Note: a Raspberry Pi with an SD card is fine for a demonstration, not for a pilot site (SD cards wear out).

## Before shipping

1. Install Docker 24+ and the gateway bundle (`deploy/setup.py add-edge <id> --bundle`, add `--with-image` for a
   site without internet) on the bench.
2. Run `tools/soak/install_check.py` on the bench, then label the gateway with its id, site and fixed address.
3. Record the serial numbers in the site's asset model (the gateway is equipment too).
