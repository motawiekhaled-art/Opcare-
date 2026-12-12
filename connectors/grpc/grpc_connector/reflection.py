"""gRPC server reflection (grpc.reflection.v1 and, for older servers, v1alpha — same messages), Opcare's own code:
lists services and loads the file descriptors (with their dependencies) that describe a service's methods and
messages, so requests can be encoded and responses decoded without .proto files. Also the server side for the
simulators.
"""
from __future__ import annotations

import asyncio

from opcare_connector_sdk import ConnectorError

from . import grpc as G
from . import protobuf as pb

SERVICES = ("grpc.reflection.v1.ServerReflection", "grpc.reflection.v1alpha.ServerReflection")
R = pb.Registry()
R.message(".r.Request", (1, "host", "string"), (3, "file_by_filename", "string"), (4, "file_containing_symbol", "string"),
          (7, "list_services", "string"))
R.message(".r.Response", (1, "valid_host", "string"), (4, "file_descriptor_response", "message", False, ".r.Files"),
          (6, "list_services_response", "message", False, ".r.Services"), (7, "error_response", "message", False, ".r.Error"))
R.message(".r.Files", (1, "file_descriptor_proto", "bytes", True))
R.message(".r.Services", (1, "service", "message", True, ".r.Service"))
R.message(".r.Service", (1, "name", "string"))
R.message(".r.Error", (1, "error_code", "int32"), (2, "error_message", "string"))


class Reflection:
    """One reflection stream on a channel; `registry` collects everything loaded."""

    def __init__(self, ch: G.Channel, timeout: float = 10.0):
        self.ch, self.timeout = ch, timeout
        self.registry = pb.Registry()
        self.files: set[str] = set()
        self.version: str | None = None
        self.call: G.Call | None = None

    async def _ask(self, req: dict) -> dict:
        if self.call is None:
            last = None
            for svc in SERVICES:
                self.call = await self.ch.open(f"/{svc}/ServerReflectionInfo", guard_name="REFLECTION")
                try:
                    await self.call.send(R.encode(".r.Request", req))
                    msg = await asyncio.wait_for(self.call.recv(), self.timeout)
                except G.GrpcError as exc:
                    self.call = None
                    last = exc
                    if exc.status == 12:                      # UNIMPLEMENTED: try the older version
                        continue
                    raise
                except asyncio.TimeoutError:
                    await self.call.cancel()
                    self.call = None
                    raise ConnectorError("TIMEOUT", "server reflection: no answer") from None
                self.version = svc.split(".")[2]
                return self._check(msg)
            raise ConnectorError("OP_UNSUPPORTED", "the server does not offer gRPC server reflection") from last
        try:
            await self.call.send(R.encode(".r.Request", req))
            msg = await asyncio.wait_for(self.call.recv(), self.timeout)
        except asyncio.TimeoutError:
            raise ConnectorError("TIMEOUT", "server reflection: no answer") from None
        return self._check(msg)

    @staticmethod
    def _check(msg: bytes | None) -> dict:
        if msg is None:
            raise ConnectorError("PROTOCOL_ERROR", "server reflection: the stream ended")
        r = R.decode(".r.Response", msg)
        if "error_response" in r:
            e = r["error_response"]
            raise G.GrpcError(e.get("error_code", 2), e.get("error_message", ""))
        return r

    async def services(self) -> list[str]:
        r = await self._ask({"list_services": "*"})
        return [s["name"] for s in r.get("list_services_response", {}).get("service", [])]

    async def _load(self, files: list[bytes]) -> None:
        pending = []
        for raw in files:
            fd = pb.DESCRIPTOR.decode(".google.protobuf.FileDescriptorProto", raw)
            if fd.get("name") in self.files:
                continue
            self.files.add(fd.get("name", ""))
            self.registry.add_file_descriptor(raw)
            pending += [d for d in fd.get("dependency", []) if d not in self.files]
        for dep in pending:
            if dep not in self.files:
                try:
                    r = await self._ask({"file_by_filename": dep})
                except G.GrpcError:
                    continue                                   # a missing dependency: its types stay unknown
                await self._load(r.get("file_descriptor_response", {}).get("file_descriptor_proto", []))

    async def symbol(self, name: str) -> None:
        """Loads the file defining a service or message (and its dependencies)."""
        r = await self._ask({"file_containing_symbol": name})
        await self._load(r.get("file_descriptor_response", {}).get("file_descriptor_proto", []))

    async def describe(self, service: str) -> list[dict]:
        if service not in self.registry.services:
            await self.symbol(service)
        if service not in self.registry.services:
            raise ConnectorError("POINT_NOT_FOUND", f"service {service} is not described by the server")
        return self.registry.services[service]

    async def close(self) -> None:
        if self.call is not None:
            try:
                await self.call.stream.send_data(b"", end_stream=True)
            except Exception:                                  # noqa: BLE001 — closing only
                pass
            await self.call.cancel()
            self.call = None


# ------------------------------------------------------------------ server side (simulators)
def handlers(files: dict[str, bytes], services: list[str]) -> dict:
    """files: {filename: FileDescriptorProto bytes}. Symbols are looked up by package prefix of each file."""
    index: dict[str, str] = {}
    for fname, raw in files.items():
        fd = pb.DESCRIPTOR.decode(".google.protobuf.FileDescriptorProto", raw)
        pkg = fd.get("package", "")
        for kind in ("message_type", "service", "enum_type"):
            for x in fd.get(kind, []):
                index[f"{pkg}.{x['name']}" if pkg else x["name"]] = fname

    async def info(requests, ctx):
        async for raw in requests:
            req = R.decode(".r.Request", raw)
            if "list_services" in req:
                yield R.encode(".r.Response", {"list_services_response": {"service": [{"name": s} for s in services + list(SERVICES)]}})
                continue
            fname = req.get("file_by_filename")
            if "file_containing_symbol" in req:
                sym = req["file_containing_symbol"]
                fname = index.get(sym) or index.get(sym.rsplit(".", 1)[0])
            if fname in files:
                yield R.encode(".r.Response", {"file_descriptor_response": {"file_descriptor_proto": [files[fname]]}})
            else:
                yield R.encode(".r.Response", {"error_response": {"error_code": 5, "error_message": "not found"}})
    return {f"/{s}/ServerReflectionInfo": info for s in SERVICES}
