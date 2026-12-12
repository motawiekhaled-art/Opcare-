"""Bluetooth LE sensor connector (spec OSS-DAQ-CON-001 section 15.61), built on opcare_connector_sdk, Opcare's own MQTT
client and Opcare's own advertisement decoders: no BlueZ, bleak or BLE library.

BLE sensors (temperature / humidity tags, door and motion sensors, asset beacons) only advertise. Gateways near them
— Ruuvi Gateway, OpenMQTTGateway / Theengs Gateway, ESPHome or Shelly scripts — hear the advertisements and publish
them to an MQTT broker; the connector subscribes there and decodes the raw advertising data itself:

- `ruuvi_gateway`: `ruuvi/<gateway mac>/<tag mac>` JSON with the raw advertisement in `data`.
- `theengs`: OpenMQTTGateway / Theengs Gateway `.../BTtoMQTT/<mac>` JSON with `manufacturerdata`, `servicedata` and
  `servicedatauuid` (raw advertisement publishing on).
- `raw_json`: any JSON with a MAC, an RSSI and the advertisement as hex, by configurable keys (ESPHome
  `esp32_ble_tracker` automations, Shelly scripts, custom gateways).

Formats decoded: BTHome v2 (also AES-CCM encrypted, with the device's bindkey), Ruuvi data format 5, iBeacon and
Eddystone UID / URL / TLM. Per device: decoded fields, RSSI (strongest gateway over the last `rssi_window_s`),
nearest gateway, gateways hearing it, adverts, TX power, estimated distance, online and seconds since last seen.
Per gateway: online, adverts, devices heard. Devices heard but not configured are offered by browse.

Read-only (spec 12 rule 23): MQTT CONNECT, SUBSCRIBE, PINGREQ and acknowledgements only — never PUBLISH (no
gateway command); the connector never connects to a BLE device.
"""
from __future__ import annotations

import asyncio
import json
import re
import time

from opcare_connector_sdk import ALLOW, Connector, ConnectorError, PointTable, Q, ReadOnlyGuard, now_iso

from . import decoders as DEC
from . import packets as P
from .client import MqttClient, tls_context

DEVICE_METRICS = ["online", "last_seen_s", "rssi", "gateway", "gateways", "adverts", "tx_power", "distance_m", "format", "decode_errors"]
GATEWAY_METRICS = ["online", "last_seen_s", "adverts", "devices"]
STRING = {"gateway", "format"}
DEFAULT_TOPICS = {"ruuvi_gateway": "ruuvi/#", "theengs": "home/+/BTtoMQTT/#", "raw_json": "ble/#"}
MAC_RE = re.compile(r"^([0-9a-f]{2}:){5}[0-9a-f]{2}$")


def norm_mac(s) -> str | None:
    if not isinstance(s, str):
        return None
    h = re.sub(r"[^0-9a-fA-F]", "", s).lower()
    return ":".join(h[i:i + 2] for i in range(0, 12, 2)) if len(h) == 12 else None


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
    if isinstance(value, bool):
        return int(value) if data_type == "int" else float(value)
    if isinstance(value, (str, dict, list)):
        raise TypeError("not a number")
    return int(round(value)) if data_type == "int" else float(value)


def flatten(doc: dict, prefix: str = "") -> dict:
    out = {}
    for k, v in doc.items():
        if k.startswith("_"):
            continue
        if isinstance(v, dict):
            out.update(flatten(v, f"{prefix}{k}."))
        else:
            out[prefix + k] = v
    return out



class _NullSink:
    """Sink for a short look at a source that is not running (browse before saving): values and events are dropped."""
    def value(self, *a, **k): pass
    def event(self, *a, **k): pass
    def device_state(self, *a, **k): pass
    def device_ok(self, *a, **k): pass

