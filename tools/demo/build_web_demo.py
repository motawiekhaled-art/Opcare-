"""Build the hosted web demo: one self-contained HTML page with the real GUI (platform/web) and an in-browser
stand-in for the platform server and simulated devices (tools/demo/web/mock-backend.js).

    python tools/demo/build_web_demo.py OUT.html

The page needs no server: open it from disk or publish it. Data lives in the page and resets on reload.
"""
from __future__ import annotations

import base64
import json
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
WEB = ROOT / "platform" / "web"
sys.path.insert(0, str(ROOT / "platform"))
from daq_platform.catalog import CATALOG, TEMPLATES  # noqa: E402
from daq_platform import templates as asset_templates  # noqa: E402
from daq_platform.energy import PRESETS as ENERGY_PRESETS, UTILITIES as ENERGY_UTILITIES  # noqa: E402

sys.path.insert(0, str(ROOT / "tools" / "simulators"))
from vehicle_bus import DBC_TEXT  # noqa: E402
from iolink_master import iodd as iolink_iodd  # noqa: E402
sys.path.insert(0, str(ROOT / "connectors" / "snmp" / "snmp_connector"))
import ntcip  # noqa: E402  (the NTCIP object table only: ntcip.py has no package imports)


def _ntcip_table() -> dict:
    out = {}
    for oid, o in ntcip.OBJECTS.items():
        miss = {"lo": o.missing.start, "hi": o.missing.stop - 1} if isinstance(o.missing, range) else list(o.missing)
        out[oid[len(ntcip.DEVICES) + 1:]] = [o.name, o.profile, o.unit, o.scale, miss, {str(k): v for k, v in o.enum.items()} if o.enum else None]
    return out

