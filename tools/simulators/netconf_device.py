"""A NETCONF server (SSH subsystem "netconf", RFC 6241 / 6242) for the connector tests and the demo (Opcare DAQ): an
edge router with ietf-interfaces (NMDA, counters that grow), ietf-system (platform, clock) and an optical-transport
module (transceiver power and temperature, written here as "opcare-optics"), answering <get> and <get-config> with
subtree filtering, base:1.0 and base:1.1 framing, and RFC 5277 notifications (a link goes down and up again).

Any RPC that would change the device (edit-config, copy-config, delete-config, lock, commit, kill-session...) is
answered with rpc-error access-denied and recorded in `writes`. CI checks this simulator with ncclient (an
independent client) and its data against the published YANG modules with yanglint.

    python tools/simulators/netconf_device.py --port 8300         # user netconf / password Netconf@2026
"""
from __future__ import annotations

import argparse
import asyncio
import datetime
import math
import pathlib
import sys
import time
import xml.etree.ElementTree as ET

for _p in ("connectors/netconf", "connectors/sdk-python"):
    sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[2] / _p))
from netconf_connector import proto as P  # noqa: E402  (framing and XML helpers only)

IF = "urn:ietf:params:xml:ns:yang:ietf-interfaces"
IANA = "urn:ietf:params:xml:ns:yang:iana-if-type"
SYS = "urn:ietf:params:xml:ns:yang:ietf-system"
OPT = "urn:opcare:params:xml:ns:yang:opcare-optics"
NCN = "urn:ietf:params:xml:ns:yang:ietf-netconf-notifications"
CAPS = [P.BASE10, P.BASE11, "urn:ietf:params:netconf:capability:notification:1.0", "urn:ietf:params:netconf:capability:interleave:1.0",
        f"{IF}?module=ietf-interfaces&revision=2018-02-20", f"{IANA}?module=iana-if-type&revision=2017-01-19",
        f"{SYS}?module=ietf-system&revision=2014-08-06", f"{OPT}?module=opcare-optics&revision=2026-12-01",
        f"{NCN}?module=ietf-netconf-notifications&revision=2012-02-06"]
READ = {"get", "get-config", "get-schema", "create-subscription", "close-session"}
PORTS = [("ge-0/0/0", "Uplink to core-1", 10_000_000_000), ("ge-0/0/1", "Uplink to core-2", 10_000_000_000),
         ("ge-0/0/2", "Customer A", 1_000_000_000), ("ge-0/0/3", "Customer B (spare)", 1_000_000_000)]