class Device:
    def __init__(self, cfg: dict):
        self.cfg, self.id = cfg, cfg["id"]
        self.mac = norm_mac(cfg.get("mac"))
        ib = cfg.get("ibeacon") or {}
        self.beacon = f"{ib['uuid'].lower()}/{ib.get('major', '*')}/{ib.get('minor', '*')}" if ib.get("uuid") else None
        ed = cfg.get("eddystone") or {}
        self.uid = f"{ed['namespace'].lower()}/{ed.get('instance', '*').lower()}" if ed.get("namespace") else None
        self.fields: dict = {}
        self.heard: dict[str, tuple[float, int]] = {}         # gateway -> (monotonic time, rssi)
        self.m: dict = {"adverts": 0, "decode_errors": 0}
        self.last_seen: float | None = None
        self.online: bool | None = None
        self.last_counter: int | None = None


class BleConnector(Connector):
    type = "ble"
    version = "1.0.0"
    capabilities = {"browse": True, "read_now": True}

    def __init__(self):
        self.sink = None
        self.config: dict = {}
        self.table: PointTable | None = None
        self.devs: dict[str, Device] = {}
        self.by_mac: dict[str, Device] = {}
        self.learned: dict[str, Device] = {}
        self.gateways: dict[str, dict] = {}
        self.unknown: dict[str, dict] = {}
        self.keys: dict[str, bytes] = {}
        self.client: MqttClient | None = None
        self.task = self.tick = None
        self.state = "connecting"
        self.stats = {"messages": 0, "adverts": 0, "decode_errors": 0, "ignored": 0, "replays": 0}

    # ---------------------------------------------------------------- configuration
    def device_of(self, address: dict) -> str:
        return address["device"] if "device" in address else f"gateway-{address['gateway']}"

    def devices(self, config: dict) -> list[str]:
        gws = sorted({p["address"]["gateway"] for p in config.get("points", []) if "gateway" in p["address"]})
        return [d["id"] for d in config["connection"].get("devices", [])] + [f"gateway-{g}" for g in gws]

    async def validate(self, config: dict) -> list[str]:
        errs = []
        c = config["connection"]
        ids = {d["id"]: d for d in c.get("devices", [])}
        gw_ids = {g["id"] for g in c.get("gateways", [])}
        for d in ids.values():
            n = sum(1 for k in ("mac", "ibeacon", "eddystone") if d.get(k))
            if n != 1:
                errs.append(f"connection/devices/{d['id']}: give exactly one of mac, ibeacon or eddystone")
            if d.get("bindkey_ref") and d.get("decoder", "auto") not in ("auto", "bthome"):
                errs.append(f"connection/devices/{d['id']}: bindkey_ref is for BTHome devices")
            if d.get("bindkey_ref") and not d.get("mac"):
                errs.append(f"connection/devices/{d['id']}: encrypted BTHome needs the device's mac (it is part of the nonce)")
        for g in c.get("gateways", []):
            if g["kind"] == "raw_json" and not g.get("topic"):
                errs.append(f"connection/gateways/{g['id']}: raw_json needs its topic")
        seen = {}
        for p in config["points"]:
            a = p["address"]
            if "device" in a and a["device"] not in ids:
                errs.append(f"{p['tag_id']}: no device '{a['device']}' in the connection")
            if "gateway" in a and a["gateway"] not in gw_ids and not MAC_RE.match(str(a["gateway"]).lower()):
                errs.append(f"{p['tag_id']}: gateway '{a['gateway']}' is neither a configured gateway id nor a gateway MAC")
            if a.get("metric") in STRING and p["data_type"] != "string":
                errs.append(f"{p['tag_id']}: '{a['metric']}' is text: use data_type string")
            key = (a.get("device"), a.get("gateway"), a.get("metric"), a.get("field"), p["data_type"])
            if key in seen:
                errs.append(f"{p['tag_id']}: the same value is already tag {seen[key]}")
            seen[key] = p["tag_id"]
        return errs

    def _acq(self, config: dict | None = None) -> dict:
        return (config or self.config).get("acquisition") or {}

    def _blocked(self, request: str) -> None:
        if self.sink:
            self.sink.event("guard.blocked", "critical", f"Blocked BLE request {request}", attrs={"request": request})

    def _client(self, config: dict, on_message=None) -> MqttClient:
        c = config["connection"]
        tls = c.get("tls") or {}
        ctx = None
        if c["broker_url"].startswith("mqtts"):
            ctx = tls_context(self.secret(tls["ca_cert_ref"]) if tls.get("ca_cert_ref") else None, None, None, bool(tls.get("insecure_skip_verify")))
        return MqttClient(c["broker_url"], ReadOnlyGuard("ble", ALLOW["ble"], on_block=self._blocked),
                          P.V311 if c.get("protocol_version", "3.1.1") == "3.1.1" else P.V5, client_id=c.get("client_id"),
                          username=c.get("username"), password=self.secret(c["password_ref"]) if c.get("password_ref") else None,
                          keepalive=c.get("keepalive_s", 60), ssl_ctx=ctx, on_message=on_message)

    def _topics(self, config: dict) -> list[tuple[str, dict]]:
        return [(g.get("topic") or DEFAULT_TOPICS[g["kind"]], g) for g in config["connection"].get("gateways", [])]

    # ---------------------------------------------------------------- lifecycle
    async def start(self, config: dict, table: PointTable, sink) -> None:
        self.sink, self.config, self.table = sink, config, table
        self._setup(config)
        self.task = asyncio.create_task(self._run())
        self.tick = asyncio.create_task(self._ticker())

    def _setup(self, config: dict) -> None:
        self.devs = {d["id"]: Device(d) for d in config["connection"].get("devices", [])}
        self.by_mac = {d.mac: d for d in self.devs.values() if d.mac}
        self.learned = {}
        self.keys = {}
        for d in self.devs.values():
            if d.cfg.get("bindkey_ref"):
                try:
                    k = bytes.fromhex(self.secret(d.cfg["bindkey_ref"]).strip())
                except ValueError:
                    k = b""
                if len(k) != 16:
                    raise ConnectorError("CFG_INVALID", f"device {d.id}: a BTHome bindkey is 16 bytes (32 hex characters)")
                self.keys[d.id] = k

    async def _view(self, cfg: dict) -> "BleConnector":
        """A short look at a source that is not running (browse before saving): what the gateways publish in `listen_s`."""
        v = BleConnector()
        v.secrets_dir, v.data_dir = getattr(self, "secrets_dir", None), getattr(self, "data_dir", None)
        v.config, v.sink, v.state = cfg, _NullSink(), "connected"
        v.table = PointTable(cfg, v.device_of)
        v._setup(cfg)
        msgs: list = []
        cli = v._client(cfg, lambda t, p, r: msgs.append((t, p, r)))
        try:
            await cli.connect(10)
            await cli.subscribe([(t, 0) for t, _ in v._topics(cfg)], 10)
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

    def _points(self, device: str) -> list:
        return [p for p in self.table.points.values() if self.device_of(p.address) == device]

    def _set_state(self, state: str, exc: ConnectorError | None = None) -> None:
        if state != self.state:
            self.state = state
            for d in self.devices(self.config):
                self.sink.device_state(d, state, exc)
            if state == "connected":
                for d in self.devices(self.config):
                    self.sink.device_ok(d)

    async def _run(self) -> None:
        delay = 2.0
        timeout = self._acq().get("request_timeout_ms", 10000) / 1000
        while True:
            try:
                self.client = self._client(self.config, self._on_message)
                await self.client.connect(timeout)
                codes = await self.client.subscribe([(t, 0) for t, _ in self._topics(self.config)], timeout)
                if any(x >= 0x80 for x in codes):
                    raise ConnectorError("AUTH_FAILED", "the broker refused a subscription")
                self._set_state("connected")
                delay = 2.0
                await self.client.closed.wait()
                raise self.client.close_reason or ConnectorError("CONN_CLOSED", "connection to the broker lost")
            except ConnectorError as exc:
                self._set_state("unreachable", exc)
                auth = exc.code == "AUTH_FAILED"
                for p in self.table.points.values():
                    if p.address.get("metric") not in ("last_seen_s", "adverts", "decode_errors"):
                        self.sink.value(p.tag_id, None, Q.BAD if auth else Q.BAD_COMM_FAILURE, flags=["AUTH"] if auth else [])
            finally:
                if self.client:
                    await self.client.close()
            await asyncio.sleep(delay)
            delay = min(delay * 2, 60.0)

    # ---------------------------------------------------------------- gateway messages
    def _gateway_for(self, topic: str) -> dict | None:
        for t, g in self._topics(self.config):
            if P.topic_matches(t, topic):
                return g
        return None

    def _on_message(self, topic: str, payload: bytes, retain: bool) -> None:
        self.stats["messages"] += 1
        if retain:
            return                                                 # an old advertisement is not a reading
        g = self._gateway_for(topic)
        if g is None:
            return
        try:
            doc = json.loads(payload.decode("utf-8"))
        except (UnicodeDecodeError, ValueError):
            self.stats["ignored"] += 1
            return
        if not isinstance(doc, dict):
            self.stats["ignored"] += 1
            return
        parts = topic.split("/")
        try:
            if g["kind"] == "ruuvi_gateway":
                if "data" not in doc:                              # gateway status messages share the prefix
                    self.stats["ignored"] += 1
                    return
                gw = norm_mac(doc.get("gw_mac")) or (norm_mac(parts[1]) if len(parts) > 2 else g["id"])
                mac = norm_mac(parts[-1]) or norm_mac(doc.get("mac"))
                adv = bytes.fromhex(doc["data"])
                rssi = doc.get("rssi")
            elif g["kind"] == "theengs":
                gw = parts[parts.index("BTtoMQTT") - 1] if "BTtoMQTT" in parts else g["id"]
                mac = norm_mac(doc.get("id")) or norm_mac(doc.get("mac"))
                adv = b""
                if doc.get("manufacturerdata"):
                    m = bytes.fromhex(doc["manufacturerdata"])
                    adv += bytes([len(m) + 1, 0xFF]) + m
                if doc.get("servicedata") and doc.get("servicedatauuid"):
                    s = bytes.fromhex(doc["servicedata"])
                    u = int(str(doc["servicedatauuid"]), 16)
                    adv += bytes([len(s) + 3, 0x16]) + u.to_bytes(2, "little") + s
                if not adv:
                    self.stats["ignored"] += 1                       # no raw data (turn on raw advertisement publishing)
                    return
                rssi = doc.get("rssi")
            else:
                gw = str(doc.get(g.get("gateway_field", "gateway")) or g["id"])
                mac = norm_mac(doc.get(g.get("mac_field", "mac")))
                adv = bytes.fromhex(str(doc.get(g.get("data_field", "data")) or ""))
                rssi = doc.get(g.get("rssi_field", "rssi"))
        except (ValueError, KeyError, TypeError):
            self.stats["decode_errors"] += 1
            return
        self._advert(str(gw).lower(), g["id"], mac, adv, rssi if isinstance(rssi, (int, float)) else None)

    def _advert(self, gw: str, gw_cfg: str, mac: str | None, adv: bytes, rssi) -> None:
        self.stats["adverts"] += 1
        now = time.monotonic()
        gstat = self.gateways.setdefault(gw, {"adverts": 0, "macs": set(), "config_id": gw_cfg})
        gstat["adverts"] += 1
        gstat["last_seen"] = now
        if mac:
            gstat["macs"].add(mac)
        try:
            ad = DEC.parse_ad(adv)
        except DEC.DecodeError:
            self.stats["decode_errors"] += 1
            return
        dev = self.by_mac.get(mac) if mac else None
        fmt, fields = None, {}
        try:
            if dev is not None:
                fmt, fields = DEC.decode(ad, mac, self.keys.get(dev.id), dev.cfg.get("decoder", "auto"))
            else:
                fmt, fields = DEC.decode(ad, mac, None)
        except DEC.DecodeError as e:
            if dev is not None:
                dev.m["decode_errors"] += 1
            if dev is None and "bindkey" in str(e):
                fmt, fields = "bthome", {"_encrypted": True}
            else:
                self.stats["decode_errors"] += 1
                if dev is None:
                    return
        if dev is None and mac in self.learned:
            dev = self.learned[mac]                                # an Eddystone TLM / URL frame from a device known by its UID
        if dev is None:
            if fmt == "ibeacon":
                dev = next((d for d in self.devs.values() if d.beacon and self._beacon_match(d.beacon, fields)), None)
            elif fmt == "eddystone" and fields.get("frame") == "uid":
                dev = next((d for d in self.devs.values() if d.uid and self._uid_match(d.uid, fields)), None)
                if dev is not None and mac:
                    self.learned[mac] = dev
                    self.unknown.pop(mac, None)
        if dev is None:
            key = (f"{fields['uuid']}/{fields['major']}/{fields['minor']}" if fmt == "ibeacon" else
                   f"{fields['namespace']}/{fields['instance']}" if fmt == "eddystone" and fields.get("frame") == "uid" else mac)
            if key and (fmt or ad.get("name")):
                if key not in self.unknown and len(self.unknown) > 2000:
                    for k in sorted(self.unknown, key=lambda k: self.unknown[k]["seen"])[:500]:
                        del self.unknown[k]
                self.unknown[key] = {"mac": mac, "format": fmt, "name": ad.get("name"), "rssi": rssi, "gateway": gw, "seen": now,
                                     **({k: fields[k] for k in ("uuid", "major", "minor", "namespace", "instance") if k in fields})}
            return
        counter = fields.get("_counter")
        if counter is not None and dev.last_counter is not None and counter <= dev.last_counter and dev.last_counter - counter < 1000:
            self.stats["replays"] += 1                             # an encrypted frame already seen (other gateway or replay)
            dev.heard[gw] = (now, rssi if rssi is not None else -127)
            return
        if counter is not None:
            dev.last_counter = counter
        dev.m["adverts"] += 1
        if fmt:
            dev.m["format"] = fmt
        dev.fields.update(flatten(fields))
        if rssi is not None:
            dev.heard[gw] = (now, rssi)
        if ad.get("tx_power") is not None and "tx_power" not in fields:
            dev.fields.setdefault("tx_power", ad["tx_power"])
        if dev.online is False:
            self.sink.event("ble.device_online", "info", f"BLE device {dev.id} is heard again", device=dev.id)
        dev.online = True
        dev.last_seen = now
        self._publish(dev)

    @staticmethod
    def _beacon_match(want: str, f: dict) -> bool:
        u, ma, mi = want.split("/")
        return u == f["uuid"] and ma in ("*", str(f["major"])) and mi in ("*", str(f["minor"]))

    @staticmethod
    def _uid_match(want: str, f: dict) -> bool:
        ns, inst = want.split("/")
        return ns == f["namespace"] and inst in ("*", f["instance"])

    # ---------------------------------------------------------------- values
    def _window(self, dev: Device) -> dict[str, int]:
        w = self._acq().get("rssi_window_s", 30)
        now = time.monotonic()
        return {g: r for g, (t, r) in dev.heard.items() if now - t <= w}

    def _gw_name(self, gw: str) -> str:
        names = {g.get("mac", "").lower(): g["id"] for g in self.config["connection"].get("gateways", []) if g.get("mac")}
        return names.get(gw, gw)

    def _metric(self, dev: Device, k: str):
        if k == "online":
            return bool(dev.online)
        if k == "last_seen_s":
            return round(time.monotonic() - dev.last_seen, 1) if dev.last_seen else None
        if k in ("adverts", "decode_errors", "format"):
            return dev.m.get(k)
        win = self._window(dev)
        if k == "gateways":
            return len(win)
        if not win:
            return None
        best = max(win, key=win.get)
        if k == "rssi":
            return win[best]
        if k == "gateway":
            return self._gw_name(best)
        tx = dev.fields.get("tx_power")
        if k == "tx_power":
            return tx
        if k == "distance_m":
            if tx is None:
                return None
            n = self._acq().get("path_loss_exponent", 2.0)
            return round(10 ** ((tx - win[best]) / (10 * n)), 2)
        return None

    def _publish(self, dev: Device) -> None:
        for p in self._points(dev.id):
            a = p.address
            v = self._metric(dev, a["metric"]) if "metric" in a else dev.fields.get(a["field"])
            if v is None:
                if "field" in a and dev.m["adverts"] and dev.m.get("format") not in (None, "eddystone"):
                    self.sink.value(p.tag_id, None, Q.UNCERTAIN, flags=["NOT_IN_ADVERT"])
                continue
            try:
                self.sink.value(p.tag_id, convert(v, p.data_type), Q.GOOD)
            except TypeError:
                self.sink.value(p.tag_id, None, Q.BAD_CONFIG_ERROR, flags=["TYPE_MISMATCH"])

    def _gateway_key(self, name: str) -> str:
        for g in self.config["connection"].get("gateways", []):
            if g["id"] == name and g.get("mac"):
                return g["mac"].lower()
        return name.lower()

    def _gw_metric(self, name: str, k: str):
        g = self.gateways.get(self._gateway_key(name))
        if g is None:
            g = next((x for key, x in self.gateways.items() if x.get("config_id") == name and not norm_mac(key)), None)
        off = self._acq().get("gateway_offline_s", 120)
        if k == "online":
            return bool(g and time.monotonic() - g["last_seen"] < off)
        if g is None:
            return None
        if k == "last_seen_s":
            return round(time.monotonic() - g["last_seen"], 1)
        if k == "devices":
            return len(g["macs"])
        return g.get(k)

    async def _ticker(self) -> None:
        while True:
            await asyncio.sleep(self._acq().get("default_scan_ms", 10000) / 1000)
            now = time.monotonic()
            for dev in self.devs.values():
                limit = dev.cfg.get("offline_after_s", self._acq().get("offline_after_s", 300))
                if dev.last_seen and dev.online and now - dev.last_seen > limit:
                    dev.online = False
                    self.sink.event("ble.device_offline", "medium", f"BLE device {dev.id} has not been heard for {int(now - dev.last_seen)} s",
                                    device=dev.id)
                for p in self._points(dev.id):
                    m = p.address.get("metric")
                    if m in ("online", "last_seen_s", "rssi", "gateway", "gateways", "distance_m"):
                        v = self._metric(dev, m)
                        if v is not None:
                            self.sink.value(p.tag_id, convert(v, p.data_type), Q.GOOD)
                        elif m == "online" and self.state == "connected":
                            self.sink.value(p.tag_id, convert(False, p.data_type), Q.UNCERTAIN, flags=["NOT_SEEN_YET"])
            for p in self.table.points.values():
                if "gateway" in p.address:
                    v = self._gw_metric(p.address["gateway"], p.address["metric"])
                    if v is not None:
                        self.sink.value(p.tag_id, convert(v, p.data_type), Q.GOOD)

    # ---------------------------------------------------------------- admin operations
    async def test_connection(self, config: dict) -> dict:
        t0 = time.monotonic()
        entry: dict = {"id": "broker"}
        heard: list[tuple[str, bytes]] = []
        cli = None
        try:
            cli = self._client(config, lambda t, p, r: heard.append((t, p)))
            info = await cli.connect(10)
            codes = await cli.subscribe([(t, 0) for t, _ in self._topics(config)], 10)
            if any(x >= 0x80 for x in codes):
                raise ConnectorError("AUTH_FAILED", "the broker refused a subscription")
            await asyncio.sleep(min(self._acq(config).get("listen_s", 3), 10))
            entry.update(ok=True, info={**info, "topics": ", ".join(t for t, _ in self._topics(config)), "messages_heard": len(heard)})
        except ConnectorError as exc:
            entry.update(ok=False, error=exc.as_dict())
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
        devs = {d["id"]: d for d in cfg["connection"].get("devices", [])}
        if not path:
            items = [{"path": did, "name": d.get("name") or did, "kind": "folder", "has_children": True,
                      "info": {"format": (self.devs[did].m.get("format") if did in self.devs else None) or ""}} for did, d in devs.items()]
            for gw, g in sorted(self.gateways.items()):
                items.append({"path": f"gateway/{gw}", "name": f"Gateway {self._gw_name(gw)}", "kind": "folder", "has_children": True,
                              "info": {"adverts": g["adverts"], "devices": len(g["macs"])}})
            for key, u in sorted(self.unknown.items(), key=lambda kv: (kv[1]["format"] is None, -(kv[1]["rssi"] or -127)))[:300]:
                label = u.get("name") or (f"iBeacon {u['major']}/{u['minor']}" if u["format"] == "ibeacon" else key)
                entry = {"id": "".join(ch if ch.isalnum() else "-" for ch in str(label).lower()).strip("-")[:40] or "device"}
                if u["format"] == "ibeacon":
                    entry["ibeacon"] = {"uuid": u["uuid"], "major": u["major"], "minor": u["minor"]}
                elif u["format"] == "eddystone" and u.get("namespace"):
                    entry["eddystone"] = {"namespace": u["namespace"], "instance": u["instance"]}
                else:
                    entry["mac"] = u["mac"]
                items.append({"path": f"heard/{key}", "name": f"{label} ({u['format'] or 'unknown format'}, not configured)", "kind": "object",
                              "has_children": False, "device_entry": entry,
                              "info": {k: v for k, v in u.items() if k != "seen" and v is not None and not isinstance(v, dict)}})
            return {"items": items}
        if path.startswith("gateway/"):
            gw = path.split("/", 1)[1]
            name = self._gw_name(gw)
            return {"items": [{"path": f"{path}/{k}", "name": k, "kind": "variable", "has_children": False, "address": {"gateway": name, "metric": k},
                               "data_type": "bool" if k == "online" else "float" if k == "last_seen_s" else "int"} for k in GATEWAY_METRICS]}
        if path not in devs:
            raise ConnectorError("ADDR_INVALID", f"no device '{path}'")
        dev = self.devs.get(path)
        items = []
        for k, v in sorted((dev.fields if dev else {}).items()):
            dt = "bool" if isinstance(v, bool) else "string" if isinstance(v, str) else "int" if isinstance(v, int) else "float"
            items.append({"path": f"{path}/field/{k}", "name": k, "kind": "variable", "has_children": False, "address": {"device": path, "field": k},
                          "data_type": dt, "info": {"sample": str(v).lower() if isinstance(v, bool) else str(v), "from": dev.m.get("format") or ""}})
        for k in DEVICE_METRICS:
            v = self._metric(dev, k) if dev else None
            items.append({"path": f"{path}/{k}", "name": k, "kind": "variable", "has_children": False, "address": {"device": path, "metric": k},
                          "data_type": "bool" if k == "online" else "string" if k in STRING else "int" if k in ("gateways", "adverts", "decode_errors", "tx_power") else "float",
                          "info": {"sample": "" if v is None else str(v).lower() if isinstance(v, bool) else str(v)}})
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
                    v = self._gw_metric(a["gateway"], a["metric"])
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
        return {**self.stats, "state": self.state, "unknown_devices": len(self.unknown),
                "gateways": {g: {"adverts": x["adverts"], "devices": len(x["macs"])} for g, x in self.gateways.items()},
                "devices": {d.id: {**d.m, "fields": len(d.fields), "online": d.online} for d in self.devs.values()},
                "mqtt_sent": sorted(set(self.client.sent)) if self.client else []}
