# DLMS/COSEM connector (`dlms`, 1.0.0)

Spec: `docs/connector-spec/CONNECTOR_SPEC.md` section 15.28 (draft.13). Reads electricity, water, gas and heat meters
that speak DLMS/COSEM (IEC 62056, DLMS UA Blue and Green Books), logical-name referencing:

- **TCP with the wrapper** (IEC 62056-47, port 4059): smart meters with a modem or Ethernet, data concentrators.
- **HDLC** (IEC 62056-46) on a serial line (RS-485, optical probe in mode E) or through a transparent TCP gateway;
  client and server addresses of 1, 2 or 4 bytes, negotiated window and frame size, segmentation.
- **Security**: none (public client), low (LLS password) and high (HLS-GMAC, security suite 0: AES-GCM-128 with
  authenticated and encrypted APDUs). The invocation counter is read through the public client
  (`invocation_counter_obis`) or carried on from the connector's own saved counter in `/data`.
- **Load profiles** (class 7) are read by range from the last row the connector has, so rows missed while a meter or
  the edge node was down are back-filled (up to `profile_backfill_h`) and published as records with the meter's time.

**Opcare's own DLMS code**; only `cryptography` (Apache-2.0/BSD) for AES and `pyserial` (BSD) for serial lines. No
Gurux or dlms-cosem in the product or its image.

| File | Content |
|---|---|
| `axdr.py` | A-XDR types, COSEM date-time (deviation per the Blue Book, or inverted), OBIS codes, units, class names |
| `hdlc.py` | HDLC frames (CRC-16/X-25), addresses, SNRM/UA parameter negotiation, I/RR, segmentation; the TCP wrapper |
| `cosem.py` | AARQ/AARE, GET (normal, with list, block transfer, selective access by range and entry), HLS-GMAC, RLRQ |
| `connector.py` | One association per device and scan, registers with their scalers, profiles, clock drift, browse, test_connection |

- **Read-only (spec 12 and 15.28):** GET only, never SET. The single ACTION is the HLS reply
  (`reply_to_HLS_authentication`, 0.0.40.0.0.255 method 1, rule 12.7), which proves the client's key.
- **Shared lines:** devices on one serial port or gateway take turns (one association at a time).

Tests: `python -m pytest connectors/dlms/tests -q` — codecs, the three transports with each security level against
`tools/simulators/dlms_meter.py`, back-fill and invocation counters across restarts, errors, browse. Independent
clients, test-only: the Gurux client (GPL-2/commercial) and dlms-cosem (MIT) read the simulator, in the CI job
*metering-interop*.
