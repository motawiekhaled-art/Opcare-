"""A simulated ETP 1.2 store (WebSocket + Avro binary) for tests and the demo, serving the drilling model of
drilling_rig.py as two WITSML 2.0 logs: a time-indexed surface log (one row every `step_s`, history back to
`history_h` hours) and a depth-indexed log. Core (RequestSession / OpenSession, Ping, CloseSession), Discovery
GetResources and ChannelSubscribe (GetChannelMetadata, SubscribeChannels with historical data from the start index
then live rows, UnsubscribeChannels). Basic authentication. Any other protocol or message is refused with a
ProtocolException and recorded in `refused`.

It uses the connector's own WebSocket and Avro code for transport; the tests check it independently with etpproto
and etptypes (Apache-2.0) and fastavro (MIT).
"""
from __future__ import annotations

import asyncio
import base64
import os
import pathlib
import sys
import time
import uuid

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[2] / "connectors/etp"))
sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[2] / "connectors/sdk-python"))
sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))
from drilling_rig import CHANNELS, PASSWORD, USER, model  # noqa: E402
from etp_connector import avro as A  # noqa: E402
from etp_connector import ws as W  # noqa: E402

TIME_LOG = "eml:///witsml20.Log(6f1c2a40-0b7e-4c1e-9a52-2f6c0d1e7a01)"
DEPTH_LOG = "eml:///witsml20.Log(6f1c2a40-0b7e-4c1e-9a52-2f6c0d1e7a02)"
DEPTH_CHANNELS = ["ROP", "WOB", "RPM", "GASA"]
VERSION = {"major": 1, "minor": 2, "revision": 0, "patch": 0}


def chan_uri(log: str, mnemonic: str) -> str:
    return f"eml:///witsml20.Channel({uuid.uuid5(uuid.NAMESPACE_URL, log + mnemonic)})"


