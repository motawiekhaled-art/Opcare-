"""PROFINET DCP (Discovery and Configuration Protocol, IEC 61158-6-10) over raw Ethernet, Opcare code.

Read-only by construction: the only DCP services built are Identify (all, or by NameOfStation) and Get. There is
no builder for DCP Set (name, IP address, signal / blink, reset to factory, control) or Hello.

The Ethernet link is a small interface (send / frames) so tests and demos can join an in-memory segment instead of
a raw socket; production uses RawLink (AF_PACKET, Linux, needs CAP_NET_RAW).
"""
from __future__ import annotations

import asyncio
import ipaddress
import os
import random
import socket
import struct
from dataclasses import dataclass, field

ETHERTYPE = 0x8892
MULTICAST = bytes.fromhex("010ecf000000")
FRAME_IDENTIFY_REQ, FRAME_IDENTIFY_RES, FRAME_GET_SET = 0xFEFE, 0xFEFF, 0xFEFD
SVC_GET, SVC_SET, SVC_IDENTIFY, SVC_HELLO = 3, 4, 5, 6
ROLES = {1: "IO device", 2: "IO controller", 4: "IO multidevice", 8: "IO supervisor"}
VENDORS = {0x002A: "Siemens", 0x00B0: "Phoenix Contact", 0x011E: "WAGO", 0x0109: "Beckhoff", 0x0019: "Pepperl+Fuchs",
           0x0001: "PROFIBUS & PROFINET International", 0x0115: "Festo", 0x001C: "Endress+Hauser", 0x01DF: "HMS",
           0x0175: "Turck", 0x00DA: "Murrelektronik", 0x004E: "Bosch Rexroth", 0x0108: "Balluff", 0x0263: "rt-labs",
           0x0174: "Hilscher", 0x00E5: "ABB", 0x0153: "SEW-Eurodrive", 0x0156: "Danfoss", 0x00CA: "Schneider Electric",
           0x0130: "Yaskawa", 0x002B: "Omron", 0x0118: "Lenze"}


class DcpError(Exception):
    pass


def mac_str(b: bytes) -> str:
    return ":".join(f"{x:02x}" for x in b)


def mac_bytes(s: str) -> bytes:
    b = bytes.fromhex(s.replace(":", "").replace("-", ""))
    if len(b) != 6:
        raise DcpError(f"'{s}' is not a MAC address")
    return b


def ether(dst: bytes, src: bytes, payload: bytes) -> bytes:
    frame = dst + src + struct.pack(">H", ETHERTYPE) + payload
    return frame + b"\x00" * max(0, 60 - len(frame))                 # minimum Ethernet frame


def _block(opt: int, sub: int, data: bytes = b"") -> bytes:
    b = struct.pack(">BBH", opt, sub, len(data)) + data
    return b + (b"\x00" if len(data) % 2 else b"")


def identify(src: bytes, xid: int, name: str | None = None, delay_factor: int = 1) -> bytes:
    """Identify All (or by NameOfStation): multicast to 01:0e:cf:00:00:00; devices answer after a random part of
    delay_factor x 10 ms."""
    blocks = _block(2, 2, name.encode()) if name else _block(0xFF, 0xFF)
    dcp = struct.pack(">HBBIHH", FRAME_IDENTIFY_REQ, SVC_IDENTIFY, 0, xid, delay_factor, len(blocks)) + blocks
    return ether(MULTICAST, src, dcp)


def get(dst: bytes, src: bytes, xid: int, options: list[tuple[int, int]]) -> bytes:
    """DCP Get to one device (unicast): the options to read, e.g. (1, 2) IP parameters, (2, 2) NameOfStation."""
    blocks = b"".join(struct.pack(">BB", o, s) for o, s in options)
    dcp = struct.pack(">HBBIHH", FRAME_GET_SET, SVC_GET, 0, xid, 0, len(blocks)) + blocks
    return ether(dst, src, dcp)


@dataclass
class Device:
    mac: str
    name_of_station: str = ""
    ip: str = ""
    netmask: str = ""
    gateway: str = ""
    ip_set: bool = False
    vendor_id: int = 0
    device_id: int = 0
    type_of_station: str = ""
    roles: list[str] = field(default_factory=list)
    instance: int = 1
    options: list[str] = field(default_factory=list)

    @property
    def vendor(self) -> str:
        return VENDORS.get(self.vendor_id, f"vendor 0x{self.vendor_id:04x}")


def parse(frame: bytes) -> tuple[int, int, int, int, bytes, Device | None]:
    """Ethernet frame -> (frame id, service, service type, xid, source MAC, Device from the blocks or None)."""
    if len(frame) < 14 + 12:
        raise DcpError("short frame")
    if struct.unpack_from(">H", frame, 12)[0] != ETHERTYPE:
        if struct.unpack_from(">H", frame, 12)[0] == 0x8100 and len(frame) >= 18 and struct.unpack_from(">H", frame, 16)[0] == ETHERTYPE:
            frame = frame[:12] + frame[16:]                      # strip an 802.1Q tag (priority 6 is usual for PROFINET)
        else:
            raise DcpError("not PROFINET")
    src = frame[6:12]
    fid, svc, stype, xid, _resv, length = struct.unpack_from(">HBBIHH", frame, 14)
    data = frame[26:26 + length]
    if svc not in (SVC_IDENTIFY, SVC_GET) or stype != 1:
        return fid, svc, stype, xid, src, None
    d = Device(mac_str(src))
    i = 0
    while i + 4 <= len(data):
        opt, sub, ln = struct.unpack_from(">BBH", data, i)
        body = data[i + 4:i + 4 + ln]
        info, val = (struct.unpack_from(">H", body)[0], body[2:]) if len(body) >= 2 else (0, b"")
        if (opt, sub) == (2, 2):
            d.name_of_station = val.decode("ascii", "replace")
        elif (opt, sub) == (1, 2) and len(val) >= 12:
            d.ip, d.netmask, d.gateway = (str(ipaddress.IPv4Address(val[k:k + 4])) for k in (0, 4, 8))
            d.ip_set = bool(info & 0x01)
        elif (opt, sub) == (2, 3) and len(val) >= 4:
            d.vendor_id, d.device_id = struct.unpack_from(">HH", val)
        elif (opt, sub) == (2, 1):
            d.type_of_station = val.decode("ascii", "replace").strip()
        elif (opt, sub) == (2, 4) and val:
            d.roles = [n for bit, n in ROLES.items() if val[0] & bit]
        elif (opt, sub) == (2, 7) and len(val) >= 2:
            d.instance = (val[0] << 8) | val[1]
        elif (opt, sub) == (2, 5):
            d.options = [f"{val[k]}.{val[k + 1]}" for k in range(0, len(val) - 1, 2)]
        i += 4 + ln + (ln % 2)
    return fid, svc, stype, xid, src, d


