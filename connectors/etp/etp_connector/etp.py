"""ETP 1.2 client session (Energistics Transfer Protocol), Opcare's own code: Core (0), Discovery (3) and
ChannelSubscribe (21) in the customer role, over the WebSocket of ws.py with the Avro binary encoding of avro.py.

    s = await EtpSession.open(url, guard, headers={"Authorization": "Basic ..."})
    resources = await s.get_resources("eml:///witsml20.Log(...)", ["witsml20.Channel"])
    meta = await s.get_channel_metadata([r["uri"] for r in resources])
    await s.subscribe({id: start_index_micros}, on_data)

Read-only (spec 12 and 15.35): only the messages in READ_MESSAGES go out — never Store, StoreNotification
writes, ChannelDataLoad, DataArray puts or any other protocol.
"""
from __future__ import annotations

import asyncio
import datetime as dt
import os
import time
from typing import Callable

from opcare_connector_sdk import ConnectorError

from . import avro as A
from . import ws as W

SUBPROTOCOL = "etp12.energistics.org"
VERSION = {"major": 1, "minor": 2, "revision": 0, "patch": 0}
READ_MESSAGES = frozenset({"RequestSession", "CloseSession", "Ping", "Pong", "Acknowledge", "GetResources", "GetChannelMetadata",
                           "SubscribeChannels", "UnsubscribeChannels", "GetRanges", "CancelGetRanges"})
FINAL, MULTIPART = 0x2, 0x1
ERRORS = {1: "ENOROLE", 2: "ENOSUPPORTEDPROTOCOLS", 3: "EINVALID_MESSAGETYPE", 4: "EUNSUPPORTED_PROTOCOL", 5: "EINVALID_ARGUMENT",
          6: "EREQUEST_DENIED", 7: "ENOTSUPPORTED", 8: "EINVALID_STATE", 9: "EINVALID_URI", 10: "EAUTHORIZATION_EXPIRED",
          11: "ENOT_FOUND", 12: "ELIMIT_EXCEEDED", 13: "ECOMPRESSION_NOTSUPPORTED", 14: "EINVALID_OBJECT", 16: "EMAX_TRANSACTIONS_EXCEEDED",
          17: "EDATAOBJECTTYPE_NOTSUPPORTED", 18: "EMAXSIZE_EXCEEDED", 22: "EAUTHORIZATION_REQUIRED", 23: "EAUTHORIZATION_EXPIRING"}


def micros(t: dt.datetime | float) -> int:
    ts = t.timestamp() if isinstance(t, dt.datetime) else t
    return int(round(ts * 1_000_000))


def from_micros(us: int) -> dt.datetime:
    return dt.datetime.fromtimestamp(us / 1_000_000, dt.timezone.utc)


def iso(us: int) -> str:
    d = from_micros(us)
    return d.strftime("%Y-%m-%dT%H:%M:%S.") + f"{d.microsecond // 1000:03d}Z"


def plain(v):
    """A DataValue / IndexValue 'item' -> a Python value (arrays as lists)."""
    if isinstance(v, dict) and "values" in v:
        return v["values"]
    if isinstance(v, dict) and "depth" in v:
        return v["depth"]
    return v


class EtpError(ConnectorError):
    pass


def exception_text(body: dict) -> str:
    errs = ([body["error"]] if body.get("error") else []) + list((body.get("errors") or {}).values())
    return "; ".join(f"{ERRORS.get(e['code'], e['code'])}: {e['message']}" for e in errs) or "protocol exception"


def error_code(body: dict) -> str:
    codes = {e["code"] for e in ([body["error"]] if body.get("error") else []) + list((body.get("errors") or {}).values())}
    if codes & {9, 11}:
        return "POINT_NOT_FOUND"
    if codes & {6, 10, 22}:
        return "AUTH_FAILED"
    if codes & {2, 4, 7, 17}:
        return "OP_UNSUPPORTED"
    return "PROTOCOL_ERROR"


