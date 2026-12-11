"""GigE Vision Control Protocol (GVCP, UDP 3956) as a monitoring application: discovery, READREG and READMEM only.

A GigE Vision device answers reads from any application without control privilege ("monitor access"); this client never
asks for control (no write to the CCP register), never writes a register or memory and never requests packet resends.
Opcare's own implementation (GigE Vision 2.x, AIA), standard library only.
"""
from __future__ import annotations

import asyncio
import io
import re
import socket
import struct
import zipfile


def no_connreset(s: socket.socket) -> None:
    """Windows only: WSAIoctl(SIO_UDP_CONNRESET, FALSE) — Python's socket.ioctl does not offer that control."""
    import sys
    if sys.platform != "win32":
        return
    try:
        import ctypes
        flag, returned = ctypes.c_uint32(0), ctypes.c_uint32(0)
        ctypes.windll.ws2_32.WSAIoctl(ctypes.c_size_t(s.fileno()), ctypes.c_uint32(0x9800000C), ctypes.byref(flag), 4, None, 0,
                                      ctypes.byref(returned), None, None)
    except Exception:                                              # noqa: BLE001 - best effort
        pass


def udp_socket(host: str, port: int, family: int = socket.AF_INET) -> socket.socket:
    """A bound UDP socket. On Windows an ICMP 'port unreachable' would otherwise make the socket's next receive fail
    (WSAECONNRESET) and stop asyncio's reading: that report is switched off (SIO_UDP_CONNRESET)."""
    s = socket.socket(family, socket.SOCK_DGRAM)
    no_connreset(s)
    s.bind((host, port))
    s.setblocking(False)
    return s

PORT = 3956
DISCOVERY, READREG, READMEM, PENDING_ACK = 0x0002, 0x0080, 0x0084, 0x0089
ACK_OF = {DISCOVERY: 0x0003, READREG: 0x0081, READMEM: 0x0085}
GUARD_NAME = {DISCOVERY: "DISCOVERY", READREG: "READREG", READMEM: "READMEM"}
STATUS = {0x8001: "not implemented", 0x8002: "invalid parameter", 0x8003: "invalid address", 0x8004: "write protect",
          0x8005: "bad alignment", 0x8006: "access denied", 0x8007: "busy", 0x800B: "local problem", 0x800C: "message mismatch",
          0x800D: "invalid protocol", 0x800E: "no message", 0x800F: "packet unavailable", 0x8010: "data overrun",
          0x8011: "invalid header", 0x8FFF: "error"}
MAX_READMEM = 536

# bootstrap registers (GigE Vision 2.x, table 28-1)
REG = {"version": 0x0000, "device_mode": 0x0004, "mac_high": 0x0008, "mac_low": 0x000C, "ip_config": 0x0014, "ip": 0x0024,
       "subnet": 0x0034, "gateway": 0x0044, "first_url": 0x0200, "second_url": 0x0400, "interfaces": 0x0600,
       "message_channels": 0x0900, "stream_channels": 0x0904, "gvcp_capability": 0x0934, "heartbeat_timeout": 0x0938,
       "tick_high": 0x093C, "tick_low": 0x0940, "ccp": 0x0A00, "primary_port": 0x0A10, "primary_ip": 0x0A14,
       "mcda": 0x0B10, "scp0": 0x0D00, "scps0": 0x0D04, "scpd0": 0x0D08, "scda0": 0x0D18}
STRINGS = {"manufacturer": (0x0048, 32), "model": (0x0068, 32), "device_version": (0x0088, 32), "manufacturer_info": (0x00A8, 48),
           "serial": (0x00D8, 16), "user_name": (0x00E8, 16)}


class GvcpError(Exception):
    def __init__(self, code: str, message: str, status: int | None = None):
        super().__init__(message)
        self.code, self.status = code, status


def cstr(b: bytes) -> str:
    return b.split(b"\x00", 1)[0].decode("latin-1").strip()


