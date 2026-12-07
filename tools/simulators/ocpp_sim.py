"""Simulated OCPP world for the OCPP connector's tests and the demo: a central system (CSMS) and chargers, OCPP 1.6J and
2.0.1, on Opcare's WebSocket code (opcare_connector_sdk.websocket).

Csms: a WebSocket server at ws://host:port/<prefix>/<ChargePointId>. Accepts ocpp2.0.1 or ocpp1.6 (the first one the
client offers that it supports), optional HTTP Basic passwords per charge point (401 otherwise), answers every request
(BootNotification Accepted with an interval, Heartbeat, StatusNotification, MeterValues, Authorize Accepted unless the
ID tag is in `blocked`, StartTransaction with increasing transaction ids, StopTransaction, TransactionEvent,
NotifyEvent, DataTransfer). send_call() sends a request of its own (e.g. ChangeAvailability) to a connected charger.
Records `calls` (cp, action, payload), `answers` (cp, message id, payload) and `sessions` (cp, subprotocol, headers).

Charger: connects to a URL with one OCPP version, sends a boot notification and the status of each connector, then
every period: meter values (energy register, power, current and voltage per phase, SoC, temperature), a heartbeat now
and then, and a charging session on connector / EVSE 1 (start, charging, stop) every `session_every` periods.
answers the CSMS's requests with Accepted. fault() reports a connector Faulted. Records `received` (every frame the
charger got) and `sent`. Reconnects when the connection drops.

Run standalone: python tools/simulators/ocpp_sim.py   (CSMS on 9100, one 1.6J and one 2.0.1 charger connecting to it)
"""
from __future__ import annotations

import asyncio
import base64
import datetime as dt
import itertools
import json
import math
import pathlib
import sys
import time
import urllib.parse

ROOT = pathlib.Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "connectors" / "sdk-python"))

from opcare_connector_sdk import websocket as W  # noqa: E402


