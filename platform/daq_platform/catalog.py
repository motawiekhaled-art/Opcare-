"""Source types and standard protocols shown on the configuration screen (Opcare GUI design).

`connector` is the connector type of spec OSS-DAQ-CON-001 (it has a configuration schema). A protocol is
  available  - a connector of that type is installed (Platform.available_types)
  specified  - the connector specification and schema exist; connector in development
  planned    - on the roadmap, no specification yet
`preset` pre-fills the connection form (e.g. Modbus TCP vs RTU share the 'modbus' connector).
`devices` lists typical equipment and applications that use the protocol (shown on the configuration screen).
TEMPLATES are ready-made tag sets for SNMP (standard MIBs) and UDP telegrams (NMEA 0183).
"""
from __future__ import annotations

P = lambda name, std, connector=None, preset=None, port=None, devices=None: {  # noqa: E731
    "name": name, "standard": std, "connector": connector, "preset": preset or {}, "port": port,
    "devices": devices or []}

LORAWAN_NS_DEVICES = ["LoRaWAN sensors on a ChirpStack v4 or The Things Stack network server (Milesight, Dragino, Elsys, Netvox, Browan, Decentlab, Adeunis)",
                      "Water, gas and heat meters with LoRaWAN modules (Diehl, Itron, Kamstrup, Sensus, Axioma)",
                      "Tank level, soil moisture, parking, people counting and asset trackers"]
LORAWAN_UDP_DEVICES = ["LoRaWAN gateways with the Semtech UDP packet forwarder (Kerlink, MultiTech, RAKwireless, Milesight, Dragino, Tektelic)",
                       "Devices with known session keys (ABP, or keys exported from the network server): MIC checked, payload decrypted"]
Z2M_DEVICES = ["Every device Zigbee2MQTT supports (over 4,000 models: Aqara, IKEA, Philips Hue, Sonoff, Tuya, Bosch, Danfoss, Schneider)",
               "Temperature / humidity, door / window, leak, motion, vibration sensors; metering plugs; TRVs; lights",
               "On any coordinator Zigbee2MQTT runs (Sonoff ZBDongle, SLZB-06, ConBee, EFR32 / CC2652 sticks)"]
DECONZ_DEVICES = ["Zigbee devices on a deCONZ / Phoscon gateway (ConBee II / III, RaspBee II) — sensors, plugs, lights, thermostats"]
BLE_DEVICES = ["BTHome v2 sensors, plain or encrypted (Shelly BLU, Xiaomi / ATC thermometers with custom firmware, SwitchBot, b-parasite)",
               "RuuviTag environment and motion tags (data format 5)", "iBeacon and Eddystone asset tags and beacons (Kontakt.io, Minew, Estimote)",
               "Heard by Ruuvi Gateway, OpenMQTTGateway / Theengs Gateway, ESPHome Bluetooth proxies or Shelly devices publishing to MQTT"]
MATTER_DEVICES = ["Matter sensors, plugs, thermostats, locks, blinds and lights (Eve, Aqara, Nanoleaf, Meross, TP-Link Tapo, IKEA)",
                  "Matter bridges and their bridged devices (Philips Hue, Aqara, SwitchBot, IKEA DIRIGERA)",
                  "Thread mesh health from OpenThread Border Routers (OTBR, Home Assistant SkyConnect / Connect ZBT-1)"]

ENIP_DEVICES = ["Rockwell ControlLogix 5570 / 5580 and GuardLogix (through the 1756-EN2T / EN4TR module and slot)",
                "Rockwell CompactLogix 5370 / 5380 and Micro800 (Micro820 / 850 / 870)",
                "MicroLogix 1100 / 1400, SLC 5/05 and PLC-5 (PCCC data files N7, F8, B3, T4, C5)",
                "PowerFlex drives, POINT I/O and FLEX I/O adapters, E300 overload relays (CIP attributes)",
                "Omron NX / NJ, Schneider M580 and other CIP devices: identity and attributes"]
PROFINET_DEVICES = ["Siemens SIMATIC ET 200SP / ET 200MP / ET 200eco remote I/O",
                    "Siemens SINAMICS G120 / S120 drives and SIMOCODE motor management",
                    "Valve terminals and I/O blocks (Festo CPX, Turck, Murrelektronik, Balluff, Pepperl+Fuchs)",
                    "PROFINET switches and gateways (SCALANCE, Phoenix Contact, Hilscher, HMS Anybus)",
                    "Any PROFINET IO device: presence, I&M0 identification and channel diagnosis"]
S7_DEVICES = ["Siemens S7-300 / S7-400 and ET 200 CPUs (rack 0 slot 2 / 3)",
              "Siemens S7-1200 / S7-1500 with PUT/GET allowed and standard (not optimized) data blocks",
              "LOGO! 0BA7 / 0BA8 / LOGO! 8 and S7-200 SMART (TSAP addressing)",
              "WinAC, S7-PLCSIM Advanced and S7-compatible CPUs (VIPA / Yaskawa, INSEVIS)"]
MELSEC_DEVICES = ["Mitsubishi MELSEC-Q (Q03UDV, Q04UDEH …) built-in Ethernet or QJ71E71",
                  "MELSEC-L (L02CPU, L26CPU-BT) and iQ-R (R04CPU, R08CPU …) in Q-compatible addressing",
                  "MELSEC iQ-F FX5U / FX5UC / FX5UJ built-in Ethernet (SLMP / MC protocol port)",
                  "Data registers D, file registers R / ZR, relays M / X / Y / B, timers and counters"]
FINS_DEVICES = ["Omron CJ2M / CJ2H, CJ1M, CS1 and CP1L-E / CP1H / CP2E CPUs (FINS/UDP or FINS/TCP)",
                "Omron NJ / NX controllers with FINS enabled (AT-specified variables)",
                "DM, CIO, W, H, A and EM memory areas; run mode (PROGRAM / MONITOR / RUN)"]
COAP_DEVICES = ["Constrained sensor nodes and Thread / 6LoWPAN border routers (OpenThread, Zephyr, RIOT, Contiki-NG)",
                "Smart meters and building controllers with CoAP resources (JSON, CBOR, SenML)",
                "Industrial IoT gateways with CoAP over DTLS (pre-shared keys)",
                "Any CoAP server: resource discovery through /.well-known/core, Observe for pushed values"]
LWM2M_DEVICES = ["NB-IoT and LTE-M water, gas and electricity meters (OMA LwM2M 1.0 / 1.1)",
                 "Asset trackers and fleet devices (Location object 6), environmental sensors (IPSO 3303 / 3304 / 3323)",
                 "Cellular modules with built-in LwM2M clients (Nordic nRF91, Quectel, u-blox, Sierra Wireless)",
                 "Devices built on Zephyr, Anjay, Wakaama or Leshan clients; queue mode for sleeping devices"]
AMQP_DEVICES = ["RabbitMQ, LavinMQ and Amazon MQ telemetry exchanges and queues (AMQP 0-9-1)",
                "Azure Event Hubs and Service Bus (AMQP 1.0, SAS key), Azure IoT Hub's built-in endpoint",
                "RabbitMQ 4, Apache ActiveMQ Artemis and Qpid (AMQP 1.0)",
                "MES, SCADA and IoT platforms that publish to a message broker (JSON or plain values)"]
DLMS_DEVICES = ["Smart electricity meters in utility rollouts (Landis+Gyr E450 / E570, Itron SL7000 / ACE, Kamstrup OMNIPOWER, Iskraemeco, Sagemcom, Hexing, ZIV)",
                "Substation, feeder and generation meters with RS-485 or Ethernet (HDLC or the TCP wrapper on port 4059)",
                "Data concentrators and head-end gateways that expose meters as DLMS logical devices",
                "Water, gas and heat meters with DLMS / IDIS / SMETS companion specifications",
                "Load profiles (15-minute energy), billing registers, instantaneous values, events and the meter clock"]
IEC62056_DEVICES = ["Electricity meters with an optical port or RS-485 / CL0 interface (Landis+Gyr ZMD / ZxF, Elster A1700 / AS1440, Itron ACE6000, EMH, Iskra)",
                    "Heat meters and gas volume correctors with an IEC 62056-21 readout (Elster EK, Itron Corus)",
                    "Older meters through an optical probe on the edge node's USB port, or a serial-to-Ethernet gateway"]
MBUS_DEVICES = ["Heat and cooling meters (Kamstrup MULTICAL, Landis+Gyr ULTRAHEAT, Diehl SHARKY, Itron CF Echo, Engelmann SensoStar)",
                "Water meters with M-Bus modules (Sensus, Zenner, Itron, Diehl HYDRUS)",
                "Electricity sub-meters with M-Bus (ABB, Schneider iEM, Carlo Gavazzi, Janitza)",
                "Gas meters and pulse collectors; M-Bus level converters and M-Bus-to-Ethernet gateways (Relay, ADFweb, Lansen)"]
WMBUS_DEVICES = ["Radio water and heat meters (Kamstrup MULTICAL / flowIQ, Diehl IZAR, Itron, Apator, Techem, Engelmann, Sensus)",
                 "Heat cost allocators and smoke detectors with OMS radio", "Electricity and gas meters with OMS wireless M-Bus",
                 "Received with an IMST iM871A or Amber stick on the edge node, or a gateway that forwards telegrams"]
UDP_TELEMETRY = ["GNSS / GPS receivers and marine instruments (NMEA 0183)", "Weather stations and environmental sensors",
                 "Vibration and condition-monitoring sensors", "LiDAR, radar and level sensors with UDP output",
                 "Power-quality analysers, inverters and UPSs with UDP telemetry", "Custom IoT sensors (CSV or JSON)"]
