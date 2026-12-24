# Site survey checklist

Walk the site with the site's engineer (facility manager, utilities engineer or the BMS contractor). Two people, one
day for a compound of 300 villas. Take photos of every panel and nameplate. At the end, both sign the last page;
the engineer then ticks **Site survey done** in Acceptance → Commissioning.

**Site:** ____________________ **Date:** ____________ **Opcare engineer:** ____________ **Site engineer:** ____________

## 1. The site

| | Answer |
|---|---|
| Building type (gated compound / tower / mall / hospital) | |
| Villas or apartments, floors, beds, floor area (m²) | |
| Areas (neighbourhoods, plant rooms, car parks, gates) | |
| Who runs it day to day (facility manager, O&M contractor) | |
| Control room: where, staffed when (hours, shifts) | |
| The customer's sponsor and the daily contact | |

## 2. Systems and their data (one row each)

| System | Make / model | Protocol (BACnet, Modbus, OPC UA, IEC 104, MQTT, REST …) | Where (panel, room) | Who holds the password | Can export its tag list? |
|---|---|---|---|---|---|
| BMS (HVAC, chillers, AHUs) | | | | | ☐ |
| Water pumps, tanks, booster stations | | | | | ☐ |
| Sewage lift stations | | | | | ☐ |
| MV / LV electricity: RTU, protection relays, meters | | | | | ☐ |
| Generators, UPS, transfer switches | | | | | ☐ |
| Lifts and escalators | | | | | ☐ |
| Fire alarm and fire pumps | | | | | ☐ |
| Street lighting | | | | | ☐ |
| Gates, access control, perimeter | | | | | ☐ |
| Villa / apartment meters (electricity, water, gas) | | | | | ☐ |
| Solar PV, EV chargers | | | | | ☐ |
| Medical gas, isolation rooms (hospitals) | | | | | ☐ |

**Ask for every tag list** (an export from the BMS or SCADA, the PLC's symbol table, the meter register maps). They
go into Assets → Tag mapping. A list in Excel is fine.

## 3. Network

| | Answer |
|---|---|
| Is there a separate OT / BMS network? Its address range | |
| Where the gateway will sit (rack, power, network port) and its fixed address | |
| Internet for the gateway: outbound HTTPS (443) and MQTT over TLS (8883) to Opcare's server | ☐ allowed ☐ to be requested |
| Who approves firewall rules (the customer's IT), and their e-mail | |
| Mobile signal in the plant rooms (for the technicians' app) | |

Opcare needs **no inbound connection** into the site: the gateway and remote support only connect outwards.

## 4. Power and the cabinet

- Gateway power: 230 V AC socket or 24 V DC from the panel; on a UPS? ☐
- Space for a DIN-rail or small fanless PC; temperature in the room (°C): ______
- Earthing and surge protection in the panel: ☐

## 5. People and phones

- Operators, engineers, technicians: names, roles, phone numbers (for on-call rotas and the app).
- Who acknowledges alarms at night?
- Which phones (Android / iPhone) the technicians use.

## 6. Risks and open points

| # | Risk or open point | Owner | By |
|---|---|---|---|
| 1 | | | |
| 2 | | | |

**Signed:** Opcare ____________________ Site ____________________