BANNER = ('<div class="demo-banner" role="note"><strong>Interactive demo</strong> &middot; simulated devices run in your '
          'browser; changes reset when you reload. New in step 6.1: the <a href="#insights">Insights</a> tab, with a run of the models on half a year of the gated-community twin (leaks, a tank running low, a bearing wearing out, tomorrow\'s energy); and in step 6.2, <a href="#maintenance-risk">Maintenance › Failure risk</a>: every pump, chiller, AHU, transformer, lift and barrier rated for failure risk, with the work order requests waiting for the planner. Admins manage users in the <a href="#admin">Admin</a> tab. Try <a href="#new-source">+ New source</a> &rarr; '
          '<b>Energy &amp; Utilities</b> &rarr; IEC 61850 (feeder relay, reports), IEC 104 (substation gateway) or DNP3 (feeder RTU), <b>Building Automation</b> &rarr; BACnet/IP (AHU and VAVs), <b>Video &amp; Cameras</b> &rarr; ONVIF (gate camera with events) or RTSP (loading bay), <b>Industrial PLC</b> &rarr; OPC UA (bottling line: certificate, trust, browse), <b>IT &amp; Network</b> &rarr; SNMP (switch + UPS), <b>IoT Sensors</b> &rarr; MQTT / Sparkplug B (water meters + solar plant) or UDP datagrams (GPS + weather station), '
          '<b>Databases</b> &rarr; SQL Server (plant historian: read-only queries, browse tables), <b>Web &amp; Cloud APIs</b> &rarr; REST (tank farm portal, API key), <b>Files</b> &rarr; Folder or SFTP (lab and logger exports), '
          '<b>Medical</b> &rarr; HL7 v2 (ICU monitor gateway), IEEE 11073 SDC (bed monitor), ASTM (chemistry analyzer) or FHIR R4 (hospital server; patient IDs pseudonymised), '
          '<b>Building Automation</b> &rarr; KNX IP (office floor: ETS import, listen on the bus) or LonWorks (AHU, meter, light: browse network variables), '
          '<b>Industrial PLC</b> &rarr; EtherNet/IP (ControlLogix tags and structures, SLC data files, Find devices), PROFINET (ET 200SP and G120: discovery, identification, diagnosis), Siemens S7 (S7-300: data blocks, paste a tag list), MELSEC (Q03UDV press) or Omron FINS (CJ2M bottling line), '
          '<b>IoT Sensors</b> &rarr; CoAP (pump room gateway over DTLS: browse resources, Observe), LwM2M (NB-IoT water meter registers: browse objects; a tracker asks to be added) or AMQP 0-9-1 / 1.0 (plant RabbitMQ: listen &amp; pick values; building meters queue), '
          '<b>Utility Metering</b> &rarr; DLMS/COSEM (feeder smart meter with HLS-GMAC keys: browse OBIS objects and the load profile), IEC 62056-21 (two older meters on one line), M-Bus (plant room: search the bus) or wireless M-Bus (building B radio meters: listen, add a heard meter), '
          '<b>IT &amp; Network</b> &rarr; NetFlow / IPFIX or sFlow (core router and plant switches: traffic, top talkers; a router to add) or gNMI (leaf switch: browse OpenConfig paths, counters as bit/s), <b>Web &amp; Cloud APIs</b> &rarr; WebSocket (plant platform feed: listen &amp; pick values) or gRPC (MES tank service: browse by reflection; writes refused), <b>Files</b> &rarr; S3 object storage (the exports in a MinIO bucket), <b>Industrial PLC</b> &rarr; OPC UA with history back-fill, '
          '<b>Energy Transition</b> &rarr; OCPP EV chargers (read-only proxy in front of the central system: status, sessions, meter values), SunSpec (rooftop solar and battery: browse the models found) or wind turbines (IEC 61400-25 turbine WTG07), '
          '<b>Vehicles, Marine &amp; Fleet</b> &rarr; J1939 / CANopen / DBC (genset CAN bus behind a CAN-to-Ethernet gateway: browse ECUs, import the demo DBC), NMEA 2000 (supply vessel through a YDWG: engines, tanks, GNSS by instance), AIS (Port Said receiver: listen &amp; follow vessels) or Teltonika (delivery fleet: trackers connect to the edge node), '
          '<b>Oil &amp; Gas / Process</b> &rarr; HART-IP (wellpad multiplexer: find the instruments behind it), HART modem (tank loop: search polling addresses), WITS0 (rig 7 EDR feed: listen &amp; pick items), WITSML 1.4.1.1 or ETP 1.2 (rig stores: walk wells to logs, back-filled) or OPC DA / HDA (gas plant DCS through the Windows bridge node), '
          '<b>Transport &amp; Infrastructure</b> &rarr; NTCIP (Main St corridor: signal controller phases, message sign text, road weather station, radar detector — NTCIP objects by name), DATEX II (ring road traffic centre: sites and lanes, travel times, incidents, VMS), GTFS Realtime / SIRI (city buses: routes, delays, next bus at Tahrir; API key bus-2026) or ADS-B / ASTERIX (Cairo airport: aircraft in view, a 7700 emergency), '
          '<b>Video &amp; Cameras</b> &rarr; SRT (studio A encoder, passphrase Studio-A-2026, and an OB van that calls the edge node: bitrate, loss, RTT, codec and size from the MPEG-TS), GigE Vision (line 3 cameras beside the inspection PC: GenICam features, control, the multicast stream) or WebRTC / WHEP (port gate streams, token whep-2026: frame rate, resolution, loss), <b>Medical &amp; Clinical</b> &rarr; DICOM (radiology PACS and RIS: studies and worklist counts by modality, a storage receiver; no patient data), '
          '<b>Wireless IoT Networks</b> &rarr; LoRaWAN (farm sensors through ChirpStack, or the gateways\' packet forwarder with session keys: values, RSSI, SNR, lost uplinks), Zigbee2MQTT or deCONZ (cold store sensors, door contact, metering plug; permit-join alarm), Bluetooth LE (Ruuvi and Theengs gateways: BTHome, encrypted door sensor, RuuviTag, a pallet iBeacon\'s nearest gateway) or Matter / Thread (Eve, Aqara and a Hue bridge through the Matter Server; the Thread border router\'s role), '
          '<b>Data Centres &amp; Telecom</b> &rarr; Redfish (row C server BMCs: sensors, health, power; a fan fails), IPMI (storage head: SDR sensors, chassis, DCMI power, SEL), Prometheus (row B exporter: UPS, cooling, PDU, CPU rates) or NETCONF (edge router 07: YANG paths, interface rates, optics, link notifications), '
          '<b>Discrete Manufacturing</b> &rarr; MTConnect (VMC 07 agent: browse devices and components; lathe 2 SHDR adapter), IO-Link (line 3 ifm master: ports, IODD-decoded sensors, a pressure sensor by bits) or EUROMAP 77 / umati / PackML / Weihenstephan (machine hall OPC UA server: Find machines), '
          'or Energy &amp; Utilities &rarr; Modbus TCP (pump station) &rarr; &ldquo;Use these settings&rdquo;.</div>')
BANNER_CSS = """
.demo-banner{background:#FFF7E0;color:#5A4300;border-bottom:1px solid #F0D58A;padding:8px 24px;font-size:13px;line-height:1.4}
.demo-banner a{color:#0B57B8}
body{background:#F4F6FA}
@media (max-width:640px){.demo-banner{padding:8px 16px}}
"""