def now() -> str:
    return dt.datetime.now(dt.timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z")


class Csms:
    def __init__(self, passwords: dict | None = None, heartbeat_s: int = 300, blocked=()):
        self.passwords = passwords or {}
        self.heartbeat_s = heartbeat_s
        self.blocked = set(blocked)
        self.calls: list[tuple] = []
        self.answers: list[tuple] = []
        self.sessions: list[tuple] = []
        self.refused: list[tuple] = []
        self.links: dict[str, W.WebSocket] = {}
        self.waiting: dict[str, asyncio.Future] = {}
        self.tx = itertools.count(1001)
        self.server = None
        self.port = 0

    async def start(self, host: str = "127.0.0.1", port: int = 0) -> "Csms":
        self.server = await asyncio.start_server(self._conn, host, port)
        self.port = self.server.sockets[0].getsockname()[1]
        self.url = f"ws://{host}:{self.port}/ocpp"
        return self

    def stop(self) -> None:
        if self.server:
            self.server.close()
        for ws in self.links.values():
            ws.w.close()

    def _check(self, hdrs: dict):
        cp = urllib.parse.unquote(hdrs[":path"].rstrip("/").rsplit("/", 1)[-1])
        if cp in self.passwords:
            want = "Basic " + base64.b64encode(f"{cp}:{self.passwords[cp]}".encode()).decode()
            if hdrs.get("authorization") != want:
                self.refused.append((cp, "auth"))
                return 401
        return None

    async def _conn(self, r, w) -> None:
        ws, hdrs = await W.accept(r, w, ("ocpp2.0.1", "ocpp1.6"), check=self._check)
        if ws is None:
            return
        cp = urllib.parse.unquote(hdrs[":path"].rstrip("/").rsplit("/", 1)[-1])
        self.sessions.append((cp, ws.subprotocol, {k: v for k, v in hdrs.items() if k in ("authorization", "sec-websocket-protocol")}))
        self.links[cp] = ws
        try:
            while True:
                msg = json.loads(await ws.recv())
                if msg[0] == 2:
                    self.calls.append((cp, msg[2], msg[3]))
                    await ws.send(json.dumps([3, msg[1], self._answer(ws.subprotocol, msg[2], msg[3])]))
                elif msg[0] in (3, 4):
                    self.answers.append((cp, msg[1], msg[2] if msg[0] == 3 else {"error": msg[2]}))
                    f = self.waiting.pop(msg[1], None)
                    if f and not f.done():
                        f.set_result(msg)
        except (W.Closed, ValueError):
            pass
        finally:
            if self.links.get(cp) is ws:
                self.links.pop(cp, None)

    def _answer(self, sub: str, action: str, p: dict) -> dict:
        if action == "BootNotification":
            return {"status": "Accepted", "currentTime": now(), "interval": self.heartbeat_s}
        if action == "Heartbeat":
            return {"currentTime": now()}
        if action == "Authorize":
            tag = p.get("idTag") or (p.get("idToken") or {}).get("idToken")
            info = {"status": "Blocked" if tag in self.blocked else "Accepted"}
            return {"idTagInfo": info} if sub == "ocpp1.6" else {"idTokenInfo": info}
        if action == "StartTransaction":
            return {"transactionId": next(self.tx), "idTagInfo": {"status": "Blocked" if p.get("idTag") in self.blocked else "Accepted"}}
        if action == "StopTransaction":
            return {"idTagInfo": {"status": "Accepted"}}
        if action == "TransactionEvent" and p.get("idToken"):
            return {"idTokenInfo": {"status": "Accepted"}}
        if action == "DataTransfer":
            return {"status": "Accepted"}
        return {}

    async def send_call(self, cp: str, action: str, payload: dict, timeout: float = 5) -> list:
        mid = f"csms-{time.monotonic_ns()}"
        f = asyncio.get_running_loop().create_future()
        self.waiting[mid] = f
        await self.links[cp].send(json.dumps([2, mid, action, payload]))
        return await asyncio.wait_for(f, timeout)


class Charger:
    def __init__(self, cp: str, version: str = "1.6", connectors: int = 2, period_s: float = 1.0, password: str | None = None,
                 vendor: str = "Opcare", model: str = "AC22-Sim", power_kw: float = 11.0, session_every: int = 12, session_len: int = 8,
                 start_wh: float = 152_340.0, id_tag: str = "04A1B2C3D4"):
        self.cp, self.version, self.connectors, self.period = cp, version, connectors, period_s
        self.password, self.vendor, self.model, self.power_kw = password, vendor, model, power_kw
        self.session_every, self.session_len, self.id_tag = session_every, session_len, id_tag
        self.energy = {c: start_wh + 1000 * c for c in range(1, connectors + 1)}
        self.received: list = []
        self.sent: list = []
        self.connected = asyncio.Event()
        self.ws: W.WebSocket | None = None
        self.task: asyncio.Task | None = None
        self.ids = itertools.count(1)
        self.pending: dict[str, asyncio.Future] = {}
        self.tick = 0
        self.tx: dict[int, object] = {}
        self.seq = itertools.count(0)
        self.refusals: list = []

    def start(self, url: str) -> "Charger":
        self.url = url.rstrip("/") + "/" + urllib.parse.quote(self.cp, safe="")
        self.task = asyncio.create_task(self._run())
        return self

    def stop(self) -> None:
        if self.task:
            self.task.cancel()
        if self.ws:
            self.ws.w.close()

    async def _run(self) -> None:
        while True:
            try:
                hdrs = {"Authorization": "Basic " + base64.b64encode(f"{self.cp}:{self.password}".encode()).decode()} if self.password else {}
                self.ws = await W.connect(self.url, headers=hdrs, subprotocol="ocpp1.6" if self.version == "1.6" else "ocpp2.0.1", timeout=5)
            except W.ConnectorError as exc:
                self.refusals.append(exc.code)
                await asyncio.sleep(0.5)
                continue
            reader = asyncio.create_task(self._reader(self.ws))
            try:
                await self._session()
            except (W.Closed, asyncio.TimeoutError, asyncio.CancelledError, ConnectionError):
                if self.task and self.task.cancelling():
                    raise
            finally:
                reader.cancel()
                self.connected.clear()
            await asyncio.sleep(0.5)

    async def _reader(self, ws) -> None:
        try:
            while True:
                m = json.loads(await ws.recv())
                self.received.append(m)
                if m[0] == 2:
                    await ws.send(json.dumps([3, m[1], {"status": "Accepted"} if m[2] not in ("GetConfiguration", "GetVariables") else {}]))
                else:
                    f = self.pending.pop(m[1], None)
                    if f and not f.done():
                        f.set_result(m)
        except (W.Closed, ValueError):
            for f in self.pending.values():
                f.cancel()                                   # the session ends; its waiting calls end with it

    async def call(self, action: str, payload: dict) -> dict:
        mid = str(next(self.ids))
        f = asyncio.get_running_loop().create_future()
        self.pending[mid] = f
        self.sent.append((action, payload))
        await self.ws.send(json.dumps([2, mid, action, payload]))
        m = await asyncio.wait_for(f, 10)
        return m[2] if m[0] == 3 else {}

    def _status(self, c: int, status: str) -> tuple:
        if self.version == "1.6":
            return "StatusNotification", {"connectorId": c, "errorCode": "NoError" if status != "Faulted" else "GroundFailure", "status": status, "timestamp": now()}
        st = {"Charging": "Occupied", "Preparing": "Occupied", "Finishing": "Occupied", "SuspendedEV": "Occupied"}.get(status, status)
        return "StatusNotification", {"timestamp": now(), "connectorStatus": st, "evseId": c, "connectorId": 1}

    def _samples(self, c: int, charging: bool) -> list:
        p = (self.power_kw * 1000 * (0.97 + 0.03 * math.sin(time.time() / 7))) if charging else 0.0
        amps = p / (3 * 230)
        v = [229.8 + 1.2 * math.sin(time.time() / 11 + k) for k in range(3)]
        if self.version == "1.6":
            out = [{"value": f"{self.energy[c]:.1f}", "measurand": "Energy.Active.Import.Register", "unit": "Wh", "context": "Sample.Periodic"},
                   {"value": f"{p / 1000:.3f}", "measurand": "Power.Active.Import", "unit": "kW", "context": "Sample.Periodic"}]
            out += [{"value": f"{amps:.2f}", "measurand": "Current.Import", "phase": f"L{k + 1}", "unit": "A"} for k in range(3)]
            out += [{"value": f"{v[k]:.1f}", "measurand": "Voltage", "phase": f"L{k + 1}-N", "unit": "V"} for k in range(3)]
            out += [{"value": "34.5", "measurand": "Temperature", "location": "Body", "unit": "Celsius"}]
            if charging:
                out.append({"value": str(min(100, 40 + self.tick % 60)), "measurand": "SoC", "location": "EV", "unit": "Percent"})
            return out
        out = [{"value": round(self.energy[c] / 1000, 4), "measurand": "Energy.Active.Import.Register", "unitOfMeasure": {"unit": "Wh", "multiplier": 3}},
               {"value": round(p, 1), "measurand": "Power.Active.Import", "unitOfMeasure": {"unit": "W"}}]
        out += [{"value": round(amps, 2), "measurand": "Current.Import", "phase": f"L{k + 1}"} for k in range(3)]
        out += [{"value": round(v[k], 1), "measurand": "Voltage", "phase": f"L{k + 1}-N"} for k in range(3)]
        if charging:
            out.append({"value": min(100, 40 + self.tick % 60), "measurand": "SoC", "location": "EV", "unitOfMeasure": {"unit": "Percent"}})
        return out

    async def fault(self, c: int = 2) -> None:
        await self.call(*self._status(c, "Faulted"))

    async def _session(self) -> None:
        if self.version == "1.6":
            await self.call("BootNotification", {"chargePointVendor": self.vendor, "chargePointModel": self.model, "chargePointSerialNumber": f"SN-{self.cp}",
                                                 "firmwareVersion": "1.4.2", "meterType": "Opcare MID meter"})
        else:
            await self.call("BootNotification", {"reason": "PowerUp", "chargingStation": {"model": self.model, "vendorName": self.vendor,
                                                                                         "serialNumber": f"SN-{self.cp}", "firmwareVersion": "2.0.7"}})
        if self.version == "1.6":
            await self.call("StatusNotification", {"connectorId": 0, "errorCode": "NoError", "status": "Available", "timestamp": now()})
        for c in range(1, self.connectors + 1):
            await self.call(*self._status(c, "Charging" if c in self.tx else "Available"))
        self.connected.set()
        while True:
            self.tick += 1
            phase = self.tick % self.session_every
            if phase == 1 and 1 not in self.tx:
                await self._start(1)
            elif phase == 1 + self.session_len and 1 in self.tx:
                await self._stop(1)
            for c in range(1, self.connectors + 1):
                charging = c in self.tx
                if charging:
                    self.energy[c] += self.power_kw * 1000 * self.period / 3600 * 20       # time runs 20x in the meter
                mv = [{"timestamp": now(), "sampledValue": self._samples(c, charging)}]
                if self.version == "1.6":
                    await self.call("MeterValues", {"connectorId": c, **({"transactionId": self.tx[c]} if charging else {}), "meterValue": mv})
                elif charging:
                    await self.call("TransactionEvent", {"eventType": "Updated", "timestamp": now(), "triggerReason": "MeterValuePeriodic", "seqNo": next(self.seq),
                                                         "transactionInfo": {"transactionId": self.tx[c], "chargingState": "Charging"},
                                                         "evse": {"id": c, "connectorId": 1}, "meterValue": mv})
                else:
                    await self.call("MeterValues", {"evseId": c, "meterValue": mv})
            if self.tick % 5 == 0:
                await self.call("Heartbeat", {})
            await asyncio.sleep(self.period)

    async def _start(self, c: int) -> None:
        if self.version == "1.6":
            await self.call(*self._status(c, "Preparing"))
            res = await self.call("StartTransaction", {"connectorId": c, "idTag": self.id_tag, "meterStart": int(self.energy[c]), "timestamp": now()})
            if (res.get("idTagInfo") or {}).get("status") != "Accepted":
                await self.call(*self._status(c, "Available"))
                return
            self.tx[c] = res["transactionId"]
            await self.call(*self._status(c, "Charging"))
        else:
            tid = f"TX-{self.cp}-{self.tick}"
            await self.call(*self._status(c, "Charging"))
            await self.call("TransactionEvent", {"eventType": "Started", "timestamp": now(), "triggerReason": "Authorized", "seqNo": next(self.seq),
                                                 "transactionInfo": {"transactionId": tid, "chargingState": "Charging"}, "evse": {"id": c, "connectorId": 1},
                                                 "idToken": {"idToken": self.id_tag, "type": "ISO14443"},
                                                 "meterValue": [{"timestamp": now(), "sampledValue": [{"value": round(self.energy[c], 1), "measurand": "Energy.Active.Import.Register",
                                                                                                      "context": "Transaction.Begin"}]}]})
            self.tx[c] = tid

    async def _stop(self, c: int) -> None:
        tid = self.tx.pop(c)
        if self.version == "1.6":
            await self.call(*self._status(c, "Finishing"))
            await self.call("StopTransaction", {"transactionId": tid, "meterStop": int(self.energy[c]), "timestamp": now(), "reason": "EVDisconnected"})
            await self.call(*self._status(c, "Available"))
        else:
            await self.call("TransactionEvent", {"eventType": "Ended", "timestamp": now(), "triggerReason": "EVDeparted", "seqNo": next(self.seq),
                                                 "transactionInfo": {"transactionId": tid, "chargingState": "Idle", "stoppedReason": "EVDisconnected"},
                                                 "evse": {"id": c, "connectorId": 1},
                                                 "meterValue": [{"timestamp": now(), "sampledValue": [{"value": round(self.energy[c], 1), "measurand": "Energy.Active.Import.Register",
                                                                                                      "context": "Transaction.End"}]}]})
            await self.call(*self._status(c, "Available"))


async def _main() -> None:
    csms = await Csms().start("0.0.0.0", 9100)
    print(f"CSMS on {csms.url}")
    for c in (Charger("CP-1-16", "1.6"), Charger("CP-2-201", "2.0.1")):
        c.start(f"ws://127.0.0.1:{csms.port}/ocpp")
    await asyncio.Event().wait()


if __name__ == "__main__":
    asyncio.run(_main())
