"""The OPC Classic backend the connector talks to, behind one interface:

- ComBackend (Windows): OPC DA and HDA servers over COM (com.py), all calls on one thread that owns the COM apartment;
- any object with the same methods, e.g. tools/simulators/opc_classic.py for tests and the demo on other systems.

Methods (synchronous; the connector runs them on the backend's own thread):
    da_connect(update_ms) -> status dict           da_status() -> dict
    da_add(items: [(item id, access path)]) -> [(handle | None, error | None, vartype, rights)]
    da_read(handles, device: bool) -> [(value, quality word, datetime | None, error | None)]
    da_browse(path: [str]) -> {"branches": [...], "leaves": [(name, item id)]}     da_properties(item id) -> dict
    hda_connect() -> status dict                    hda_handles(item ids) -> [(handle | None, error | None)]
    hda_read_raw(handles, start, end, max_values) -> [([(time, value, quality)], error | None, more: bool)]
    hda_browse(path) -> {...}                       close()
"""
from __future__ import annotations

import concurrent.futures
import sys

from opcare_connector_sdk import ConnectorError


RPC_E_CHANGED_MODE = -2147417850


def _com_init() -> None:
    """Join the multithreaded apartment on the backend's thread. comtypes initialises COM itself in the thread that
    first imports it (as an STA unless sys.coinit_flags says otherwise), so tell it MTA before a first import here."""
    if "comtypes" not in sys.modules:
        sys.coinit_flags = 0                                   # COINIT_MULTITHREADED for comtypes' own CoInitializeEx
    import comtypes
    try:
        comtypes.CoInitializeEx(comtypes.COINIT_MULTITHREADED)
    except OSError as exc:
        if getattr(exc, "winerror", None) != RPC_E_CHANGED_MODE:
            raise


def executor_for(backend) -> concurrent.futures.ThreadPoolExecutor:
    """One worker thread per backend: COM objects stay in the apartment that created them."""
    init = _com_init if isinstance(backend, ComBackend) else None
    return concurrent.futures.ThreadPoolExecutor(max_workers=1, thread_name_prefix="opc-classic", initializer=init)


class ComBackend:
    def __init__(self, conn: dict, guard):
        if sys.platform != "win32":
            raise ConnectorError("OP_UNSUPPORTED", "OPC Classic (COM/DCOM) runs on Windows: install the Opcare OPC Classic bridge "
                                 "on the OPC server's computer and set the source's edge node to it")
        self.conn, self.guard = conn, guard
        self.da = self.hda = None

    def da_connect(self, update_ms: int) -> dict:
        from . import com
        self.da = com.ComDa(self.conn.get("server_progid"), self.conn.get("server_clsid"), self.conn.get("host"), self.guard,
                            self.conn.get("locale_id", 0x0409))
        return self.da.connect(update_ms)

    def da_status(self) -> dict:
        return self.da.status()

    def da_add(self, items):
        return self.da.add_items(items)

    def da_read(self, handles, device=False):
        return self.da.read(handles, device)

    def da_browse(self, path):
        return self.da.browse(path)

    def da_properties(self, item_id):
        return self.da.properties(item_id)

    def hda_connect(self) -> dict:
        from . import com
        self.hda = com.ComHda(self.conn.get("hda_progid"), self.conn.get("hda_clsid"), self.conn.get("host"), self.guard)
        return self.hda.connect()

    def hda_handles(self, item_ids):
        return self.hda.handles(item_ids)

    def hda_read_raw(self, handles, start, end, max_values):
        return self.hda.read_raw(handles, start, end, max_values)

    def hda_browse(self, path):
        return self.hda.browse(path)

    def close(self) -> None:
        for x in (self.da, self.hda):
            if x is not None:
                try:
                    x.close()
                except Exception:                                   # noqa: BLE001
                    pass
        self.da = self.hda = None