UDP_PLC = ["Siemens S7-1200 / S7-1500 (TSEND_C / TURCV telegrams)", "Rockwell ControlLogix / CompactLogix (UDP sockets)",
           "Beckhoff TwinCAT (TCP/UDP RT, TF6310)", "Mitsubishi, Omron, Schneider PLCs (socket services)",
           "Robot and machine controllers sending status telegrams"]
SYSLOG = ["Switches and routers (Cisco, Juniper, HPE Aruba, MikroTik)", "Firewalls (Fortinet, Palo Alto, Sophos)",
          "Linux and Windows servers (rsyslog, syslog-ng, NXLog)", "Wireless controllers and access points",
          "Industrial switches (Hirschmann, Moxa, Siemens SCALANCE)", "UPS, PDU and storage appliances"]
SNMP_DEVICES = ["Network switches and routers (IF-MIB: port status, traffic, errors)",
                "Firewalls and wireless controllers", "Servers and storage (HOST-RESOURCES-MIB: CPU, memory, disks)",
                "UPSs (UPS-MIB, RFC 1628: battery, load, on-battery alarms)", "PDUs, cooling units and environmental monitors",
                "Industrial Ethernet switches and gateways (Moxa, Hirschmann, Siemens SCALANCE)", "Printers and IP phones"]
MQTT_DEVICES = ["IoT gateways and edge computers (Node-RED, AWS / Azure IoT edge, Teltonika, Moxa)",
                "Smart water, gas and electricity meters through LoRaWAN / NB-IoT network servers (ChirpStack, TTN)",
                "Solar inverters, battery systems and EV chargers with MQTT gateways",
                "Sparkplug B edge nodes (Ignition Edge, Cirrus Link, HiveMQ Edge, Opto 22 groov)",
                "Wireless sensors (temperature, vibration, pressure) and building IoT platforms"]
OPCUA_DEVICES = ["Siemens S7-1500 / S7-1200 (built-in OPC UA server), WinCC OA and WinCC Unified",
                 "Rockwell ControlLogix through FactoryTalk Linx Gateway / FactoryTalk Optix",
                 "Beckhoff TwinCAT (TF6100), B&R, Omron NX/NJ, Mitsubishi iQ-R, Schneider M580",
                 "DCS: ABB 800xA, Emerson DeltaV, Honeywell Experion, Yokogawa CENTUM",
                 "Gateways and SCADA: Kepware KEPServerEX, Ignition, Matrikon, Softing, AVEVA",
                 "Machines with OPC UA companion specifications (EUROMAP, umati, PackML)"]
MTCONNECT_DEVICES = ["CNC machine tools with a built-in MTConnect agent (Mazak SmartBox / Smooth, Okuma App, DMG MORI, Haas NGC, Hurco)",
                     "Fanuc, Siemens SINUMERIK, Heidenhain and Mitsubishi CNCs through an adapter + agent (cppagent, MTConnect.NET, MachineMetrics, Memex)",
                     "Additive machines, grinders, saws and robots that publish MTConnect", "Shop-floor MTConnect agents that aggregate many machines"]
MTCONNECT_SHDR_DEVICES = ["Machines and retrofit kits that run only an SHDR adapter (no agent) on TCP 7878",
                          "Custom adapters for older CNCs (FOCAS, RS-232 DNC, PLC I/O)"]
IOLINK_JSON_DEVICES = ["IO-Link masters with the IO-Link Community JSON REST API (Balluff BNI, SICK SIG200, Turck, Pepperl+Fuchs, Murrelektronik, Belden)",
                       "IO-Link sensors behind them: distance, pressure, temperature, flow, level, vibration, RFID, smart lights"]
IOLINK_IOTCORE_DEVICES = ["ifm IO-Link masters with IoT Core (AL13xx, AL14xx, AL19xx DataLine / ProfiNet / EtherNet/IP)",
                          "ifm sensors: VVB vibration, PN pressure, TV temperature, SD flow, LR / O1D distance, VSE inputs"]
EUROMAP_DEVICES = ["Injection moulding machines with EUROMAP 77 (ENGEL, ARBURG, KraussMaffei, Wittmann Battenfeld, Haitian, Sumitomo Demag)",
                   "Peripherals with EUROMAP 82 / 83 types (temperature control units, dryers, robots)"]
UMATI_DEVICES = ["Machine tools with umati / OPC 40501 (DMG MORI, TRUMPF, Chiron, GROB, Heller, Index, EMAG, Liebherr-Verzahntechnik)",
                 "Siemens SINUMERIK Access MyMachine / OPC UA umati, Heidenhain TNC with OPC UA NC Server, Fanuc OPC UA umati"]
PACKML_DEVICES = ["Packaging lines with PackML / OPC 30050 (Rockwell, Siemens, B&R, Beckhoff, Omron OMAC templates)",
                  "Fillers, cappers, labellers, cartoners and palletisers (ISA-TR88.00.02 state machine and counters)"]
WS_DEVICES = ["Beverage, food and filling lines with Weihenstephan Standards over OPC UA (OPC 40600: WS Pack, WS Food, WS Bake, WS Brew)",
              "Krones, KHS, Sidel, GEA, Tetra Pak and Syntegon machines with WS interfaces"]
MACHINERY_DEVICES = ["Any machine with OPC 40001-1 Machinery: identification (manufacturer, serial number), machine state, operation mode",
                     "Robots (OPC 40010), compressors, pumps, scales and other companion specifications built on Machinery"]
NTCIP_ASC_DEVICES = ["Actuated traffic signal controllers with NTCIP 1202 (Econolite Cobalt / EOS, Siemens / Yunex m60, Q-Free / Intelight MaxTime, McCain ATC, Trafficware, Peek)",
                     "ATC 5201 / 2070 cabinets: phase and overlap states, detector calls and occupancy, coordination, preemption, alarms"]
NTCIP_DMS_DEVICES = ["Dynamic and variable message signs with NTCIP 1203 (Daktronics, SWARCO, Ledstar, Skyline, Ver-Mac and Wanco portable signs)",
                     "Displayed message (MULTI text), message source, brightness, door, power, lamp and pixel errors"]
NTCIP_ESS_DEVICES = ["Road weather information systems (RWIS) with NTCIP 1204 (Vaisala, Lufft / OTT HydroMet, Campbell Scientific, High Sierra, Boschung)",
                     "Air and pavement temperature, surface status and freeze point, wind, visibility, precipitation, air quality"]
NTCIP_TSS_DEVICES = ["Transportation sensor systems with NTCIP 1209: loop detector cards, radar and video detectors (Wavetronix, Iteris, Sensys, EIS RTMS)",
                     "Per-zone volume, occupancy, speed and zone status"]
DATEX_DEVICES = ["National access points (NAP) and traffic centres publishing DATEX II (NDW, Mobilithek / MDM, Bison Futé, Trafikverket, Digitraffic, National Highways)",
                 "Motorway and urban traffic management centres (loop and radar detection sites, travel time systems, incident management, VMS)",
                 "Toll, tunnel and bridge operators exchanging DATEX II v2.3 or v3"]
TRANSIT_GTFS_DEVICES = ["Public transport operators and agencies with GTFS Realtime feeds (vehicle positions, trip updates, service alerts)",
                        "AVL / CAD systems (INIT, Trapeze, Clever Devices, Swiftly, Optibus) and trip planners' real-time feeds"]
TRANSIT_SIRI_DEVICES = ["European real-time passenger information servers with SIRI 2.0 (VM, ET, SM, SX) — by GET (SIRI Lite) or ServiceRequest",
                        "Bus, tram, metro and rail operators' RTPI and national access points (Entur, Trafiklab, transport.data.gouv)"]
ADSB_DEVICES = ["ADS-B / Mode S receivers: dump1090, readsb, dump1090-fa, FlightAware / Flightradar24 / ADS-B Exchange feeders, Radarcape, Mode-S Beast",
                "Beast binary (30005), AVR (30002) or SBS-1 BaseStation (30003) output over TCP"]
REDFISH_DEVICES = ["Dell iDRAC 8 / 9, HPE iLO 4 / 5 / 6, Lenovo XClarity Controller, Supermicro BMC, Cisco IMC, Fujitsu iRMC",
                   "OpenBMC (Meta, Google, IBM), Huawei iBMC, Inspur and Gigabyte BMCs; chassis managers and Redfish aggregators"]
IPMI_DEVICES = ["Servers and appliances with IPMI 2.0 LAN (RMCP+): older iDRAC / iLO / IMM, Supermicro, ASRock Rack, Tyan BMCs",
                "Storage heads, network appliances and embedded systems with an IPMI BMC; DCMI power readings where offered"]
PROM_DEVICES = ["Prometheus exporters: node_exporter, windows_exporter, snmp_exporter, redfish / ipmi exporters, nut / apcupsd UPS exporters",
                "DCIM and cooling systems, PDUs and storage arrays with a /metrics endpoint; Prometheus servers' /federate"]
NETCONF_DEVICES = ["Routers and switches: Cisco IOS XE / XR / NX-OS, Juniper Junos, Nokia SR OS, Huawei VRP, Arista EOS",
                   "Optical transport and access (Ciena, Infinera, Adtran, Nokia), RAN and 5G core elements with YANG models (OpenConfig, IETF, vendor)"]
SRT_DEVICES = ["Contribution encoders and decoders: Haivision Makito, Kiloview, Matrox Monarch, AJA, Teradek, Magewell, Blackmagic",
               "Broadcast gateways and cloud ingest: Haivision SRT Gateway, Zixi, AWS MediaConnect / Elemental, Wowza, vMix, OBS, ffmpeg"]
GIGE_DEVICES = ["GigE Vision 2.x area and line-scan cameras: Basler ace / boost, Teledyne DALSA / FLIR (Blackfly S GigE), Allied Vision,",
                "Baumer, JAI, Hikrobot, Daheng, IDS (GigE models) and smart cameras / 3D sensors with a GigE Vision interface"]
