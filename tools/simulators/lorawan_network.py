"""Simulated LoRaWAN network for tests and the demo:

- `LoraDevice`: an end device with session keys, frame counter and a Cayenne LPP payload (temperature, humidity,
  battery voltage) — it can skip frame counters (lost uplinks) and rejoin.
- `ChirpStackFeed` / `TtsFeed`: what ChirpStack v4 and The Things Stack publish on their MQTT integrations (JSON
  uplink, join and status events), injected into tools/simulators/mqtt_broker.py.
- `PacketForwarder`: a gateway speaking the Semtech UDP protocol (PUSH_DATA with real, encrypted PHYPayloads and
  statistics, PULL_DATA keep-alives) to a network server address — the connector, or ChirpStack's gateway bridge.

Run on its own (packet forwarder towards udp/1700):  python tools/simulators/lorawan_network.py --server 127.0.0.1:1700
"""
from __future__ import annotations

import argparse
import asyncio
import base64
import json
import math
import pathlib
import random
import struct
import sys
import time
from datetime import datetime, timezone

HERE = pathlib.Path(__file__).resolve().parent
for p in (HERE.parents[1] / "connectors" / "lorawan", HERE.parents[1] / "connectors" / "sdk-python"):
    if str(p) not in sys.path:
        sys.path.insert(0, str(p))

from lorawan_connector import phy as L  # noqa: E402


def cayenne(temp: float, hum: float, volts: float) -> bytes:
    return (bytes([1, 103]) + struct.pack(">h", round(temp * 10)) + bytes([2, 104, round(hum * 2)])
            + bytes([3, 116]) + struct.pack(">H", round(volts * 100)))


class LoraDevice:
    def __init__(self, name: str, dev_eui: str, dev_addr: str, nwk_s_key: str, app_s_key: str, *, fport: int = 2, base_temp: float = 22.0,
                 rssi: int = -95, snr: float = 6.0, sf: int = 9):
        self.name, self.dev_eui, self.dev_addr = name, dev_eui.lower(), dev_addr.lower()
        self.nwk, self.app = bytes.fromhex(nwk_s_key), bytes.fromhex(app_s_key)
        self.fport, self.base_temp, self.rssi, self.snr, self.sf = fport, base_temp, rssi, snr, sf
        self.fcnt = 0
        self.t0 = time.monotonic()

    def reading(self) -> tuple[float, float, float]:
        t = time.monotonic() - self.t0
        return round(self.base_temp + 1.5 * math.sin(t / 60), 1), round(45 + 10 * math.sin(t / 90)) * 1.0, 3.6

    def payload(self) -> bytes:
        self.last = self.reading()
        return cayenne(*self.last)

    def frame(self, skip: int = 0) -> tuple[bytes, int, bytes]:
        """(PHYPayload, fcnt, plain payload); skip frame counters to simulate lost uplinks."""
        self.fcnt += skip
        data = self.payload()
        phy = L.build_data_up(int(self.dev_addr, 16), self.fcnt, self.fport, data, self.nwk, self.app)
        fc = self.fcnt
        self.fcnt += 1
        return phy, fc, data

    def lpp_object(self) -> dict:
        t, h, v = getattr(self, "last", None) or self.reading()
        return {"temperatureSensor": {"1": t}, "humiditySensor": {"2": h}, "analogInput": {"3": v}}


def _now() -> str:
    return datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")