def ip_str(v: int) -> str:
    return socket.inet_ntoa(struct.pack(">I", v))


def parse_discovery(p: bytes) -> dict:
    """The DISCOVERY_ACK payload (the first 248 bytes of the bootstrap registers)."""
    if len(p) < 0xF8:
        raise GvcpError("PROTOCOL_ERROR", "short discovery answer")
    ver, mode = struct.unpack(">II", p[0:8])
    mac = p[0x0A:0x10]
    return {"spec_version": f"{ver >> 16}.{ver & 0xFFFF}", "device_class": ("transmitter", "receiver", "transceiver", "peripheral")[(mode >> 28) & 3]
            if (mode >> 28) & 7 < 4 else "other", "mac": ":".join(f"{b:02x}" for b in mac), "ip": ip_str(struct.unpack(">I", p[0x24:0x28])[0]),
            "subnet": ip_str(struct.unpack(">I", p[0x34:0x38])[0]), **{k: cstr(p[a:a + n]) for k, (a, n) in STRINGS.items()}}


class _Proto(asyncio.DatagramProtocol):
    def __init__(self, client: "GvcpClient"):
        self.client = client

    def datagram_received(self, data, addr):
        self.client._on(data, addr)

    def error_received(self, exc):
        self.client._error(exc)


class GvcpClient:
    def __init__(self, host: str, port: int = PORT, guard=None, timeout: float = 1.0, retries: int = 2):
        self.host, self.port, self.guard, self.timeout, self.retries = host, port, guard, timeout, retries
        self.transport = None
        self.req_id = 0
        self.waiting: dict[int, asyncio.Future] = {}
        self.lock = asyncio.Lock()            # one outstanding command at a time, as GVCP requires
        self.multi: bool | None = None
        self.stats = {"commands": 0, "retries": 0, "timeouts": 0, "pending_acks": 0}

    async def open(self) -> "GvcpClient":
        loop = asyncio.get_running_loop()
        self.transport, _ = await loop.create_datagram_endpoint(lambda: _Proto(self), sock=udp_socket("0.0.0.0", 0))
        return self

    def close(self) -> None:
        if self.transport:
            self.transport.close()
            self.transport = None

    def _on(self, data: bytes, addr) -> None:
        if len(data) < 8 or addr[0] != self.target_ip:
            return
        status, answer, length, ack_id = struct.unpack(">HHHH", data[:8])
        fut = self.waiting.get(ack_id)
        if fut is None or fut.done():
            return
        if answer == PENDING_ACK:                                        # the device needs longer: wait as long as it says
            self.stats["pending_acks"] += 1
            fut.extend = struct.unpack(">HH", data[8:12])[1] / 1000 if len(data) >= 12 else self.timeout
            return
        fut.set_result((status, answer, data[8:8 + length]))

    def _error(self, exc) -> None:
        for f in self.waiting.values():
            if not f.done():
                f.set_exception(GvcpError("CONN_REFUSED", f"{self.host}: {exc}"))

    @property
    def target_ip(self) -> str:
        return self._ip if hasattr(self, "_ip") else self.host

    async def _resolve(self) -> None:
        if not hasattr(self, "_ip"):
            infos = await asyncio.get_running_loop().getaddrinfo(self.host, self.port, family=socket.AF_INET, type=socket.SOCK_DGRAM)
            if not infos:
                raise GvcpError("ADDR_INVALID", f"cannot resolve {self.host}")
            self._ip = infos[0][4][0]

    async def command(self, cmd: int, payload: bytes = b"") -> bytes:
        if self.guard is not None:
            self.guard.check(GUARD_NAME.get(cmd, f"0x{cmd:04x}"))
        if self.transport is None:
            await self.open()
        await self._resolve()
        async with self.lock:
            self.req_id = self.req_id % 0xFFFF + 1
            rid = self.req_id
            pkt = struct.pack(">BBHHH", 0x42, 0x01, cmd, len(payload), rid) + payload
            loop = asyncio.get_running_loop()
            fut = loop.create_future()
            fut.extend = None
            self.waiting[rid] = fut
            try:
                for attempt in range(self.retries + 1):
                    self.stats["commands"] += 1
                    if attempt:
                        self.stats["retries"] += 1
                    self.transport.sendto(pkt, (self._ip, self.port))
                    wait = self.timeout
                    while True:
                        try:
                            status, answer, data = await asyncio.wait_for(asyncio.shield(fut), wait)
                            break
                        except asyncio.TimeoutError:
                            if fut.extend:
                                wait, fut.extend = fut.extend, None
                                continue
                            status = None
                            break
                    if status is not None:
                        break
                else:
                    self.stats["timeouts"] += 1
                    raise GvcpError("CONN_TIMEOUT", f"no GVCP answer from {self.host}:{self.port}")
            finally:
                self.waiting.pop(rid, None)
        if answer != ACK_OF.get(cmd):
            raise GvcpError("PROTOCOL_ERROR", f"unexpected GVCP answer 0x{answer:04x}")
        if status:
            name = STATUS.get(status, f"0x{status:04x}")
            code = {0x8003: "POINT_NOT_FOUND", 0x8006: "DEVICE_BUSY", 0x8007: "DEVICE_BUSY", 0x8001: "OP_UNSUPPORTED"}.get(status, "PROTOCOL_ERROR")
            raise GvcpError(code, f"{self.host}: {name}", status)
        return data

    async def discover(self) -> dict:
        return parse_discovery(await self.command(DISCOVERY))

    async def readregs(self, addresses: list[int]) -> list[int]:
        """Several registers per READREG when the device takes it (at most 135), else one at a time."""
        out = []
        step = 135 if self.multi is not False else 1
        k = 0
        while k < len(addresses):
            chunk = addresses[k:k + step]
            try:
                data = await self.command(READREG, b"".join(struct.pack(">I", a) for a in chunk))
                if len(data) < 4 * len(chunk):
                    raise GvcpError("PROTOCOL_ERROR", "short READREG answer")
            except GvcpError as e:
                if len(chunk) > 1 and e.code in ("PROTOCOL_ERROR", "OP_UNSUPPORTED") or (len(chunk) > 1 and e.status == 0x8002):
                    self.multi, step = False, 1                          # this device reads one register per command
                    continue
                raise
            if len(chunk) > 1:
                self.multi = True
            out += list(struct.unpack(f">{len(chunk)}I", data[:4 * len(chunk)]))
            k += len(chunk)
        return out

    async def readreg(self, address: int) -> int:
        return (await self.readregs([address]))[0]

    async def readmem(self, address: int, length: int) -> bytes:
        out = bytearray()
        a, end = address & ~3, address + length
        while a < end:
            n = min(MAX_READMEM, (end - a + 3) & ~3)
            data = await self.command(READMEM, struct.pack(">IHH", a, 0, n))
            if len(data) < 4 + n or struct.unpack(">I", data[:4])[0] != a:
                raise GvcpError("PROTOCOL_ERROR", "bad READMEM answer")
            out += data[4:4 + n]
            a += n
        off = address - (address & ~3)
        return bytes(out[off:off + length])

    async def bootstrap(self, strings: bool = True) -> dict:
        """Identity and state from the bootstrap registers (the name strings only when asked: they do not change)."""
        regs = ["version", "mac_high", "mac_low", "ip", "stream_channels", "heartbeat_timeout", "ccp", "scp0", "scps0", "scda0",
                "gvcp_capability", "tick_high", "tick_low"]
        v = dict(zip(regs, await self.readregs([REG[r] for r in regs])))
        names = {k: cstr(await self.readmem(a, n)) for k, (a, n) in STRINGS.items()} if strings else {}
        info = {**names, "spec_version": f"{v['version'] >> 16}.{v['version'] & 0xFFFF}",
                "mac": ":".join(f"{b:02x}" for b in struct.pack(">HI", v["mac_high"] & 0xFFFF, v["mac_low"])),
                "ip": ip_str(v["ip"]), "stream_channels": v["stream_channels"], "heartbeat_timeout_ms": v["heartbeat_timeout"],
                "control": "exclusive" if v["ccp"] & 1 else "controlled" if v["ccp"] & 2 else "free",
                "stream_port": v["scp0"] & 0xFFFF, "stream_packet_size": v["scps0"] & 0xFFFF,
                "stream_destination": f"{ip_str(v['scda0'])}:{v['scp0'] & 0xFFFF}" if v["scda0"] else "",
                "tick_frequency": (v["tick_high"] << 32) | v["tick_low"]}
        info["controller_ip"] = ""
        if v["ccp"] & 3:                                                 # who controls it (primary application IP, 2.0; optional)
            try:
                ip = await self.readreg(REG["primary_ip"])
                info["controller_ip"] = ip_str(ip) if ip else ""
            except GvcpError as e:
                if e.code in ("CONN_TIMEOUT", "DEVICE_BUSY"):
                    raise
        return info

    async def xml(self) -> tuple[str, bytes]:
        """The GenICam description named by the first (else second) URL register: (url, XML bytes)."""
        last = None
        for reg in ("first_url", "second_url"):
            url = cstr(await self.readmem(REG[reg], 512))
            m = re.match(r"(?i)^local:(?:///)?([^;]+);([0-9a-f]+);([0-9a-f]+)", url)
            if not m:
                last = url
                continue
            name, addr, length = m.group(1), int(m.group(2), 16), int(m.group(3), 16)
            if length > 16 * 1024 * 1024:
                raise GvcpError("PROTOCOL_ERROR", "GenICam file larger than 16 MiB")
            data = await self.readmem(addr, length)
            if name.lower().endswith(".zip") or data[:2] == b"PK":
                try:
                    with zipfile.ZipFile(io.BytesIO(data)) as z:
                        member = next(n for n in z.namelist() if n.lower().endswith(".xml"))
                        info = z.getinfo(member)
                        if info.file_size > 64 * 1024 * 1024:
                            raise GvcpError("PROTOCOL_ERROR", "GenICam XML larger than 64 MiB")
                        data = z.read(member)
                except (zipfile.BadZipFile, StopIteration):
                    raise GvcpError("PROTOCOL_ERROR", f"bad GenICam zip file {name}") from None
            return url, data
        raise GvcpError("OP_UNSUPPORTED", f"the GenICam description is not in the camera ({last or 'no URL'}): "
                                          "only Local: URLs are read")