DICOM_DEVICES = ["PACS and vendor-neutral archives (Sectra, Agfa, GE Centricity, Philips, Fujifilm Synapse, Orthanc, dcm4chee)",
                 "RIS / modality worklist servers; CT, MR, CR / DR, US, mammography and nuclear medicine modalities; DICOM routers"]
WHEP_DEVICES = ["Media servers with WHEP: MediaMTX, Janus, Wowza, OvenMediaEngine, Red5, Millicast / Dolby.io, Cloudflare Stream, LiveKit",
                "Camera gateways and encoders that play out live video over WebRTC (WHEP)"]
ASTERIX_DEVICES = ["Air traffic surveillance systems sending EUROCONTROL ASTERIX over UDP: SDPS / ARTAS system tracks (CAT062)",
                   "Secondary and Mode S radars (CAT048) and ADS-B ground stations (CAT021), airport surface movement systems"]
OPCUA = P("OPC UA", "IEC 62541 (Part 4 services, Part 6 UA-TCP binary, Part 7 security profiles)", "opcua", {}, 4840, OPCUA_DEVICES)
IEC61850_DEVICES = ["Protection relays: SEL-4xx/7xx, Siemens SIPROTEC 5, ABB Relion 615/620/670, GE UR / Multilin 8 Series",
                    "Schneider Easergy MiCOM P40 / Sepam, NR Electric PCS, Hitachi Energy, ZIV, Arcteq",
                    "Bay controllers, station computers and gateways (SICAM A8000, ABB COM600, SEL RTAC as server)",
                    "Power-quality and revenue meters with IEC 61850 (Siemens SICAM Q, Schneider ION)",
                    "Inverter and battery plant controllers with IEC 61850-7-420 models"]
IEC61850 = P("IEC 61850 MMS", "IEC 61850-8-1 (MMS over TCP, TLS per IEC 62351-4)", "iec61850", {}, 102, IEC61850_DEVICES)
DNP3_DEVICES = ["Substation RTUs and gateways: SEL RTAC, GE D20/D400, ABB RTU500, Siemens SICAM, NovaTech OrionLX",
                "Protection relays and IEDs: SEL-351/451/751, GE Multilin, Schneider Easergy, ABB Relion",
                "Water, wastewater and pipeline RTUs: Schneider SCADAPack, Emerson ROC/FloBoss, Survalent",
                "Recloser and capacitor-bank controllers, distribution automation and feeder RTUs",
                "SCADA front ends and protocol gateways (Triangle MicroWorks SCADA Data Gateway, Kepware DNP3)"]
DNP3 = P("DNP3", "IEEE 1815-2012 (DNP3 over TCP, TLS per IEC 62351-3)", "dnp3", {}, 20000, DNP3_DEVICES)
IEC104_DEVICES = ["Substation RTUs and gateways: ABB RTU500 / RTU560, Siemens SICAM A8000 / AK3, GE D20 / D400, Hitachi Energy",
                  "Schneider Saitel DP / Easergy T300, Efacec, NARI, NR Electric, Arteche, Kalkitech SYNC gateways",
                  "Protection relays and bay controllers with an IEC 104 interface",
                  "Wind, solar and battery plant controllers reporting to grid operators (TSO / DSO links)",
                  "Control-centre front ends and protocol gateways (Triangle MicroWorks SCADA Data Gateway, Kepware)"]
IEC104 = P("IEC 60870-5-104", "IEC 60870-5-104 (over TCP, TLS per IEC 62351-3)", "iec104", {}, 2404, IEC104_DEVICES)
CAMERA_ONVIF = ["ONVIF Profile S / T IP cameras: Axis, Hikvision, Dahua, Hanwha (Wisenet), Bosch, Uniview, Vivotek, Avigilon",
                "Thermal and PTZ cameras with ONVIF (health and events only: the connector never moves a PTZ camera)",
                "NVRs and video encoders that expose their channels over ONVIF",
                "Camera events: motion, tampering, line crossing and other analytics rules, digital inputs"]
CAMERA_RTSP = ["Any camera, encoder, NVR or video server with an RTSP stream URL (rtsp://…)",
               "Older or budget cameras without ONVIF; media servers re-streaming cameras (mediamtx, Wowza, VLC)"]
BACNET_DEVICES = ["Building management stations and supervisory controllers: Siemens Desigo PXC, Johnson Controls Metasys NAE / SNE,",
                  "Honeywell WEBs / Spyder, Schneider EcoStruxure Building (SmartX AS-P), Tridium Niagara JACE, Distech ECLYPSE, Delta Controls",
                  "Air-handling units, fan coils, VAV boxes and room controllers (MS/TP behind a BACnet router)",
                  "Chillers, boilers, heat pumps, cooling towers and variable-speed drives with BACnet cards (Trane, Carrier, York, Daikin, ABB, Danfoss)",
                  "Lighting, access-control and fire panels with a BACnet interface; electricity, heat and water meters"]
SQL_DEVICES = ["Process historians and SCADA archives on SQL Server (AVEVA / Wonderware Historian SQL views, Ignition, WinCC, iFIX, Citect)",
               "MES, batch and production records; LIMS laboratory results; quality and SPC databases",
               "Energy-management and metering databases; CMMS / maintenance (Maximo, SAP PM tables or views)",
               "TimescaleDB and PostgreSQL time-series tables from IoT platforms; MySQL / MariaDB tables of web and building systems",
               "Read-only: one SELECT per query, in a read-only transaction, with an account that has read rights only"]
REST_DEVICES = ["Inverter, battery, meter and EV-charger portals (SolarEdge, Huawei FusionSolar, SMA, Fronius, Enphase — their REST APIs)",
                "Weather, irradiance and energy-market feeds; tariff and grid-operator data",
                "Cloud IoT and fleet platforms, building and parking systems, maintenance and ERP systems with REST APIs",
                "REST interfaces of historians, gateways and edge devices (PI Web API, Ignition WebDev, Node-RED)",
                "GET only, with Basic, Bearer, API key or OAuth 2.0 client credentials; JSON or CSV answers"]
FILE_DEVICES = ["Data loggers and weather stations that export CSV (Campbell Scientific, Vaisala, HOBO, Lufft)",
                "Laboratory (LIMS) and quality exports; historian and SCADA reports saved as CSV / JSON",
                "Meter-reading and billing files; PLC, robot and machine logs (CSV, JSON Lines)",
                "Files on a shared or mounted folder, or on an FTP, FTPS or SFTP server of a partner or a legacy system",
                "Read-only: files are listed and read, never changed, moved or deleted"]
HL7_DEVICES = ["Patient-monitor gateways: Philips IntelliBridge / IntelliVue Information Center, GE CARESCAPE Gateway, Mindray eGateway, Dräger Infinity Gateway",
               "Device-integration engines (Capsule / Qualcomm, Bernoulli) and interface engines forwarding device data (Mirth / NextGen Connect, Rhapsody, Cloverleaf)",
               "Infusion-pump and ventilator servers with IHE PCD-01 output; alarm managers with IHE PCD-04 (ORU^R40)",
               "Listens on a fixed port for the senders you allow, or connects to a gateway; only HL7 acknowledgements are sent"]
SDC_DEVICES = ["Patient monitors, ventilators and anaesthesia workstations with IEEE 11073 SDC (Dräger and others in the OR.NET ecosystem)",
               "Infusion pumps and OR integration systems (B. Braun, Karl Storz OR1, SurgiTAIX)",
               "Found by WS-Discovery (endpoint reference) or at a fixed address; mutual TLS",
               "Read-only: GetMdib and GetMdState only; no set, activate or context operations"]
ASTM_DEVICES = ["Chemistry and immunoassay analyzers: Roche cobas, Siemens Atellica / ADVIA / Dimension, Abbott Architect / Alinity, Beckman Coulter AU",
                "Haematology and coagulation: Sysmex XN, Beckman DxH, Mindray BC; microbiology (bioMérieux VITEK)",
                "Blood-gas and point-of-care analyzers; laboratory middleware with an ASTM interface",
                "RS-232 serial or TCP; results only — no orders or worklists are sent"]
FHIR_DEVICES = ["EHRs with a FHIR R4 API: Epic, Oracle Health / Cerner, InterSystems HealthShare / IRIS, MEDITECH Expanse",
                "Cloud FHIR services: Azure Health Data Services, Google Cloud Healthcare API, AWS HealthLake; HAPI FHIR",
                "Device-integration platforms and remote-monitoring services that publish Observations",
                "GET only; Basic, Bearer, OAuth 2.0 client credentials or SMART Backend Services (signed JWT)"]
KNX_DEVICES = ["KNX IP interfaces and routers: ABB IPR/S, Siemens N 146 / N 148, Gira X1 / IP router, MDT SCN-IP, Weinzierl, Enertex",
               "Lighting, dimming and blinds actuators; push buttons and room controllers (temperature, set point, HVAC mode, CO2)",
               "Weather stations, presence detectors, window contacts, KNX energy meters and heating actuators",
               "Values come as the devices' group telegrams; group reads only — nothing is switched or written"]
LON_DEVICES = ["LonWorks / IP routers and servers: Echelon / Dialog i.LON and SmartServer, Loytec L-IP / L-INX, Netx",
               "HVAC, VAV and fan-coil controllers (Honeywell, Siemens, Distech, Johnson Controls, Trane), lighting and blind controllers",
               "Electricity, heat and water meters; fire, access and elevator panels with LonWorks interfaces",
               "Network variables read by index (NV fetch), SNVT scaling; nothing is written, bound or commissioned"]
FLOW_DEVICES = ["Routers and layer-3 switches (Cisco IOS / IOS XE / NX-OS NetFlow v9 and Flexible NetFlow, Juniper J-Flow / IPFIX, MikroTik Traffic Flow)",
                "Firewalls and SD-WAN (Fortinet, Palo Alto, Check Point, pfSense / OPNsense softflowd, Cisco ASA NSEL)",
                "Switches with sFlow (Arista, HPE Aruba, Juniper EX, Dell, Extreme, Brocade, Cumulus), including interface counters",
                "Industrial switches and OT firewalls on plant networks (Hirschmann, Moxa, Siemens SCALANCE) — e.g. Modbus or OPC UA traffic per subnet"]
