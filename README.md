# opcare-daq

[![Open in GitHub Codespaces](https://github.com/codespaces/badge.svg)](https://codespaces.new/motawiekhaled-art/Opcare-?quickstart=1)

Opcare Smart Services — Data Acquisition Platform, main repository (closed source).
Layout follows Architecture document OSS-DAQ-ARC-001 section 13.1. Only the parts built so far are present.

```
docs/connector-spec/        Connector specification OSS-DAQ-CON-001: rulebook, schemas, AsyncAPI, examples
connectors/sdk-python/      Python connector SDK (runtime, value pipeline, guard, test harness, CoAP and DTLS 1.2 PSK)
connectors/modbus/          Modbus TCP / RTU connector 1.0.0 (reference connector)
connectors/mqtt/            MQTT subscriber 1.0.0 (3.1.1 / 5.0, TLS): JSON, plain values and Sparkplug B from IoT and edge gateways
connectors/opcua/           OPC UA client 1.0.0 with Opcare's own stack: all four security policies, subscriptions, browse, history back-fill (HistoryRead)
connectors/dnp3/            DNP3 master 1.0.0 with Opcare's own stack (TCP / TLS): integrity, class polls, unsolicited, event time
connectors/iec61850/        IEC 61850 MMS client 1.0.0 with Opcare's own stack: buffered / unbuffered reports, GI, quality and time
connectors/iec104/          IEC 60870-5-104 master 1.0.0 with Opcare's own stack: interrogation, spontaneous data with time tags, counters, redundant link
connectors/bacnet/          BACnet/IP client 1.0.0 with Opcare's own stack: ReadPropertyMultiple, COV, MS/TP through routers, object-list browse
connectors/camera/          IP camera connector 1.0.0 with Opcare's own ONVIF / RTSP code: stream health, ONVIF events, WS-Discovery
connectors/sql/             SQL connector 1.0.0: SQL Server, PostgreSQL / TimescaleDB, MySQL / MariaDB, Oracle; read-only queries (free pure-Python drivers)
connectors/rest/            REST / HTTP API connector 1.0.0: GET only, JSON pointers, CSV; Basic, Bearer, API key, OAuth 2.0 (standard library)
connectors/file/            File connector 1.0.0: CSV / JSON / JSON Lines from folders, FTP, FTPS, SFTP, S3 object storage (own SigV4 signing); newest file or new rows; read-only
connectors/hl7/             HL7 v2 over MLLP receiver 1.0.0 (Opcare parser): monitor gateways, ORU^R01 observations, ORU^R40 alarms; patient IDs pseudonymised
connectors/astm/            ASTM E1381 / E1394 (LIS2-A2) receiver 1.0.0 (Opcare stack): laboratory analyzers over TCP or RS-232; results only
connectors/sdc/             IEEE 11073 SDC consumer 1.0.0 (Opcare SOAP / BICEPS code): WS-Discovery, GetMdib, GetMdState; Get services only
connectors/fhir/            FHIR R4 client 1.0.0: Observation searches, SMART Backend Services / OAuth 2.0 / Bearer; GET only
connectors/knx/             KNX IP client 1.0.0 with Opcare's own KNXnet/IP stack: tunnelling and routing, datapoint types, ETS group-address import; group reads only
connectors/lon/             LonWorks client 1.0.0 with Opcare's own LonTalk / IP-852 stack: network variable fetch, SNVTs, Neuron ID addressing; read-only
connectors/enip/            EtherNet/IP client 1.0.0 with Opcare's own CIP / PCCC stack: Logix tags (batched, fragmented, structures, programs), SLC / MicroLogix data files, CIP attributes, chassis routing, List Identity; unconnected reads only
connectors/profinet/        PROFINET monitor 1.0.0 with Opcare's own DCP and DCE/RPC code: device discovery and presence, I&M0 identification, channel diagnosis and events; no I/O, no writes
connectors/s7/              Siemens S7 client 1.0.0 with Opcare's own S7comm / ISO-on-TCP stack: data blocks, M / I / Q, timers, counters, CPU state, DB browse; Read Var only
connectors/melsec/          Mitsubishi MELSEC client 1.0.0 with Opcare's own MC protocol (3E binary, TCP / UDP): word and bit devices; Batch Read only
connectors/fins/            Omron FINS client 1.0.0 with Opcare's own FINS/UDP and FINS/TCP stack: DM / CIO / W / H / A / EM areas, run mode; Memory Area Read only
connectors/coap/            CoAP client 1.0.0 with Opcare's own CoAP and DTLS 1.2 PSK code (in the SDK): Observe, block-wise, JSON / CBOR / SenML, resource discovery; GET only
connectors/lwm2m/           LwM2M 1.0 / 1.1 server 1.0.0: registration over CoAP / DTLS PSK, Read and Observe, OMA / IPSO object names, queue mode; no writes or executes
connectors/amqp/            AMQP consumer 1.0.0 with Opcare's own 0-9-1 and 1.0 code: RabbitMQ exchanges and queues, Event Hubs / Service Bus / Artemis links; never publishes
connectors/dlms/            DLMS/COSEM client 1.0.0 with Opcare's own HDLC, wrapper, A-XDR and HLS-GMAC code: registers, clock, load profiles with back-fill; GET only
connectors/iec62056/        IEC 62056-21 readout 1.0.0 (modes A and C) over an optical probe, serial line or TCP gateway; never enters programming mode
connectors/mbus/            Wired M-Bus master 1.0.0 (EN 13757-2/-3): primary and secondary addressing, multi-telegram reads, bus search; REQ_UD2 only
connectors/wmbus/           Wireless M-Bus receiver 1.0.0 (EN 13757-4, OMS 4): IMST, Amber or raw gateways, AES modes 5 and 7 with the AFL MAC; receive only
connectors/hart/            HART connector 1.0.0 with Opcare's own HART code: HART-IP (UDP / TCP), instruments behind gateways and multiplexers (74 / 84 / 77), FSK modems; read commands only
connectors/wits0/           WITS level 0 receiver 1.0.0: rig EDR / mud-logging feeds over serial, TCP client or listener; receive only
connectors/witsml/          WITSML 1.4.1.1 / 1.3.1.1 store client 1.0.0 (Opcare SOAP code): time logs read incrementally with back-fill; GetFromStore only
connectors/etp/             ETP 1.2 client 1.0.0 with Opcare's own WebSocket, Avro and ETP code: channel streaming with back-fill; read-only
connectors/opcda/           OPC Classic DA / HDA client 1.0.0 (Opcare COM code on comtypes), run by the Windows edge bridge (bridges/opc-classic); no writes
connectors/can/             CAN connector 1.0.0 with Opcare's own stacks: SAE J1939 (SPNs, DM1, BAM, requests), DBC signals, CANopen (heartbeat, EMCY, TPDOs, SDO upload) over SocketCAN, SLCAN, CAN-to-Ethernet or YDWG RAW
connectors/nmea2000/        NMEA 2000 connector 1.0.0: fast packets, PGN fields by instance, devices on the network; YDWG RAW, Actisense, CAN-to-Ethernet, SLCAN or SocketCAN; listen only
connectors/ais/             AIS connector 1.0.0 (AIVDM / AIVDO: classes A and B, base stations, aids to navigation) over TCP, UDP or serial; receive only
connectors/teltonika/       Teltonika connector 1.0.0: TCP server for Codec 8 / 8 Extended trackers, IMEI accept list, records with their own timestamps; no commands
connectors/ocpp/             OCPP connector 1.0.0: a read-only, transparent OCPP 1.6J / 2.0.1 proxy in front of the chargers' central system (status, sessions, meter values, events); never sends a message of its own
connectors/sunspec/          SunSpec connector 1.0.0: solar inverters, batteries and meters over Modbus TCP / RTU, models discovered on the device (function code 3 only)
connectors/flow/             Flow collector 1.0.0 with Opcare's own decoders: NetFlow v5 / v9, IPFIX and sFlow v5; traffic rates, top talkers, sFlow interface counters; receive only
connectors/websocket/        WebSocket API connector 1.0.0: JSON feeds over ws:// / wss://, fixed subscribe messages, JSON pointers with match filters; receives only
connectors/grpc/             gRPC connector 1.0.0 with Opcare's own HTTP/2, HPACK, protobuf and reflection code: gNMI streaming telemetry, and any gRPC service with server reflection (read methods only)
connectors/mtconnect/        MTConnect connector 1.0.0: agent REST (probe, current, multipart sample streams; restarts and buffer gaps detected) or an SHDR adapter; GET and * PING only
connectors/iolink/           IO-Link connector 1.0.0: IO-Link masters (JSON REST API, ifm IoT Core), process data decoded with the device's IODD, parameters and port status; read services only
connectors/datex2/           DATEX II connector 1.0.0: road traffic data (v2, v3) from traffic centres — measured and elaborated data, situations as events, VMS; GET only
connectors/transit/          public transport connector 1.0.0: GTFS Realtime and SIRI — vehicles, trips, routes, stop countdowns, alerts as events; GET and SIRI ServiceRequest only
connectors/surveillance/     air traffic surveillance connector 1.0.0: ADS-B / Mode S receivers (Beast, AVR, SBS) and ASTERIX CAT021/048/062; receive-only
connectors/redfish/          Redfish connector 1.0.0: server BMCs (iDRAC, iLO, XClarity, OpenBMC) — sensors, health, power, event logs; GET and sessions only
connectors/ipmi/             IPMI connector 1.0.0: BMCs over IPMI 2.0 RMCP+ (own stack) — SDR sensors, chassis status, DCMI power, SEL events; read commands only
connectors/prometheus/       Prometheus / OpenMetrics connector 1.0.0: scrapes exporters (node, UPS, cooling, PDU …); series, aggregates, rates, quantiles
connectors/netconf/          NETCONF connector 1.0.0: routers and telecom equipment over SSH — YANG paths with get / get-config, notifications as events
connectors/srt/              SRT connector 1.0.0: contribution streams (own SRT stack, caller / listener, AES passphrase) — bitrate, loss, RTT, codec, size and TS errors; receiver only
connectors/gigevision/       GigE Vision connector 1.0.0: machine vision cameras with monitor access — GenICam features, control, multicast stream health; never writes
connectors/dicom/            DICOM connector 1.0.0: PACS, modalities, worklists — C-ECHO, C-FIND counts, a counting storage receiver; no patient data
connectors/webrtc/           WebRTC connector 1.0.0: live streams by WHEP (own ICE, DTLS 1.2, SRTP) — codec, resolution, frame rate, loss, jitter; receive-only viewer
connectors/lorawan/          LoRaWAN connector 1.0.0: ChirpStack v4, The Things Stack or Semtech packet forwarders (own MIC / decryption, Cayenne LPP) — values, RSSI, SNR, lost uplinks; never a downlink
connectors/zigbee/           Zigbee connector 1.0.0: Zigbee2MQTT (exposes) or deCONZ / Phoscon — sensors, plugs, lights; permit-join alarm; never /set
connectors/ble/              Bluetooth LE connector 1.0.0: advertisements through Ruuvi, Theengs, ESPHome or Shelly gateways — BTHome (also encrypted), Ruuvi, iBeacon, Eddystone; nearest gateway
connectors/matter/           Matter / Thread connector 1.0.0: nodes through python-matter-server, Thread health from an OTBR — measurements in units, bridged endpoints; no commands
connectors/udp/             UDP listener 1.0.0: NMEA 0183, CSV, JSON, binary telegrams and syslog pushed by devices
connectors/snmp/            SNMP manager 1.0.0 (v1, v2c, v3): switches, servers, UPSs, firewalls; traps as events; NTCIP signal controllers, message signs, road weather stations and detectors
platform/                   Central platform: ingest, storage, configuration service, API, live-values and configuration screens
edge/                       Edge agent: starts a connector per configured source, tests configurations before saving; placement on edge nodes (edge_id) and the edge bridge (MQTT/TLS, Windows service)
bridges/opc-classic/        Installer of the OPC Classic bridge on the OPC server's Windows computer
tools/simulators/           Device simulators (Modbus TCP, SNMP agent, MQTT broker, OPC UA server, DNP3 outstation, IEC 61850 server from SCL, IEC 104 station, BACnet device and router, ONVIF / RTSP camera, REST API, FTP / FTPS / SFTP servers, HL7 monitor gateway, ASTM analyzer, SDC monitor, FHIR server, KNX IP router, LON/IP router, EtherNet/IP, PROFINET and native PLCs, CoAP gateway, LwM2M devices, AMQP broker, DLMS smart meter, IEC 62056-21 meters, wired M-Bus segment, wireless M-Bus meters, NetFlow / IPFIX / sFlow exporters, WebSocket feed, gNMI switch, gRPC service with reflection, S3 server, MTConnect agent and SHDR adapter, IO-Link masters, OPC UA machines with EUROMAP 77, umati, PackML and Weihenstephan models, Redfish BMCs, IPMI BMC, Prometheus exporter, NETCONF router, SRT encoder, GigE Vision camera, DICOM PACS / RIS and modality, WHEP media server, LoRaWAN network server feeds and packet forwarder, Zigbee2MQTT bridge and deCONZ gateway, BLE sensors and gateways, Matter Server and Thread border router)
tools/demo/                 One-command demo: substation, pump station, switch + UPS, GNSS/weather station, water meters + solar plant (MQTT), bottling line PLC (OPC UA), feeder RTU (DNP3), feeder relay (IEC 61850), substation gateway (IEC 104), building BMS (BACnet), gate and loading-bay cameras, tank farm portal (REST), lab and logger exports (files), ICU monitor gateway (HL7 v2), bed monitor (SDC), chemistry analyzer (ASTM), hospital FHIR server, office floor (KNX IP), building B (LonWorks), tank farm PLCs (EtherNet/IP, Siemens S7), PROFINET devices, press line (MELSEC), bottling line (Omron FINS), pump room CoAP gateway, NB-IoT meter and tracker (LwM2M), plant RabbitMQ and building meters (AMQP 0-9-1 / 1.0), feeder and incomer smart meters (DLMS/COSEM), older meters (IEC 62056-21), plant room M-Bus and building B radio meters (wireless M-Bus), wellpad HART instruments, rig 7 WITS0 / WITSML / ETP feeds, gas plant DCS (OPC DA / HDA through a bridge node), genset CAN bus (J1939, CANopen, DBC), supply vessel NMEA 2000 network, Port Said AIS receiver, Cairo delivery fleet (Teltonika trackers), car park EV chargers (OCPP proxy), rooftop solar and battery (SunSpec), wind turbine WTG07 (IEC 61400-25); IT & cloud: core router flows, plant platform WebSocket feed, gNMI leaf switch, MES gRPC service, S3 bucket; manufacturing: VMC 07 (MTConnect agent), lathe 2 (SHDR adapter), line 3 IO-Link master, machine hall OPC UA server (EUROMAP 77, umati, PackML, Weihenstephan); transport: Main St corridor NTCIP devices (signal controller, message sign, road weather station, detector), ring road traffic centre (DATEX II), city buses (GTFS Realtime + SIRI), Cairo airport ADS-B receiver and ACC tracks (ASTERIX); data centre: row C server BMCs (Redfish), storage head (IPMI), row B exporter (Prometheus: node, UPS, cooling, PDU), edge router 07 (NETCONF); video & imaging: studio A and OB van (SRT), line 3 vision camera (GigE Vision), radiology PACS / RIS and storage receiver (DICOM), port gate streams (WebRTC / WHEP); wireless IoT: farm sensors through ChirpStack and a packet-forwarder gateway (LoRaWAN), cold store Zigbee (Zigbee2MQTT and deCONZ), cold-chain BLE tags (Ruuvi and Theengs gateways), office Matter fabric and Thread border router
```

Asset model (ISA-95 hierarchy with tag bindings) and equipment templates: the **Assets** tab. Built-in templates:
centrifugal pump, water-cooled chiller, 3-phase power meter, air compressor, power transformer. A template's tag roles
bind automatically to a device's tags, whatever protocol they come from.

History: hourly and local-day rollups kept as values arrive, a query API for any range (a year of 50,000 tags answers
in under 2 s), retention settings; calculated tags (efficiency, totals, conditions) worked out as their inputs change.

Roadmap: pilot site sign-off (Phase 1 gate), alarms and notifications, operator screens, reports, the container-based
production edge agent, other connectors, `video/`.

## Business-complex sample (demos, tutorials, offers)

`python pilots/business-park/run.py [--port 8090] [--days 62]` starts a complete sample for a fictional client,
"Delta Properties (sample client)", built from the Buildings industry pack:

- **Sites:** Delta Towers (2 office towers), Delta Business Park (3 buildings) and Delta Mall.
- **Data:** 18 sources and 1,380 tags fed live, plus 62 days of history.
- **Activity:** faults and alarms, a month of maintenance with breakdowns, energy meters, tariffs and bills, carbon,
  insights, AI drafts and six users.

Sign in at http://127.0.0.1:8090 as `admin` / `Opcare@2026`. It uses the development licence, so a "Development licence"
notice is shown. The screenshots in the user tutorial come from this sample. Its tests are in
`pilots/business-park/tests`.

## Pilot at a customer (Gate 2)

`docs/pilot/gate2-pilot-kit.md`: how the 30-day pilot is measured (built into the platform: Reports › Pilot monitoring),
the rehearsal on the Gated Community twin on a cloud server (`deploy/pilot-twin/`), and the checklist for a real site.

## Maintenance month (Gate 4)

`docs/pilot/gate4-maintenance-month.md` covers the monthly maintenance scorecard and Gate 4 verdict (Maintenance ›
Monthly scorecard):
- PM compliance;
- breakdowns, each with a work order opened from the line stop;
- work orders closed in the platform;
- MTTR / MTBF;
- the monthly maintenance report accepted by the maintenance manager.

It was rehearsed for a month on the packing line and on the compound.

## Report acceptance (Gate 3)

`docs/pilot/gate3-acceptance.md`: the customer accepts its monthly energy and carbon report from a link (no account),
or asks for corrections with a comment; the platform keeps the answers and shows the Gate 3 verdict (Reports › Report
acceptance).

## Maintenance (Phase 4)

`docs/maintenance/condition-based-maintenance.md`: maintenance plans triggered by run hours, starts, usage, the calendar
and the equipment's condition (a limit, and its trend projected to the limit); work orders open by themselves and go to
the technicians' app — the **Maintenance** tab.

## Control (Phase 5)

`docs/control/control-from-the-platform.md` and connector spec section 12a cover control:
- Control images of the Modbus, OPC UA, IEC 104 and DNP3 connectors write only the points a retained control document
  lists. They support select-before-operate where the protocol has it, and read each point back.
- Every read-only image stays unchanged and still cannot write (`docs/connector-spec/readonly-images.json`).
- The command service (step 5.2, `docs/control/command-service.md`, the **Control** tab) covers:
  - control grants per person and scope;
  - a reason for every command;
  - interlocks on live values, active alarms and lock-out work orders;
  - a second person's approval for critical points;
  - the record of every command.

  Its FAT runs on the software rig in `pilots/control-rig`.
- Security (step 5.3, `security/README.md`): hardening, zones and conduits, the automated penetration test and the
  IEC 62443-3-3 SL 2 gap assessment.
- Site acceptance (Gate 5, `docs/sat/site-acceptance-test.md`, the **Acceptance** tab): a SAT made from the site's
  configuration and run with the client's witness. Field readings are checked against the platform, the link-loss
  and power-cut tests are judged from the platform's records, and the platform issues and certifies a PDF that
  Opcare and the client e-sign. The signed file is verified back. The dress rehearsal is `pilots/gated-community`
  GC.14.
- Anomaly detection and forecasting (step 6.1, `docs/analytics/anomaly-detection-and-forecasting.md`, the
  **Insights** tab): every hour the history is checked for values out of their usual pattern, stuck or drifting
  readings, villa leaks and network losses, tanks, bearings and bins heading for their limit, and tomorrow's energy
  demand is forecast. Statistics by default, machine learning where the backtest shows a clear gain; each insight says
  why, people confirm or dismiss it, and rules promote insights to alarms. The backtest on the twin is GC.15.
- Predictive maintenance (step 6.2, `docs/analytics/predictive-maintenance.md`, **Maintenance › Failure risk**):
  every pump, chiller, AHU, transformer, lift and barrier gets a daily failure risk for the next 30 days from its
  condition (its signals against how it ran when healthy) and its type's failure history, with the reasons; a high
  risk raises a work order request for the planner. The backtest on the twin is GC.16.
- Operations assistant (step 6.3, `docs/analytics/operations-assistant.md`, the **Assistant** tab): questions in plain
  Arabic or English answered from the platform's own data through read-only tools, every number checked against
  what the tools returned; Claude or an on-premise model; the shift handover drafted into the logbook. The 50-question
  test on the twin is GC.17.
- Gate 6, measured benefit (`docs/analytics/gate6-measured-benefit.md`, **Insights › Benefit**): water not lost to
  villa leaks found by the leak model and time saved by the assistant, month by month, with a monthly report and the
  signed Gate 6 record. On the twin (GC.18) the leak model gives 51 % less water lost and finds 91 % of new leaks within
  48 hours; the assistant's answer times wait for a real model.

## Multi-site and security (Phase 7)

- Customers, roles on equipment and single sign-on (step 7.1, `docs/security/multi-site-and-sso.md`, **Admin**): one
  platform serves several customers; each sees only its own sites, and its people hold roles on parts of its asset
  tree (an operator of the pump station operates its pumps, nothing else). Customers sign in with the platform's
  passwords or their own OpenID Connect, SAML 2.0 or LDAP / Active Directory, their groups giving the roles.
  Configuration stays with Opcare's staff. Isolation is tested on every route of the API; the scale test runs
  50 sites × 20,000 tags = 1 million tags (`docs/scale/scale-test-1m-tags.md`); on the twin it is GC.19.
- Deployment and licensing (step 7.2, `docs/deploy/`): edge gateways (x86-64 and ARM64, a ready bundle per
  gateway), an on-premise server from offline media, the cloud with a Helm chart (customers kept apart down to the
  broker), and Windows Server as services. Each is installed from nothing and verified in CI. Licences per site with a
  tag tier plus add-ons: signed files that work offline, renewed online where there is internet; beyond the licence
  everything works for 30 days, then new sources lock, while data collection never stops. On the twin it is GC.20.
- Manuals, training, partners and IEC 62443 (step 7.3): the operator manual (English and Arabic), the administrator
  manual (English and Arabic), the integrator and partner manual and the step-by-step user guide by role (English and Arabic, with
  screenshots; GC.23) live inside the product (**?** on every page opens the chapter for it,
  search, PDF per manual; `docs/manuals/`). **Training** has three certification tracks with labs on the twin and a
  timed exam; a pass gives a signed certificate anyone can check at `/verify/<number>`. Partners own their customers in
  the **Partners** portal: usage, the customers' people, licence requests that Opcare issues (`docs/partners/`). The
  IEC 62443-4-1 / 4-2 certification pack, the threat model, the SBOM and the dependency audit are checked in CI
  (`docs/security/certification-pack.md`, `SECURITY.md`). On the twin it is GC.21.
- Product launch (Gate 7, `docs/release/`): release 1.0.0 is built by the release workflow — images for amd64 and
  arm64, offline media, the Windows Server bundle and the SBOM, all signed with Sigstore (keyless) and checked at
  install; an upgrade check from the pilot sites' build and from main runs on every change. The Gate 7 page (Reports →
  Product launch) judges the release, the IEC 62443 audit, the first paying customer (a production-signed licence)
  and two certified partners. Before launch: request-rate limits per client, alarms on disk, audit failures and
  lock-outs, audit retention, container limits and static analysis closed the remaining IEC 62443 gaps. On the twin it
  is GC.22.

## First industry pack (Phase 8)

- Buildings & compounds pack (step 8.1, **Assets → Industry packs**): gated compounds, office and residential towers,
  malls and hospitals. A short wizard asks the site id (the first part of every tag name) and how big the site is
  (villas, floors, pump stations, chillers, beds…), shows what it will make, then makes the asset tree from 39
  templates, binds the tags by name, and adds alarm rules, maintenance plans, screens (an overview and one per area),
  daily and monthly reports and energy indicators (electricity per villa, per m², per bed). Applying again adds only
  what is missing; rules the site already has are kept. On the twin it is GC.24.
- Real pilot site kit (step 8.2, `docs/site-kit/`): the questionnaire, the site survey checklist, the edge gateway
  bill of materials (x86-64 and ARM64), the installation and commissioning guide and the customer's go-live pack
  (English and Arabic). In the product: **Assets → Tag mapping** (the site's own tag list from a CSV or Excel export
  or a source, matched to the equipment; map the contractor's names or rename them to the pack's), **Acceptance →
  Commissioning** (the go-live check), **Acceptance → Gate 8** (30 days live on the pack, week by week, signed with the
  customer) and **Admin → Remote support** (the site's health to Opcare's desk over outbound HTTPS, support bundles
  without secrets). On the twin it is GC.25.
- Updates (step 8.3): **Admin → Updates** shows Opcare's signed releases for the installation's channel (stable, or
  preview for pilot sites and partners), learned through remote support or a feed address; **Install** hands the
  update to the host's updater (`deploy/updater.py`), which checks the signature itself, backs up, pulls the images by
  digest, restarts and rolls back if the new version does not come up healthy. Offline update files for closed sites.
  Each minor release is fixed for 12 months ([support policy](docs/release/support-policy.md)). The Release workflow
  signs the feed and the offline update file with Opcare's release key. On the twin it is GC.26.

## Portfolio, residents and AI operations (Phase 9)

- Hardening before customers (step 9.0): secrets kept in the database are encrypted with the server's data key
  (`daq_platform/vault.py`; `deploy/secrets/platform/data_key`, made by `setup.py` or by the updater on older
  servers): the support desk's site keys and each site's own link key. **New key** gives a site a new key while the
  old one keeps working for 7 days or until the site uses the new one. Renames in the tag mapping take every binding
  along, and are undone if the equipment's bindings cannot be saved. The desk shows its sites at a glance
  (`GET /api/support/desk-status` for an outside monitor), and `deploy/restore_drill.py` proves a backup restores into
  a scratch database without touching the live one (one real run against TimescaleDB in CI). On the twin it is GC.27.

- Portfolio and multi-site (step 9.1, **Portfolio**, `docs/manuals/admin/en/13-portfolio.md`): every compound in one
  view, for developers, FM companies and Opcare. Compounds on this server are computed here. Compounds on their own
  servers link out to the portfolio server and send their figures and high and critical alarms every 5 minutes, signed,
  with nothing connecting in. The view has 30-day figures (uptime, alarm response, active alarms, work orders, energy
  per unit, sources down) with the best and worst compound marked, one alarm queue across compounds, tenants seeing only
  theirs, a monthly portfolio report (PDF, English and Arabic, e-mailed on the 2nd), and a rollout that sets up a new
  compound from an existing one's pack answers. On the twin it is GC.28.

- Residents' app (step 9.2, **/resident/**, `docs/manuals/admin/en/14-residents.md`): an installable web app, Arabic first,
  for each villa's residents: their own electricity, water and gas use (today, this month, last month, 30 days), leak
  alerts on their villa (the leak model or the meter's flag, pushed to their phone), service requests with a photo that
  become requested work orders on the villa, the owners' association's notices, and visitor passes (code and QR) that
  the guard checks once in the technician app. Residents sign in with a phone code (SMS or WhatsApp) or e-mail and
  password after an invitation, and see their own villa only. The association manages residents in **Admin →
  Residents** (CSV import). Priced per villa per year (licence add-on `residents`, `resident_villas`). On the twin it is
  GC.29.

- AI operations (step 9.3, **Drafts**, `docs/manuals/operator/en/11-drafts.md`, `daq_platform/aiops.py`): drafts a
  person approves. Alarm bursts (5 or more alarms in 15 minutes) are triaged: grouped, with the likely cause (lost
  communication with one source, a power loss, or the first alarm upstream) and the first checks. The shift handover is
  drafted from the shift's alarms, work orders, insights and sources down. A high alarm standing 30 minutes gets a
  work-order draft from a table of faults. An energy and pump schedule moves pump, chiller and compressor load out of
  the time-of-use peak, with the saving. The drafts are written by rules, so they work with no model. When the
  assistant's model is set up it rewrites them, and its numbers must be in the draft's facts. The model has a fallback:
  the cloud by default, the site's own server for a closed site, each the other's fallback. Approving acknowledges
  alarms, writes the logbook or opens a work order; nothing is written to equipment. On the twin it is GC.30.

- Residents' fees (**Admin → Residents → Fees and payments**, `daq_platform/payments.py`): the owners' association
  bills villas (a service charge for all 300 at once, or a single villa); residents pay in the app by card or wallet on
  Paymob's hosted page or at a Fawry outlet with a reference number. A charge is paid only when the gateway's signed
  callback (Paymob's HMAC-SHA512, Fawry's SHA-256 signature) arrives with the same amount; receipts in English and
  Arabic; cash recorded by hand. Test mode unless the server sets `OPCARE_PAYMENTS_LIVE=1`. On the twin it is GC.33.

- Utility bills from the meters (`daq_platform/billing.py`): the association's tariff per utility (price bands charged
  progressively or whole, a fixed fee); on the 1st of each month a draft for every villa from its electricity, water and
  gas registers, with the lines to check (a meter that went backwards, no readings, far above the compound's median);
  corrections with a reason; issued as one charge per villa, paid in the app like any charge. On the twin it is GC.34.

- Recurring charges, reminders and collections (`daq_platform/fees.py`): the monthly service charge issued by itself on
  its day, once; reminders 3 days before, on the due date and 7 days after (push, SMS if wanted), each once; the
  collections report (issued, paid, rate, by kind and by gateway, owed by days past due, the villas that owe) and an Excel
  workbook for the association's accountant. On the twin it is GC.35.

- The board's view (**Board** tab, `daq_platform/board.py`): the owners' association board's month: budget against
  actual (income from paid charges, utilities from the supply meters' bills, expenses it records), collections, utility
  losses (bought against billed to the villas), residents' requests against the service level, and the monthly board
  pack PDF in English and Arabic. On the twin it is GC.37.

- Public demo compound (`deploy/demo`): the twin with the platform on a cloud server behind HTTPS, for store reviewers
  and sales: seeded bills, notices and residents, a reviewer account, demo payment pages that move no money but send the
  real gateways' signed callbacks, in memory and fresh every night. On the twin it is GC.36.

- Residents' store apps (`apps/residents`, Capacitor): the residents' web app for Google Play and the App Store. One app
  for every compound: it asks once for the compound's address, then talks to that server (which answers the app's
  origins on the residents' routes only). Push through Firebase Cloud Messaging (HTTP v1, the project's service account
  stored as a secret); the payment page in the in-app browser; receipts to the share sheet. CI builds a debug APK and
  an iOS simulator build (`.github/workflows/apps.yml`); signed store builds are made offline with Opcare's keys.

- Gate 9 (Phase 9 done, **Reports → Phase 9 done**, `daq_platform/gate9.py`): a day judged from the platform's records
  (stored keys sealed, the portfolio kept up, residents served, every AI draft decided by a person) plus two pieces of
  evidence the server checks: 300 residents using the app at the same moment (`tools/loadtest/residents_load.py`,
  checked against the residents the server saw itself) and the security review of the new surfaces
  (`security/pentest/run.py --phase9`). Signed by Opcare; the report is a PDF in English and Arabic. The load run
  found, and this step fixed, password checks on the event loop, whole-table reads on residents' screens and a missing
  lockout on residents' password sign-in. On the twin it is GC.31.

- Egyptian SMS providers (**Alarms → Notify → Channels**, `daq_platform/notify_channels.py`): besides Twilio and any
  HTTP gateway, the SMS channel speaks CEQUENS (API token), Victory Link and SMS Misr (user name and a password kept as a
  secret) directly. Arabic texts go as Unicode, numbers go in the format each provider takes (01… or 201…), and a refusal
  is logged with the provider's own reason; their delivery receipts mark each message delivered or undelivered. Alarm
  messages and residents' sign-in codes both use it. On the twin it is
  GC.32.

- Instructions behind a button (`platform/web/help.js`): every page opens with its title, not a paragraph of how-to.
  The explanation under a page's title is folded into a panel that an **Instructions** button (ⓘ) beside the title
  opens and closes, closed by default and remembered per module in the browser. It works on every module without
  changes to them; a paragraph that reports state (a report's period, the revision being edited) has class `keep` and
  stays visible. The **?** button in the header still opens the manual for the page. On the twin it is GC.39.

- One **Export** button per report (`platform/web/share.js`): instead of a row of buttons, a menu with the files in
  each format and language (PDF and Excel, English and Arabic; Word where a report offers it), **Print**, **Share…**
  (the PDF in the page's language, on devices that share files: WhatsApp, e-mail) and **Copy link**, plus **Send by
  e-mail now** where the report sends. Used by reports and sent reports, the board pack, the portfolio's monthly
  report, Gate 9, the residents' welcome letter, the SAT, the monthly benefit report, the GHG worksheet, the savings
  workbook and the collections workbook. Keyboard: arrows, Home/End, Esc. On the twin it is GC.40.

## Production (Phase 4)

`docs/production/oee-and-shift-logbook.md` covers the **Production** tab:
- OEE per shift (availability × performance × quality, ISO 22400);
- stops from the line's running signal, each given its reason by the operators;
- the losses Pareto;
- the shift logbook for lines and areas, with handover notes, open issues carried over, the shift's own summary and the
  handover signed, in Arabic and English.

The test bed is `pilots/packing-line`.

## Energy (Phase 3)

`docs/energy/energy-model.md`: meters on assets and virtual meters, tariffs (Egyptian presets with their source, time of
use, demand, net metering for solar, any customer tariff), utility bills typed in and checked against the platform
within ±2 % — the **Energy** tab. `docs/energy/performance-and-savings.md`: EnPIs, regression baselines (ISO 50006) and
savings with their uncertainty, and the energy engineer's workbook to recalculate and sign off. `docs/energy/carbon-and-esg.md`:
the GHG Protocol inventory (Scopes 1, 2 and 3 apart) with versioned factors, an audit trail, the GHG worksheet for an
external review, and the monthly carbon and ESG report.

## Install on a site

`docs/INSTALL.md`: one computer with Docker runs the database, the MQTT broker, the platform and the site's edge agent
with every connector (`deploy/`). `python deploy/setup.py init --site <id>`, `docker compose -f deploy/docker-compose.yml up -d --build`,
then prove it with `tools/soak/install_check.py`; `tools/soak/soak.py` is the long soak test.

## Try it in the browser (nothing to install)

Click **Open in GitHub Codespaces** above, or share this link with anyone who has access to the repository:
`https://codespaces.new/motawiekhaled-art/Opcare-?quickstart=1`

GitHub starts the demo in the cloud and opens it in a new tab (first start about 2 minutes, later starts
faster). Sign in as `admin` / `Opcare@2026` (shown on the sign-in screen). Details: `.devcontainer/README.md`.

## Demo page (one HTML file, opens in Chrome)

**Actions → Demo page → Run workflow**, wait about a minute, open the run and download **opcare-demo-page**
from Artifacts. Unzip it and double-click `opcare-demo.html`: the real screens run with a simulated
substation and pump station, no server needed. Send the file to anyone who should try it.
Build it locally with `python tools/demo/build_web_demo.py opcare-demo.html`.
The page takes its screens from `platform/web/index.html`, so it has the same side menu as the platform (left in
English, right in Arabic, a drawer on a phone). Pages that need the real server (the board, residents, portfolio,
AI drafts, industry packs, tag lists, two acceptance pages, training, partners, updates and support) are left out
of its menu: the list is `DEMO_NOT_SERVED` in the build script.
The manuals are built into the page (from `docs/manuals` with the platform's own `daq_platform.manuals`), so the **?**
button opens the chapter for the page and its search works without a server; `--images` writes the screenshots as files
beside the page (`manual-img/`) instead of inlining them, for a hosted copy. Report files (PDF, Excel) need the
platform: in the demo the Export menu's downloads say so and Print works.

## Users and sign-in

People sign in with a user name and password. Admins manage users in the **Admin** tab: add a user with a role
(viewer, operator, engineer, admin) and a temporary password, change roles, reset passwords, disable or delete users,
and read the audit log. A new user must choose their own password at first sign-in. Passwords are stored only as
salted scrypt hashes; five wrong passwords lock a user name for 5 minutes; there is always at least one active admin.

- Demo: user `admin`, password `Opcare@2026`.
- Production (`python -m daq_platform.server`): the first admin is created on an empty database from
  `OPCARE_ADMIN_USER` / `OPCARE_ADMIN_PASSWORD_FILE` (without a file a random password is written once to the log).
- Machines and scripts can still use static API tokens (`OPCARE_API_TOKENS_FILE`).

## Run everything

```bash
pip install starlette uvicorn jsonschema referencing pytest cryptography   # + playwright for the browser tests
python tools/demo/run_demo.py                                 # live demo; open the printed URL
python docs/connector-spec/tools/validate_examples.py          # spec examples
python -m pytest connectors platform edge -q                  # all tests
python tools/simulators/modbus_sim.py --port 5020              # a Modbus device to point a connector at
python tools/simulators/snmp_sim.py --port 10161               # an SNMP agent (community "public")
```

## Automatic testing (GitHub Actions)

Every pull request and every change to `main` runs `.github/workflows/ci.yml`:

| Job | What it proves |
|---|---|
| Linux | All tests, the browser test, and the full path simulator → connector → **real Mosquitto** → platform → **real PostgreSQL + TimescaleDB**; every database statement on TimescaleDB |
| Windows, macOS | All tests, and the double-click launcher starting the demo and receiving live values (`--self-test`) |
| SNMP interop | The SNMP connector against the real **net-snmp** agent (v1, v2c, v3 with SHA-256/SHA/MD5 + AES) and net-snmp's `snmptrap` / `snmpinform` |
| Docker | All container images build; each connector refuses to start without its settings |

Results: the **Actions** tab of the repository, and the checks at the bottom of each pull request.

## Rules for every change

- Follow `docs/connector-spec/CONNECTOR_SPEC.md`; schemas are generated by `docs/connector-spec/tools/gen_schemas.py`.
- No AGPL, BSL or non-commercial licences in this repository. GPL code only in separate connector repositories.
- Connectors never write to field devices (spec section 12). New request types need a spec change first.
