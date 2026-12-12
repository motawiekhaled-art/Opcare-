# Gated Community pilot: Opcare Gardens

A pilot project that runs alongside the product roadmap. Every product step is tested here before it goes to a
customer. It has two parts:

- **The digital twin** (this folder): a fictional 300-villa compound whose devices are simulated on the protocols a
  real compound uses. It runs anywhere: on a laptop, in CI, or at a client meeting.
- **The real site:** a real compound surveyed with the Gated Community Data Acquisition Questionnaire
  (`survey/`). Its answers become a DAQ report and an offer. Once it is modelled and signed off by its engineer, it is
  the Phase 1 gate.

## Run it

```bash
python pilots/gated-community/run.py            # http://127.0.0.1:8090  ·  admin / Opcare@2026
python pilots/gated-community/run.py --incident pump_trip:pump=1 --incident intruder:zone=3
python pilots/gated-community/run.py --no-cameras --db /tmp/gc.db
```

One command starts the twin, the platform, an edge agent with the connectors, the 17 sources and the asset model
(466 assets). Every tag is Good within seconds.

## The community

Six neighbourhoods of 50 villas (large, standard, townhouses; some empty, some with a pool, an EV or a hidden leak),
plus a clubhouse with pools, a mosque, a school, two gates, pump station PS-1 (two 2,500 m³ tanks and three booster
pumps), sewage lift station SL-1, 12 irrigation zones, an 11 kV intake with substations SS-1 and SS-2 (1,500 kVA
each), 12 street-lighting pillars, 160 kWp of rooftop PV, 8 EV chargers, 30 waste bins, 4 cameras and a fence in 8
zones.

| Source | Protocol | Tags | Stands for |
|---|---|---:|---|
| gc-ami-electricity | MQTT JSON | 1,500 | Smart-meter head-end: kW, kWh, voltage, PF, supply per villa |
| gc-amr-water-gas | MQTT Sparkplug B | 1,500 | Water and gas data concentrators: volume, flow, leak flag, battery |
| gc-pump-station | OPC UA | 46 | Pump-station PLC: tanks, header, analysers, 3 pumps × 12 |
| gc-utility-plc | Modbus TCP | 10 | Inlet bulk meter and sewage lift station |
| gc-lighting | Modbus TCP | 60 | Street-lighting gateway: 12 pillars |
| gc-lv-meters | Modbus TCP | 26 | LV meters: T1, T2 and the large loads |
| gc-mv-rtu | IEC 60870-5-104 | 26 | 11 kV intake and substation RTU, incl. energy counters |
| gc-bms | BACnet/IP | 50 | Clubhouse controller (chillers, AHUs, pool, lifts, fire panel), mosque and school behind it |
| gc-solar | SunSpec | 8 | Two PV inverters |
| gc-lorawan | LoRaWAN (ChirpStack) | 174 | Soil-moisture sensors, irrigation valves, waste bins |
| gc-access-control | REST | 14 | Gates: barrier, entries, visitors, last plate |
| gc-perimeter | MQTT JSON | 19 | Fence intrusion panel |
| gc-cam-* (4) | ONVIF / RTSP | 12 | Cameras: online, frame rate, motion |
| gc-ev-chargers | OCPP 1.6J / 2.0.1 | 24 | EV chargers through the OCPP proxy |
| **17 sources** | **11 protocols** | **3,469** | |

One model (`model.py`) drives every device, in Cairo time. It covers sunrise and sunset, the temperature, prayer times,
school days, and people's routines. Its balances close, so calculations have real answers:
- **Water out** of the pump station = villa, clubhouse, mosque, school and irrigation use + network losses.
- **The 11 kV intake** = T1 + T2 + 1.5 % losses.
- **Each neighbourhood feeder** = its villas.

Incidents can be switched on and off for test scenarios: `pump_trip`, `fire_alarm`, `gate_forced`, `tank_low`,
`villa_leak`, `power_cut`, `intruder`, `burst`, `chiller_trip` and `bin_fire`.

## Files

- `community.py`: the layout (deterministic).
- `model.py`: the physics.
- `twin.py`: the simulated devices and the source configs, both built from one point table.
- `pilot.py`: twin + platform + edge + sources + asset model.
- `run.py`: the command above.
- `tests/`: the scenarios (`python -m pytest pilots -q`).
- `survey/`: the questionnaire for the real site.

## Pilot track (on the roadmap whiteboard)

| Step | Output | Test | Status |
|---|---|---|---|
| GC.1 Digital twin | this folder | one command; every source Good within 2 min; 3,469 tags as designed | done |
| GC.2 Real site survey | questionnaire → visit → DAQ report → offer | report approved by the compound's engineer | questionnaire ready |
| GC.3 Model and templates | villa, gate, tank, lighting, lift and EV templates | every role bound, every asset conformant; real site signed off (Gate 1) | |
| GC.4 Calculations and history | energy balance, water loss, per-villa use, solar share | equals hand calculation; year-long queries < 2 s | |
| GC.5–GC.8 | alarms, screens and reports, energy and carbon, maintenance / control / AI | each phase gate run on the community | |

## Found by the pilot so far

- **Live values page (fixed in this PR):** with 3,469 tags and about 200 values a second, the page froze. Every
  value repainted its row, forced a layout, and re-filtered and re-counted every row. Values are now painted in
  batches of 250 ms, highlights no longer force a layout, and rows off screen are not drawn. The page now runs at
  ~38 frames a second.
- **For the Phase 2 soak:** while the machine's CPU was saturated (the frozen browser), the 8 OCPP chargers
  disconnected and did not come back in that run. Under normal load they reconnect within 10 s (tested). Repeat this
  under load during the pilot soak.