GNMI_DEVICES = ["Arista EOS, Cisco IOS XR / NX-OS / IOS XE, Juniper Junos, Nokia SR Linux / SR OS switches and routers (OpenConfig and vendor paths)",
                "Data-centre fabrics and 5G / optical transport (Ciena, Infinera, Ericsson), Wi-Fi controllers and SONiC switches",
                "Interface counters and status, CPU, memory, temperatures, PSUs and optics as streaming telemetry (SAMPLE or ON_CHANGE)",
                "gNMI gateways and collectors (gNMIc, Cisco Crosswork, Arista CloudVision) with a target name"]
GRPC_DEVICES = ["MES, quality and production services that publish a gRPC API with server reflection",
                "Robot, vision and machine controllers with gRPC interfaces (e.g. ABB, Universal Robots add-ons, Cognex, NVIDIA Triton / AI inference servers)",
                "Cloud and vendor platforms with gRPC streaming (server-streaming read methods kept open)",
                "Read methods only: names starting with Get, List, Read, Query, Search, Watch, Stream …; writes are refused"]
WEBSOCKET_DEVICES = ["Cloud and vendor IoT platforms that push JSON over WebSocket (Losant, ThingsBoard, Particle, Azure Web PubSub, AWS API Gateway WebSocket)",
                     "Energy-market, weather and price feeds; building and fleet platforms; SCADA web gateways (Ignition Perspective, WebSocket APIs of HMIs)",
                     "Exchanges and data services with a subscribe message (channels, topics, symbols)",
                     "Any ws:// or wss:// JSON stream: bearer, API-key or Basic sign-in"]
S3_DEVICES = ["Amazon S3 buckets that systems export to (historian and SCADA reports, LIMS and quality exports, data-logger files)",
              "MinIO, Ceph RGW, NetApp StorageGRID and Dell ECS on premises; Wasabi, Cloudflare R2, Backblaze B2, Google Cloud Storage (interoperability)",
              "CSV, JSON and JSON Lines objects: the newest file or new rows of growing logs"]
OPCUA_HA_DEVICES = ["OPC UA servers with history (Kepware, Ignition, Prosys, Unified Automation, Siemens WinCC OA / WinCC Unified, Inductive Automation, AVEVA, Honeywell)",
                    "Values the server historized while the connector or network was down are filled in after reconnecting (HistoryRead, raw values)"]
SQL = lambda name, std, engine, port: P(name, std, "sql", {"engine": engine}, port, SQL_DEVICES)  # noqa: E731
FILES = lambda name, std, kind, port=None: P(name, std, "file", {"kind": kind}, port, FILE_DEVICES)  # noqa: E731
BACNET = P("BACnet/IP", "ASHRAE 135 / ISO 16484-5 (BACnet/IP, MS/TP via router)", "bacnet", {}, 47808, BACNET_DEVICES)
MQTT = P("MQTT / Sparkplug B", "ISO/IEC 20922, OASIS MQTT 5.0, Eclipse Sparkplug 3.0", "mqtt", {}, 1883, MQTT_DEVICES)
SNMP_V2C = P("SNMP v1 / v2c", "RFC 1157, RFC 3416 (community)", "snmp", {"version": "2c"}, 161, SNMP_DEVICES)
SNMP_V3 = P("SNMPv3 (secure)", "RFC 3414 USM, RFC 3826 AES, RFC 7860", "snmp", {"version": "3"}, 161, SNMP_DEVICES)

MODBUS_METER = P("Modbus meters (RS-485 / TCP)", "Modbus over Serial Line v1.02, Modbus TCP", "modbus", {"transport": "rtu"}, None,
                 ["Power meters and analysers (Schneider PM / iEM, ABB, Janitza, Socomec, Carlo Gavazzi) through register maps"])

HART_DEVICES = ["Pressure, temperature, flow and level transmitters (Rosemount, Yokogawa EJA, Endress+Hauser, Krohne, VEGA)",
                "HART multiplexers and I/O systems with HART-IP (Pepperl+Fuchs, Phoenix Contact, Moore Industries, MTL)",
                "WirelessHART gateways and their field devices (Emerson 1410, Yokogawa, Endress+Hauser SWG)",
                "Gas analyzers, Coriolis meters and valve positioners (read only) with HART 5, 6 or 7"]
HART_SERIAL_DEVICES = ["A HART FSK modem (USB or RS-232) on a 4-20 mA loop: one instrument, or up to 15 in multidrop",
                       "Tank gauging and wellhead instruments in multidrop by polling address",
                       "Instruments behind a transparent serial-to-Ethernet gateway"]
WITS0_DEVICES = ["Rig electronic drilling recorders (NOV RigSense, Pason EDR, Petron, MD Totco)",
                 "Mud-logging units (Geoservices, Weatherford, Halliburton Sperry) on RS-232 or TCP",
                 "Bit and hole depth, hookload, WOB, RPM, torque, standpipe pressure, pump strokes, pit volumes, gas"]
WITSML_DEVICES = ["Rig contractor and service company WITSML 1.4.1.1 / 1.3.1.1 stores (Kongsberg SiteCom, Petrolink, NOV, Halliburton InSite)",
                  "Operator real-time centres and aggregators serving time and depth logs",
                  "Surface time logs, mud logs and MWD / LWD depth logs"]
ETP_DEVICES = ["WITSML 2.0 / ETP 1.2 stores and rig-site aggregators (Petrolink, Kongsberg, Halliburton, SLB)",
               "OSDU real-time services and RDDMS stores (RESQML, PRODML)",
               "Drilling and production channels streamed in real time, back-filled after outages"]
OPCDA_DEVICES = ["DCS and SCADA OPC DA servers (Honeywell Experion, Yokogawa CENTUM, ABB 800xA, Emerson DeltaV, Siemens WinCC)",
                 "PLC drivers with OPC DA (Kepware KEPServerEX, Matrikon, RSLinx, SIMATIC NET)",
                 "Historians with OPC HDA (PI OPC HDA server, Aspen IP.21, Honeywell PHD, AVEVA Historian)",
                 "Runs in the Opcare OPC Classic bridge on the OPC server's Windows computer"]

CAN_J1939_DEVICES = ["Diesel engines and gensets with J1939 ECUs (Cummins, Caterpillar, Volvo Penta, MTU, Perkins, Deutz, Scania)",
                     "Trucks, buses and construction or agricultural machines (J1939 / ISOBUS diagnostics, DM1 fault codes)",
                     "Genset controllers on J1939 (DSE, ComAp, Woodward easYgen) and battery systems"]
CAN_DBC_DEVICES = ["Any CAN device with a DBC file: BMS and battery packs, EV and e-machine controllers, mobile hydraulics",
                   "Vehicle body and chassis controllers, telematics and test benches",
                   "Through SocketCAN, SLCAN adapters (CANable, CANUSB) or CAN-to-Ethernet gateways (USR-CANET200, ZLG, Waveshare)"]
CANOPEN_DEVICES = ["CANopen I/O modules and sensors (CiA 401 / 404), drives and motion controllers (CiA 402)",
                   "Battery systems, lift and forklift controllers, medical and laboratory equipment on CANopen",
                   "Node state (heartbeat), PDO signals, object-dictionary reads (SDO upload), emergency messages"]
N2K_DEVICES = ["Ships, workboats, offshore supply vessels and yachts: engines, tanks, batteries, navigation, wind, depth",
               "Through Yacht Devices YDWG-02 / YDEN-02, Actisense NGT-1 / NGX, or a CAN gateway on the backbone",
               "Engine gateways (Volvo Penta, Yamaha, Mercury), tank and battery monitors (Maretron, Victron), GNSS and multisensors (Airmar, Garmin)"]
AIS_DEVICES = ["AIS receivers and transponders with NMEA 0183 output (Digital Yacht, Comar, em-trak, Furuno, Simrad, dAISy)",
               "Port, terminal, platform and coast-station AIS feeds over TCP or UDP",
               "Vessels by MMSI: position, speed, course, status, destination, ETA, draught"]
TELTONIKA_DEVICES = ["Teltonika FMB / FMC / FMM / FMT vehicle trackers (FMB920, FMB130, FMC130, FMC650 with CAN, FMT100)",
                     "Trucks, vans, buses, gensets, construction machines, containers and trailers",
                     "Positions, ignition, voltages, odometer, fuel and CAN / OBD data, temperatures, alarms and crash events"]
OCPP_DEVICES = ["AC wall boxes and car-park chargers (ABB Terra AC, Alfen Eve, Schneider EVlink, Wallbox, Kempower, Zaptec)",
                "DC fast chargers (ABB Terra DC, Kempower, Tritium, Alpitronic, Delta, Siemens Sicharge)",
                "Bus depot and fleet chargers, kept on their existing central system (CSMS): the proxy only reads",
                "Status, faults, sessions and meter values: energy, power, current and voltage per phase, SoC"]
SUNSPEC_DEVICES = ["String and central solar inverters (SMA, Fronius, SolarEdge, Huawei, Sungrow, Kostal, Enphase gateways)",
                   "Battery systems and hybrid inverters (models 124, 802, 803: SoC, SoH, power, cell voltages)",
                   "Revenue and grid meters with SunSpec maps (models 201-204), irradiance and weather sensors (302-308)",
                   "MPPT inputs and string combiners (160, 401-404), DER controllers (701-714)"]
