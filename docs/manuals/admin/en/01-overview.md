# Overview

This manual is for the people who install, set up and run an Opcare installation: the customer's administrators,
Opcare's engineers and partners' engineers. Operators have their own manual.

## The parts

| Part | Where it runs | What it does |
|---|---|---|
| **Connectors** | on an edge agent | one per protocol (Modbus, OPC UA, BACnet, IEC 104, MQTT and many more); they **read** devices and publish the values. They never write to devices |
| **Control connectors** | on an edge agent, only where the site uses control | separate images for Modbus, OPC UA, IEC 104 and DNP3 that send commands granted in the platform |
| **Edge agent** | the server itself, or a small edge gateway at each site | runs the connectors, buffers values when the link is down (store-and-forward), and sends them on |
| **Broker** | with the platform | MQTT, deny-by-default access list, TLS for gateways |
| **Platform** | a Linux server, Windows Server or Kubernetes | history, alarms, screens, reports, analytics, people and the web pages |
| **Database** | with the platform | SQLite for small installations; PostgreSQL + TimescaleDB from about 20,000 tags |

The data flows one way: device → connector → broker → platform. Commands, where they exist, take their own path
through the control connectors, with grants, reasons and interlocks.

## The administrator's jobs

1. Install (chapter 2) and finish the first day (chapter 3).
2. Add sources (chapter 4) and give them a structure: assets and templates (chapter 5).
3. Set up alarms and who is told (chapter 6), screens and reports (chapter 7).
4. Add people and customers, with their roles (chapter 8).
5. Keep the licence valid (chapter 9), take backups and upgrade (chapter 10).
6. Keep the installation secure (chapter 11) and healthy (chapter 12).

Everything an administrator changes is written to the **audit log** (Admin → Audit log): who, when, what, and
from which address.