class ChirpStackFeed:
    """ChirpStack v4 MQTT integration events (JSON marshaler) for application `app_id`."""

    def __init__(self, broker, app_id: str = "4f6c7a2e-1b9d-4c6a-9f00-0000000000a1", gateways: tuple = ("0016c001ff10a235", "0016c001ff10a236")):
        self.broker, self.app_id, self.gateways = broker, app_id, gateways

    def info(self, d: LoraDevice) -> dict:
        return {"tenantId": "52f14cd4-c6f1-4fbd-8f87-4025e1d49242", "tenantName": "Opcare", "applicationId": self.app_id,
                "applicationName": "site-sensors", "deviceProfileId": "a3a8c3a4-0000-4000-8000-000000000001", "deviceProfileName": "LPP sensor",
                "deviceName": d.name, "devEui": d.dev_eui, "tags": {}}

    def uplink(self, d: LoraDevice, skip: int = 0, gateways: int = 2) -> dict:
        phy, fcnt, data = d.frame(skip)
        rx = [{"gatewayId": g, "uplinkId": random.randint(1, 65535), "rssi": d.rssi - 7 * i, "snr": round(d.snr - 2.5 * i, 1), "channel": 2,
               "location": {}, "context": base64.b64encode(b"ctx").decode(), "metadata": {"region_config_id": "eu868"}}
              for i, g in enumerate(self.gateways[:gateways])]
        m = {"deduplicationId": f"{random.getrandbits(64):016x}", "time": _now(), "deviceInfo": self.info(d), "devAddr": d.dev_addr, "adr": True,
             "dr": 12 - d.sf, "fCnt": fcnt, "fPort": d.fport, "confirmed": False, "data": base64.b64encode(data).decode(), "object": d.lpp_object(),
             "rxInfo": rx, "txInfo": {"frequency": 868300000, "modulation": {"lora": {"bandwidth": 125000, "spreadingFactor": d.sf, "codeRate": "CR_4_5"}}}}
        self.broker.publish(f"application/{self.app_id}/device/{d.dev_eui}/event/up", json.dumps(m))
        return m

    def join(self, d: LoraDevice) -> None:
        d.fcnt = 0
        self.broker.publish(f"application/{self.app_id}/device/{d.dev_eui}/event/join",
                            json.dumps({"deduplicationId": "x", "time": _now(), "deviceInfo": self.info(d), "devAddr": d.dev_addr}))

    def status(self, d: LoraDevice, battery: float = 87.5, margin: int = 9) -> None:
        self.broker.publish(f"application/{self.app_id}/device/{d.dev_eui}/event/status",
                            json.dumps({"deduplicationId": "y", "time": _now(), "deviceInfo": self.info(d), "margin": margin,
                                        "externalPowerSource": False, "batteryLevelUnavailable": False, "batteryLevel": battery}))


class TtsFeed:
    """The Things Stack v3 MQTT events for `app@tenant`."""

    def __init__(self, broker, app: str = "site-sensors", tenant: str = "ttn"):
        self.broker, self.app, self.tenant = broker, app, tenant

    def ids(self, d: LoraDevice) -> dict:
        return {"device_id": d.name, "application_ids": {"application_id": self.app}, "dev_eui": d.dev_eui.upper(), "dev_addr": d.dev_addr.upper()}

    def uplink(self, d: LoraDevice, skip: int = 0) -> dict:
        phy, fcnt, data = d.frame(skip)
        t, h, v = d.last
        m = {"end_device_ids": self.ids(d), "correlation_ids": ["as:up:01H"], "received_at": _now(),
             "uplink_message": {"session_key_id": "AYk=", "f_port": d.fport, "f_cnt": fcnt, "frm_payload": base64.b64encode(data).decode(),
                                "decoded_payload": {"temperature_1": t, "relative_humidity_2": h, "analog_in_3": v},
                                "rx_metadata": [{"gateway_ids": {"gateway_id": "opcare-gw-1", "eui": "0016C001FF10A235"}, "time": _now(),
                                                 "rssi": d.rssi, "channel_rssi": d.rssi, "snr": d.snr, "uplink_token": "eyJn"}],
                                "settings": {"data_rate": {"lora": {"bandwidth": 125000, "spreading_factor": d.sf, "coding_rate": "4/5"}},
                                             "frequency": "868100000", "timestamp": 1234},
                                "received_at": _now(), "consumed_airtime": "0.185344s", "network_ids": {"net_id": "000013"}}}
        self.broker.publish(f"v3/{self.app}@{self.tenant}/devices/{d.name}/up", json.dumps(m))
        return m

    def join(self, d: LoraDevice) -> None:
        d.fcnt = 0
        self.broker.publish(f"v3/{self.app}@{self.tenant}/devices/{d.name}/join",
                            json.dumps({"end_device_ids": self.ids(d), "received_at": _now(), "join_accept": {"session_key_id": "AYk="}}))