WIND_DEVICES = ["Wind turbine controllers with IEC 61400-25 (Siemens Gamesa, Vestas, Nordex, Enercon, GE, Goldwind via their 61400-25 servers)",
                "Wind farm SCADA servers and park controllers (WAPC / WRPC)",
                "Turbine state, power, wind, rotor and generator speed, pitch, temperatures, energy and alarm counters"]

CATALOG = [
    {"id": "energy", "name": "Energy & Utilities", "short": "Substations, IEDs, RTUs, meters",
     "description": "Protection relays, intelligent electronic devices, RTUs and meters in power substations, "
                    "generation plants and water networks.",
     "standards": ["IEC 61850", "IEC 60870-5-104", "IEEE 1815 (DNP3)", "IEC 62351"],
     "protocols": [IEC61850,
                   IEC104,
                   P("DLMS/COSEM meters", "IEC 62056 (DLMS/COSEM), TCP wrapper or HDLC", "dlms", {"transport": "tcp", "framing": "wrapper"}, 4059, DLMS_DEVICES),
                   DNP3,
                   OPCUA,
                   P("Modbus TCP", "Modbus Application Protocol v1.1b3", "modbus", {"transport": "tcp"}, 502),
                   P("Modbus RTU", "Modbus over Serial Line v1.02", "modbus", {"transport": "rtu"}),
                   MQTT,
                   P("UDP telemetry", "RFC 768 (NMEA 0183, CSV, JSON, binary)", "udp", {}, 5514,
                     ["Power-quality analysers and meters with UDP push", "Inverters and battery systems",
                      "Weather stations at solar and wind sites", "GNSS time and position receivers"]),
                   SNMP_V2C]},
    {"id": "plc", "name": "Industrial PLC / SCADA", "short": "Controllers, DCS, SCADA servers",
     "description": "PLCs, distributed control systems and SCADA servers. Process values, alarms and events.",
     "standards": ["IEC 62541", "IEC 61158", "IEC 61784", "ISA-95"],
     "protocols": [OPCUA,
                   P("Modbus TCP", "Modbus Application Protocol v1.1b3", "modbus", {"transport": "tcp"}, 502),
                   P("Modbus RTU", "Modbus over Serial Line v1.02", "modbus", {"transport": "rtu"}),
                   DNP3,
                   P("UDP telegrams", "RFC 768 (PLC send / receive)", "udp", {}, 5514, UDP_PLC),
                   P("MQTT / Sparkplug B", "OASIS MQTT 5.0, Eclipse Sparkplug 3.0", "mqtt", {}, 1883,
                     ["Sparkplug B edge nodes and SCADA (Ignition, Inductive Automation)", "PLC and drive gateways publishing MQTT",
                      "Unified Namespace (UNS) brokers in manufacturing"]),
                   P("EtherNet/IP (CIP)", "ODVA EtherNet/IP, IEC 61158 / 61784 CPF 2 (CIP, PCCC)", "enip", {}, 44818, ENIP_DEVICES),
                   P("Siemens S7 (S7comm)", "S7 communication over ISO-on-TCP (RFC 1006, ISO 8073)", "s7", {}, 102, S7_DEVICES),
                   P("Mitsubishi MELSEC (MC protocol)", "MELSEC communication protocol / SLMP, 3E frame binary", "melsec", {}, 5007, MELSEC_DEVICES),
                   P("Omron FINS", "FINS (Factory Interface Network Service) over UDP / TCP", "fins", {}, 9600, FINS_DEVICES),
                   P("PROFINET (discovery and diagnosis)", "IEC 61158-6-10 / 61784 CPF 3 (DCP, I&M, diagnosis)", "profinet", {}, None, PROFINET_DEVICES)]},
    {"id": "transport", "name": "Transport & Infrastructure", "short": "Traffic signals, roads, transit, aircraft",
     "description": "Road and traffic field devices (NTCIP signal controllers, message signs, road weather stations, detectors), "
                    "traffic centres and national access points (DATEX II), public transport operators (GTFS Realtime, SIRI) "
                    "and air traffic surveillance (ADS-B receivers, ASTERIX). Read-only and passive throughout.",
     "standards": ["NTCIP 1201 / 1202 / 1203 / 1204 / 1209", "EN 16157 DATEX II", "GTFS Realtime", "CEN/TS 15531 SIRI", "RTCA DO-260B (ADS-B)",
                   "EUROCONTROL ASTERIX CAT021 / 048 / 062"],
     "protocols": [P("Traffic signal controller (NTCIP 1202)", "NTCIP 1202 over SNMP v1 / v2c / v3", "snmp", {"version": "1", "profile": "ntcip1202"}, 161, NTCIP_ASC_DEVICES),
                   P("Message sign (NTCIP 1203)", "NTCIP 1203 over SNMP", "snmp", {"version": "1", "profile": "ntcip1203"}, 161, NTCIP_DMS_DEVICES),
                   P("Road weather station (NTCIP 1204)", "NTCIP 1204 ESS over SNMP", "snmp", {"version": "1", "profile": "ntcip1204"}, 161, NTCIP_ESS_DEVICES),
                   P("Traffic detector (NTCIP 1209)", "NTCIP 1209 TSS over SNMP", "snmp", {"version": "1", "profile": "ntcip1209"}, 161, NTCIP_TSS_DEVICES),
                   P("DATEX II traffic centre", "EN 16157 / CEN/TS 16157 DATEX II v2.3 and v3 over HTTP", "datex2", {}, 443, DATEX_DEVICES),
                   P("GTFS Realtime", "GTFS Realtime 2.0 (protocol buffers over HTTP)", "transit", {"profile": "gtfs-rt"}, 443, TRANSIT_GTFS_DEVICES),
                   P("SIRI real-time passenger information", "CEN/TS 15531 SIRI 2.0 (VM, ET, SM, SX) over HTTP", "transit", {"profile": "siri"}, 443, TRANSIT_SIRI_DEVICES),
                   P("ADS-B / Mode S receiver", "RTCA DO-260B / ICAO Annex 10 Mode S, Beast / AVR / SBS-1 over TCP", "surveillance", {"input": "beast"}, 30005, ADSB_DEVICES),
                   P("ASTERIX surveillance data", "EUROCONTROL ASTERIX CAT021 / CAT048 / CAT062 over UDP", "surveillance", {"input": "asterix"}, 8600, ASTERIX_DEVICES)]},
    {"id": "dc", "name": "Data Centres & Telecom", "short": "Servers, UPS, cooling, routers",
     "description": "Server management controllers (Redfish, IPMI), metrics exporters (Prometheus / OpenMetrics), routers, optical and "
                    "telecom equipment (NETCONF / YANG), and the power and cooling plant (SNMP, Modbus). Read-only throughout: "
                    "no power actions, no configuration changes.",
     "standards": ["DMTF Redfish (DSP0266)", "IPMI v2.0 / DCMI 1.5", "OpenMetrics 1.0", "RFC 6241 / 6242 (NETCONF)", "RFC 8343 (ietf-interfaces)",
                   "RFC 1628 (UPS-MIB)"],
     "protocols": [P("Redfish (server BMCs)", "DMTF Redfish DSP0266 over HTTPS (sessions, Sensors, Thermal / Power, log services)", "redfish", {}, 443, REDFISH_DEVICES),
                   P("IPMI over LAN", "IPMI v2.0 RMCP+ (cipher suites 3 / 17), DCMI power reading", "ipmi", {}, 623, IPMI_DEVICES),
                   P("Prometheus / OpenMetrics", "Prometheus text format 0.0.4, OpenMetrics 1.0", "prometheus", {}, 9100, PROM_DEVICES),
                   P("NETCONF / YANG", "RFC 6241 over SSH (RFC 6242): get, get-config, notifications (RFC 5277)", "netconf", {}, 830, NETCONF_DEVICES),
                   P("SNMP (UPS, PDU, cooling)", "RFC 3416, RFC 1628 UPS-MIB", "snmp", {"version": "2c"}, 161,
                     ["UPSs and PDUs", "Precision cooling (CRAC / CRAH) units", "Environmental monitors (temperature, humidity, leak)"]),
                   P("Modbus TCP (chillers, UPS, generators)", "Modbus Application Protocol v1.1b3", "modbus", {"transport": "tcp"}, 502)]},
    {"id": "mfg", "name": "Discrete Manufacturing", "short": "CNC machines, moulding, packaging, IO-Link",
     "description": "Machine tools and production machines: MTConnect agents and adapters, IO-Link masters and their sensors "
                    "(decoded with the device's IODD), and OPC UA machines that follow a companion specification. Raw values only: "
                    "states, counters, positions and conditions as the machine reports them.",
     "standards": ["ANSI/MTC1.4 MTConnect", "IEC 61131-9 (IO-Link)", "IO-Link JSON REST API", "OPC 40001 (Machinery)",
                   "OPC 40077 / 40083 (EUROMAP)", "OPC 40501 (umati machine tools)", "OPC 30050 (PackML)", "OPC 40600 (Weihenstephan)"],
     "protocols": [P("MTConnect agent", "ANSI/MTC1.4 MTConnect 1.x / 2.x REST (probe, current, sample streams)", "mtconnect", {}, 5000, MTCONNECT_DEVICES),
                   P("MTConnect SHDR adapter", "MTConnect SHDR (adapter protocol) over TCP", "mtconnect", {"mode": "adapter"}, 7878, MTCONNECT_SHDR_DEVICES),
                   P("IO-Link master (JSON REST)", "IEC 61131-9 IO-Link, IO-Link JSON integration (REST API v1 / v2), IODD 1.1", "iolink", {}, 80, IOLINK_JSON_DEVICES),
                   P("IO-Link master (ifm IoT Core)", "IEC 61131-9 IO-Link, ifm IoT Core JSON (read services), IODD 1.1", "iolink", {"api": "iotcore"}, 80, IOLINK_IOTCORE_DEVICES),
                   P("Injection moulding (EUROMAP 77 / 83)", "OPC 40077 / 40083 over OPC UA (IEC 62541)", "opcua", {"profile": "euromap77"}, 4840, EUROMAP_DEVICES),
                   P("Machine tools (umati)", "OPC 40501-1 Machine Tools over OPC UA (IEC 62541)", "opcua", {"profile": "machine_tool"}, 4840, UMATI_DEVICES),
                   P("Packaging (PackML)", "OPC 30050 PackML / ISA-TR88.00.02 over OPC UA", "opcua", {"profile": "packml"}, 4840, PACKML_DEVICES),
                   P("Food and beverage (Weihenstephan)", "OPC 40600 Weihenstephan Standards over OPC UA", "opcua", {"profile": "weihenstephan"}, 4840, WS_DEVICES),
                   P("Any machine (OPC 40001 Machinery)", "OPC 40001-1 Machinery over OPC UA", "opcua", {"profile": "machinery"}, 4840, MACHINERY_DEVICES),
                   OPCUA]},
    {"id": "transition", "name": "Energy Transition", "short": "EV chargers, solar, batteries, wind",
     "description": "EV chargers (through a read-only OCPP proxy in front of their central system), solar inverters, battery "
                    "systems and meters with SunSpec Modbus maps, and wind turbines with IEC 61400-25.",
     "standards": ["OCPP 1.6J", "OCPP 2.0.1", "SunSpec Modbus (IEEE 1547.1)", "IEC 61400-25-2 / -4", "IEC 61850"],
     "protocols": [P("OCPP EV chargers (read-only proxy)", "OCPP 1.6J / 2.0.1 over WebSocket, forwarded unchanged to the CSMS", "ocpp", {}, 9000, OCPP_DEVICES),
                   P("SunSpec Modbus (solar, batteries, meters)", "SunSpec information models over Modbus TCP / RTU", "sunspec", {"transport": "tcp"}, 502, SUNSPEC_DEVICES),
                   P("Wind turbines (IEC 61400-25)", "IEC 61400-25-4 MMS mapping (IEC 61850-8-1)", "iec61850", {"profile": "wind"}, 102, WIND_DEVICES),
                   P("Modbus TCP (inverters without SunSpec)", "Modbus Application Protocol v1.1b3", "modbus", {"transport": "tcp"}, 502),
                   MQTT]},
    {"id": "vehicle", "name": "Vehicles, Marine & Fleet", "short": "Engines, gensets, vessels, trackers",
     "description": "Vehicles, engines, gensets and machines on CAN bus (SAE J1939, DBC, CANopen), vessels on NMEA 2000, "
                    "ships around a port or platform by AIS, and fleet trackers that report over the mobile network.",
     "standards": ["ISO 11898 (CAN)", "SAE J1939", "CiA 301 (CANopen)", "IEC 61162-3 (NMEA 2000)", "ITU-R M.1371 (AIS)", "IEC 61162-1 (NMEA 0183)"],
     "protocols": [P("SAE J1939 (engines, gensets, trucks)", "SAE J1939-21 / -71 / -73 over CAN (ISO 11898)", "can", {"profile": "j1939"}, None, CAN_J1939_DEVICES),
                   P("CAN signals (DBC file)", "ISO 11898 CAN 2.0A / 2.0B with a DBC database", "can", {"profile": "dbc"}, None, CAN_DBC_DEVICES),
                   P("CANopen", "CiA 301 (NMT state, PDO, SDO upload, EMCY)", "can", {"profile": "canopen"}, None, CANOPEN_DEVICES),
                   P("NMEA 2000", "IEC 61162-3 / NMEA 2000 (fast packets, standard PGNs)", "nmea2000", {}, 1457, N2K_DEVICES),
                   P("AIS (AIVDM)", "ITU-R M.1371 over IEC 61162-1 sentences", "ais", {}, 10110, AIS_DEVICES),
                   P("Teltonika trackers", "Teltonika AVL protocol, Codec 8 / 8E over TCP", "teltonika", {}, 5027, TELTONIKA_DEVICES)]},
    {"id": "oilgas", "name": "Oil & Gas / Process", "short": "Field instruments, rigs, DCS",
     "description": "Process plants, wells and drilling rigs: HART field instruments, the rig's WITS feed and WITSML / ETP drilling "
                    "data stores, and DCS or SCADA servers that only speak OPC Classic (DA / HDA) through a Windows bridge.",
     "standards": ["IEC 62591 (WirelessHART)", "HCF_SPEC-085 (HART-IP)", "WITS (API RP 3855)", "Energistics WITSML 1.4.1.1",
                   "Energistics ETP 1.2", "OPC DA 2.05a / 3.0", "OPC HDA 1.20"],
     "protocols": [P("HART-IP", "HCF_SPEC-085 HART-IP over UDP / TCP, HART 5 / 6 / 7 universal and common-practice commands", "hart", {"transport": "hartip"}, 5094, HART_DEVICES),
                   P("HART (FSK modem)", "HCF_SPEC-054 FSK physical layer, HCF_SPEC-081 data link, polling addresses 0-63", "hart", {"transport": "serial"}, None, HART_SERIAL_DEVICES),
                   P("WITS level 0", "Wellsite Information Transfer Specification (API RP 3855), level 0 ASCII", "wits0", {}, None, WITS0_DEVICES),
                   P("WITSML 1.4.1.1 (SOAP Store API)", "Energistics WITSML 1.4.1.1 / 1.3.1.1 Store API", "witsml", {}, 443, WITSML_DEVICES),
                   P("ETP 1.2 (WITSML 2.0 real time)", "Energistics Transfer Protocol 1.2 over WebSocket (Avro)", "etp", {}, 443, ETP_DEVICES),
                   P("OPC DA / HDA (OPC Classic)", "OPC Data Access 2.05a / 3.0, OPC Historical Data Access 1.20 (COM/DCOM)", "opcda", {}, None, OPCDA_DEVICES),
                   OPCUA,
                   P("Modbus TCP (flow computers)", "Modbus Application Protocol v1.1b3", "modbus", {"transport": "tcp"}, 502,
                     ["Flow computers (ABB TotalFlow, Emerson FloBoss, KROHNE Summit, Emerson S600+) through register maps"])]},
    {"id": "meter", "name": "Utility Metering", "short": "Electricity, water, gas, heat",
     "description": "Revenue and sub-meters for electricity, water, gas and heat: registers, instantaneous values and load "
                    "profiles, read over DLMS/COSEM, the IEC 62056-21 readout, wired M-Bus or wireless M-Bus radio.",
     "standards": ["IEC 62056 (DLMS/COSEM)", "IEC 62056-21", "EN 13757-2 / -3 (M-Bus)", "EN 13757-4 (wireless M-Bus)", "OMS 4"],
     "protocols": [P("DLMS/COSEM over TCP (wrapper)", "IEC 62056-47 / -5-3 / -6-2 (DLMS UA Blue and Green Books)", "dlms", {"transport": "tcp", "framing": "wrapper"}, 4059, DLMS_DEVICES),
                   P("DLMS/COSEM over HDLC (serial)", "IEC 62056-46 HDLC, IEC 62056-5-3 / -6-2", "dlms", {"transport": "serial", "framing": "hdlc"}, None, DLMS_DEVICES),
                   P("IEC 62056-21 readout (optical / serial)", "IEC 62056-21 (IEC 61107) modes A and C", "iec62056", {}, None, IEC62056_DEVICES),
                   P("M-Bus (wired)", "EN 13757-2 / -3 (Meter-Bus)", "mbus", {}, None, MBUS_DEVICES),
                   P("Wireless M-Bus (OMS)", "EN 13757-4, OMS 4 (modes T1, C1, S1; AES modes 5 and 7)", "wmbus", {}, None, WMBUS_DEVICES),
                   MODBUS_METER]},
    {"id": "cam", "name": "Video & Cameras", "short": "IP, PTZ, thermal, machine vision, live streams",
     "description": "IP and thermal cameras and NVRs, machine vision cameras on production lines, SRT contribution feeds and "
                    "WebRTC live streams: stream health and camera state, for live video and AI video analytics. No video "
                    "is decoded or stored, and nothing is changed on a camera or stream.",
     "standards": ["ONVIF Profile S / T", "RFC 7826 (RTSP 2.0)", "RFC 3550 (RTP)", "ITU-T H.264 / H.265", "SRT (draft-sharabayko-srt)",
                   "ISO/IEC 13818-1 (MPEG-TS)", "GigE Vision 2.x / GenICam GenApi", "RFC 9725 (WHEP)", "RFC 5764 (DTLS-SRTP)"],
     "protocols": [P("ONVIF", "ONVIF Profile S, T", "camera", {"onvif": True}, 80, CAMERA_ONVIF),
                   P("RTSP / RTP", "RFC 2326 / 7826, RFC 3550", "camera", {"onvif": False}, 554, CAMERA_RTSP),
                   P("SRT streams", "SRT HSv5 (caller / listener, AES passphrase), MPEG-TS", "srt", {}, 9000, SRT_DEVICES),
                   P("GigE Vision (machine vision)", "GigE Vision 2.x GVCP / GVSP, GenICam GenApi (monitor access)", "gigevision", {}, 3956, GIGE_DEVICES),
                   P("WebRTC (WHEP)", "RFC 9725 WHEP, ICE (RFC 8445), DTLS-SRTP (RFC 5764), RTP (RFC 3550)", "webrtc", {}, 443, WHEP_DEVICES)]},
    {"id": "wireless", "name": "Wireless IoT Networks", "short": "LoRaWAN, Zigbee, Bluetooth LE, Matter",
     "description": "Battery and wireless sensors across sites, cold chains, buildings and farms: LoRaWAN devices through their "
                    "network server or gateways, Zigbee networks through Zigbee2MQTT or deCONZ, Bluetooth LE tags and beacons "
                    "through gateways, and Matter / Thread devices through their controller. Values plus radio health (signal, lost "
                    "uplinks, battery, online). Nothing is ever sent to a device: no downlink, no switching, no commissioning.",
     "standards": ["LoRaWAN 1.0.x / 1.1 (LoRa Alliance)", "Semtech UDP packet forwarder", "Zigbee 3.0 / ZCL", "Bluetooth Core 5.x advertising",
                   "BTHome v2", "Ruuvi data format 5", "Apple iBeacon", "Google Eddystone", "Matter 1.x (CSA)", "Thread 1.3"],
     "protocols": [P("LoRaWAN — ChirpStack v4", "ChirpStack MQTT integration (JSON)", "lorawan", {"source": "chirpstack"}, 1883, LORAWAN_NS_DEVICES),
                   P("LoRaWAN — The Things Stack", "TTS v3 MQTT integration", "lorawan", {"source": "tts"}, 8883, LORAWAN_NS_DEVICES),
                   P("LoRaWAN gateways (packet forwarder)", "Semtech UDP packet forwarder, LoRaWAN MAC (MIC, FRMPayload decryption)", "lorawan",
                     {"source": "semtech_udp"}, 1700, LORAWAN_UDP_DEVICES),
                   P("Zigbee — Zigbee2MQTT", "Zigbee2MQTT MQTT API (bridge/devices exposes)", "zigbee", {"source": "zigbee2mqtt"}, 1883, Z2M_DEVICES),
                   P("Zigbee — deCONZ / Phoscon", "deCONZ REST API and event WebSocket", "zigbee", {"source": "deconz"}, 80, DECONZ_DEVICES),
                   P("Bluetooth LE sensors (gateways)", "BTHome v2, Ruuvi RAWv2, iBeacon, Eddystone over MQTT gateways", "ble", {}, 1883, BLE_DEVICES),
                   P("Matter / Thread", "python-matter-server WebSocket API, OTBR REST API", "matter", {}, 5580, MATTER_DEVICES)]},
    {"id": "iot", "name": "IoT Sensors & Gateways", "short": "Edge devices, smart meters",
     "description": "Sensors, smart meters and gateways that publish telemetry over lightweight messaging.",
     "standards": ["ISO/IEC 20922 (MQTT)", "Sparkplug B", "RFC 7252 (CoAP)", "RFC 6347 (DTLS 1.2)", "OMA LwM2M 1.2",
                   "ISO/IEC 19464 (AMQP 1.0)", "AMQP 0-9-1"],
     "protocols": [MQTT,
                   P("UDP datagrams", "RFC 768 (NMEA 0183, CSV, JSON, binary)", "udp", {}, 5514, UDP_TELEMETRY),
                   P("CoAP (UDP / DTLS)", "RFC 7252, RFC 7641 Observe, RFC 7959 block-wise, RFC 6347 DTLS 1.2 PSK", "coap", {}, 5683, COAP_DEVICES),
                   P("LwM2M server", "OMA LwM2M 1.0 / 1.1 / 1.2 (registration, Read, Observe; DTLS PSK)", "lwm2m", {}, 5683, LWM2M_DEVICES),
                   P("AMQP 0-9-1 (RabbitMQ)", "AMQP 0-9-1", "amqp", {"version": "0-9-1"}, 5672, AMQP_DEVICES),
                   P("AMQP 1.0 (Event Hubs, Service Bus)", "ISO/IEC 19464 (OASIS AMQP 1.0)", "amqp", {"version": "1.0"}, 5671, AMQP_DEVICES)]},
    {"id": "it", "name": "IT & Network", "short": "Switches, routers, servers, UPS, firewalls",
     "description": "IT and network infrastructure that the operation depends on: switches, routers, firewalls, servers, "
                    "UPSs, PDUs and industrial Ethernet. Health, traffic and alarms through SNMP polling, traps and syslog; "
                    "traffic and top talkers from NetFlow, IPFIX and sFlow; streaming telemetry over gNMI.",
     "standards": ["RFC 3411-3418 (SNMP)", "RFC 3414 (USM)", "RFC 2863 (IF-MIB)", "RFC 1628 (UPS-MIB)",
                   "RFC 5424 (Syslog)", "RFC 3954 (NetFlow v9)", "RFC 7011 (IPFIX)", "sFlow v5", "gNMI 0.10 (OpenConfig)"],
     "protocols": [SNMP_V2C, SNMP_V3,
                   P("Syslog over UDP", "RFC 5424, RFC 3164, RFC 5426", "udp", {}, 5514, SYSLOG),
                   P("NetFlow / IPFIX", "NetFlow v5, RFC 3954 (v9), RFC 7011 (IPFIX)", "flow", {}, 2055, FLOW_DEVICES),
                   P("sFlow", "sFlow v5 (flow samples and interface counters)", "flow", {"sflow_port": 6343}, 6343, FLOW_DEVICES),
                   P("gNMI streaming telemetry", "OpenConfig gNMI 0.10 over gRPC (Subscribe, Get, Capabilities)", "grpc", {"mode": "gnmi"}, 9339, GNMI_DEVICES)]},
    {"id": "bms", "name": "Building Automation", "short": "HVAC, lighting, access",
     "description": "Building management systems, HVAC and lighting controllers, sub-meters.",
     "standards": ["ISO 16484-5", "ASHRAE 135", "ISO/IEC 14543-3 (KNX)", "ISO/IEC 14908 (LonWorks)"],
     "protocols": [BACNET,
                   P("KNX IP (tunnelling)", "ISO/IEC 14543-3, KNXnet/IP tunnelling", "knx", {"mode": "tunnel"}, 3671, KNX_DEVICES),
                   P("KNX IP (routing)", "ISO/IEC 14543-3, KNXnet/IP routing (multicast)", "knx", {"mode": "routing"}, 3671, KNX_DEVICES),
                   P("LonWorks over IP (IP-852)", "ISO/IEC 14908-1 / -4, ANSI/CEA-709.1, CEA-852", "lon", {}, 1628, LON_DEVICES),
                   P("SNMP (UPS, PDU, cooling)", "RFC 3416, RFC 1628 UPS-MIB", "snmp", {"version": "2c"}, 161,
                     ["UPSs and PDUs", "Precision cooling (CRAC) units", "Environmental monitors (temperature, humidity, leak)",
                      "Generator and transfer-switch controllers with SNMP cards"])]},
    {"id": "db", "name": "Databases & Historians", "short": "SQL, historians",
     "description": "Relational databases and process historians holding operational records, read with read-only SQL queries.",
     "standards": ["ISO/IEC 9075 (SQL)", "IEC 62541-11 (Historical Access)"],
     "protocols": [SQL("Microsoft SQL Server", "ISO/IEC 9075 over TDS 7.4 (MS-TDS)", "sqlserver", 1433),
                   SQL("PostgreSQL / TimescaleDB", "ISO/IEC 9075, PostgreSQL protocol 3.0", "postgresql", 5432),
                   SQL("MySQL / MariaDB", "ISO/IEC 9075, MySQL client/server protocol", "mysql", 3306),
                   SQL("Oracle Database", "ISO/IEC 9075 over Oracle Net (TNS)", "oracle", 1521),
                   P("OPC UA Historical Access (back-fill)", "IEC 62541-11 (HistoryRead, raw values)", "opcua", {}, 4840, OPCUA_HA_DEVICES)]},
    {"id": "api", "name": "Web & Cloud APIs", "short": "REST, streaming, SaaS",
     "description": "Business applications and cloud services exposing data over web APIs: REST requests, WebSocket "
                    "streams and gRPC services.",
     "standards": ["RFC 9110 (HTTP)", "RFC 6455 (WebSocket)", "RFC 9113 (HTTP/2)", "gRPC, server reflection", "OpenAPI 3"],
     "protocols": [P("REST / HTTPS (JSON, CSV)", "RFC 9110, RFC 8259, RFC 6901 pointers, OAuth 2.0 (RFC 6749)", "rest", {}, 443, REST_DEVICES),
                   P("WebSocket (JSON streams)", "RFC 6455, RFC 6901 pointers", "websocket", {}, 443, WEBSOCKET_DEVICES),
                   P("gRPC (server reflection)", "gRPC over HTTP/2 (RFC 9113), protobuf, grpc.reflection v1", "grpc", {"mode": "generic"}, 50051, GRPC_DEVICES)]},
    {"id": "file", "name": "Files & Transfers", "short": "CSV, logs, batch exports",
     "description": "Files that instruments, legacy systems or partners export: CSV, JSON and JSON Lines, read from a folder, a file server or object storage.",
     "standards": ["RFC 4180 (CSV)", "RFC 8259 (JSON)", "RFC 959 / 4217 (FTP, FTPS)", "SSH (RFC 4253)", "Amazon S3 API"],
     "protocols": [FILES("Folder (local or mounted share)", "RFC 4180 CSV, RFC 8259 JSON, JSON Lines", "local"),
                   FILES("SFTP", "SSH File Transfer (RFC 4251-4254)", "sftp", 22),
                   FILES("FTPS", "RFC 959 + RFC 4217 (explicit TLS)", "ftps", 21),
                   FILES("FTP", "RFC 959", "ftp", 21),
                   P("S3 object storage", "Amazon S3 API (ListObjectsV2, GetObject), AWS Signature Version 4", "file", {"kind": "s3"}, 443, S3_DEVICES)]},
    {"id": "med", "name": "Medical & Clinical Devices", "short": "Monitors, LIS, imaging",
     "description": "Patient monitors, ventilators, laboratory analyzers and clinical systems. Patient identifiers are "
                    "pseudonymised in the connector; names and birth dates never reach the platform.",
     "standards": ["HL7 v2.x (IHE PCD-01 / PCD-04)", "ISO/IEEE 11073 SDC", "ASTM E1394 / CLSI LIS2-A2", "HL7 FHIR R4",
                   "DICOM PS3.4 / PS3.7 / PS3.8 (C-ECHO, C-FIND, Storage, Modality Worklist)"],
     "protocols": [P("HL7 v2 (MLLP)", "HL7 v2.3 to v2.8, IHE PCD-01 / PCD-04, MLLP", "hl7", {}, 2575, HL7_DEVICES),
                   P("IEEE 11073 SDC", "IEEE 11073-20701 / -10207 (BICEPS) / -20702 (MDPWS)", "sdc", {}, None, SDC_DEVICES),
                   P("ASTM / LIS2-A2 (laboratory analyzers)", "ASTM E1381 / E1394, CLSI LIS1-A / LIS2-A2", "astm", {}, 5001, ASTM_DEVICES),
                   P("HL7 FHIR R4 (REST)", "HL7 FHIR R4 (4.0.1), SMART Backend Services", "fhir", {}, 443, FHIR_DEVICES),
                   P("DICOM (PACS, modalities, worklists)", "DICOM PS3.7 / PS3.8: C-ECHO, C-FIND (Study / Patient Root, Modality Worklist), Storage SCP",
                     "dicom", {}, 104, DICOM_DEVICES)]},
]


