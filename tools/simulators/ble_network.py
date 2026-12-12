"""Simulated Bluetooth LE sensors and gateways for tests and the demo.

Sensors build real advertising data:
- `BthomeSensor`: BTHome v2 temperature / humidity / battery (or door / motion), plain or AES-CCM encrypted with a bindkey;
- `RuuviTag`: Ruuvi data format 5 (temperature, humidity, pressure, acceleration, battery, movement, sequence);
- `IBeacon`: an asset tag sending Apple iBeacon frames;
- `Eddystone`: UID and TLM frames.

Gateways publish what they hear into tools/simulators/mqtt_broker.py as the real ones do:
- `RuuviGateway`: `ruuvi/<gw mac>/<tag mac>` with the raw advertisement in `data`;
- `TheengsGateway`: `home/<gateway>/BTtoMQTT/<MAC>` with `manufacturerdata` / `servicedata` (raw publishing on);
- `RawGateway`: `<prefix>/<gateway>` with {"mac", "rssi", "data"} (ESPHome or Shelly script style).

Run on its own:  python tools/simulators/ble_network.py --mqtt-port 1883
"""
from __future__ import annotations

import argparse
import asyncio
import json
import math
import pathlib
import struct
import sys
import time

from cryptography.hazmat.primitives.ciphers.aead import AESCCM

HERE = pathlib.Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parents[1] / "connectors" / "ble"))
sys.path.insert(0, str(HERE.parents[1] / "connectors" / "sdk-python"))
sys.path.insert(0, str(HERE))

from ble_connector import decoders as D  # noqa: E402


def bthome_encrypt(mac: str, key: bytes, objects: bytes, counter: int, info: int = 0x41) -> bytes:
    """BTHome v2 service data, encrypted: info byte, ciphertext, counter (LE), 4-byte MIC."""
    c = struct.pack("<I", counter)
    nonce = bytes.fromhex(mac.replace(":", "")) + struct.pack("<H", D.BTHOME_UUID) + bytes([info]) + c
    sealed = AESCCM(key, tag_length=4).encrypt(nonce, objects, None)
    return bytes([info]) + sealed[:-4] + c + sealed[-4:]


class Sensor:
    mac = "00:00:00:00:00:00"
    rssi = -70
    t0 = time.monotonic()

    def t(self) -> float:
        return time.monotonic() - self.t0


class BthomeSensor(Sensor):
    def __init__(self, mac: str, name: str = "BTHome", kind: str = "climate", bindkey: str | None = None, base_temp: float = 4.0, rssi: int = -68):
        self.mac, self.name, self.kind, self.rssi, self.base = mac.lower(), name, kind, rssi, base_temp
        self.key = bytes.fromhex(bindkey) if bindkey else None
        self.packet = 0
        self.counter = 1000
        self.door_open = False

    def reading(self) -> dict:
        if self.kind == "door":
            return {"battery": 97, "door": self.door_open}
        return {"battery": 88, "temperature": round(self.base + 0.6 * math.sin(self.t() / 40), 2), "humidity": round(78 + 4 * math.sin(self.t() / 60), 2)}

    def objects(self) -> bytes:
        r = self.last = self.reading()
        self.packet = (self.packet + 1) % 256
        out = bytes([0x00, self.packet, 0x01, r["battery"]])
        if self.kind == "door":
            return out + bytes([0x1A, 1 if r["door"] else 0])
        return out + bytes([0x02]) + struct.pack("<h", round(r["temperature"] * 100)) + bytes([0x03]) + struct.pack("<H", round(r["humidity"] * 100))

    def advert(self) -> bytes:
        obj = self.objects()
        if self.key:
            self.counter += 1
            sd = bthome_encrypt(self.mac, self.key, obj, self.counter)
        else:
            sd = bytes([0x40]) + obj
        return D.build_ad(service_data={D.BTHOME_UUID: sd}, name=self.name)