class PacketForwarder(asyncio.DatagramProtocol):
    """A Semtech UDP packet forwarder (protocol version 2)."""

    def __init__(self, server: tuple[str, int], gateway_eui: str = "0016c001ff10a235", bind: str = "127.0.0.1"):
        self.server, self.eui, self.bind = server, gateway_eui.lower(), bind
        self.transport = None
        self.token = random.getrandbits(16)
        self.acks: dict[int, int] = {}            # ack type -> count
        self.other: list[bytes] = []              # anything that is not an ACK (a downlink would land here)
        self.counters = {"rxnb": 0, "rxok": 0, "rxfw": 0, "dwnb": 0, "txnb": 0}

    async def start(self) -> "PacketForwarder":
        self.transport, _ = await asyncio.get_running_loop().create_datagram_endpoint(lambda: self, local_addr=(self.bind, 0))
        return self

    def close(self) -> None:
        if self.transport:
            self.transport.close()

    def datagram_received(self, data: bytes, addr) -> None:
        if len(data) == 4 and data[3] in (L.PUSH_ACK, L.PULL_ACK):
            self.acks[data[3]] = self.acks.get(data[3], 0) + 1
        else:
            self.other.append(data)

    def _send(self, pkt: bytes) -> None:
        self.token = (self.token + 1) & 0xFFFF
        self.transport.sendto(pkt[:1] + struct.pack(">H", self.token) + pkt[3:], self.server)

    def uplink(self, d: LoraDevice, skip: int = 0, rssi: int | None = None) -> int:
        phy, fcnt, _ = d.frame(skip)
        self.counters["rxnb"] += 1
        self.counters["rxok"] += 1
        self.counters["rxfw"] += 1
        self._send(L.push_data(self.eui, [L.rxpk(phy, rssi or d.rssi, d.snr, 868.3, d.sf, tmst=int(time.monotonic() * 1e6) & 0xFFFFFFFF)]))
        return fcnt

    def join_request(self, dev_eui: str, join_eui: str = "70b3d57ed0000000", app_key: bytes = bytes(16)) -> None:
        phy = L.build_join_request(join_eui, dev_eui, random.getrandbits(16), app_key)
        self._send(L.push_data(self.eui, [L.rxpk(phy, -101, 3.2, 868.1, 10)]))

    def stat(self) -> None:
        self._send(L.push_data(self.eui, stat={"time": datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S GMT"), "lati": 30.0444, "long": 31.2357,
                                               "alti": 23, **self.counters, "ackr": 100.0}))

    def pull(self) -> None:
        self._send(bytes([2, 0, 0, L.PULL_DATA]) + bytes.fromhex(self.eui))


async def _main() -> None:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--server", default="127.0.0.1:1700")
    ap.add_argument("--every", type=float, default=10.0)
    a = ap.parse_args()
    host, _, port = a.server.rpartition(":")
    gw = await PacketForwarder((host, int(port))).start()
    devs = [LoraDevice("cold-room-1", "70b3d57ed0050a01", "26011f01", "00" * 15 + "01", "00" * 15 + "02"),
            LoraDevice("tank-level-2", "70b3d57ed0050a02", "26011f02", "00" * 15 + "03", "00" * 15 + "04", base_temp=28, rssi=-112, sf=11)]
    print(f"packet forwarder {gw.eui} -> {a.server}", flush=True)
    n = 0
    while True:
        for d in devs:
            gw.uplink(d)
        if n % 3 == 0:
            gw.stat()
            gw.pull()
        n += 1
        await asyncio.sleep(a.every)


if __name__ == "__main__":
    try:
        asyncio.run(_main())
    except KeyboardInterrupt:
        pass
