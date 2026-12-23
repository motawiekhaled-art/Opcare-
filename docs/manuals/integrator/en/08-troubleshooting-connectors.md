# Troubleshooting connectors

## Method

1. **Test connection** from the source. It runs from the edge agent, so it tests the right route.
2. Read the source's **events** and its **status** (state, last error, counters).
3. Read the connector's log: `docker compose logs --tail 200 edge` on the server, or on the gateway.
4. Compare with the device's own diagnostics or the vendor's tool, from the same network.

## By protocol

| Protocol | Frequent causes |
|---|---|
| Modbus | wrong unit id; addresses off by one (register 40001 is offset 0); word order of 32-bit values; too many registers in one read; a gateway that allows one client only |
| OPC UA | the server's certificate not trusted, or ours not trusted by the server; security policy mismatch; namespace index changed after a server update (use browse names) |
| BACnet | broadcast does not cross routers (use a BBMD or the device's address); device instance clash; COV subscriptions limited on the device |
| IEC 104 | common address or IOA wrong; the RTU accepts only listed client addresses; one active connection per RTU |
| DNP3 | outstation / master addresses swapped; unsolicited not enabled; event buffer overflow at the outstation |
| SNMP | community or v3 user wrong; the device allows only listed managers |
| M-Bus / wireless M-Bus | primary vs secondary addressing; missing AES keys for encrypted meters |
| MQTT | topic filter does not match; payload format mapping; the client id used twice |

## Quality tells you where

| Quality | Look at |
|---|---|
| BAD_COMM_FAILURE (24) | network, firewall, device off or busy |
| BAD_CONFIG_ERROR (4) | the address or type in the tag |
| BAD_DEVICE_FAILURE (12) | the device itself |
| UNCERTAIN_LAST_USABLE (68) | the device's data is old |

When a connector misbehaves in a way its profile does not allow, collect its log, the source's configuration
(without secrets) and a capture of the traffic, and send them to Opcare.