class RuuviTag(Sensor):
    def __init__(self, mac: str, base_temp: float = 21.0, rssi: int = -74):
        self.mac, self.base, self.rssi = mac.lower(), base_temp, rssi
        self.seq = 0
        self.moves = 3

    def reading(self) -> dict:
        return {"temperature": round(round((self.base + 0.5 * math.sin(self.t() / 50)) / 0.005) * 0.005, 3), "humidity": 41.5, "pressure": 1009.87,
                "acceleration_z": 1.002, "battery_voltage": 2.995, "tx_power": 4, "movement_counter": self.moves}

    def advert(self) -> bytes:
        r = self.last = self.reading()
        self.seq = (self.seq + 1) % 65535
        power = ((round(r["battery_voltage"] * 1000) - 1600) << 5) | ((r["tx_power"] + 40) // 2)
        m = bytes([5]) + struct.pack(">hHHhhhHBH", round(r["temperature"] / 0.005), round(r["humidity"] / 0.0025), round(r["pressure"] * 100) - 50000,
                                    12, -8, round(r["acceleration_z"] * 1000), power, r["movement_counter"], self.seq)
        m += bytes.fromhex(self.mac.replace(":", ""))
        return D.build_ad(manufacturer={D.RUUVI_ID: m})


class IBeacon(Sensor):
    def __init__(self, mac: str, uuid: str, major: int, minor: int, tx: int = -59, rssi: int = -66):
        self.mac, self.uuid, self.major, self.minor, self.tx, self.rssi = mac.lower(), uuid, major, minor, tx, rssi

    def advert(self) -> bytes:
        m = b"\x02\x15" + bytes.fromhex(self.uuid.replace("-", "")) + struct.pack(">HHb", self.major, self.minor, self.tx)
        return D.build_ad(manufacturer={D.APPLE_ID: m}, flags=0x1A)


class Eddystone(Sensor):
    def __init__(self, mac: str, namespace: str, instance: str, rssi: int = -80):
        self.mac, self.ns, self.inst, self.rssi = mac.lower(), namespace, instance, rssi
        self.n = 0

    def advert(self) -> bytes:
        self.n += 1
        if self.n % 2:
            sd = bytes([0x00, 0xEB]) + bytes.fromhex(self.ns) + bytes.fromhex(self.inst) + b"\x00\x00"
        else:
            sd = bytes([0x20, 0x00]) + struct.pack(">HhII", 3010, round(19.5 * 256), self.n, round(self.t() * 10) + 36000)
        return D.build_ad(service_data={D.EDDYSTONE_UUID: sd}, flags=0x06)


class RuuviGateway:
    def __init__(self, broker, gw_mac: str = "C8:25:2D:8E:9C:2C"):
        self.b, self.mac = broker, gw_mac.upper()

    def hear(self, s: Sensor, rssi: int | None = None, adv: bytes | None = None) -> None:
        now = int(time.time())
        self.b.publish(f"ruuvi/{self.mac}/{s.mac.upper()}", json.dumps({"gw_mac": self.mac, "rssi": rssi if rssi is not None else s.rssi, "aoa": [],
                                                                        "gwts": now, "ts": now, "data": (adv or s.advert()).hex().upper(), "coords": ""}))


class TheengsGateway:
    def __init__(self, broker, name: str = "TheengsGateway", prefix: str = "home"):
        self.b, self.name, self.prefix = broker, name, prefix

    def hear(self, s: Sensor, rssi: int | None = None, adv: bytes | None = None) -> None:
        ad = D.parse_ad(adv or s.advert())
        doc = {"id": s.mac.upper(), "rssi": rssi if rssi is not None else s.rssi}
        if ad.get("name"):
            doc["name"] = ad["name"]
        for cid, m in ad["manufacturer"].items():
            doc["manufacturerdata"] = (struct.pack("<H", cid) + m).hex()
        for uuid, sd in ad["service_data"].items():
            doc["servicedata"], doc["servicedatauuid"] = sd.hex(), f"0x{uuid:04x}"
        self.b.publish(f"{self.prefix}/{self.name}/BTtoMQTT/{s.mac.replace(':', '').upper()}", json.dumps(doc))


class RawGateway:
    def __init__(self, broker, name: str = "esphome-proxy-1", prefix: str = "ble"):
        self.b, self.name, self.prefix = broker, name, prefix

    def hear(self, s: Sensor, rssi: int | None = None, adv: bytes | None = None) -> None:
        self.b.publish(f"{self.prefix}/{self.name}", json.dumps({"mac": s.mac, "rssi": rssi if rssi is not None else s.rssi,
                                                                 "data": (adv or s.advert()).hex(), "gateway": self.name}))


def fleet() -> dict:
    return {"fridge": BthomeSensor("a4:c1:38:11:22:33", "ATC_112233", base_temp=4.0),
            "door": BthomeSensor("3c:2e:f5:aa:bb:cc", "SBDW-002C", kind="door", bindkey="231d39c1d7cc1ab1aee224cd096db932"),
            "ruuvi": RuuviTag("cb:b8:33:4c:88:4f"),
            "pallet": IBeacon("5e:11:22:33:44:55", "e2c56db5-dffb-48d2-b060-d0f5a71096e0", 100, 7),
            "eddy": Eddystone("e7:00:11:22:33:44", "edd1ebeac04e5defa017", "0badc0ffee01")}


async def _main(port: int) -> None:
    from mqtt_broker import MqttBroker
    broker = MqttBroker()
    port = await broker.start("0.0.0.0", port)
    f = fleet()
    gws = [RuuviGateway(broker), TheengsGateway(broker), RawGateway(broker)]
    print(f"BLE gateways publishing on mqtt://127.0.0.1:{port} (ruuvi/#, home/+/BTtoMQTT/#, ble/#)")
    while True:
        for i, s in enumerate(f.values()):
            gws[i % 3].hear(s)
        await asyncio.sleep(2)


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--mqtt-port", type=int, default=1883)
    asyncio.run(_main(ap.parse_args().mqtt_port))
