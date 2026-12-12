"""LoRaWAN connector (spec OSS-DAQ-CON-001 section 15.59), built on opcare_connector_sdk and Opcare's own MQTT client,
LoRaWAN frame code and payload decoders: no paho, ChirpStack or TTS SDK, no LoRaWAN library.

LoRaWAN sensors (meters, environment, tracking, level, parking …) reach a site through a network server. The connector
takes their uplinks where the network server publishes them — ChirpStack v4 or The Things Stack MQTT integrations
(JSON) — or straight from gateways speaking the Semtech UDP packet-forwarder protocol, where it decodes frames itself
(MIC check and decryption with the device's session keys, when given).

Per device: decoded values (from the network server's codec or our Cayenne LPP / byte-layout decoders), RSSI, SNR,
spreading factor, frequency, gateways heard, frame counter, lost uplinks (frame counter gaps), joins, battery and margin
(ChirpStack device status), airtime (TTS), online and seconds since last seen. Per gateway (packet forwarder): uplinks,
received / OK / forwarded counts from its statistics, online.

Read-only (spec 12 rule 21): MQTT CONNECT, SUBSCRIBE, PINGREQ and acknowledgements only — never PUBLISH (no downlink,
no device queue). Packet forwarder: PUSH_ACK and PULL_ACK only — never PULL_RESP (no downlink).
"""
from __future__ import annotations

import asyncio
import base64
import ipaddress
import json
import time

from opcare_connector_sdk import ALLOW, Connector, ConnectorError, PointTable, Q, ReadOnlyGuard, now_iso

from . import decoders as DEC
from . import phy as L
from . import packets as P
from .client import MqttClient, tls_context

DEVICE_METRICS = ["online", "last_seen_s", "uplinks", "joins", "rssi", "snr", "sf", "frequency_mhz", "gateways", "fcnt", "frames_lost",
                  "loss_pct", "fport", "confirmed", "adr", "battery", "margin", "airtime_ms", "mic_ok"]
GATEWAY_METRICS = ["online", "last_seen_s", "uplinks", "rx_packets", "rx_ok", "rx_forwarded", "ack_pct", "latitude", "longitude"]
BOOL = {"online", "confirmed", "adr", "mic_ok"}


def convert(value, data_type: str):
    if value is None:
        raise TypeError("no value")
    if data_type == "string":
        return str(value).lower() if isinstance(value, bool) else json.dumps(value) if isinstance(value, (dict, list)) else str(value)
    if data_type == "bool":
        if isinstance(value, bool):
            return value
        if isinstance(value, (int, float)) and value in (0, 1):
            return bool(value)
        raise TypeError("not on/off")
    if isinstance(value, (str, dict, list)) or isinstance(value, bool) and data_type == "float":
        if isinstance(value, bool):
            return float(value)
        raise TypeError("not a number")
    return int(round(value)) if data_type == "int" else float(value)


def _sf(datr: str | None) -> int | None:
    if datr and datr.upper().startswith("SF"):
        try:
            return int(datr[2:].upper().split("BW")[0])
        except ValueError:
            return None
    return None



class _NullSink:
    """Sink for a short look at a source that is not running (browse before saving): values and events are dropped."""
    def value(self, *a, **k): pass
    def event(self, *a, **k): pass
    def device_state(self, *a, **k): pass
    def device_ok(self, *a, **k): pass

class Device:
    def __init__(self, cfg: dict):
        self.cfg, self.id = cfg, cfg["id"]
        self.dev_eui = (cfg.get("dev_eui") or "").lower()
        self.dev_addr = (cfg.get("dev_addr") or "").lower()
        self.m: dict = {"uplinks": 0, "joins": 0, "frames_lost": 0}
        self.fields: dict = {}
        self.last_fcnt: int | None = None
        self.last_seen: float | None = None
        self.online: bool | None = None
        self.expected = 0


class Gateway:
    def __init__(self, eui: str):
        self.eui = eui
        self.m: dict = {"uplinks": 0}
        self.last_seen: float | None = None
        self.addr = None


