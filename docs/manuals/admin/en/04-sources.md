# Sources

A **source** is one connection to a device or a system: a PLC over Modbus TCP, an OPC UA server, a BACnet network, a
meter gateway, a building management system, an MQTT broker. Each source runs on an edge agent and publishes tags.

## Adding a source

1. **Sources → Add source.**
2. Choose the **protocol**. The form shows only the fields that protocol needs, with sensible defaults.
3. Choose the **edge agent** that reaches the device (the server's own, or a gateway's).
4. Fill in the address, port, and the protocol's settings (unit id, security policy, community, …). Secrets
   (passwords, keys, certificates) are kept apart, encrypted, and never shown again.
5. **Test connection.** The agent tries the device and says what it found or what went wrong.
6. **Browse** where the protocol allows it (OPC UA, BACnet, SNMP, KNX, many meters): pick the points from the list
   instead of typing addresses. **Add these tags.**
7. Otherwise **Add tag** by hand: name, address, data type, unit, scaling and deadband.
8. **Create source.** Values start arriving within seconds.

## Tag names

Use a structure that follows the site, for example `gc.ps1.pump-1.running`: site, area, equipment, value. Alarm
rules, templates, screens and reports find tags by these names, and customers' access is by site.

## Changing and stopping

Every change creates a new **revision**; the edge agent picks it up without restarting the others. **Disable** stops
a source without losing its configuration or history. **Delete** removes the configuration; the history stays until
the retention removes it.

## Health

Each source shows its state (**Running**, **Connecting**, **Degraded**, **Error**, **Offline**, **Waiting config**), the last error, and counters
(reads, errors, values per second). The source's **events** list says when it lost and found its device. A source
whose device does not answer publishes its tags with quality **bad** and the reason: values are never silently
frozen.

## Calculations

**Calculations** make new tags from others: sums, differences, averages, running hours, counts, states, formulas.
For example, the water lost in the network as the bulk meter minus the sum of the villa meters. Calculated tags are
free in the licence.

> Note: the protocols, and every field of each, are listed in the integrator manual, *Protocol catalogue*.
