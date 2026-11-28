"""Small BACnet/IP device (and router) for tests and the demo, built from the connector's own BACnet code.

One UDP endpoint is one BACnet/IP device; more devices can sit "behind" it as a BACnet router on a remote network
(addressed by DNET/DADR, answered with SNET/SADR), like MS/TP controllers behind a router. Supports what a read-only
client uses: ReadProperty (with array indexes and the wildcard device instance), ReadPropertyMultiple (switchable),
SubscribeCOV with unconfirmed or confirmed notifications, segmented answers when an answer is larger than the
client's (or this device's) maximum APDU, and Error answers for unknown objects and properties. Any other confirmed
service is answered with Reject (unrecognized service).

Every APDU received is recorded in `requests` (service names, "SimpleACK", "SegmentACK"), so tests can prove the
client sends nothing outside the read-only allow-list.

    site = BacnetSite(port=0)
    ahu = site.add_device(1001, "AHU-1 controller")
    ahu.add("analog-input", 1, "Supply air temperature", 14.2, units=62)
    await site.start()                       # site.port
    site.set(1001, "analog-input", 1, 15.0)  # COV notifications go out
"""
from __future__ import annotations

import asyncio
import pathlib
import sys
from dataclasses import dataclass, field

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[2] / "connectors" / "bacnet"))

from bacnet_connector import apdu as A  # noqa: E402
from bacnet_connector import tags as T  # noqa: E402

PV, SF, OBJECT_LIST = 85, 111, 76
REAL_TYPES = {0, 1, 2}
ENUM_PROPS = {36: T.ENUM, 79: T.ENUM, 103: T.ENUM, 107: T.ENUM, 112: T.ENUM, 117: T.ENUM}
TEXT_PROPS = {4, 28, 44, 46, 70, 77, 121, 12}
UNSIGNED_PROPS = {62, 74, 120, 139, 155}


@dataclass
class SimObject:
    type: int
    instance: int
    props: dict = field(default_factory=dict)            # property id -> Python value (list for arrays)
    cov_increment: float = 0.0


class SimDevice:
    def __init__(self, instance: int, name: str, network: int | None = None, mac: bytes | None = None,
                 vendor: str = "Opcare Smart Services", model: str = "Opcare test controller", max_apdu: int = 1476,
                 segmentation: bool = True, rpm: bool = True):
        self.instance, self.name, self.network, self.mac = instance, name, network, mac
        self.max_apdu, self.segmentation, self.rpm = max_apdu, segmentation, rpm
        self.objects: dict[tuple[int, int], SimObject] = {}
        dev = self.add("device", instance, name)
        dev.props.update({121: vendor, 70: model, 44: "1.0", 12: "1.0", 120: 999, 139: 22, 62: max_apdu,
                          107: T.Enumerated(0 if segmentation else 3), 112: T.Enumerated(0), 155: 1})

    def add(self, type_name: str, instance: int, name: str, value=None, units: int | None = None,
            description: str | None = None, states: list[str] | None = None, cov_increment: float = 0.0,
            texts: tuple[str, str] | None = None) -> SimObject:
        t = A.object_type(type_name)
        o = SimObject(t, instance, {75: T.ObjectId(t, instance), 79: T.Enumerated(t), 77: name}, cov_increment)
        if t != 8:
            pv = T.Enumerated(int(value)) if t in (3, 4, 5) else value
            o.props.update({PV: pv, SF: T.BitString((False, False, False, False)), 36: T.Enumerated(0),
                            81: False, 103: T.Enumerated(0)})
            if units is not None:
                o.props[117] = T.Enumerated(units)
            if states:
                o.props.update({110: list(states), 74: len(states)})
            if texts:
                o.props.update({4: texts[0], 46: texts[1]})
        if description:
            o.props[28] = description
        self.objects[(t, instance)] = o
        return o

    def object_list(self) -> list:
        return [T.ObjectId(t, i) for t, i in self.objects]


def encode(obj: SimObject, prop: int, value) -> bytes:
    """Python value of a property -> application-tagged octets with the type ASHRAE 135 gives the property."""
    if isinstance(value, list):
        return b"".join(encode(obj, prop, v) for v in value)
    if prop == PV:
        if obj.type in REAL_TYPES:
            return T.app(float(value), T.REAL)
        if obj.type == 46:
            return T.app(float(value), T.DOUBLE)
        if obj.type in (3, 4, 5):
            return T.app(T.Enumerated(int(value)))
        if obj.type in (13, 14, 19, 23, 48):
            return T.app(int(value), T.UNSIGNED)
        if obj.type == 45:
            return T.app(int(value), T.SIGNED)
        if obj.type == 40:
            return T.app(str(value), T.CHARSTR)
    if prop in ENUM_PROPS:
        return T.app(T.Enumerated(int(value)))
    if prop in TEXT_PROPS or prop == 110:
        return T.app(str(value), T.CHARSTR)
    if prop in UNSIGNED_PROPS:
        return T.app(int(value), T.UNSIGNED)
    return T.app(value)


