# Architecture

This manual is for system integrators and Opcare partners who design, commission and support Opcare installations.
It assumes the administrator manual.

## The data path

```
field device ──protocol──▶ connector ──MQTT──▶ broker ──▶ platform ──▶ history, alarms, screens, reports, API
                           (edge agent)                    (one per installation, or per cloud)
```

- A **connector** is a container that speaks one protocol. It is configured by the platform, reads the device, and
  publishes values with their **quality** and **time**. Every connector follows the connector specification
  (`docs/connector-spec/CONNECTOR_SPEC.md`), so the platform starts, configures, monitors and replaces any connector
  the same way.
- The **edge agent** runs the connectors of its site. On an edge gateway it keeps values in its store when the link
  to the broker is down and sends them, in order, when it is back (store-and-forward).
- The **broker** (MQTT, QoS 1) carries every message. Each source has its own account and may publish only its own
  topics.
- The **platform** keeps the history (SQLite, or PostgreSQL + TimescaleDB), evaluates alarms, runs analytics and
  serves the web pages and the API.

## Read-only by construction

Connector images built from `connectors/<type>/Dockerfile` **cannot write** to devices: the write services are not in
the image at all, and a guard at the lowest layer checks every outgoing request against the protocol's allow-list.
A file manifest checked on every build proves these images unchanged.

Writing exists only in separate **control images** for Modbus, OPC UA, IEC 104 and DNP3 (chapter 7). A site that does
not need control never runs them.

## Topics

| Topic | Direction |
|---|---|
| `opcare/v1/{site}/config/{source}` | platform → connector (retained) |
| `opcare/v1/{site}/data/{source}` | connector → platform: value batches |
| `opcare/v1/{site}/event/{source}` | connector → platform: events |
| `opcare/v1/{site}/status/{source}` | connector → platform: heartbeat (retained) |
| `opcare/v1/{site}/admin/{source}/req`, `…/res` | test connection, browse, read now |
| `opcare/v1/{site}/control/{source}` | platform → control connector (retained; control images only) |

## Deployment shapes

| Shape | Typical |
|---|---|
| All in one | one server at the site: platform, broker, database, edge agent |
| Server + gateways | a server, and an edge gateway in each remote building or station |
| Cloud + gateways | a cloud installation (Kubernetes) for many sites or customers; a gateway per site over TLS |

Sizes and runbooks: administrator manual, *Installation*.