# ---------------------------------------------------------------- links
class Link:
    """An Ethernet segment endpoint: send(frame); frames arrive on .queue."""
    mac: bytes

    def __init__(self):
        self.queue: asyncio.Queue = asyncio.Queue(maxsize=4096)

    def deliver(self, frame: bytes) -> None:
        try:
            self.queue.put_nowait(frame)
        except asyncio.QueueFull:
            pass

    def send(self, frame: bytes) -> None:
        raise NotImplementedError

    def close(self) -> None:
        pass


class RawLink(Link):
    """AF_PACKET socket on one interface, PROFINET EtherType only (Linux; the container needs CAP_NET_RAW and the
    host network, or a macvlan / dedicated interface on the PROFINET segment)."""

    def __init__(self, interface: str):
        super().__init__()
        if not hasattr(socket, "AF_PACKET"):
            raise DcpError("raw Ethernet needs Linux (AF_PACKET)")
        try:
            self.sock = socket.socket(socket.AF_PACKET, socket.SOCK_RAW, socket.htons(ETHERTYPE))
            self.sock.bind((interface, ETHERTYPE))
        except PermissionError:
            raise DcpError("no permission for raw Ethernet: run the connector with CAP_NET_RAW") from None
        except OSError as exc:
            raise DcpError(f"interface {interface}: {exc}") from None
        self.sock.setblocking(False)
        self.interface = interface
        try:
            with open(f"/sys/class/net/{interface}/address") as f:
                self.mac = mac_bytes(f.read().strip())
        except OSError:
            self.mac = bytes(6)
        if self.mac == bytes(6):                                 # loopback has no address: use a locally administered one
            self.mac = bytes([0x02]) + os.urandom(5)
        asyncio.get_running_loop().add_reader(self.sock.fileno(), self._readable)

    def _readable(self) -> None:
        while True:
            try:
                frame, addr = self.sock.recvfrom(1600)
            except (BlockingIOError, InterruptedError):
                return
            except OSError:
                return
            if addr[2] == socket.PACKET_OUTGOING:                 # our own frames
                continue
            self.deliver(frame)

    def send(self, frame: bytes) -> None:
        frame = frame[:6] + self.mac + frame[12:]
        self.sock.send(frame)

    def close(self) -> None:
        try:
            asyncio.get_running_loop().remove_reader(self.sock.fileno())
        except (RuntimeError, ValueError):
            pass
        self.sock.close()


class Segment:
    """An in-memory Ethernet segment (tests, demos): frames go to every other endpoint whose MAC matches the
    destination, or to all for multicast / broadcast."""

    def __init__(self):
        self.ends: list[Link] = []

    def join(self, mac: bytes | None = None) -> "SegmentLink":
        end = SegmentLink(self, mac or bytes([0x02]) + os.urandom(5))
        self.ends.append(end)
        return end


class SegmentLink(Link):
    def __init__(self, seg: Segment, mac: bytes):
        super().__init__()
        self.seg, self.mac = seg, mac

    def send(self, frame: bytes) -> None:
        frame = frame[:6] + self.mac + frame[12:]
        dst = frame[:6]
        for end in self.seg.ends:
            if end is not self and (dst[0] & 1 or dst == end.mac):
                end.deliver(frame)

    def close(self) -> None:
        if self in self.seg.ends:
            self.seg.ends.remove(self)


def open_link(interface: str) -> Link:
    """Production: a raw socket on the named interface. Tests and demos replace this function."""
    return RawLink(interface)


async def identify_all(link: Link, timeout_s: float = 2.0, name: str | None = None) -> list[Device]:
    """Send Identify and collect the answers that arrive within timeout_s (devices spread their answers out)."""
    xid = random.getrandbits(32)
    while not link.queue.empty():
        link.queue.get_nowait()
    link.send(identify(link.mac, xid, name, delay_factor=max(1, min(int(timeout_s * 100) - 10, 6400))))
    found: dict[str, Device] = {}
    loop = asyncio.get_running_loop()
    end = loop.time() + timeout_s
    while (left := end - loop.time()) > 0:
        try:
            frame = await asyncio.wait_for(link.queue.get(), left)
        except asyncio.TimeoutError:
            break
        try:
            fid, svc, stype, rxid, _src, dev = parse(frame)
        except (DcpError, struct.error):
            continue
        if fid == FRAME_IDENTIFY_RES and svc == SVC_IDENTIFY and rxid == xid and dev:
            found[dev.mac] = dev
    return list(found.values())