class _Protocol(asyncio.DatagramProtocol):
    def __init__(self, site: "BacnetSite"):
        self.site = site

    def connection_made(self, transport) -> None:
        self.site.transport = transport

    def datagram_received(self, data: bytes, addr) -> None:
        self.site._received(data, addr)


@dataclass
class _Sub:
    addr: tuple
    snet: int | None
    sadr: bytes | None
    pid: int
    device: SimDevice
    obj: SimObject
    confirmed: bool
    last: dict


class BacnetSite:
    def __init__(self, host: str = "127.0.0.1", port: int = 0, network: int = 5):
        self.host, self.port, self.remote_network = host, port, network
        self.devices: dict[int, SimDevice] = {}
        self.local: SimDevice | None = None
        self.transport = None
        self.requests: list[str] = []
        self.subs: list[_Sub] = []
        self.respond = True                                 # tests: False = the site stops answering
        self.segments_sent = 0
        self.invoke = 0
        self.pending_segments: dict = {}

    def add_device(self, instance: int, name: str, routed_mac: int | None = None, **kw) -> SimDevice:
        """First device without routed_mac is the BACnet/IP device itself; routed ones sit behind it as a router."""
        d = SimDevice(instance, name, self.remote_network if routed_mac is not None else None,
                      bytes([routed_mac]) if routed_mac is not None else None, **kw)
        self.devices[instance] = d
        if routed_mac is None:
            if self.local is not None:
                raise ValueError("one BACnet/IP device per site; add the others behind the router")
            self.local = d
        return d

    async def start(self) -> "BacnetSite":
        loop = asyncio.get_running_loop()
        await loop.create_datagram_endpoint(lambda: _Protocol(self), local_addr=(self.host, self.port))
        self.port = self.transport.get_extra_info("sockname")[1]
        return self

    async def stop(self) -> None:
        if self.transport:
            self.transport.close()

    # ------------------------------------------------------------ values
    def get(self, instance: int, type_name: str, obj_instance: int, prop: int = PV):
        return self.devices[instance].objects[(A.object_type(type_name), obj_instance)].props.get(prop)

    def set(self, instance: int, type_name: str, obj_instance: int, value=None, status=None) -> None:
        """Changes present-value (and/or status-flags as (in_alarm, fault, overridden, out_of_service)); COV
        subscribers are notified when the change exceeds the COV increment or the status changes."""
        o = self.devices[instance].objects[(A.object_type(type_name), obj_instance)]
        if value is not None:
            o.props[PV] = T.Enumerated(int(value)) if o.type in (3, 4, 5) else value
        if status is not None:
            o.props[SF] = T.BitString(tuple(bool(x) for x in status))
        for s in list(self.subs):
            if s.obj is o:
                old = s.last
                changed = old.get(SF) != o.props[SF] or (
                    abs(float(o.props[PV]) - float(old[PV])) >= max(o.cov_increment, 1e-9) if o.type in REAL_TYPES | {46}
                    else o.props[PV] != old.get(PV))
                if changed:
                    self._notify(s)

    def _notify(self, s: _Sub) -> None:
        o = s.obj
        s.last = {PV: o.props[PV], SF: o.props[SF]}
        data = A.cov_notification_data(s.pid, s.device.instance, T.ObjectId(o.type, o.instance), 300,
                                       [(PV, encode(o, PV, o.props[PV])), (SF, encode(o, SF, o.props[SF]))])
        if s.confirmed:
            self.invoke = (self.invoke + 1) % 256
            apdu = A.confirmed_cov_notification(self.invoke, data)
        else:
            apdu = A.unconfirmed(A.UNCONFIRMED_COV_NOTIFICATION, data)
        self._send(s.addr, s.device, s.snet, s.sadr, apdu)

    # ------------------------------------------------------------ network
    def _send(self, addr, device: SimDevice, dnet, dadr, apdu: bytes) -> None:
        if not self.respond or self.transport is None:
            return
        snet, sadr = (device.network, device.mac) if device.network is not None else (None, None)
        self.transport.sendto(A.bvlc(A.npdu(apdu, dnet, dadr, snet=snet, sadr=sadr)), addr)

    def _received(self, data: bytes, addr) -> None:
        try:
            fn, npdu_bytes, _ = A.parse_bvlc(data)
            n = A.parse_npdu(npdu_bytes)
            a = A.parse_apdu(n.apdu)
        except (A.ApduError, T.TagError, IndexError):
            return
        self.requests.append(a.name)
        if not self.respond:
            return
        if n.dnet is not None:                               # through the router to a remote device
            device = next((d for d in self.devices.values() if d.network == n.dnet and d.mac == bytes(n.dadr or b"")), None)
        else:
            device = self.local
        if device is None:
            return                                           # nobody there: no answer (the client times out)
        if a.type == A.SEGMENT_ACK:
            self._next_segment(addr, a)
            return
        if a.type != A.CONFIRMED:
            return
        reply = lambda apdu: self._send(addr, device, n.snet, n.sadr, apdu)  # noqa: E731
        try:
            if a.service == A.READ_PROPERTY:
                obj, prop, idx = A.parse_read_property(a.data)
                if obj.type == 8 and obj.instance == T.WILDCARD_INSTANCE:
                    obj = T.ObjectId(8, device.instance)
                value = self._read(device, obj, prop, idx)
                if isinstance(value, tuple):
                    reply(A.error_pdu(a.invoke, a.service, *value))
                    return
                self._answer(addr, device, n, a, A.read_property_ack(obj, prop, idx, value))
            elif a.service == A.READ_PROPERTY_MULTIPLE and device.rpm:
                results = []
                for obj, props in A.parse_read_property_multiple(a.data):
                    results.append((obj, [(p, idx, self._read(device, obj, p, idx)) for p, idx in props]))
                self._answer(addr, device, n, a, A.rpm_ack(results))
            elif a.service == A.SUBSCRIBE_COV:
                pid, obj, confirmed, lifetime = A.parse_subscribe_cov(a.data)
                o = device.objects.get((obj.type, obj.instance))
                if o is None:
                    reply(A.error_pdu(a.invoke, a.service, 1, 31))
                    return
                if obj.type not in (0, 1, 2, 3, 4, 5, 13, 14, 19):
                    reply(A.error_pdu(a.invoke, a.service, 5, 43))       # cov-subscription-failed
                    return
                self.subs = [s for s in self.subs if not (s.addr == addr and s.pid == pid and s.obj is o)]
                reply(A.simple_ack(a.invoke, a.service))
                if confirmed is not None:                     # subscribe / renew: send the current value
                    s = _Sub(addr, n.snet, n.sadr, pid, device, o, confirmed, {})
                    self.subs.append(s)
                    self._notify(s)
            else:
                reply(A.reject(a.invoke, 9))                  # unrecognized service (writes included)
        except (A.ApduError, T.TagError, IndexError):
            reply(A.reject(a.invoke, 4))                      # invalid tag

    def _read(self, device: SimDevice, obj: T.ObjectId, prop: int, idx: int | None):
        o = device.objects.get((obj.type, obj.instance))
        if o is None:
            return (1, 31)                                    # object, unknown-object
        value = device.object_list() if (obj.type == 8 and prop == OBJECT_LIST) else o.props.get(prop)
        if value is None:
            return (2, 32)                                    # property, unknown-property
        if idx is not None:
            if not isinstance(value, list):
                return (2, 50)                                # property-is-not-an-array
            if idx == 0:
                return T.app(len(value), T.UNSIGNED)
            if idx > len(value):
                return (2, 42)                                # invalid-array-index
            value = value[idx - 1]
        return encode(o, prop, value)

    def _answer(self, addr, device: SimDevice, n, a: A.Apdu, data: bytes) -> None:
        """ComplexACK, segmented when it does not fit the client's maximum APDU or ours."""
        limit = min(a.max_apdu, device.max_apdu)
        if len(data) + 3 <= limit:
            self._send(addr, device, n.snet, n.sadr, A.complex_ack(a.invoke, a.service, data))
            return
        if not (a.seg_accepted and device.segmentation):
            self._send(addr, device, n.snet, n.sadr, A.abort(a.invoke, 4))      # segmentation-not-supported
            return
        size = limit - 5
        chunks = [data[i:i + size] for i in range(0, len(data), size)]
        self.pending_segments[(addr, a.invoke)] = (device, n.snet, n.sadr, a.service, chunks)
        self._segment(addr, a.invoke, 0)

    def _segment(self, addr, invoke: int, seq: int) -> None:
        device, snet, sadr, service, chunks = self.pending_segments[(addr, invoke)]
        self.segments_sent += 1
        self._send(addr, device, snet, sadr,
                   A.complex_ack(invoke, service, chunks[seq], seq=seq, more=seq < len(chunks) - 1))

    def _next_segment(self, addr, a: A.Apdu) -> None:
        key = (addr, a.invoke)
        if key not in self.pending_segments:
            return
        chunks = self.pending_segments[key][4]
        nxt = a.seq if a.nak else a.seq + 1
        if nxt >= len(chunks):
            del self.pending_segments[key]
            return
        self._segment(addr, a.invoke, nxt)


async def _main() -> None:                       # python tools/simulators/bacnet_device.py [port]
    port = int(sys.argv[1]) if len(sys.argv) > 1 else 47808
    site = BacnetSite(host="0.0.0.0", port=port)
    d = site.add_device(1001, "AHU-1 controller")
    d.add("analog-input", 1, "Supply air temperature", 14.2, units=62, cov_increment=0.1)
    d.add("binary-input", 1, "Supply fan status", 1, texts=("Running", "Stopped"))
    await site.start()
    print(f"BACnet/IP device 1001 on UDP port {site.port}", flush=True)
    await asyncio.Event().wait()


if __name__ == "__main__":
    asyncio.run(_main())