class LoRaWanConnector(Connector):
    type = "lorawan"
    version = "1.0.0"
    capabilities = {"browse": True, "read_now": True}

    def __init__(self):
        self.sink = None
        self.config: dict = {}
        self.table: PointTable | None = None
        self.devs: dict[str, Device] = {}
        self.by_eui: dict[str, Device] = {}
        self.by_addr: dict[str, Device] = {}
        self.gateways: dict[str, Gateway] = {}
        self.unknown: dict[str, dict] = {}
        self.client: MqttClient | None = None
        self.udp = None
        self.task: asyncio.Task | None = None
        self.tick: asyncio.Task | None = None
        self.state = "connecting"
        self.keys: dict[str, tuple[bytes | None, bytes | None]] = {}
        self.stats = {"messages": 0, "uplinks": 0, "joins": 0, "unknown_devices": 0, "decode_errors": 0, "mic_failures": 0,
                      "refused_senders": 0, "push_data": 0, "pull_data": 0}

    # ---------------------------------------------------------------- configuration
    def device_of(self, address: dict) -> str:
        return address["device"] if "device" in address else f"gateway-{address['gateway']}"

    def devices_(self, config: dict) -> list[dict]:
        return config["connection"].get("devices", [])

    def devices(self, config: dict) -> list[str]:
        gws = {p["address"]["gateway"] for p in config.get("points", []) if "gateway" in p["address"]}
        return [d["id"] for d in self.devices_(config)] + [f"gateway-{g}" for g in sorted(gws)]

    async def validate(self, config: dict) -> list[str]:
        errs = []
        c = config["connection"]
        src = c["source"]
        ids = {d["id"]: d for d in self.devices_(config)}
        for d in ids.values():
            if src in ("chirpstack", "tts") and not d.get("dev_eui"):
                errs.append(f"connection/devices/{d['id']}: dev_eui is needed with a network server")
            if src == "semtech_udp" and not d.get("dev_addr"):
                errs.append(f"connection/devices/{d['id']}: dev_addr is needed with a packet forwarder (ABP or a session's address)")
            if d.get("decoder") == "layout" and not d.get("layout"):
                errs.append(f"connection/devices/{d['id']}: the layout decoder needs 'layout'")
            if d.get("decoder") == "network" and src == "semtech_udp":
                errs.append(f"connection/devices/{d['id']}: a packet forwarder has no network codec: use cayenne, layout or none")
            if src == "semtech_udp" and d.get("decoder", "none") not in ("none",) and not d.get("app_s_key_ref"):
                errs.append(f"connection/devices/{d['id']}: decoding uplinks from a gateway needs app_s_key_ref")
        if src == "semtech_udp" and not c.get("semtech_udp", {}).get("allowed_senders"):
            errs.append("connection/semtech_udp: allowed_senders is required (spec 2 rule 4)")
        if src != "semtech_udp" and not c.get("broker_url"):
            errs.append("connection: broker_url is required for ChirpStack and The Things Stack")
        if src == "tts" and not c.get("tts", {}).get("application_id"):
            errs.append("connection/tts: application_id is required")
        seen = {}
        for p in config["points"]:
            a = p["address"]
            if "gateway" in a and src != "semtech_udp":
                errs.append(f"{p['tag_id']}: gateway metrics come from a packet forwarder (source semtech_udp)")
            if "device" in a and a["device"] not in ids:
                errs.append(f"{p['tag_id']}: no device '{a['device']}' in the connection")
            if a.get("metric") == "online" and p["data_type"] == "float":
                errs.append(f"{p['tag_id']}: 'online' cannot be 'float'")
            key = (a.get("device"), a.get("gateway"), a.get("metric"), a.get("field"), p["data_type"])
            if key in seen:
                errs.append(f"{p['tag_id']}: the same value is already tag {seen[key]}")
            seen[key] = p["tag_id"]
        return errs

    def _acq(self, config: dict | None = None) -> dict:
        return (config or self.config).get("acquisition") or {}

    def _blocked(self, request: str) -> None:
        if self.sink:
            self.sink.event("guard.blocked", "critical", f"Blocked LoRaWAN request {request}", attrs={"request": request})

    def _guard(self) -> ReadOnlyGuard:
        return ReadOnlyGuard("lorawan", ALLOW["lorawan"], on_block=self._blocked)

    def _topics(self, config: dict) -> list[str]:
        c = config["connection"]
        if c["source"] == "chirpstack":
            apps = c.get("chirpstack", {}).get("application_ids") or ["+"]
            return [f"application/{a}/device/+/event/{e}" for a in apps for e in ("up", "join", "status")]
        t = c["tts"]
        app = f"{t['application_id']}@{t.get('tenant', 'ttn')}"
        return [f"v3/{app}/devices/+/{e}" for e in ("up", "join")]

    def _client(self, config: dict, on_message=None) -> MqttClient:
        c = config["connection"]
        ctx = None
        tls = c.get("tls") or {}
        if c["broker_url"].startswith("mqtts"):
            ctx = tls_context(self.secret(tls["ca_cert_ref"]) if tls.get("ca_cert_ref") else None, None, None, bool(tls.get("insecure_skip_verify")))
        user = c.get("username")
        if c["source"] == "tts" and not user:
            user = f"{c['tts']['application_id']}@{c['tts'].get('tenant', 'ttn')}"
        return MqttClient(c["broker_url"], self._guard(), P.V311 if c.get("protocol_version", "3.1.1") == "3.1.1" else P.V5,
                          client_id=c.get("client_id"), username=user, password=self.secret(c["password_ref"]) if c.get("password_ref") else None,
                          keepalive=c.get("keepalive_s", 60), ssl_ctx=ctx, on_message=on_message)

    # ---------------------------------------------------------------- lifecycle
    async def start(self, config: dict, table: PointTable, sink) -> None:
        self.sink, self.config, self.table = sink, config, table
        self._setup(config)
        if config["connection"]["source"] == "semtech_udp":
            await self._start_udp()
        else:
            self.task = asyncio.create_task(self._run_mqtt())
        self.tick = asyncio.create_task(self._ticker())

    def _setup(self, config: dict) -> None:
        self.devs, self.by_eui, self.by_addr = {}, {}, {}
        for d in self.devices_(config):
            dev = self.devs[d["id"]] = Device(d)
            if dev.dev_eui:
                self.by_eui[dev.dev_eui] = dev
            if dev.dev_addr:
                self.by_addr[dev.dev_addr] = dev
            app = bytes.fromhex(self.secret(d["app_s_key_ref"])) if d.get("app_s_key_ref") else None
            nwk = bytes.fromhex(self.secret(d["nwk_s_key_ref"])) if d.get("nwk_s_key_ref") else None
            if (app and len(app) != 16) or (nwk and len(nwk) != 16):
                raise ConnectorError("CFG_INVALID", f"device {d['id']}: session keys are 16 bytes (32 hex characters)")
            self.keys[d["id"]] = (app, nwk)

    async def _view(self, cfg: dict) -> "LoRaWanConnector":
        """A short look at a source that is not running (browse before saving): listen for `listen_s` to what the
        network server publishes. A packet-forwarder source cannot be looked at before it runs (its port)."""
        v = LoRaWanConnector()
        v.secrets_dir, v.data_dir = getattr(self, "secrets_dir", None), getattr(self, "data_dir", None)
        v.config, v.sink, v.state = cfg, _NullSink(), "connected"
        v.table = PointTable(cfg, v.device_of)
        v._setup(cfg)
        if cfg["connection"]["source"] != "semtech_udp":
            msgs: list = []
            cli = v._client(cfg, lambda t, p, r: msgs.append((t, p, r)))
            try:
                await cli.connect(10)
                await cli.subscribe([(t, 0) for t in v._topics(cfg)], 10)
                await asyncio.sleep(min(self._acq(cfg).get("listen_s", 3), 10))
            finally:
                await cli.close()
            for m in msgs:
                v._on_message(*m)
        return v

    async def apply_points(self, config: dict, table: PointTable) -> bool:
        if config.get("connection") != self.config.get("connection"):
            return False
        self.config, self.table = config, table
        return True

    async def stop(self) -> None:
        for t in (self.task, self.tick):
            if t:
                t.cancel()
        await asyncio.gather(*(t for t in (self.task, self.tick) if t), return_exceptions=True)
        if self.client:
            await self.client.close()
        if self.udp:
            self.udp.close()

    def _points(self, device: str) -> list:
        return [p for p in self.table.points.values() if self.device_of(p.address) == device]

    def _set_state(self, state: str, exc: ConnectorError | None = None) -> None:
        if state != self.state:
            self.state = state
            for d in self.devices(self.config):
                self.sink.device_state(d, state, exc)

    async def _run_mqtt(self) -> None:
        delay = 2.0
        timeout = self._acq().get("request_timeout_ms", 10000) / 1000
        while True:
            try:
                self.client = self._client(self.config, self._on_message)
                await self.client.connect(timeout)
                codes = await self.client.subscribe([(t, 1) for t in self._topics(self.config)], timeout)
                if any(c >= 0x80 for c in codes):
                    raise ConnectorError("AUTH_FAILED", "the broker refused the subscription (check the application id and API key's rights)")
                self._set_state("connected")
                for d in self.devices(self.config):
                    self.sink.device_ok(d)
                delay = 2.0
                await self.client.closed.wait()
                raise self.client.close_reason or ConnectorError("CONN_CLOSED", "connection to the broker lost")
            except ConnectorError as exc:
                self._set_state("unreachable", exc)
                for p in self.table.points.values():
                    if p.address.get("metric") == "online" and exc.code != "AUTH_FAILED":
                        continue                               # devices are not known to be off because the broker is
                    if not p.address.get("metric") in ("last_seen_s", "uplinks", "joins", "frames_lost"):
                        self.sink.value(p.tag_id, None, Q.BAD if exc.code == "AUTH_FAILED" else Q.BAD_COMM_FAILURE,
                                        flags=["AUTH"] if exc.code == "AUTH_FAILED" else [])
            finally:
                if self.client:
                    await self.client.close()
            await asyncio.sleep(delay)
            delay = min(delay * 2, 60.0)

    # ---------------------------------------------------------------- packet forwarder
    async def _start_udp(self) -> None:
        u = self.config["connection"]["semtech_udp"]
        guard = self._guard()
        guard.check("LISTEN")
        allowed = [ipaddress.ip_network(n, strict=False) for n in u["allowed_senders"]]
        only = {g.lower() for g in u.get("gateways", [])}
        conn = self

        class Proto(asyncio.DatagramProtocol):
            def connection_made(self, transport):
                self.t = transport

            def datagram_received(self, data, addr):
                try:
                    ip = ipaddress.ip_address(addr[0].split("%")[0])
                except ValueError:
                    return
                if not any(ip in n for n in allowed):
                    conn.stats["refused_senders"] += 1           # 2 rule 4: dropped, never answered
                    return
                try:
                    pkt = L.parse_udp(data)
                except L.LoraError:
                    conn.stats["decode_errors"] += 1
                    return
                if only and pkt.get("gateway") not in only:
                    conn.stats["refused_senders"] += 1
                    return
                a = L.ack(pkt)
                if a is not None:
                    guard.check("PUSH_ACK" if pkt["type"] == L.PUSH_DATA else "PULL_ACK")
                    self.t.sendto(a, addr)
                conn._gateway_packet(pkt, addr)

        loop = asyncio.get_running_loop()
        try:
            sock = L.udp_socket(u.get("bind_host", "0.0.0.0"), u.get("port", 1700))
            self.udp, _ = await loop.create_datagram_endpoint(Proto, sock=sock)
        except OSError as e:
            exc = ConnectorError("CONN_REFUSED", f"cannot listen on udp/{u.get('port', 1700)}: {e}")
            self._set_state("unreachable", exc)
            return
        self._set_state("connected")

    def _gateway_packet(self, pkt: dict, addr) -> None:
        eui = pkt["gateway"]
        gw = self.gateways.setdefault(eui, Gateway(eui))
        gw.last_seen, gw.addr = time.monotonic(), addr
        if pkt["type"] == L.PULL_DATA:
            self.stats["pull_data"] += 1
            return
        self.stats["push_data"] += 1
        body = pkt.get("json") or {}
        st = body.get("stat")
        if st:
            gw.m.update(rx_packets=st.get("rxnb"), rx_ok=st.get("rxok"), rx_forwarded=st.get("rxfw"), ack_pct=st.get("ackr"),
                        latitude=st.get("lati"), longitude=st.get("long"))
        for rx in body.get("rxpk") or []:
            if rx.get("modu", "LORA") != "LORA" or rx.get("stat", 1) != 1:
                continue
            gw.m["uplinks"] += 1
            try:
                f = L.parse(base64.b64decode(rx.get("data", "")))
            except (L.LoraError, ValueError):
                self.stats["decode_errors"] += 1
                continue
            radio = {"rssi": rx.get("rssi"), "snr": rx.get("lsnr"), "sf": _sf(rx.get("datr")), "frequency_mhz": rx.get("freq"), "gateways": 1}
            if f["mtype"] == "join_request":
                dev = self.by_eui.get(f["dev_eui"])
                self._join(dev, f["dev_eui"], {"dev_eui": f["dev_eui"], "join_eui": f["join_eui"], "gateway": eui})
                continue
            if not f.get("uplink"):
                continue
            dev = self.by_addr.get(f["dev_addr"])
            if dev is None:
                self._unknown(f["dev_addr"], {"dev_addr": f["dev_addr"], "gateway": eui, **radio})
                continue
            fcnt = L.full_fcnt(f["fcnt16"], dev.last_fcnt)
            if dev.last_fcnt is not None and fcnt == dev.last_fcnt:
                continue                                          # the same uplink through another gateway
            app, nwk = self.keys.get(dev.id, (None, None))
            mic = None
            if nwk:
                mic = L.check_mic(f, nwk, fcnt)
                if not mic:
                    self.stats["mic_failures"] += 1
                    continue
            payload = None
            if app and f["fport"] is not None and f["frm"]:
                try:
                    payload = L.decrypt(f, app, nwk, fcnt)
                except L.LoraError:
                    payload = None
            self._uplink(dev, fcnt, f["fport"], payload, None,
                         {**radio, "confirmed": f["confirmed"], "adr": f["adr"], "mic_ok": mic})

    # ---------------------------------------------------------------- network servers
    def _on_message(self, topic: str, payload: bytes, retain: bool) -> None:
        self.stats["messages"] += 1
        try:
            msg = json.loads(payload.decode("utf-8"))
        except (UnicodeDecodeError, ValueError):
            self.stats["decode_errors"] += 1                       # ChirpStack set to protobuf? (the integration must use JSON)
            return
        parts = topic.split("/")
        try:
            if self.config["connection"]["source"] == "chirpstack":
                self._chirpstack(parts[-1], msg)
            else:
                self._tts(parts[-1], msg)
        except (KeyError, TypeError, ValueError, AttributeError):
            self.stats["decode_errors"] += 1

    def _chirpstack(self, event: str, m: dict) -> None:
        info = m.get("deviceInfo") or {}
        eui = (info.get("devEui") or m.get("devEui") or "").lower()
        dev = self.by_eui.get(eui)
        if event == "join":
            self._join(dev, eui, {"dev_eui": eui, "dev_addr": m.get("devAddr"), "name": info.get("deviceName")})
            return
        if dev is None:
            self._unknown(eui, {"dev_eui": eui, "name": info.get("deviceName"), "application": info.get("applicationName") or info.get("applicationId"),
                                "profile": info.get("deviceProfileName")})
            return
        if event == "status":
            dev.m.update(battery=m.get("batteryLevel"), margin=m.get("margin"))
            self._publish(dev)
            return
        rx = m.get("rxInfo") or []
        best = max(rx, key=lambda r: r.get("rssi", -999)) if rx else {}
        lora = ((m.get("txInfo") or {}).get("modulation") or {}).get("lora") or {}
        freq = (m.get("txInfo") or {}).get("frequency")
        radio = {"rssi": best.get("rssi"), "snr": best.get("snr"), "sf": lora.get("spreadingFactor"),
                 "frequency_mhz": round(freq / 1e6, 4) if freq else None, "gateways": len(rx), "confirmed": bool(m.get("confirmed")),
                 "adr": bool(m.get("adr"))}
        data = base64.b64decode(m["data"]) if m.get("data") else None
        self._uplink(dev, int(m.get("fCnt", 0)), m.get("fPort"), data, m.get("object"), radio)

    def _tts(self, event: str, m: dict) -> None:
        ids = m.get("end_device_ids") or {}
        eui = (ids.get("dev_eui") or "").lower()
        dev = self.by_eui.get(eui)
        if event == "join":
            self._join(dev, eui, {"dev_eui": eui, "device_id": ids.get("device_id")})
            return
        if dev is None:
            self._unknown(eui, {"dev_eui": eui, "device_id": ids.get("device_id"), "application": (ids.get("application_ids") or {}).get("application_id")})
            return
        up = m.get("uplink_message") or {}
        rx = up.get("rx_metadata") or []
        best = max(rx, key=lambda r: r.get("rssi", r.get("channel_rssi", -999))) if rx else {}
        st = up.get("settings") or {}
        lora = (st.get("data_rate") or {}).get("lora") or {}
        air = up.get("consumed_airtime")
        radio = {"rssi": best.get("rssi", best.get("channel_rssi")), "snr": best.get("snr"), "sf": lora.get("spreading_factor"),
                 "frequency_mhz": round(int(st["frequency"]) / 1e6, 4) if st.get("frequency") else None, "gateways": len(rx),
                 "confirmed": bool(up.get("confirmed")), "airtime_ms": round(float(str(air).rstrip("s")) * 1000, 3) if air else None}
        data = base64.b64decode(up["frm_payload"]) if up.get("frm_payload") else None
        self._uplink(dev, int(up.get("f_cnt", 0)), up.get("f_port"), data, up.get("decoded_payload"), radio)

    # ---------------------------------------------------------------- device state
    def _unknown(self, key: str, info: dict) -> None:
        if key and key not in self.unknown:
            self.stats["unknown_devices"] += 1
        if key:
            self.unknown[key] = {**info, "seen": time.monotonic()}
            if len(self.unknown) > 2000:
                for k in sorted(self.unknown, key=lambda k: self.unknown[k]["seen"])[:500]:
                    del self.unknown[k]

    def _join(self, dev: Device | None, eui: str, info: dict) -> None:
        self.stats["joins"] += 1
        if dev is None:
            self._unknown(eui, info)
            return
        dev.m["joins"] += 1
        dev.last_fcnt = None                                       # a new session starts its counters again
        self.sink.event("lorawan.join", "info", f"LoRaWAN device {dev.id} joined", device=dev.id, attrs={k: v for k, v in info.items() if v})
        self._publish(dev)

    def _uplink(self, dev: Device, fcnt: int, fport, data: bytes | None, decoded, radio: dict) -> None:
        self.stats["uplinks"] += 1
        if dev.last_fcnt is not None:
            gap = fcnt - dev.last_fcnt
            if gap <= 0:
                if gap == 0:
                    return                                         # a duplicate
                dev.last_fcnt = None                               # counters reset (rejoin or ABP reset)
            elif gap > 1:
                dev.m["frames_lost"] += gap - 1
            if dev.last_fcnt is not None:
                dev.expected += gap
        if dev.last_fcnt is None:
            dev.expected += 1
        dev.last_fcnt = fcnt
        dev.m["uplinks"] += 1
        dev.m.update({k: v for k, v in radio.items() if v is not None})
        dev.m.update(fcnt=fcnt, fport=fport)
        dev.m["loss_pct"] = round(100 * dev.m["frames_lost"] / max(dev.expected, 1), 3)
        dev.last_seen = time.monotonic()
        dec = dev.cfg.get("decoder", "network" if self.config["connection"]["source"] != "semtech_udp" else "none")
        try:
            if dec == "network" and decoded is not None:
                dev.fields.update(DEC.flatten(decoded))
            elif dec == "cayenne" and data:
                dev.fields.update(DEC.flatten(DEC.cayenne(data)))
            elif dec == "layout" and data:
                dev.fields.update(DEC.layout(data, fport, dev.cfg.get("layout", [])))
        except DEC.DecodeError:
            self.stats["decode_errors"] += 1
        if dev.online is False:
            self.sink.event("lorawan.device_online", "info", f"LoRaWAN device {dev.id} is sending again", device=dev.id)
        dev.online = True
        self._publish(dev)

    def _metric(self, dev: Device, k: str):
        if k == "online":
            return bool(dev.online)
        if k == "last_seen_s":
            return round(time.monotonic() - dev.last_seen, 1) if dev.last_seen else None
        return dev.m.get(k)

    def _publish(self, dev: Device) -> None:
        for p in self._points(dev.id):
            a = p.address
            v = self._metric(dev, a["metric"]) if "metric" in a else dev.fields.get(a["field"])
            if v is None:
                if "field" in a and dev.m["uplinks"]:
                    self.sink.value(p.tag_id, None, Q.UNCERTAIN, flags=["NOT_IN_UPLINK"])
                continue
            try:
                self.sink.value(p.tag_id, convert(v, p.data_type), Q.GOOD)
            except TypeError:
                self.sink.value(p.tag_id, None, Q.BAD_CONFIG_ERROR, flags=["TYPE_MISMATCH"])

    def _publish_gateway(self, gw: Gateway | None, eui: str) -> None:
        now = time.monotonic()
        off = self._acq().get("gateway_offline_s", 120)
        for p in self._points(f"gateway-{eui}"):
            k = p.address["metric"]
            if gw is None:
                v = False if k == "online" else None
            elif k == "online":
                v = bool(gw.last_seen and now - gw.last_seen < off)
            elif k == "last_seen_s":
                v = round(now - gw.last_seen, 1) if gw.last_seen else None
            else:
                v = gw.m.get(k)
            if v is None:
                continue
            try:
                self.sink.value(p.tag_id, convert(v, p.data_type), Q.GOOD)
            except TypeError:
                self.sink.value(p.tag_id, None, Q.BAD_CONFIG_ERROR, flags=["TYPE_MISMATCH"])

    async def _ticker(self) -> None:
        """Every scan: seconds since last seen, online / offline, gateway statistics."""
        while True:
            await asyncio.sleep(self._acq().get("default_scan_ms", 10000) / 1000)
            now = time.monotonic()
            for dev in self.devs.values():
                limit = dev.cfg.get("offline_after_s", self._acq().get("offline_after_s", 3600))
                if dev.last_seen and dev.online and now - dev.last_seen > limit:
                    dev.online = False
                    self.sink.event("lorawan.device_offline", "medium", f"LoRaWAN device {dev.id} has not sent for {int(now - dev.last_seen)} s",
                                    device=dev.id, attrs={"last_seen_s": int(now - dev.last_seen)})
                if dev.last_seen:
                    for p in self._points(dev.id):
                        if p.address.get("metric") in ("last_seen_s", "online"):
                            self.sink.value(p.tag_id, convert(self._metric(dev, p.address["metric"]), p.data_type), Q.GOOD)
                elif self.state == "connected":
                    for p in self._points(dev.id):
                        if p.address.get("metric") == "online":
                            self.sink.value(p.tag_id, convert(False, p.data_type), Q.UNCERTAIN, flags=["NOT_SEEN_YET"])
            for eui in {p.address["gateway"] for p in self.table.points.values() if "gateway" in p.address}:
                self._publish_gateway(self.gateways.get(eui.lower()), eui)

    # ---------------------------------------------------------------- admin operations
    async def test_connection(self, config: dict) -> dict:
        c = config["connection"]
        t0 = time.monotonic()
        entry: dict = {"id": "network-server" if c["source"] != "semtech_udp" else "packet-forwarder"}
        if c["source"] == "semtech_udp":
            u = c["semtech_udp"]
            if self.udp:
                entry.update(ok=True, info={"port": u.get("port", 1700), "gateways": sorted(self.gateways), **{k: v for k, v in self.stats.items() if v}})
            else:
                entry.update(ok=False, error={"code": "CONN_REFUSED", "message": f"the source is not running: start it to listen on udp/{u.get('port', 1700)}"})
            entry["latency_ms"] = round((time.monotonic() - t0) * 1000, 1)
            return {"devices": [entry]}
        seen: list[tuple[str, dict]] = []
        cli = None
        try:
            cli = self._client(config, lambda t, p, r: seen.append((t, p)))
            info = await cli.connect(config["acquisition"].get("request_timeout_ms", 10000) / 1000 if config.get("acquisition") else 10)
            codes = await cli.subscribe([(t, 0) for t in self._topics(config)], 10)
            if any(x >= 0x80 for x in codes):
                raise ConnectorError("AUTH_FAILED", "the broker refused the subscription")
            await asyncio.sleep(min(self._acq(config).get("listen_s", 3), 10))
            ups = [json.loads(p) for t, p in seen if t.endswith("/up")]
            euis = set()
            for u in ups:
                euis.add(((u.get("deviceInfo") or {}).get("devEui") or (u.get("end_device_ids") or {}).get("dev_eui") or "").lower())
            known = {d.get("dev_eui", "").lower() for d in self.devices_(config)}
            entry.update(ok=True, info={**info, "topics": ", ".join(self._topics(config)), "uplinks_heard": len(ups),
                                        "devices_heard": len(euis - {""}), "configured_heard": len(euis & known)})
        except ConnectorError as exc:
            entry.update(ok=False, error=exc.as_dict())
        except ValueError:
            entry.update(ok=False, error={"code": "PROTOCOL_ERROR", "message": "messages are not JSON: set the integration to JSON"})
        finally:
            if cli:
                await cli.close()
        entry["latency_ms"] = round((time.monotonic() - t0) * 1000, 1)
        return {"devices": [entry]}

    async def browse(self, args: dict) -> dict:
        cfg = args.get("config") or self.config
        if not cfg:
            raise ConnectorError("CFG_INVALID", "no configuration to browse")
        if self.config.get("connection") != cfg.get("connection"):
            return await (await self._view(cfg)).browse({**args, "config": cfg})
        path = str(args.get("path") or "")
        devs = {d["id"]: d for d in self.devices_(cfg)}
        if not path:
            items = [{"path": did, "name": f"{d.get('name') or did} ({d.get('dev_eui') or d.get('dev_addr')})", "kind": "folder", "has_children": True,
                      "info": {"uplinks": self.devs[did].m["uplinks"] if did in self.devs else 0}} for did, d in devs.items()]
            for eui, g in sorted(self.gateways.items()):
                items.append({"path": f"gateway/{eui}", "name": f"Gateway {eui}", "kind": "folder", "has_children": True,
                              "info": {"uplinks": g.m["uplinks"]}})
            for key, u in sorted(self.unknown.items(), key=lambda kv: -kv[1]["seen"])[:200]:
                label = u.get("name") or u.get("device_id") or key
                entry = {"id": "".join(ch if ch.isalnum() else "-" for ch in str(label).lower()).strip("-")[:40] or key}
                entry.update({"dev_eui": key} if len(key) == 16 else {"dev_addr": key})
                items.append({"path": f"heard/{key}", "name": f"{label} ({key}, not configured)", "kind": "object", "has_children": False,
                              "info": {k: v for k, v in u.items() if k != "seen" and v is not None}, "device_entry": entry})
            return {"items": items}
        if path.startswith("gateway/"):
            eui = path.split("/", 1)[1]
            g = self.gateways.get(eui)
            return {"items": [{"path": f"{path}/{k}", "name": k, "kind": "variable", "has_children": False, "address": {"gateway": eui, "metric": k},
                               "data_type": "bool" if k == "online" else "float" if k in ("ack_pct", "latitude", "longitude", "last_seen_s") else "int",
                               "info": {"sample": "" if not g or g.m.get(k) is None else str(g.m.get(k))}} for k in GATEWAY_METRICS]}
        if path not in devs:
            raise ConnectorError("ADDR_INVALID", f"no device '{path}'")
        dev = self.devs.get(path)
        items = []
        for k, v in sorted((dev.fields if dev else {}).items()):
            dt = "bool" if isinstance(v, bool) else "string" if isinstance(v, str) else "int" if isinstance(v, int) else "float"
            items.append({"path": f"{path}/field/{k}", "name": k, "kind": "variable", "has_children": False, "address": {"device": path, "field": k},
                          "data_type": dt, "info": {"sample": str(v).lower() if isinstance(v, bool) else str(v), "from": "payload"}})
        for k in DEVICE_METRICS:
            v = self._metric(dev, k) if dev else None
            items.append({"path": f"{path}/{k}", "name": k, "kind": "variable", "has_children": False, "address": {"device": path, "metric": k},
                          "data_type": "bool" if k in BOOL else "float" if k in ("rssi", "snr", "frequency_mhz", "loss_pct", "last_seen_s", "airtime_ms", "battery") else "int",
                          "info": {"sample": "" if v is None else str(v).lower() if isinstance(v, bool) else str(v), "from": "radio"}})
        if not (dev and dev.m["uplinks"]):
            items.insert(0, {"path": f"{path}/note", "name": "No uplink received yet: payload fields appear after the first one", "kind": "object", "has_children": False})
        return {"items": items}

    async def read_now(self, args: dict) -> dict:
        wanted = []
        for t in args.get("tag_ids") or []:
            p = self.table.points.get(t) if self.table else None
            if p is None:
                raise ConnectorError("POINT_NOT_FOUND", f"no point {t}")
            wanted.append((t, p.address, p.data_type))
        for a in args.get("addresses") or []:
            wanted.append((None, a["address"], a.get("data_type") or "float"))
        out = []
        for tag, a, dt in wanted:
            entry: dict = {"ts": now_iso()}
            try:
                if "gateway" in a:
                    g = self.gateways.get(a["gateway"].lower())
                    v = (bool(g) if a["metric"] == "online" else g.m.get(a["metric"]) if g else None)
                else:
                    dev = self.devs.get(a["device"])
                    v = None if dev is None else self._metric(dev, a["metric"]) if "metric" in a else dev.fields.get(a["field"])
                entry.update(v=convert(v, dt), q=Q.GOOD)
            except TypeError:
                entry.update(v=None, q=Q.UNCERTAIN, flags=["NOT_SEEN_YET"])
            entry.update({"t": tag} if tag else {"address": a})
            out.append(entry)
        return {"values": out}

    async def diagnostics(self) -> dict:
        return {**self.stats, "state": self.state, "devices": {d.id: {**d.m, "fields": len(d.fields), "online": d.online} for d in self.devs.values()},
                "gateways": {e: {**g.m, "last_seen_s": round(time.monotonic() - g.last_seen, 1) if g.last_seen else None} for e, g in self.gateways.items()},
                "unknown_devices": len(self.unknown), "mqtt_sent": sorted(set(self.client.sent)) if self.client else []}