class EtpSession:
    def __init__(self, sock: W.WebSocket, guard, timeout: float):
        self.sock, self.guard, self.timeout = sock, guard, timeout
        self.next_id = 2                                    # ETP 1.2: the client uses even message ids
        self.pending: dict[int, tuple[asyncio.Future, list]] = {}
        self.listeners: dict[int, Callable[[str, dict], None]] = {}
        self.on_unsolicited: Callable[[str, dict], None] = lambda name, body: None
        self.server: dict = {}
        self.rx: asyncio.Task | None = None
        self.closed = False
        self.close_reason = ""
        self.stats = {"sent": 0, "received": 0, "bytes": 0}

    # ------------------------------------------------------------------ session
    @classmethod
    async def open(cls, url: str, guard, headers: dict | None = None, ssl_context=None, timeout: float = 15.0,
                   application: str = "Opcare DAQ", version: str = "1.0.0") -> "EtpSession":
        sock = await W.connect(url, {"etp-encoding": "binary", **(headers or {})}, SUBPROTOCOL, ssl_context, timeout)
        s = cls(sock, guard, timeout)
        s.rx = asyncio.create_task(s._receive())
        body = {"applicationName": application, "applicationVersion": version, "clientInstanceId": os.urandom(16),
                "requestedProtocols": [{"protocol": 3, "protocolVersion": VERSION, "role": "store"},
                                       {"protocol": 21, "protocolVersion": VERSION, "role": "store"}],
                "supportedDataObjects": [{"qualifiedType": "witsml20.*"}, {"qualifiedType": "eml21.*"}],
                "supportedCompression": [], "supportedFormats": ["xml"], "currentDateTime": micros(time.time()),
                "earliestRetainedChangeTime": 0, "serverAuthorizationRequired": False}
        try:
            name, rep = (await s.request("RequestSession", body))[0]
        except EtpError as exc:
            await s.close(send=False)
            if "AUTHORIZATION" in exc.message:
                raise EtpError("AUTH_FAILED", exc.message) from None
            raise
        if name != "OpenSession":
            await s.close(send=False)
            raise EtpError("PROTOCOL_ERROR", f"the server answered RequestSession with {name}")
        s.server = {"application": rep["applicationName"], "version": rep["applicationVersion"],
                    "protocols": sorted({p["protocol"] for p in rep["supportedProtocols"]}),
                    "session_id": rep["sessionId"].hex() if isinstance(rep.get("sessionId"), bytes) else ""}
        missing = {21} - set(s.server["protocols"])
        if missing:
            await s.close()
            raise EtpError("OP_UNSUPPORTED", "the ETP server does not offer ChannelSubscribe (protocol 21)")
        return s

    async def close(self, send: bool = True) -> None:
        if not self.closed and send and not self.sock.closed:
            try:
                await asyncio.wait_for(self.send("CloseSession", {"reason": "Opcare DAQ connector stopping"}), 2)
            except (ConnectorError, asyncio.TimeoutError):
                pass
        self.closed = True
        await self.sock.close()
        if self.rx:
            self.rx.cancel()

    # ------------------------------------------------------------------ messages
    async def send(self, name: str, body: dict, correlation: int = 0) -> int:
        self.guard.check(name)
        mid = self.next_id
        self.next_id += 2
        data = A.message(name, body, mid, correlation, FINAL)
        await self.sock.send(data)
        self.stats["sent"] += 1
        return mid

    async def request(self, name: str, body: dict, listener: Callable[[str, dict], None] | None = None) -> list[tuple[str, dict]]:
        """Send and collect the response parts (until FinalPart). A listener keeps receiving later messages that
        correlate to this request (ChannelData of a subscription)."""
        if self.closed:
            raise EtpError("CONN_CLOSED", self.close_reason or "the ETP session is closed")
        fut = asyncio.get_running_loop().create_future()
        mid = self.next_id
        self.pending[mid] = (fut, [])
        if listener:
            self.listeners[mid] = listener
        try:
            await self.send(name, body)
            return await asyncio.wait_for(fut, self.timeout)
        except asyncio.TimeoutError:
            raise EtpError("TIMEOUT", f"no answer to {name}") from None
        finally:
            self.pending.pop(mid, None)

    async def _receive(self) -> None:
        try:
            while True:
                data = await self.sock.recv()
                if isinstance(data, str):
                    continue                                   # JSON encoding is not used
                self.stats["received"] += 1
                self.stats["bytes"] += len(data)
                try:
                    hdr, name, body = A.parse_message(data)
                except A.AvroError:
                    continue
                if name is None:
                    continue
                corr = hdr["correlationId"]
                if name == "Ping":
                    asyncio.create_task(self.send("Pong", {"currentDateTime": micros(time.time())}, hdr["messageId"]))
                    continue
                if name == "CloseSession":
                    self.close_reason = f"the server closed the session: {body.get('reason') or 'no reason'}"
                    break
                p = self.pending.get(corr)
                if p:
                    fut, parts = p
                    if name == "ProtocolException" and not parts and hdr["messageFlags"] & FINAL and not (body.get("errors") and corr in self.listeners):
                        if not fut.done():
                            fut.set_exception(EtpError(error_code(body), exception_text(body)))
                        continue
                    parts.append((name, body))
                    if hdr["messageFlags"] & FINAL and not fut.done():
                        fut.set_result(parts)
                    continue
                if corr in self.listeners:
                    self.listeners[corr](name, body)
                else:
                    self.on_unsolicited(name, body)
        except W.Closed as exc:
            self.close_reason = self.close_reason or exc.message
        except asyncio.CancelledError:
            return
        self.closed = True
        for fut, _ in self.pending.values():
            if not fut.done():
                fut.set_exception(EtpError("CONN_CLOSED", self.close_reason or "the ETP connection closed"))

    # ------------------------------------------------------------------ protocols
    async def get_resources(self, uri: str, types: list[str], depth: int = 1, scope: str = "targets") -> list[dict]:
        parts = await self.request("GetResources", {"context": {"uri": uri, "depth": depth, "dataObjectTypes": types,
                                                                "navigableEdges": "Primary"}, "scope": scope})
        out = []
        for name, body in parts:
            if name == "GetResourcesResponse":
                out += body["resources"]
            elif name == "ProtocolException":
                raise EtpError(error_code(body), f"{uri}: {exception_text(body)}")
        return out

    async def get_channel_metadata(self, uris: list[str]) -> tuple[list[dict], dict[str, str]]:
        """-> (metadata records, {uri: error})"""
        parts = await self.request("GetChannelMetadata", {"uris": {str(i): u for i, u in enumerate(uris)}})
        meta, errors = [], {}
        for name, body in parts:
            if name == "GetChannelMetadataResponse":
                meta += list(body["metadata"].values())
            elif name == "ProtocolException":
                for k, e in (body.get("errors") or {}).items():
                    errors[uris[int(k)] if k.isdigit() and int(k) < len(uris) else k] = f"{ERRORS.get(e['code'], e['code'])}: {e['message']}"
        return meta, errors

    async def subscribe(self, channels: dict[int, int | None], listener: Callable[[str, dict], None],
                        latest: int | None = None) -> dict[str, str]:
        """channels: {channel id: start index (µs or depth) or None for 'from now'}. ChannelData of this subscription
        goes to listener. -> {key: error} for channels the store refused."""
        infos = {}
        for i, (cid, start) in enumerate(channels.items()):
            infos[str(i)] = {"channelId": cid, "startIndex": {"item": start}, "dataChanges": True,
                             "requestLatestIndexCount": latest if start is None else None}
        try:
            parts = await self.request("SubscribeChannels", {"channels": infos}, listener)
        except EtpError as exc:
            if exc.code != "TIMEOUT":
                raise
            parts = []                                       # stores that answer only with data (no response message)
        errors = {}
        for name, body in parts:
            if name == "ProtocolException":
                for k, e in (body.get("errors") or {}).items():
                    errors[k] = f"{ERRORS.get(e['code'], e['code'])}: {e['message']}"
                if body.get("error") and not body.get("errors"):
                    raise EtpError("PROTOCOL_ERROR", exception_text(body))
            elif name not in ("SubscribeChannelsResponse",):
                listener(name, body)
        return errors

    async def unsubscribe(self, ids: list[int]) -> None:
        await self.send("UnsubscribeChannels", {"channelIds": {str(i): c for i, c in enumerate(ids)}})