def build() -> str:
    html = (WEB / "index.html").read_text(encoding="utf-8")
    logo = "data:image/png;base64," + base64.b64encode((WEB / "opcare-logo.png").read_bytes()).decode()
    body = re.search(r"<body[^>]*>(.*)</body>", html, re.S).group(1)
    body = re.sub(r'<script[^>]*src="[^"]*"[^>]*></script>\s*', "", body)
    body = body.replace("/static/opcare-logo.png", logo)
    body = body.replace('<div class="accent"', BANNER + '\n<div class="accent"', 1)

    def script(text: str) -> str:
        return "<script>\n" + text.replace("</script", "<\\/script") + "\n</script>\n"

    catalog = ("window.__DEMO_CATALOG__ = " + json.dumps(CATALOG, ensure_ascii=False) + ";\n"
               "window.__DEMO_TEMPLATES__ = " + json.dumps(TEMPLATES, ensure_ascii=False) + ";\n"
               "window.__DEMO_DBC__ = " + json.dumps(DBC_TEXT) + ";\n"
               "window.__DEMO_IODDS__ = " + json.dumps({p: iolink_iodd(p) for p in (1, 2, 3)}) + ";\n"
               "window.__NTCIP__ = " + json.dumps(_ntcip_table()) + ";\n"
               "window.__DEMO_ASSET_TEMPLATES__ = " + json.dumps({
                   "packs": list(asset_templates.load_packs().values()), "synonyms": asset_templates.SYNONYMS,
                   "noise": sorted(asset_templates.NOISE), "units": asset_templates.UNIT_ALIASES,
                   "address_skip": sorted(asset_templates.ADDRESS_SKIP), "type_ok": {k: sorted(v) for k, v in asset_templates.TYPE_OK.items()}},
                   ensure_ascii=False) + ";\n"
               "window.__DEMO_PREDICTIVE__ = " + (ROOT / "tools" / "demo" / "demo_predictive.json").read_text(encoding="utf-8").strip() + ";\n"
               "window.__DEMO_INSIGHTS__ = " + (ROOT / "tools" / "demo" / "demo_insights.json").read_text(encoding="utf-8").strip() + ";\n"
               "window.__DEMO_ASSETS__ = " + (ROOT / "tools" / "demo" / "demo_assets.json").read_text(encoding="utf-8").strip() + ";")
    return ("<title>Opcare DAQ Live Demo</title>\n"
            '<meta name="viewport" content="width=device-width, initial-scale=1">\n'
            f'<link rel="icon" href="{logo}">\n'
            "<style>\n" + (WEB / "style.css").read_text(encoding="utf-8") + (WEB / "hmi.css").read_text(encoding="utf-8") + BANNER_CSS + "</style>\n"
            + script((WEB / "i18n.js").read_text(encoding="utf-8")) + script((WEB / "i18n-ar.js").read_text(encoding="utf-8"))
            + body.strip() + "\n"
            + script(catalog)
            + script("window.OPCARE_ENERGY = " + json.dumps({"presets": ENERGY_PRESETS, "utilities": ENERGY_UTILITIES}, ensure_ascii=False) + ";")
            + script((ROOT / "tools" / "demo" / "web" / "mock-backend.js").read_text(encoding="utf-8"))
            + script((WEB / "app.js").read_text(encoding="utf-8"))
            + script((WEB / "config.js").read_text(encoding="utf-8"))
            + script((WEB / "admin.js").read_text(encoding="utf-8"))
            + script((WEB / "assets.js").read_text(encoding="utf-8"))
            + script((WEB / "alarms.js").read_text(encoding="utf-8"))
            + script((WEB / "notify.js").read_text(encoding="utf-8"))
            + script((WEB / "hmi-symbols.js").read_text(encoding="utf-8"))
            + script((WEB / "hmi.js").read_text(encoding="utf-8"))
            + script((WEB / "hmi-editor.js").read_text(encoding="utf-8"))
            + script((WEB / "reports.js").read_text(encoding="utf-8"))
            + script((WEB / "energy.js").read_text(encoding="utf-8"))
            + script((WEB / "maintenance.js").read_text(encoding="utf-8"))
            + script((WEB / "production.js").read_text(encoding="utf-8"))
            + script((WEB / "predictive.js").read_text(encoding="utf-8"))
            + script((WEB / "insights.js").read_text(encoding="utf-8"))
            + script((WEB / "assistant.js").read_text(encoding="utf-8"))
            + script((WEB / "lang-btn.js").read_text(encoding="utf-8")))


if __name__ == "__main__":
    out = Path(sys.argv[1] if len(sys.argv) > 1 else "opcare-web-demo.html")
    out.write_text(build(), encoding="utf-8")
    print(f"wrote {out} ({out.stat().st_size // 1024} KB)")
