"""TCP receiving for listener connectors (spec section 2 rule 4, draft.8): one port from the configuration,
connections only from configured sender addresses, every other peer closed at once and counted.
"""
from __future__ import annotations

import asyncio
import ipaddress
import ssl

from .core import ConnectorError


class Senders:
    """Maps a peer address to the configured sender id (first match wins); host may be an address or a network."""

    def __init__(self, senders: list[dict]):
        self.nets = [(s["id"], ipaddress.ip_network(s["host"], strict=False)) for s in senders]

    def match(self, ip: str) -> str | None:
        try:
            addr = ipaddress.ip_address(ip)
        except ValueError:
            return None
        if addr.version == 6 and addr.ipv4_mapped:
            addr = addr.ipv4_mapped
        for sid, net in self.nets:
            if addr.version == net.version and addr in net:
                return sid
        return None


class TcpListener:
    """Accepts connections from known senders and hands each to on_connection(reader, writer, sender_id)."""

    def __init__(self, host: str, port: int, senders: Senders, on_connection, ssl_ctx: ssl.SSLContext | None = None,
                 max_connections: int = 64):
        self.host, self.port, self.senders, self.on_connection, self.ssl_ctx = host, port, senders, on_connection, ssl_ctx
        self.max_connections = max_connections
        self.server: asyncio.base_events.Server | None = None
        self.refused_unknown = 0
        self.open: set[asyncio.Task] = set()

    async def open_port(self) -> None:
        try:
            self.server = await asyncio.start_server(self._accept, self.host, self.port, ssl=self.ssl_ctx,
                                                     reuse_address=True)
        except OSError as exc:
            raise ConnectorError("CONN_REFUSED", f"cannot listen on tcp port {self.port}: {exc.strerror or exc}") from None

    @property
    def bound_port(self) -> int:
        return self.server.sockets[0].getsockname()[1] if self.server and self.server.sockets else self.port

    async def _accept(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        peer = writer.get_extra_info("peername") or ("", 0)
        sid = self.senders.match(peer[0])
        if sid is None or len(self.open) >= self.max_connections:
            self.refused_unknown += sid is None
            writer.close()
            return
        task = asyncio.current_task()
        self.open.add(task)
        try:
            await self.on_connection(reader, writer, sid)
        except (ConnectionError, asyncio.IncompleteReadError, ssl.SSLError, OSError):
            pass
        finally:
            self.open.discard(task)
            writer.close()

    async def close(self) -> None:
        if self.server:
            self.server.close()
            for t in list(self.open):
                t.cancel()
            await asyncio.gather(*self.open, return_exceptions=True)
            try:
                await asyncio.wait_for(self.server.wait_closed(), 2)
            except asyncio.TimeoutError:
                pass
            self.server = None


def server_tls(tls: dict | None, secret_path) -> ssl.SSLContext | None:
    """TLS for a listener: our certificate (client_cert_ref / client_key_ref hold the node's own certificate);
    with ca_cert_ref, senders must present a certificate from that CA (mutual TLS)."""
    if not tls or not tls.get("enabled"):
        return None
    if not tls.get("client_cert_ref"):
        raise ConnectorError("CFG_INVALID", "TLS on a listener needs the node certificate (tls.client_cert_ref)")
    ctx = ssl.create_default_context(ssl.Purpose.CLIENT_AUTH)
    ctx.load_cert_chain(str(secret_path(tls["client_cert_ref"])),
                        str(secret_path(tls["client_key_ref"])) if tls.get("client_key_ref") else None)
    if tls.get("ca_cert_ref"):
        ctx.load_verify_locations(cafile=str(secret_path(tls["ca_cert_ref"])))
        ctx.verify_mode = ssl.CERT_REQUIRED
    return ctx


def client_tls(tls: dict | None, secret, secret_path) -> ssl.SSLContext | None:
    if not tls or not tls.get("enabled"):
        return None
    ctx = ssl.create_default_context()
    if tls.get("ca_cert_ref"):
        ctx.load_verify_locations(cadata=secret(tls["ca_cert_ref"]))
    if tls.get("client_cert_ref"):
        ctx.load_cert_chain(str(secret_path(tls["client_cert_ref"])),
                            str(secret_path(tls["client_key_ref"])) if tls.get("client_key_ref") else None)
    if tls.get("insecure_skip_verify"):
        ctx.check_hostname, ctx.verify_mode = False, ssl.CERT_NONE
    return ctx
