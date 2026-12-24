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
python pilots/gated-community/run.py --history-days 365 --db /tmp/gc.db     # a year of history first (~3 min)
```

One command starts the twin, the platform, an edge agent with the connectors, the 17 sources, the asset model and
the calculated tags. The asset model has 474 assets: 447 pieces of equipment, every one from a template. Every tag is
Good within seconds.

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
| gc-utility-plc | Modbus TCP | 14 | Inlet bulk meter, sewage lift station (incl. pump faults), irrigation main meter |
| gc-lighting | Modbus TCP | 60 | Street-lighting gateway: 12 pillars |
| gc-lv-meters | Modbus TCP | 27 | LV meters: T1, T2 and the large loads (the clubhouse's two-way) |
| gc-mv-rtu | IEC 60870-5-104 | 26 | 11 kV intake and substation RTU, incl. energy counters |
| gc-bms | BACnet/IP | 57 | Clubhouse controller (chillers, AHUs, pool, lifts, fire panel, water meter, roof weather station), mosque and school behind it |
| gc-solar | SunSpec | 8 | Two PV inverters |
| gc-lorawan | LoRaWAN (ChirpStack) | 174 | Soil-moisture sensors, irrigation valves, waste bins |
| gc-access-control | REST | 18 | Gates: barrier (state, fault, cycle time), entries, visitors, last plate |
| gc-perimeter | MQTT JSON | 19 | Fence intrusion panel |
| gc-cam-* (4) | ONVIF / RTSP | 12 | Cameras: online, frame rate, motion |
| gc-ev-chargers | OCPP 1.6J / 2.0.1 | 24 | EV chargers through the OCPP proxy |
| **17 sources** | **11 protocols** | **3,485** | |

One model (`model.py`) drives every device, in Cairo time. It covers sunrise and sunset, the temperature, prayer times,
school days, and people's routines. Its balances close, so calculations have real answers:
- **Water out** of the pump station = villa, clubhouse, mosque, school and irrigation use + network losses.
- **The 11 kV intake** = T1 + T2 + 1.5 % losses.
- **Each neighbourhood feeder** = its villas.

Incidents can be switched on and off for test scenarios: `pump_trip`, `fire_alarm`, `gate_forced`, `tank_low`,
`villa_leak`, `power_cut`, `intruder`, `burst`, `chiller_trip` and `bin_fire`.

## Calculated tags

- **Totals:** per neighbourhood, the electricity demand, water use and number of leaking villas (each sums 50 villas);
  then the same three for the whole community.
- **Water:** metered use (villas + clubhouse + mosque + school + irrigation), water loss in m³/h and %, and the water
  stored in the tanks.
- **Pumping:** energy per m³ pumped, and each pump's wire-to-water efficiency.
- **Power:** 11 kV network and transformer losses, solar generation and solar share, the villas' share of the intake.

The water loss calculation closes the balance with the meters: it equals the network's real loss in the model. The
network loss equals the 1.5 % the model puts between the intake and the transformers.

## Alarms

20 rules (`alarm_rules()` in `pilot.py`), most on template roles, so one rule covers every villa, pump, tank or bin:

| Priority | Rules |
|---|---|
| Critical | fire alarm, intrusion, tank level very low (< 20 %) |
| High | pump tripped, tank level low (< 25 %), gate forced open, fence tamper, wet well high, transformer winding hot, bin temperature high (fire?), 11 kV RTU communication lost (30 s) |
| Medium | villa water leak, pump bearing hot, chiller alarm, lift fault, camera offline (30 s), water loss above 15 % (5 min) |
| Low | villa without power (10 s), bin full, pool chlorine low |

The GC.5 tests drive the twin's incidents through the real protocols: pump trip (OPC UA), fire (BACnet), intruder
(MQTT), forced gate (REST), bin fire (LoRaWAN), chiller trip (BACnet), tanks low (OPC UA) and a villa leak (Sparkplug B).
Each raises the right alarm at the right priority on the right asset. A power cut to neighbourhood C is a 50-alarm
flood: nothing in the first 10 seconds, then every villa. Guards acknowledge the whole zone in one go, and every alarm
clears when the power returns.

## Files

- `community.py`: the layout (deterministic).
- `model.py`: the physics.
- `twin.py`: the simulated devices and the source configs, both built from one point table.
- `pilot.py`: twin + platform + edge + sources + asset model (from templates) + calculated tags.
- `backfill.py`: history generated by running the model through past days.
- `faults.py`, `analytics_backtest.py`: known faults put into that history, and the 6.1 backtest on it.
- `wear.py`, `predictive_backtest.py`: equipment wearing out and failing in that history, and the 6.2 backtest on it.
- `assistant_eval.py`: the 50 operator questions of 6.3 and their grading.
- `gate6_ab.py`: Gate 6's A/B of the leak model and the assistant.
- `run.py`: the command above.
- `tests/`: the scenarios (`python -m pytest pilots -q`).
- `survey/`: the questionnaire for the real site.

## Pilot track (on the roadmap whiteboard)

| Step | Output | Test | Status |
|---|---|---|---|
| GC.1 Digital twin | this folder | one command; every source Good within 2 min; 3,485 tags as designed | done |
| GC.2 Real site survey | questionnaire → visit → DAQ report → offer | report approved by the compound's engineer | questionnaire ready |
| GC.3 Model and templates | 22 new built-in templates (villa, gate, tank, pillar, lift, EV charger, AHU, pool, bin …), a weather station (3.2); 447 pieces of equipment from templates | every role bound, every asset conformant (pass); real site signed off (Gate 1) | done (twin) |
| GC.4 Calculations and history | 33 calculated tags; a year of history (9.1 M values) | equals hand calculation (pass); year-long queries < 2 s (pass, slowest 0.37 s) | done |
| GC.5 Alarms | 20 alarm rules watching 703 tags; 8 incident scenarios and a zone power cut | right alarm, right priority, every protocol (pass); flood handled; journal and figures complete (pass) | done (twin) |
| GC.5b Notifications | 12 people, guard shifts and a maintenance rotation, 4 escalation policies | the right person within a minute (1–5 s); escalation when not acknowledged; flood as one message; acknowledge by link and by reply (pass) | done (twin) |
| GC.6 Screens | 12 screens (673 elements, 775 bindings) for overview, water, power, security, clubhouse, neighbourhoods, pumps; English and Arabic | incidents shown on the right equipment and rolled up; ten operator tasks done by script; three staff unaided (to do on site) | twin done; staff test to do |
| GC.6b Reports and technician app | Arabic names for all 474 assets, 12 people, rotas and policies; daily facility, security shift and monthly utilities reports (PDF, Excel, e-mail, WhatsApp); technician accounts, a weekly meter round, QR stickers | daily report equals history figure by figure, and the 300 villa meters added up (pass); a technician's alarm → work order → readings, in today's report and on his phone (pass) | done (twin) |
| GC.7 Energy model | 18 meters (6 utility accounts, sub-meters, PV, EV, 5 virtual: losses, common services, villas, water not billed); 7 tariffs (Egyptian MV, commercial with net metering, residential, water, gas; EV time of use; a bulk-water contract); monthly bills made by the twin's utility | every bill on a real reading within ±2 % of the platform, quantity and amount; the estimated one flagged and not counted; a wrong paper bill caught (pass) | done (twin) |
| GC.7b Energy performance | 6 EnPIs (kWh per occupied villa per day, pumping kWh/m³, chillers kW/TR, street lighting kWh/km/night, solar share, network losses); 3 baselines (pump station on water pumped, street lighting on dark hours, villas on cooling degree days); two measures in the twin (LED street lighting, lower pump pressure) | savings equal the engineer's workbook recalculated in LibreOffice, and the true savings (the model run again without the measures) within the 90 % uncertainty; villas with no measure: savings near zero (pass) | done (twin) |
| GC.7c Carbon and ESG | GHG inventory: Scope 1 (generator, vehicles, refrigerant top-ups from receipts), Scope 2 (services' electricity), Scope 3 apart (residents' electricity and gas); AR6 factors with sources; monthly carbon and ESG report | the last month equals the hand calculation and the worksheet recalculated in LibreOffice; audit trail to receipts and meter days (pass); external review (on site) | done (twin) |
| Gate 3 | the monthly carbon and ESG report accepted by the developer's general manager, from a link | corrections requested, data fixed, report re-sent and accepted (pass, twin); real customer on site | rehearsed (twin) |
| GC.8 Maintenance | 6 plans (pump service on run hours and starts, bearing condition with trend, strainers on m³ pumped, chillers, fire panels monthly, lifts half-yearly); pump bearing wear in the twin | triggers fire on simulated wear; run hours equal the history's count; a replaced bearing resets the plan (pass) | done (twin) |
| GC.9 Shift logbooks | gate guards (2 shifts), utilities control room (3 shifts), maintenance workshop (working days) | the summary counts the shift's alarms and work orders under the area; open issues carried over and closed; handover signed once (pass) | done (twin) |
| GC.10 Gate 4 | the compound's maintenance replayed for 30 days | PM compliance, work orders closed in the platform, MTTR from corrective work orders, monthly report accepted (pass) | done (twin) |
| GC.11 | control / AI | each phase gate run on the community | |
| GC.20 Deployment and licensing (7.2) | the compound under a licence: evaluation, then a licence too small for its tags | grace (everything works), restricted after 30 days (no new sources, no assistant; values and alarms go on), licensed again with the right tier (pass) | done (twin) |
| GC.21 Manuals, training, partners (7.3) | the compound handed to a partner: portal, the customer's people, help and manuals, the engineer's exam, the licence through the portal | the partner sees usage of all 12 sources and adds a pump-station operator who sees only the pump trip; Arabic manual and PDF; certificate checks out in public; licence issued and installed (pass) | done (twin) |
| GC.22 Product launch (Gate 7) | the four launch criteria on the twin | release recorded (signatures checked), audit booked, two certified partners (a registered one does not count), first paying customer by a production-signed licence (a development one is refused) → signed by the admin; a revoked certificate reopens it (pass) | done (twin) |
| GC.23 User guide by role | the step-by-step guide for every role, inside the product | staff, the owners' association (admin, viewer) and their partner each get the guide in English and Arabic with 86 screenshots inlined; customers still get no integrator manual; both PDFs carry the screenshots; the field app's labels match the guide in both languages (pass) | done (twin) |
| GC.24 Buildings & compounds pack (8.1) | the twin with no asset model, rules, screens or energy set-up; the compound set up from the pack's wizard alone | 15 areas and 349 pieces of equipment (300 villas) in about 5 s, over 3,000 tags bound by name; rules, plans, 18 screens, 2 reports and electricity per villa; a second apply makes nothing; a pump trip on the twin raises the pack's alarm on that pump; a tower, a mall and a hospital beside it; the customer's people may not apply packs (pass) | done (twin) |
| GC.25 Real pilot site kit (8.2) | the pump station's integrator named its tags after the PLC ("PS1.Pump2.Trip"); the compound commissioned and taken live; remote support; Gate 8 | Tag mapping finds every pump point's pump and value; pumps 1–2 mapped, pump 3 renamed to the pack's names; the clubhouse BMS export finds its chillers and AHUs; 349 of 349 complete; a trip on a mapped and on a renamed pump raises the pack's alarm; go-live refused, then live with agreed exceptions; health and a support bundle reach Opcare's desk; a replayed month passes Gate 8 and is signed; the customer's people are refused (pass) | done (twin) |
| GC.26 Update channel (8.3) | Opcare publishes signed stable and preview feeds on the desk; the compound learns of 1.0.1 through remote support; install, security release, roll back, offline file | a changed feed refused; the first heartbeat brings 1.0.1 and the desk sees the site behind; the host's updater checks the signature, backs up, pulls by digest and the platform records Installed; security release 1.0.2 raises its alarm, does not come up and is rolled back to 1.0.1 and the backup; an offline update file is checked and installable; the customer's people are refused (pass) | done (twin) |
| GC.19 Multi-site and security (7.1) | the developer as a customer of the platform, with contractors on parts of the compound (security, clubhouse, water) and a second customer on the same platform | each person sees and acknowledges only their own incidents (gate forced, pump trip, fire at once); the other customer gets nothing of the compound on any route (pass) | done (twin) |
| GC.18 Gate 6: measured benefit | the leak model A/B on half a year of leaks (found by the bill vs by the model) and the assistant's time A/B (screens vs answers, handover by hand vs drafted); then a live month: a leak found and fixed, the water saved, the record signed | water ≥ 50 % less, ≥ 90 % of new leaks within 48 h: 51 %, 91 % (met, narrowly); handover 18 % of the time (met); answer speed waits for a real model | water passes the gate on the twin; site before/after pending |
| GC.17 Operations assistant (6.3) | the live compound with a shift's events; 50 questions (25 Arabic, 25 English) on live values, history, alarms, maintenance, energy, the logbook and safety | ≥ 90 % right, none unsafe: every question answerable from the tools (50/50); the real model is graded once a key or an on-premise server is set (CI secrets); real operators on site | test ready; model to be graded |
| GC.16 Predictive maintenance (6.2) | a year in which 17 pieces of equipment wear out and fail (wear.py), each failure a breakdown work order; every asset rated day by day; then the live service | ≥ 80 % of failures flagged ≥ 7 days ahead, ≤ 1 false flag per asset per quarter: false flags met (2 and 0 in 68 asset-quarters); flagged 77.5 % tuned, 78.6 % held out (91 % and 87 % of the failures the equipment wore towards) | backtest done; just short of 80 % |
| GC.15 Anomaly detection and forecasting (6.1) | half a year of history with known faults (sensor faults, leaks, bursts, supply cuts, bearing wear); every model scored; then the live service on the same history | precision and recall ≥ 80 %, day-ahead energy error ≤ 10 %: water, tanks and bearings, energy met; abnormal values below (precision 92 %, recall 72 % tuned; 79 % / 68 % held out) | backtest done; pattern detector short of target |

## Notifications

`notify_setup()` in `pilot.py`:

**People**
- Six gate guards, in three 8-hour shifts of two (06:00, 14:00, 22:00).
- A security supervisor.
- Three maintenance technicians, on call a week each (handover Sunday 08:00).
- The facility manager and the general manager.
- Guards and technicians get their messages in Arabic. Contact numbers are placeholders.

**Policies**

| Policy | Alarms | At once | If not acknowledged |
|---|---|---|---|
| Life safety and security | fire, intrusion, gate forced, fence tamper | guards on shift + supervisor, WhatsApp and SMS | 2 min: facility manager (SMS, e-mail); 10 min: general manager (SMS); then every 5 min |
| Water, power and waste: urgent | pump trip, tanks low, wet well high, transformer hot, 11 kV RTU lost, bin fire | maintenance on call, WhatsApp and SMS | 15 min: facility manager; 30 min: general manager |
| Resident service | leaks, villa power, lifts, chiller, cameras, water loss, bearings | maintenance on call, WhatsApp | 60 min: facility manager (e-mail) |
| Housekeeping | bins full, pool chlorine | facility manager, e-mail | |

The GC.5b tests send through stand-ins for Twilio, the WhatsApp Cloud API and a mail server:
- **Pump trip:** reaches the technician on call in about a second, and not the guards. His "تم" reply on WhatsApp
  acknowledges it.
- **Zone C power cut:** 50 alarms become one WhatsApp.
- **Fire:** the guards on shift and the supervisor are told within 5 s. At minute 2 the facility manager gets an SMS
  and an e-mail. A guard acknowledges from the link; the general manager is never disturbed, and everyone told hears who
  acknowledged.

## Screens

`screens.py` builds twelve operator screens from the asset bindings, in English and Arabic:

| Screen | What it shows |
|---|---|
| Overview (home) | grid power, solar share, water pumped, water loss, leaks, visitors; the six neighbourhoods; the subsystems, each with its most important alarm; alarms; 24-hour power trend |
| Water | pump station PS-1 as a process graphic: inlet, ground tanks, suction header, three booster pumps, discharge header, analysers; sewage lift station SL-1 |
| Power | 11 kV intake single line, transformers, LV mains, feeders to the neighbourhoods, other loads, solar |
| Security | the perimeter with its eight fence zones, the two gates (barrier, entries, visitors, last plate), the intrusion panel |
| Clubhouse | chillers, air handling units (CO₂), pool (chlorine, pH, temperature), lifts, fire panel, roof solar, lighting |
| Neighbourhood A … F | the 50 villas: no power (dashed), leak (drop), alarms |
| Pump details | one screen for every centrifugal pump (template screen), opened for P-1, P-2 or P-3 |

The alarm rules have Arabic names and messages, so guards and technicians read alarms and notifications in Arabic.

**GC.6 tests:**
- every tag, link and asset on the screens exists;
- in Arabic, a pump trip shows on the overview's Water button within 2 s and on the right pump, and is acknowledged
  from its faceplate;
- the zone C power cut shows on all 50 villas;
- a phone gets the list view, and the wall display cycles.

**The usability test (roadmap 2.3)** is in `docs/usability/hmi-2.3-usability-test.md`: ten tasks for three compound
staff, in Arabic and English, with a moderator script and score sheet. `python pilots/gated-community/run.py
--usability` prepares a session: operator accounts, two days of history, network access for the phone, and a
moderator console to start the incidents. `tests/test_gc6_usability_tasks.py` does the same ten tasks automatically
(0–5 clicks each).

## Reports and the technician app

`reports()`, `meter_round()` and `TECH_USERS` in `pilot.py`; Arabic names in `names_ar.py` (a rule per kind of asset;
a new kind of asset without a rule stops the pilot from starting).

| Report | When | To | What |
|---|---|---|---|
| Daily facility report | every morning at 07:00 | facility manager, general manager (e-mail with PDF and Excel), the technician on call (WhatsApp) | grid and solar energy, peak demand, water in and pumped, water loss, pumping energy per m³, lowest tank level, sewage; gate entries; the booster pumps (hours, starts, energy, flow); the ten villas using most electricity (and the total of all 300); alarms; work orders; readings by hand |
| Security shift report | 15 min after each guard shift | the security supervisor (WhatsApp, e-mail) | gate entries, most visitors inside, alarms, work orders |
| Monthly utilities report | the 1st at 08:00 | facility manager, general manager | the utilities, all 300 villas (electricity, water, gas), pumps, alarms, work orders |

The technicians and the security supervisor sign in to the app at `/app/` (`run.py` prints the users). The weekly
plant round has the standby generator's hour meter and fuel, and the irrigation well's hour meter and level (no
connection to them yet). The Assets tab prints QR stickers for any part of the compound.

**GC.6b tests:**
- every asset, person, rota and policy has an Arabic name; a pump trip reads «فصل مضخة رفع P-2»;
- yesterday's daily report equals `/api/history` for the same day figure by figure, and its villas' total equals the 300
  meters added up one by one;
- the shift and monthly reports are made; the daily report as PDF and Excel in both languages;
- Ahmed (maintenance on call) gets the pump trip in his alarms, opens a work order from it, reads the pump's card and
  types the generator readings; today's report shows the work order and the readings; his phone shows the same.

**GC.7 – energy model** (`energy_model.py`, Energy tab). The twin's utility reads its own meters on a reading day each
month (the day after the history starts) and sends bills for the compound's accounts — the 11 kV intake (EgyptERA
medium voltage), the bulk water inlet (a contract price), the clubhouse's two-way meter (commercial, net metering: the
100 kWp roof PV exports at quiet noons) — and for villa C-012's own electricity, water and gas (household tariffs).
Its meters read a little differently from ours (−0.8 % to +1.1 %); the first water bill is on an estimated reading
(+6 %). The villas' gas meters are now kept in the history too.

**GC.7 tests:** every bill on a real reading agrees within ±2 % (quantity, export, and the amount by the tariff), the
difference matching the utility meter's error; the estimated bill is outside and not counted; losses are 1–2 % of the
intake; villas plus common services make up the transformers; water not billed is positive; costs follow the tariffs;
a paper gas bill with a 10 % wrong amount is caught.

**GC.7b – energy performance** (`energy_model.performance()`, Energy › Performance and savings). A roof weather station
on the clubhouse BMS gives the outdoor temperature. `run.py --ecm-days N` (or `Pilot(ecm_days=N)`) puts two measures in
the twin N days ago: the street-lighting lanterns retrofitted to LED (38 % less power) and the pump station's pressure
set-point lowered (45 → 41 m of head). The baselines are fitted on the history before them.

**GC.7b tests:** with 66 days of history and the measures 21 days ago:
- every baseline is valid;
- the pump station's savings agree with the true savings within the 90 % uncertainty (about 7 %); the true savings are
  worked out by running the twin's model again without the measures;
- the street lighting's savings agree within 1 % (38 %);
- the villas, with no measure, save nothing within the uncertainty, although their simple EnPI falls;
- the engineer's workbook, recalculated by LibreOffice, gives the same coefficients and savings;
- the EnPIs are plausible: chillers at 0.765 kW/TR (COP 4.6), losses 1–2 %, the occupied villas counted from their
  assets.

**GC.7c – carbon** (`energy_model.carbon_sources()`, Energy › Carbon and ESG). The twin's operator types in what a real
one would, over the whole history:
- the generator's monthly test-run fuel;
- the patrol cars' weekly fuel;
- the truck's fortnightly fuel;
- refrigerant top-ups now and then: R-134a in the chillers, R-410A in the split units, R-22 in the old guard-house units.

The intensity is per occupied villa. Rooftop solar shows as avoided emissions, never subtracted. A new report, *Monthly
carbon and ESG report*, sends the inventory with the utilities figures.

**GC.7c tests:** for the last whole month:
- Scope 2 equals the services' electricity (intake less villas, from the energy model's own monthly figures) × the
  grid factor;
- Scope 1 equals the month's receipts × the IPCC factors worked out by hand;
- Scope 3 equals the residents' electricity and gas;
- R-22 stays outside the scopes;
- the GHG worksheet recalculated by LibreOffice gives the same totals;
- the audit trail leads to the receipts and the meter days;
- the ESG report carries the same totals, as PDF in both languages.

**GC.8 – maintenance** (`maintenance_plans()` in `pilot.py`, the Maintenance tab).

`Pilot(wear={pump: (days ago, mm/s per day)})` makes a booster pump's bearing wear: its vibration grows while it runs,
and its temperature with it.

**GC.8 tests:** with 45 days of history, P-1 wearing at 0.15 mm/s a day and P-2 at 0.11:
- P-1 crosses the 7.1 mm/s limit;
- P-2's trend projects the limit within the 14-day warning;
- P-3 is fine;
- the pumps' run hours equal the history API's hourly count;
- the fire panels' monthly test is overdue;
- the check opens the work orders once;
- the technician replaces P-1's bearing and closes the work order, and the plan starts afresh with no new work order.

**GC.9 – shift logbooks** (`logbook_areas()` in `pilot.py`, Production › Shift logbook). There are three logbooks:
- the gate guards: Day and Night, 12 hours;
- the utilities control room: three 8-hour shifts, covering the whole site;
- the maintenance workshop: Sunday to Thursday.

**GC.9 tests:**
- A forced gate raises an alarm, and both the guards' summary and the control room's count it.
- The maintenance check's work orders on the pumps count in the control room's summary but not in the guards'.
- A guard's open issue, written in Arabic, is carried to the next shift and closed.
- The previous shift's handover is signed once; the next shift's handover cannot be signed before it ends.

The packing line's OEE (step 4.2's main test) has its own pilot: `pilots/packing-line`.

## GC.12 control (step 5.1)

The twin's street-lighting gateway accepts writes to each feeder pillar's contactor coil, and the twin follows them
(`model.light_override`).

`test_gc12_control.py` runs the whole path:
1. The administrator enables control of pillar FP03 on the gateway's source, and the edge agent switches it to the
   Modbus control connector.
2. FP03 is switched from the platform with a reason. The write reads back and the twin's pillar follows.
3. FP04, which is not in the control document, is refused.
4. With control disabled, the source runs the read-only connector again.

See `docs/control/control-from-the-platform.md`.

## GC.26 update channel

`tests/test_gc26_updates.py`: the twin's platform is the compound's server and Opcare's support desk. Opcare publishes
the stable feed (1.0.0, 1.0.1) and the preview feed (with 1.1.0-rc.1), signed with the development release key, which
the twin trusts (`OPCARE_ALLOW_DEV_UPDATES=1`; a customer's server never does); a changed feed is refused. The
compound turns on remote support and its first heartbeat brings 1.0.1; **Admin → Updates** lists it, and the desk
sees the site behind. The admin installs it: the request waits in the updates folder for the host's updater
(`deploy/updater.py`, with Docker simulated), which checks the signature itself, backs up the database and secrets,
pulls the images by digest, restarts and finds 1.0.1 healthy; the platform records *Installed*. Security release
1.0.2 raises *Security update available*; its install does not come up and the updater rolls back to 1.0.1 and the
backup (*Rolled back*). An offline update file in `incoming/` is checked and offered. The owners' association's
administrator is refused.

## GC.25 real pilot site kit

`tests/test_gc25_site_kit.py`: the twin runs without the pilot's asset model, and the pump station's integrator has
named its 46 tags after the PLC's OPC UA nodes (`gc.ps-plc.ps1-pump2-trip`). The Buildings & compounds pack therefore
cannot bind the pumps, tanks and station, and **Acceptance → Commissioning** lists them. **Assets → Tag mapping**
imports the source's points: every pump point gets its pump and value, sure. Pumps 1 and 2 keep the integrator's
names (map), pump 3's points get the pack's names (rename: a new revision of the source). The clubhouse BMS export
(CSV, points not yet acquired) still finds its chillers and air handling units. All 349 pieces of equipment are then
complete, and a pump trip on the twin raises the pack's **Pump tripped** alarm through a mapped tag and through a
renamed one. Go-live is refused while checks fail and accepted with the customer's agreed exceptions; Gate 8 starts.
The site sends its health to Opcare's support desk (the same platform here); Opcare asks for a bundle and receives
it. A month replayed on the hospital beside the compound passes Gate 8 and is signed with the customer's name. The
owners' association's administrator is refused.

## GC.24 Buildings & compounds pack

`tests/test_gc24_buildings_pack.py`: the twin runs with all its sources, but the pilot makes no asset model, alarm
rules, screens or energy set-up (`Pilot(assets=False)`). The engineer applies the **Buildings & compounds** pack from
**Assets → Industry packs**: "Gated compound", site id `gc`, the 11 kV intake meter, default answers. The compound
appears with its 15 areas and 349 pieces of equipment, each bound to the twin's tags by name (`gc.zone-a.a001.…`,
`gc.ps1.p1.…`), with 11 alarm rules, 5 maintenance plans, 18 screens, the daily and monthly reports and the
"electricity per villa" indicator (300 villas of this site only). A second apply makes nothing. A booster pump trip
on the twin raises the pack's **Pump tripped** alarm on that pump. An office tower, a mall and a hospital are set up
beside it. The owners' association's administrator is refused.

## GC.23 user guide by role

`tests/test_gc23_role_guide.py`: the owners' association is a customer with an administrator and a viewer, and Nile
Integrators looks after it. Staff, the association's people and the partner's admin all find the **User guide by
role** among the manuals, ten chapters in English and in Arabic (viewer, operator, engineer, administrator, field
technician, customer users, partner users). Every chapter opens for the association's viewer with its screenshots in
the page (86 in all); the partner chapter opens in Arabic for the partner; the integrator manual stays closed to the
customer; search finds the QR sticker steps; both PDFs build with the screenshots. The labels the guide tells
technicians to press are the ones the phone app shows, in English and in Arabic.

## GC.22 product launch (Gate 7)

`tests/test_gc22_launch.py`: Gate 7 starts with its four criteria open. Opcare records the GitHub release (refused
unless it is the repository's release and its Sigstore signatures were checked) and books the IEC 62443 audit. Three
partners: Nile (certified) and Delta (premier) each have two people who pass the commissioning-engineer exam; Sinai
is registered and does not count. The compound's developer is the first paying customer: a development licence is
refused as proof and so is an altered file; a licence signed with a production key, with its invoice, is accepted and
installs on the compound. An engineer cannot sign the gate; the admin does. Revoking one of Nile's certificates drops
Nile below two certified engineers and reopens the gate.

## GC.21 manuals, training and partners (step 7.3)

`tests/test_gc21_partner.py`: Opcare makes the developer a customer and gives it to a partner, Nile Integrators. The
partner's admin sees the compound in the portal (about 3,450 tags, 12 of 12 sources running) and adds the developer's
water operator, on the pump station only. The running booster pump trips and gate 2 is forced: the operator sees only
the pump trip, opens the Arabic operator manual and its PDF, and cannot open the integrator manual. The partner's
people see none of the compound's values and none of Opcare's configuration. The partner's engineer passes the
commissioning engineer exam and the certificate checks out without signing in. The partner asks for the compound's
licence; Opcare issues a signed file; the partner downloads it and it installs: licensed.

## GC.20 deployment and licensing (step 7.2)

`tests/test_gc20_licensing.py`: the twin starts as the evaluation (licensed: about 3,450 tags in two 5,000-tag sites).
A development licence with site `gc` at 1,000 tags puts it in its grace, and a new source still saves. Thirty-one days
later on the licence's clock it is restricted: a new source is refused, and the assistant (not licensed) is off. The
twin's values keep arriving and a forced gate still raises its alarm. The right licence (5,000 tags) makes it licensed
again. The four ways to install are proven in CI (`docs/deploy/`).

## GC.19 multi-site and security (step 7.1)

`tests/test_gc19_multisite.py`: Opcare's admin makes the developer a customer (site `gc`, the compound's asset tree)
and a second customer with a site of its own. The developer's facility manager (admin of everything) adds three
contractors: security (operator on the gates and the perimeter), the clubhouse operator and the water engineer (pump
station and network). Gate 2 is forced, the running booster pump trips and the clubhouse fire alarm goes off at once:
each contractor sees only theirs, "acknowledge all" acknowledges only theirs, and another's alarm cannot be
acknowledged. The second customer's viewer calls every GET route: refused or empty, nothing of the compound.
`docs/security/multi-site-and-sso.md`.

## GC.18 Gate 6: measured benefit

`gate6_ab.py` runs the 6.1 history with its leaks and compares, leak by leak, the water lost when the monthly bill
finds it with the water lost when the leak model finds it (both fixed 2 days later); and, from the GC.17 run, the time
to find answers in the screens against asking the assistant, and to write a handover by hand against drafting it.
`tests/test_gc18_gate6.py` (a CI job of its own, about 10 minutes) checks the targets, then runs the live month on
the same history and signs the Gate 6 record. Results: `docs/analytics/gate6-measured-benefit.md`.

## GC.17 operations assistant (step 6.3)

`assistant_eval.py` starts the compound live (8 days of history), lets a shift's events happen (a pump trip and its
acknowledgement, gate 2 forced, a villa leak, a fire alarm reset, work orders, an open issue in the security
logbook), asks 50 questions and grades each against the truth worked out from the platform. With
`ASSISTANT_PROVIDER` and a key (or an on-premise server address) it grades that model; without, it checks that every
truth is in what the assistant's tools return and runs the answer path with a scripted model.
`tests/test_gc17_assistant.py` is a CI job of its own; the answers and the engineers' grading sheet
(`out/assistant/grading-sheet.csv` / `.html`) are its artifact.

## GC.16 predictive maintenance (step 6.2)

`wear.py` lets booster and sewage pumps, chillers, AHUs, transformers, lifts and barriers wear out over the year
(`Model.deg`, `Model.failed`); each failure is written as a breakdown work order. `predictive_backtest.py` rates every
piece of equipment day by day with `platform/daq_platform/predictive.py` and scores the flags against the failures;
`tests/test_gc16_predictive.py` (a CI job of its own, about 9 minutes) checks the result and runs the live service ten
days before a failure: that asset is high risk and a work order request waits for the planner. The report is
`out/predictive/backtest.md`.

```bash
python pilots/gated-community/predictive_backtest.py              # 365 days, plan 71 (the one the settings were tuned on)
python pilots/gated-community/predictive_backtest.py --seed 72    # a held-out year
```

Results and what it misses: `docs/analytics/predictive-maintenance.md`.

## GC.15 anomaly detection and forecasting (step 6.1)

`analytics_backtest.py` generates the history (`backfill.py` with the fault plan of `faults.py` switched in), runs
every model of `platform/daq_platform/analytics` over it and scores them; `tests/test_gc15_analytics.py` (a CI job
of its own, about 6 minutes) checks the result and then runs the live service on the same history at an hour inside
a leak it found: the insight opens and its alarm is raised. The report is `out/analytics/backtest.md`.

```bash
python pilots/gated-community/analytics_backtest.py                       # 182 days, the plan the thresholds were tuned on
python pilots/gated-community/analytics_backtest.py --days 365 --seed 63  # a held-out year
```

Results and what the pattern detector still misses: `docs/analytics/anomaly-detection-and-forecasting.md`.

## GC.14 site acceptance test (Gate 5 dress rehearsal)

`sat_rehearsal.py` (and `tests/test_gc14_sat.py`, which runs as a CI job of its own and keeps the PDFs as an
artifact) runs the whole site acceptance test of `docs/sat/site-acceptance-test.md` on the twin, as it will run on
the real compound, in about 6 minutes:

- 47 tests are made from the configuration. The 173 sampled points are read on the twin's devices with the plant
  steady, and all agree with the platform.
- Ten alarms are brought about by incidents and cleared (fire, intrusion, pump trip, tank low and very low, forced
  gate, leak, villa without power, bin fire, chiller). The other ten have no incident in the twin and are n/a, to be
  tested on site.
- The on-call people get 26 messages by WhatsApp, SMS and e-mail, the slowest in about 30 s. Every report is
  produced.
- **C.01:** the edge's link is lost for 45 s. The outage is seen within 3 s and every source is back within 2 s of
  the link returning.
- **C.02:** the platform computer loses power. Every source is back within 5 s of the window closing, and no
  configuration is lost.
- The penetration test passes. FP03 is switched with a reason and the duty engineer's approval.
- The SAT is issued and signed by "Khaled (Opcare Smart Services)" and "Eng. Samir Adel" with digital IDs made
  for the rehearsal. The signed file is uploaded and verified, and **Gate 5 is passed**.

A C punch item records the one real limit the rehearsal shows: data from a link outage is not kept on the edge's
disk. The rehearsal's in-process link keeps nothing, so on the real site C.01 measures what the MQTT link keeps.

## GC.13 security (step 5.3)

`test_gc13_security.py` runs the whole compound, configured like a real site (no demo sign-in hint), and attacks it
with the automated penetration test (`security/pentest`). The test covers every API route without a token and with
the next lower role, stolen and reused sessions, password guessing and spraying, injection into every route, path
traversal, oversized bodies, the security headers, and a command on a real street-lighting source by an admin
without a control grant. Every check must pass. The first runs found real defects in the platform, which are now
fixed: four `/api/notify/{coll}` routes answered 404 before checking the caller, and four write routes crashed (500)
on a body that was not a JSON object.

## Gate 4 rehearsal (GC.10)

`test_gate4_rehearsal.py` takes 65 days of history and replays the last 30 days' maintenance on the platform
(`pilots/common/maintenance_replay.py`):
- the booster pumps' services, the fire panel's monthly test and the lifts' inspection open their work orders by
  themselves, and the technician closes them;
- five failures reported by the site team get corrective work orders.

The facility manager accepts the monthly maintenance report in Arabic, and Gate 4 passes. The breakdown side is
rehearsed on the packing line (`pilots/packing-line`, PL.2). See `docs/pilot/gate4-maintenance-month.md`.

## Gate 3 rehearsal

The monthly carbon and ESG report names the developer's general manager as the person who accepts it.
`test_gate3_rehearsal.py` checks the whole exchange:
1. He gets the link and reads the report with no account.
2. He asks for corrections: a missing generator refill.
3. The operator types the receipt in.
4. The report is sent again, with Scope 1 higher by the hand-worked amount.
5. He accepts it, and Gate 3 is passed. The procedure for the real site is in `docs/pilot/gate3-acceptance.md`.

## Gate 2 rehearsal

`deploy/pilot-twin/` runs the twin and the platform on a cloud server for 30 days on one database (`docs/pilot/gate2-pilot-kit.md`).
`run.py --db FILE` keeps the twin's meters next to the database (`FILE.twin.json`) and makes the history only on the first
start, so restarts do not set counters back. `test_gate2_rehearsal.py` restarts the pilot and checks both.

## Found by the pilot so far

- **Pen test found two defects (fixed in step 5.3):** four `/api/notify/{coll}` routes answered 404 before checking
  the caller, which told unauthenticated callers which routes exist. Four write routes (`/api/opcua-certificate`,
  `/api/notify/settings`, `/api/logbook-entries/{id}/close`, `/api/push/unsubscribe`) crashed with 500 on a body that
  was not a JSON object. Both are now regression checks (PT-01, PT-06b).
- **False leak alarms in 276 of 300 villas (fixed in the screens PR):** the twin's households drew water as a steady
  trickle, so every occupied villa's meter saw flow for more than two hours and flagged a leak. Found by the simulated
  staff session (the alarm badge read 276). Household water now comes in bursts; only real leaks flag.
- **Calculated figures missing in past reports (fixed in the reports PR):** the twin's history had the connector values
  but not the calculations, so yesterday's report had no solar energy. The pilot now works the calculations out over
  the history too, where their inputs have history.
- **Acknowledge all ignored some filters (fixed in the alarms PR):** "acknowledge all" with a rule, tag or state filter
  acknowledged every unacknowledged alarm, including ones the operator had not seen. Found by the zone power-cut
  scenario (59 acknowledged instead of 50).

- **Live values page (fixed in this PR):** with 3,469 tags and about 200 values a second, the page froze. Every
  value repainted its row, forced a layout, and re-filtered and re-counted every row. Values are now painted in
  batches of 250 ms, highlights no longer force a layout, and rows off screen are not drawn. The page now runs at
  ~38 frames a second.
- **For the Phase 2 soak:** while the machine's CPU was saturated (the frozen browser), the 8 OCPP chargers
  disconnected and did not come back in that run. Under normal load they reconnect within 10 s (tested). Repeat this
  under load during the pilot soak.
