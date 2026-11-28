# BACnet/IP client connector (`bacnet`, 1.0.0)

Spec: `docs/connector-spec/CONNECTOR_SPEC.md` section 15.10 (draft.5). Reads building automation and facility
systems over BACnet/IP (ASHRAE 135 / ISO 16484-5): HVAC and plant controllers, air-handling units, VAV boxes,
chillers, boilers, lighting and access panels, meters, and supervisory controllers (Siemens Desigo PXC, Johnson
Controls Metasys, Honeywell, Schneider EcoStruxure Building, Trane, Carrier, Distech, Delta Controls, Tridium
Niagara ...). Devices on MS/TP or other BACnet networks are reached through a BACnet router (network number + MAC).

**Opcare's own BACnet stack**, standard library only; no BACnet library is used in the product or its image.

| File | Content |
|---|---|
| `tags.py` | Application / context / opening / closing tags and the primitive values (clause 20.2) |
| `apdu.py` | BVLC (Annex J), NPDU with DNET/DADR, APDU headers with segmentation, ReadProperty, ReadPropertyMultiple, SubscribeCOV, COV notifications; enumerations (object types, properties, errors, units) |
| `client.py` | One UDP socket for all devices: invoke ids, retries, reassembly of segmented answers, COV notifications (confirmed ones acknowledged) |
| `connector.py` | The connector: ReadPropertyMultiple polling with status-flags (ReadProperty for devices without RPM), COV subscriptions with renewal and polling fallback, wildcard instance discovery, object-list browse, read_now, test_connection |

- **Read-only (spec 12 and 15.10):** the only requests are ReadProperty, ReadPropertyMultiple and SubscribeCOV
  (subscribe, renew, cancel), plus SimpleACK for a received confirmed COV notification and SegmentACK. There is no
  code for writes, commands, time synchronisation, reinitialise, device communication control or BBMD registration.
  Tests check the devices receive nothing else.
- **Quality:** status-flags fault → 12, out-of-service → 64, overridden → 216, in-alarm → flag; BACnet errors →
  4 with `UNKNOWN_OBJECT`, `UNKNOWN_PROPERTY`, `INVALID_INDEX`, `ACCESS_DENIED`, or 0 with `ERROR:<code>`.
- **Text values:** multi-state present-values read as `string` show the object's `state-text`; binary ones show
  `active-text` / `inactive-text`.
- **Browse** lists the configured devices, then each device's objects (read element by element from its
  `object-list`, so no segmentation is needed) with name, units, description and current value, ready to add.

Tests: `python -m pytest connectors/bacnet/tests -q` — unit tests and end-to-end runs against
`tools/simulators/bacnet_device.py` (our stack as a BACnet/IP device and router with an MS/TP device behind it):
COV, polling, routed devices, devices without ReadPropertyMultiple, segmented answers, status flags, link loss. The
CI job *bacnet-interop* also runs them against a bacpypes3 device (MIT, test-only).