def iso(t: float) -> str:
    return datetime.datetime.fromtimestamp(t, datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


class Router:
    def __init__(self, t0: float | None = None, flap_every: float = 10 ** 9):
        self.t0 = time.time() if t0 is None else t0
        self.flap_every = flap_every                 # ge-0/0/2 goes down for a few seconds every flap_every s

    def down(self, now: float | None = None) -> bool:
        x = ((time.time() if now is None else now) - self.t0) % self.flap_every
        return self.flap_every < 10 ** 8 and self.flap_every - 4 <= x

    def data(self, config_only: bool = False) -> ET.Element:
        t = time.time() - self.t0
        root = ET.Element(f"{{{P.NC}}}data")
        ifs = ET.SubElement(root, f"{{{IF}}}interfaces")
        for i, (name, desc, speed) in enumerate(PORTS):
            e = ET.SubElement(ifs, f"{{{IF}}}interface")
            ET.SubElement(e, f"{{{IF}}}name").text = name
            ET.SubElement(e, f"{{{IF}}}description").text = desc
            ET.SubElement(e, f"{{{IF}}}type", {"xmlns:ianaift": IANA}).text = "ianaift:ethernetCsmacd"
            ET.SubElement(e, f"{{{IF}}}enabled").text = "false" if i == 3 else "true"
            if config_only:
                continue
            up = i != 3 and not (i == 2 and self.down())
            ET.SubElement(e, f"{{{IF}}}admin-status").text = "down" if i == 3 else "up"
            ET.SubElement(e, f"{{{IF}}}oper-status").text = "up" if up else "down"
            ET.SubElement(e, f"{{{IF}}}if-index").text = str(500 + i)
            ET.SubElement(e, f"{{{IF}}}phys-address").text = f"00:1b:21:3a:4c:{10 + i:02x}"
            ET.SubElement(e, f"{{{IF}}}speed").text = str(speed)
            st = ET.SubElement(e, f"{{{IF}}}statistics")
            ET.SubElement(st, f"{{{IF}}}discontinuity-time").text = iso(self.t0)
            rate = [180e6, 95e6, 12e6, 0][i]
            ET.SubElement(st, f"{{{IF}}}in-octets").text = str(int(10 ** 12 * (i + 1) + rate * t))
            ET.SubElement(st, f"{{{IF}}}in-unicast-pkts").text = str(int(10 ** 9 * (i + 1) + rate / 800 * t))
            ET.SubElement(st, f"{{{IF}}}in-errors").text = str(int(t / 600) if i == 2 else 0)
            ET.SubElement(st, f"{{{IF}}}out-octets").text = str(int(7 * 10 ** 11 * (i + 1) + rate * 0.6 * t))
            ET.SubElement(st, f"{{{IF}}}out-errors").text = "0"
        sysc = ET.SubElement(root, f"{{{SYS}}}system")
        ET.SubElement(sysc, f"{{{SYS}}}hostname").text = "edge-rtr-07"
        ET.SubElement(sysc, f"{{{SYS}}}location").text = "Cairo DC1, row C, rack 07"
        if not config_only:
            ss = ET.SubElement(root, f"{{{SYS}}}system-state")
            pl = ET.SubElement(ss, f"{{{SYS}}}platform")
            for k, v in (("os-name", "OpcareOS"), ("os-release", "24.4R1"), ("os-version", "24.4R1.9"), ("machine", "x86_64")):
                ET.SubElement(pl, f"{{{SYS}}}{k}").text = v
            ck = ET.SubElement(ss, f"{{{SYS}}}clock")
            ET.SubElement(ck, f"{{{SYS}}}current-datetime").text = iso(time.time())
            ET.SubElement(ck, f"{{{SYS}}}boot-datetime").text = iso(self.t0 - 86400 * 41)
            op = ET.SubElement(root, f"{{{OPT}}}optics")
            for i, name in enumerate(n for n, _, _ in PORTS[:3]):
                tr = ET.SubElement(op, f"{{{OPT}}}transceiver")
                ET.SubElement(tr, f"{{{OPT}}}port").text = name
                ET.SubElement(tr, f"{{{OPT}}}vendor").text = "Opcare Optics"
                ET.SubElement(tr, f"{{{OPT}}}rx-power-dbm").text = f"{-3.1 - 0.7 * i + 0.1 * math.sin(t / 30 + i):.2f}"
                ET.SubElement(tr, f"{{{OPT}}}tx-power-dbm").text = f"{-1.9 - 0.2 * i:.2f}"
                ET.SubElement(tr, f"{{{OPT}}}temperature-celsius").text = f"{38.5 + 2 * i + 0.3 * math.sin(t / 50):.1f}"
        return root


def apply_filter(data: ET.Element, flt: ET.Element | None) -> ET.Element:
    """RFC 6241 6.2 subtree filtering (namespace selection, containment, content match and selection nodes); the
    results of all filter branches are merged, so a node is returned once."""
    if flt is None or not len(flt):
        return data
    mark: dict[int, str] = {}

    def match(e: ET.Element, f: ET.Element) -> bool:
        if P.local(e.tag) != P.local(f.tag) or (P.ns_of(f.tag) and P.ns_of(f.tag) != P.ns_of(e.tag)):
            return False
        if not len(f):
            txt = (f.text or "").strip()
            if txt and (e.text or "").strip() != txt:
                return False
            mark[id(e)] = "full"
            return True
        content = [c for c in f if not len(c) and (c.text or "").strip()]
        for c in content:
            ch = [x for x in e if P.local(x.tag) == P.local(c.tag)]
            if not ch or (ch[0].text or "").strip() != (c.text or "").strip():
                return False
        selected = [c for c in f if c not in content]
        if not selected:
            mark[id(e)] = "full"
            return True
        hit = False
        for s in selected:
            for x in e:
                hit |= match(x, s)
        if not hit:
            return False
        for c in content:
            for x in e:
                if P.local(x.tag) == P.local(c.tag):
                    mark[id(x)] = "full"
        if mark.get(id(e)) != "full":
            mark[id(e)] = "partial"
        return True

    def copy(e: ET.Element) -> ET.Element:
        if mark.get(id(e)) == "full":
            return e
        out = ET.Element(e.tag, e.attrib)
        out.extend(copy(x) for x in e if id(x) in mark)
        return out

    for f in flt:
        for e in data:
            match(e, f)
    out = ET.Element(data.tag)
    out.extend(copy(e) for e in data if id(e) in mark)
    return out


class Session:
    def __init__(self, srv: "NetconfDevice", sid: int):
        self.srv, self.sid = srv, sid
        self.framer = P.Framer()
        self.hello_done = False
        self.subscribed = False


class NetconfDevice:
    def __init__(self, username: str = "netconf", password: str = "Netconf@2026", flap_every: float = 10 ** 9, base11: bool = True):
        self.username, self.password = username, password
        self.router = Router(flap_every=flap_every)
        self.base11 = base11
        self.rpcs: list[str] = []
        self.writes: list[str] = []
        self.sessions_opened = self.sessions_closed = 0
        self.server = None
        self.port = 0
        self.fingerprint = None
        self._sid = 0
        self.subscribers: list = []

    # ------------------------------------------------------------ RPCs
    def handle(self, s: Session, msg: bytes) -> bytes | None:
        root = P.safe_xml(msg)
        if P.local(root.tag) == "hello":
            caps, _ = P.parse_hello(msg)
            s.framer.chunked = self.base11 and P.BASE11 in caps
            s.hello_done = True
            return None
        mid = root.get("message-id", "")
        op = next(iter(root), None)
        name = P.local(op.tag) if op is not None else ""
        self.rpcs.append(name)
        ok = f'<rpc-reply message-id="{mid}" xmlns="{P.NC}">'
        if name not in READ:
            self.writes.append(name)
            return (ok + "<rpc-error><error-type>protocol</error-type><error-tag>access-denied</error-tag><error-severity>error</error-severity>"
                    "<error-message>read-only simulator</error-message></rpc-error></rpc-reply>").encode()
        if name in ("get", "get-config"):
            flt = next((c for c in op if P.local(c.tag) == "filter"), None)
            data = apply_filter(self.router.data(config_only=name == "get-config"), flt)
            return (ok + ET.tostring(data, encoding="unicode") + "</rpc-reply>").encode()
        if name == "create-subscription":
            s.subscribed = True
            return (ok + "<ok/></rpc-reply>").encode()
        if name == "close-session":
            return (ok + "<ok/></rpc-reply>").encode()
        return (ok + "<rpc-error><error-type>application</error-type><error-tag>operation-not-supported</error-tag><error-severity>error"
                     "</error-severity></rpc-error></rpc-reply>").encode()

    # ------------------------------------------------------------ SSH
    async def _process(self, proc) -> None:
        import asyncssh
        if proc.subsystem != "netconf":
            proc.exit(1)
            return
        self._sid += 1
        s = Session(self, self._sid)
        self.sessions_opened += 1
        proc.stdout.write(P.frame(P.hello(CAPS if self.base11 else [c for c in CAPS if c != P.BASE11], s.sid), False))
        watcher = asyncio.create_task(self._notify(s, proc))
        try:
            while True:
                data = await proc.stdin.read(65536)
                if not data:
                    break
                msgs = s.framer.feed(data)
                while msgs:
                    msg = msgs.pop(0)
                    was_chunked = s.framer.chunked
                    out = self.handle(s, msg)
                    if s.framer.chunked != was_chunked:               # after the hello: what followed it in the same read is chunked
                        msgs += s.framer.feed(b"")
                    if out is not None:
                        proc.stdout.write(P.frame(out, s.framer.chunked))
                        if b"<ok/>" in out and self.rpcs and self.rpcs[-1] == "close-session":
                            raise EOFError
        except (EOFError, asyncssh.BreakReceived, asyncssh.ConnectionLost, ConnectionError, P.NetconfError):
            pass
        finally:
            watcher.cancel()
            self.sessions_closed += 1
            proc.exit(0)

    async def _notify(self, s: Session, proc) -> None:
        was = self.router.down()
        while True:
            await asyncio.sleep(0.5)
            now = self.router.down()
            if s.subscribed and now != was:
                body = (f'<notification xmlns="{P.NOTIF}"><eventTime>{iso(time.time())}</eventTime>'
                        f'<link-{"down" if now else "up"} xmlns="{OPT}"><port>ge-0/0/2</port><perceived-severity>{"major" if now else "cleared"}'
                        f'</perceived-severity></link-{"down" if now else "up"}></notification>').encode()
                proc.stdout.write(P.frame(body, s.framer.chunked))
            was = now

    async def start(self, host: str = "127.0.0.1", port: int = 0) -> "NetconfDevice":
        import asyncssh
        key = asyncssh.generate_private_key("ssh-ed25519")
        self.fingerprint = key.get_fingerprint("sha256")
        dev = self

        class Server(asyncssh.SSHServer):
            def begin_auth(self, username):
                return True

            def password_auth_supported(self):
                return True

            def validate_password(self, username, password):
                return username == dev.username and password == dev.password

        self.server = await asyncssh.create_server(Server, host, port, server_host_keys=[key], process_factory=self._process,
                                                   encoding=None, allow_scp=False)
        self.port = self.server.sockets[0].getsockname()[1]
        return self

    def stop(self) -> None:
        if self.server:
            self.server.close()


async def _main(port: int) -> None:
    d = await NetconfDevice(flap_every=120).start("0.0.0.0", port)
    print(f"NETCONF device on ssh {d.port} (netconf / Netconf@2026), host key {d.fingerprint}")
    await asyncio.Event().wait()


if __name__ == "__main__":
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--port", type=int, default=8300)
    asyncio.run(_main(ap.parse_args().port))
