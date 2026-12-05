# Wireless M-Bus connector (`wmbus`, 1.0.0)

Spec: `docs/connector-spec/CONNECTOR_SPEC.md` section 15.31 (draft.13). Receives water, heat, gas and electricity
meters and heat cost allocators transmitting wireless M-Bus (EN 13757-4, OMS 4; modes T1, C1, S1):

- **Receivers:** IMST iM871A / iU891A, Amber AMB8465 / Metering stick (local USB or shared over TCP), or any gateway
  that forwards telegrams as hex lines (`raw`, e.g. rtl-wmbus).
- **Decoding:** format A CRCs, extended link layer (CI 0x8C/0x8D), authentication and fragmentation layer (CI 0x90),
  security mode 5 (AES-128-CBC) and mode 7 (OMS 4: keys derived with CMAC from the message counter, AFL MAC checked).
- Repeated copies are published once; a configured meter not heard for `silence_s` becomes unreachable; telegrams that
  cannot be decrypted mark the meter `AUTH_FAILED`. Meters heard but not configured are listed in browse with their
  manufacturer, medium and RSSI, and can be added from there.

**Opcare's own code** (`opcare_connector_sdk/mbus.py` with the wired connector); `cryptography` (Apache-2.0/BSD) for
AES and CMAC and `pyserial` (BSD) for the stick.

| File | Content |
|---|---|
| `receivers.py` | IMST HCI and Amber framing, link-mode setup, raw hex lines, RSSI |
| `connector.py` | Telegram handling, keys, deduplication, silence watchdog, browse, test_connection (listens 8 s) |

- **Read-only (spec 12 and 15.31):** the only thing configured is the connector's own receiver (its link mode, rule
  12.7); nothing is transmitted to meters.

Tests: `python -m pytest connectors/wmbus/tests -q` — frames, AES modes 5 and 7, all three receivers against
`tools/simulators/wmbus_meters.py`, wrong and missing keys, silence. Independent decoder, test-only: wmbusmeters (GPL-3,
never shipped) decrypts the simulator's telegrams in the CI job *metering-interop*.