class EtpStore:
    def __init__(self, step_s: float = 5.0, history_h: float = 48, user: str = USER, password: str = PASSWORD):
        self.step, self.history_h, self.user, self.password = step_s, history_h, user, password
        self.received: list[str] = []
        self.refused: list[str] = []
        self.sessions = 0
        self.conns: list[W.WebSocket] = []
        self.units = {c[0]: c[1] for c in CHANNELS}
        self.channels: dict[int, dict] = {}
        i = 100
        for mn, unit, desc, _ in CHANNELS:
            self.channels[i] = {"log": TIME_LOG, "name": mn, "uom": unit, "desc": desc, "time": True}
            i += 1
        for mn in DEPTH_CHANNELS:
            self.channels[i] = {"log": DEPTH_LOG, "name": mn, "uom": self.units[mn], "desc": mn, "time": False}
            i += 1
        self.by_uri = {chan_uri(c["log"], c["name"]): cid for cid, c in self.channels.items()}

    async def start(self, port: int = 0, host: str = "127.0.0.1") -> "EtpStore":
        self.server = await asyncio.start_server(self._conn, host, port, limit=2 ** 20)
        self.port = self.server.sockets[0].getsockname()[1]
        self.url = f"ws://{host}:{self.port}/etp"
        return self

    def stop(self) -> None:
        self.server.close()
        for c in self.conns:
            asyncio.create_task(c.close(1001, "store stopping"))

    def _check(self, headers: dict):
        want = "Basic " + base64.b64encode(f"{self.user}:{self.password}".encode()).decode()
        return None if headers.get("authorization") == want else 401

    async def _conn(self, r, w) -> None:
        sock, _ = await W.accept(r, w, ("etp12.energistics.org",), self._check)
        if sock is None:
            return
        self.conns.append(sock)
        sess = {"next": 1, "subs": {}, "open": False, "tasks": []}

        async def send(name, body, corr=0, flags=0x2):
            mid = sess["next"]
            sess["next"] += 2
            await sock.send(A.message(name, body, mid, corr, flags))

        try:
            while True:
                data = await sock.recv()
                if isinstance(data, str):
                    continue
                try:
                    hdr, name, body = A.parse_message(data)
                except A.AvroError:
                    await send("ProtocolException", {"error": {"code": 3, "message": "cannot decode the message"}})
                    continue
                mid = hdr["messageId"]
                self.received.append(name or f"{hdr['protocol']}/{hdr['messageType']}")
                if name is None or name not in HANDLED:
                    self.refused.append(name or f"{hdr['protocol']}/{hdr['messageType']}")
                    await send("ProtocolException", {"error": {"code": 4 if hdr["protocol"] not in (0, 3, 21) else 3,
                                                               "message": "this simulated store is read-only (Core, Discovery, ChannelSubscribe)"}}, mid)
                    continue
                if name == "RequestSession":
                    self.sessions += 1
                    sess["open"] = True
                    await send("OpenSession", {"applicationName": "Opcare simulated ETP store", "applicationVersion": "1.2.0",
                                               "serverInstanceId": uuid.uuid5(uuid.NAMESPACE_DNS, "opcare-etp").bytes,
                                               "supportedProtocols": [{"protocol": p, "protocolVersion": VERSION, "role": "store"} for p in (3, 21)],
                                               "supportedDataObjects": [{"qualifiedType": "witsml20.Log"}, {"qualifiedType": "witsml20.Channel"}],
                                               "currentDateTime": int(time.time() * 1e6), "earliestRetainedChangeTime": 0,
                                               "sessionId": os.urandom(16)}, mid)
                elif name == "Ping":
                    await send("Pong", {"currentDateTime": int(time.time() * 1e6)}, mid)
                elif name == "CloseSession":
                    break
                elif name == "GetResources":
                    await self._resources(send, mid, body)
                elif name == "GetChannelMetadata":
                    meta, errs = {}, {}
                    for k, uri in body["uris"].items():
                        cid = self.by_uri.get(uri)
                        if cid is None:
                            errs[k] = {"code": 11, "message": f"{uri} not found"}
                        else:
                            meta[k] = self._meta(cid)
                    await send("GetChannelMetadataResponse", {"metadata": meta}, mid, 0x1 | (0 if errs else 0x2))
                    if errs:
                        await send("ProtocolException", {"error": None, "errors": errs}, mid, 0x1 | 0x2)
                elif name == "SubscribeChannels":
                    ok, errs = {}, {}
                    for k, info in body["channels"].items():
                        if info["channelId"] in self.channels:
                            sess["subs"][info["channelId"]] = info
                            ok[k] = ""
                        else:
                            errs[k] = {"code": 11, "message": f"channel {info['channelId']} not found"}
                    await send("SubscribeChannelsResponse", {"success": ok}, mid, 0x1 | (0 if errs else 0x2))
                    if errs:
                        await send("ProtocolException", {"error": None, "errors": errs}, mid, 0x1 | 0x2)
                    sess["tasks"].append(asyncio.create_task(self._stream(send, sess, [i["channelId"] for k, i in body["channels"].items() if k in ok])))
                elif name == "UnsubscribeChannels":
                    ids = list(body["channelIds"].values())
                    for cid in ids:
                        sess["subs"].pop(cid, None)
                    await send("SubscriptionsStopped", {"reason": "unsubscribed", "channelIds": body["channelIds"]}, mid)
        except W.Closed:
            pass
        finally:
            for t in sess["tasks"]:
                t.cancel()
            if sock in self.conns:
                self.conns.remove(sock)
            await sock.close()

    def _meta(self, cid: int) -> dict:
        c = self.channels[cid]
        now = int(time.time() * 1e6)
        if c["time"]:
            idx = {"indexKind": "DateTime", "interval": {"startIndex": {"item": now - int(self.history_h * 3600e6)}, "endIndex": {"item": now}, "uom": "us"},
                   "direction": "Increasing", "name": "TIME", "uom": "us", "indexPropertyKindUri": "eml:///eml21.PropertyKind(time)"}
        else:
            idx = {"indexKind": "MeasuredDepth", "interval": {"startIndex": {"item": ("double", 3000.0)}, "endIndex": {"item": ("double", model(time.time())["HOLEDEP"])}, "uom": "m"},
                   "direction": "Increasing", "name": "DEPTH", "uom": "m", "indexPropertyKindUri": "eml:///eml21.PropertyKind(depth)"}
        return {"uri": chan_uri(c["log"], c["name"]), "id": cid, "indexes": [idx], "channelName": c["name"], "dataKind": "typeDouble",
                "uom": c["uom"], "depthDatum": "", "channelClassUri": "", "status": "Active", "source": "Opcare simulated rig",
                "axisVectorLengths": []}

    async def _resources(self, send, mid, body) -> None:
        ctx = body["context"]
        uri, types = ctx["uri"], ctx.get("dataObjectTypes") or []
        now = int(time.time() * 1e6)

        def res(u, n):
            return {"uri": u, "name": n, "lastChanged": now, "storeLastWrite": now, "storeCreated": now - int(72 * 3600e6), "activeStatus": "Active"}
        if uri in ("eml:///", "eml:///dataspace('')"):
            out = [res(TIME_LOG, "Surface time log"), res(DEPTH_LOG, "Depth log 0.5 m")] if not types or any("Log" in t or "ChannelSet" in t for t in types) else []
        elif uri in (TIME_LOG, DEPTH_LOG):
            out = [res(chan_uri(uri, c["name"]), c["name"]) for c in self.channels.values() if c["log"] == uri]
        else:
            await send("ProtocolException", {"error": {"code": 11, "message": f"{uri} not found"}}, mid)
            return
        await send("GetResourcesResponse", {"resources": out}, mid)

    async def _stream(self, send, sess, ids: list[int]) -> None:
        """Historical rows from each channel's start index, then a live row every step."""
        try:
            now = time.time()
            items = []
            for cid in ids:
                info = sess["subs"].get(cid)
                c = self.channels[cid]
                start = (info["startIndex"] or {}).get("item")
                if c["time"] and isinstance(start, int):
                    t = max(start / 1e6, now - self.history_h * 3600)
                    t = t + (-t % self.step)
                    while t <= now:
                        items.append(self._item(cid, t))
                        t += self.step
                else:
                    items.append(self._item(cid, now))
            for i in range(0, len(items), 1000):
                await send("ChannelData", {"data": items[i:i + 1000]})
            last = now - (now % self.step)
            while True:
                await asyncio.sleep(self.step - (time.time() % self.step) + 0.01)
                t = time.time()
                t -= t % self.step
                if t <= last:
                    continue
                last = t
                live = [self._item(cid, t) for cid in ids if cid in sess["subs"]]
                if live:
                    await send("ChannelData", {"data": live})
        except (W.Closed, asyncio.CancelledError):
            return

    def _item(self, cid: int, t: float) -> dict:
        c = self.channels[cid]
        m = model(t)
        idx = {"item": ("long", int(round(t * 1e6)))} if c["time"] else {"item": ("double", m["HOLEDEP"])}
        return {"channelId": cid, "indexes": [idx], "value": {"item": ("double", float(m[c["name"]]))}}


HANDLED = {"RequestSession", "Ping", "CloseSession", "GetResources", "GetChannelMetadata", "SubscribeChannels", "UnsubscribeChannels",
           "Pong", "Acknowledge"}


async def main():
    s = await EtpStore().start(9002, "0.0.0.0")
    print(f"ETP 1.2 store on {s.url} ({USER}/{PASSWORD})")
    await asyncio.Event().wait()


if __name__ == "__main__":
    asyncio.run(main())