# ------------------------------------------------------------------ tag templates (configuration screen)
def _snmp(name, oid, data_type, unit=None, gain=None, transform=None):
    t = {"name": name, "address": {"oid": oid}, "data_type": data_type}
    if transform:
        t["address"]["transform"] = transform
    if unit:
        t["unit"] = unit
    if gain is not None:
        t["scaling"] = {"gain": gain, "offset": 0}
    return t


def _nmea(name, sentence, field, data_type="float", unit=None, coordinate=False, gain=None):
    t = {"name": name, "address": {"format": "nmea", "sentence": sentence, "field": field}, "data_type": data_type}
    if coordinate:
        t["address"]["coordinate"] = True
    if unit:
        t["unit"] = unit
    if gain is not None:
        t["scaling"] = {"gain": gain, "offset": 0}
    return t


TEMPLATES = {
    "snmp": [
        {"id": "system", "name": "Device health (any SNMP device)", "instance": None, "tags": [
            _snmp("sys-name", "1.3.6.1.2.1.1.5.0", "string"),
            _snmp("uptime", "1.3.6.1.2.1.1.3.0", "float", "h", 1 / 360000)]},
        {"id": "interface", "name": "Network port (IF-MIB)", "instance": "Interface index (ifIndex)", "tags": [
            _snmp("port-{n}-up", "1.3.6.1.2.1.2.2.1.8.{n}", "bool"),
            _snmp("port-{n}-enabled", "1.3.6.1.2.1.2.2.1.7.{n}", "bool"),
            _snmp("port-{n}-in", "1.3.6.1.2.1.31.1.1.1.6.{n}", "float", "Mbit/s", 0.000008, "rate"),
            _snmp("port-{n}-out", "1.3.6.1.2.1.31.1.1.1.10.{n}", "float", "Mbit/s", 0.000008, "rate"),
            _snmp("port-{n}-in-errors", "1.3.6.1.2.1.2.2.1.14.{n}", "float", "1/s", None, "rate"),
            _snmp("port-{n}-speed", "1.3.6.1.2.1.31.1.1.1.15.{n}", "int", "Mbit/s")]},
        {"id": "ups", "name": "UPS (UPS-MIB, RFC 1628)", "instance": None, "tags": [
            _snmp("battery-status", "1.3.6.1.2.1.33.1.2.1.0", "enum"),
            _snmp("battery-charge", "1.3.6.1.2.1.33.1.2.4.0", "int", "%"),
            _snmp("battery-minutes-left", "1.3.6.1.2.1.33.1.2.3.0", "int", "min"),
            _snmp("battery-temp", "1.3.6.1.2.1.33.1.2.7.0", "int", "degC"),
            _snmp("input-voltage", "1.3.6.1.2.1.33.1.3.3.1.3.1", "int", "V"),
            _snmp("output-source", "1.3.6.1.2.1.33.1.4.1.0", "enum"),
            _snmp("output-load", "1.3.6.1.2.1.33.1.4.4.1.5.1", "int", "%")]},
        {"id": "ntcip-asc", "name": "Signal controller, 8 phases (NTCIP 1202)", "instance": None, "tags": [
            *[_snmp(f"phase-{n}-green", "1.3.6.1.4.1.1206.4.2.1.1.4.1.4.1", "bool") | {"address": {"oid": "1.3.6.1.4.1.1206.4.2.1.1.4.1.4.1", "bit": n - 1}} for n in range(1, 9)],
            _snmp("control-mode", "1.3.6.1.4.1.1206.4.2.1.3.5.0", "string"),
            _snmp("flash-status", "1.3.6.1.4.1.1206.4.2.1.3.6.0", "string"),
            _snmp("coord-pattern", "1.3.6.1.4.1.1206.4.2.1.4.10.0", "int"),
            _snmp("cycle-second", "1.3.6.1.4.1.1206.4.2.1.4.12.0", "int", "s"),
            _snmp("alarms", "1.3.6.1.4.1.1206.4.2.1.3.9.0", "int")]},
        {"id": "ntcip-ess", "name": "Road weather station (NTCIP 1204)", "instance": None, "tags": [
            _snmp("air-temp", "1.3.6.1.4.1.1206.4.2.5.2.5.2.1.3.1", "float", "degC", 0.1),
            _snmp("dew-point", "1.3.6.1.4.1.1206.4.2.5.2.5.4.0", "float", "degC", 0.1),
            _snmp("humidity", "1.3.6.1.4.1.1206.4.2.5.1.13.3.0", "int", "%"),
            _snmp("wind-speed", "1.3.6.1.4.1.1206.4.2.5.1.11.2.0", "float", "m/s", 0.1),
            _snmp("wind-direction", "1.3.6.1.4.1.1206.4.2.5.1.11.1.0", "int", "deg"),
            _snmp("visibility", "1.3.6.1.4.1.1206.4.2.5.2.8.1.0", "float", "m", 0.1),
            _snmp("surface-1-temp", "1.3.6.1.4.1.1206.4.2.5.2.9.2.1.8.1", "float", "degC", 0.1),
            _snmp("surface-1-status", "1.3.6.1.4.1.1206.4.2.5.2.9.2.1.7.1", "string")]},
        {"id": "ntcip-dms", "name": "Message sign (NTCIP 1203)", "instance": None, "tags": [
            _snmp("message", "1.3.6.1.4.1.1206.4.2.3.5.8.1.3.5.1", "string", None, None, "multi"),
            _snmp("message-source", "1.3.6.1.4.1.1206.4.2.3.6.5.0", "string", None, None, "message_id"),
            _snmp("brightness", "1.3.6.1.4.1.1206.4.2.3.7.5.0", "int"),
            _snmp("errors", "1.3.6.1.4.1.1206.4.2.3.9.7.1.0", "int")]},
        {"id": "ntcip-tss", "name": "Detector zone (NTCIP 1209)", "instance": "Zone number", "tags": [
            _snmp("zone-{n}-volume", "1.3.6.1.4.1.1206.4.2.4.3.1.1.2.{n}", "int", "veh"),
            _snmp("zone-{n}-occupancy", "1.3.6.1.4.1.1206.4.2.4.3.1.1.3.{n}", "float", "%", 0.1),
            _snmp("zone-{n}-speed", "1.3.6.1.4.1.1206.4.2.4.3.1.1.4.{n}", "float", "km/h", 0.1),
            _snmp("zone-{n}-status", "1.3.6.1.4.1.1206.4.2.4.3.1.1.5.{n}", "string")]},
        {"id": "server", "name": "Server (HOST-RESOURCES-MIB)", "instance": "Processor index (hrDeviceIndex)", "tags": [
            _snmp("cpu-{n}-load", "1.3.6.1.2.1.25.3.3.1.2.{n}", "int", "%"),
            _snmp("processes", "1.3.6.1.2.1.25.1.6.0", "int"),
            _snmp("host-uptime", "1.3.6.1.2.1.25.1.1.0", "float", "h", 1 / 360000)]},
    ],
    "udp": [
        {"id": "gnss-rmc", "name": "GNSS position (NMEA RMC)", "tags": [
            _nmea("latitude", "RMC", 3, unit="deg", coordinate=True),
            _nmea("longitude", "RMC", 5, unit="deg", coordinate=True),
            _nmea("speed", "RMC", 7, unit="km/h", gain=1.852),
            _nmea("course", "RMC", 8, unit="deg"),
            _nmea("fix-valid", "RMC", 2, data_type="bool")]},
        {"id": "gnss-gga", "name": "GNSS fix quality (NMEA GGA)", "tags": [
            _nmea("fix-quality", "GGA", 6, data_type="enum"),
            _nmea("satellites", "GGA", 7, data_type="int"),
            _nmea("hdop", "GGA", 8),
            _nmea("altitude", "GGA", 9, unit="m")]},
        {"id": "wind-mwv", "name": "Wind sensor (NMEA MWV)", "tags": [
            _nmea("wind-angle", "MWV", 1, unit="deg"),
            _nmea("wind-speed", "MWV", 3)]},
        {"id": "syslog", "name": "Syslog summary", "tags": [
            {"name": "last-severity", "address": {"format": "syslog", "field": "severity"}, "data_type": "int"},
            {"name": "last-message", "address": {"format": "syslog", "field": "message"}, "data_type": "string"}]},
    ],
}


def catalog(available: set[str], specified: set[str]) -> list[dict]:
    out = []
    for t in CATALOG:
        protos = []
        for p in t["protocols"]:
            c = p["connector"]
            status = "available" if c in available else "specified" if c in specified else "planned"
            protos.append({**p, "status": status})
        out.append({**t, "protocols": protos,
                    "available": sum(p["status"] == "available" for p in protos)})
    return out
