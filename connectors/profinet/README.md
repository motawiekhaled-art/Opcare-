# PROFINET connector (`profinet`, 1.0.0)

Spec: `docs/connector-spec/CONNECTOR_SPEC.md` section 15.21 (draft.10). Watches PROFINET IO devices — Siemens
ET 200 remote I/O, SINAMICS drives, valve terminals, gateways and switches — next to their IO controller: presence,
identification and diagnosis. It never joins the cyclic I/O exchange; process values are read from the PLC.

**Opcare's own DCP and DCE/RPC code**, standard library only; no PROFINET library is used in the product or its image.

| File | Content |
|---|---|
| `dcp.py` | DCP Identify (all or by NameOfStation) and Get over raw Ethernet (AF_PACKET), the reply blocks, an in-memory segment for tests and demos |
| `rpc.py` | DCE/RPC connectionless Read Implicit (opnum 5) on UDP 34964, PNIO object UUIDs, I&M0 and DiagnosisData records, PNIO status texts |
| `connector.py` | Identify loop (online / offline), record reads (I&M0 every 10 minutes, diagnosis every scan), diagnosis events, browse of configured and discovered devices, read_now, test_connection |

- **Read-only (spec 12 and 15.21):** the only frames built are DCP Identify and Get and RPC Read Implicit. There is
  no code for DCP Set (name, IP, blink, factory reset), Hello, or RPC Connect / Write / Control / Release. Tests check
  the devices receive nothing else.
- **No application relationship:** Read Implicit needs no AR, so the controller's connection is not touched.
- **Network:** raw Ethernet needs Linux, `CAP_NET_RAW` and the host network (or a macvlan interface on the PROFINET
  segment). The image gives the capability to its Python interpreter; run it with `--cap-drop ALL --cap-add NET_RAW`.
- **Diagnosis record:** 0xF80C (whole device); a device that refuses it is read with 0xF00C (API 0).
- **Not in 1.0:** process data, alarms (they need an AR), I&M1–4, LLDP topology, devices behind a router (DCP stays on
  one Ethernet segment, so the edge node needs a port on each PROFINET segment it watches).

Tests: `python -m pytest connectors/profinet/tests -q` — unit tests and the connector against
`tools/simulators/profinet_device.py` on an in-memory segment, and over raw sockets on the loopback interface when
CAP_NET_RAW is available (Linux, root). With pnio-dcp (MIT, test-only) installed, it identifies the simulated
devices as an independent DCP client; with tshark (GPL, test-only), Wireshark's dissectors decode the connector's
frames and the replies. The CI job *plc-interop* runs all of them.