async def broadcast_discovery(guard, listen_s: float, target: tuple[str, int] = ("255.255.255.255", PORT)) -> list[dict]:
    """DISCOVERY_CMD to the broadcast address (or one address) with the 'allow broadcast acknowledge' flag."""
    if guard is not None:
        guard.check("DISCOVERY")
    loop = asyncio.get_running_loop()
    found: dict[str, dict] = {}

    class P(asyncio.DatagramProtocol):
        def datagram_received(self, data, addr):
            if len(data) >= 8 + 0xF8 and struct.unpack(">H", data[2:4])[0] == 0x0003:
                try:
                    found[addr[0]] = {**parse_discovery(data[8:]), "host": addr[0], "port": addr[1]}
                except GvcpError:
                    pass

    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    sock.setsockopt(socket.SOL_SOCKET, socket.SO_BROADCAST, 1)
    sock.bind(("0.0.0.0", 0))
    tr, _ = await loop.create_datagram_endpoint(P, sock=sock)
    try:
        for _ in range(2):
            tr.sendto(struct.pack(">BBHHH", 0x42, 0x11, DISCOVERY, 0, 0xFFFF), target)
            await asyncio.sleep(listen_s / 2)
    finally:
        tr.close()
    return sorted(found.values(), key=lambda d: d["host"])
