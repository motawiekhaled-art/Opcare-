"""OPC Classic over COM (Windows only), Opcare's own code on comtypes (MIT): OPC Data Access 2.05a / 3.0 and OPC
Historical Data Access 1.20 custom interfaces, defined here from the OPC Foundation IDL (opcda.idl, opccomn.idl,
opchda.idl; OPC Foundation MIT License 1.00). The proxy/stub DLLs that marshal these interfaces across processes are
the OPC Core Components that every OPC Classic server installs.

All calls run on one thread that owns the COM apartment (backend.py). Every array the server allocates is freed with
CoTaskMemFree, and every VARIANT in it cleared.

Read-only (spec 12 and 15.36): AddGroup / AddItems / RemoveItems / RemoveGroup, IOPCSyncIO::Read, browsing,
properties and status for DA; GetItemHandles / ReleaseItemHandles, ReadRaw, browsing and status for HDA. Write,
WriteVQT, HDA Insert / Replace / Delete and annotations are not even declared.
"""
from __future__ import annotations

import ctypes
import datetime as dt
from ctypes import POINTER, Structure, byref, c_float, c_long, c_ulong, c_ushort, c_void_p, c_wchar_p, cast

import comtypes
from comtypes import COMMETHOD, GUID, HRESULT, IUnknown, STDMETHOD  # noqa: F401
from comtypes.automation import VARIANT

from opcare_connector_sdk import ConnectorError

DWORD, WORD, BOOL, LCID, VARTYPE, OPCHANDLE = c_ulong, c_ushort, c_long, c_ulong, c_ushort, c_ulong
CLSCTX_LOCAL_SERVER, CLSCTX_REMOTE_SERVER = 0x4, 0x10
S_OK, S_FALSE = 0, 1
OPC_S_MOREDATA, OPC_S_NODATA = 0x40041003, 0x40041002
_ole32 = ctypes.oledll.ole32
_free = ctypes.windll.ole32.CoTaskMemFree
_free.argtypes = [c_void_p]
_free.restype = None
_vclear = ctypes.oledll.oleaut32.VariantClear


class FILETIME(Structure):
    _fields_ = [("dwLowDateTime", DWORD), ("dwHighDateTime", DWORD)]


EPOCH_FT = 116444736000000000      # 1970-01-01 in 100 ns units since 1601-01-01


def ft_to_dt(ft: FILETIME) -> dt.datetime | None:
    n = (ft.dwHighDateTime << 32) | ft.dwLowDateTime
    if n == 0:
        return None
    return dt.datetime(1970, 1, 1, tzinfo=dt.timezone.utc) + dt.timedelta(microseconds=(n - EPOCH_FT) // 10)


def dt_to_ft(t: dt.datetime) -> FILETIME:
    n = int((t - dt.datetime(1970, 1, 1, tzinfo=dt.timezone.utc)).total_seconds() * 10_000_000) + EPOCH_FT
    return FILETIME(n & 0xFFFFFFFF, n >> 32)


# ------------------------------------------------------------------------------------------------- structures
class OPCITEMDEF(Structure):
    _fields_ = [("szAccessPath", c_wchar_p), ("szItemID", c_wchar_p), ("bActive", BOOL), ("hClient", OPCHANDLE),
                ("dwBlobSize", DWORD), ("pBlob", c_void_p), ("vtRequestedDataType", VARTYPE), ("wReserved", WORD)]


class OPCITEMRESULT(Structure):
    _fields_ = [("hServer", OPCHANDLE), ("vtCanonicalDataType", VARTYPE), ("wReserved", WORD), ("dwAccessRights", DWORD),
                ("dwBlobSize", DWORD), ("pBlob", c_void_p)]


class OPCITEMSTATE(Structure):
    _fields_ = [("hClient", OPCHANDLE), ("ftTimeStamp", FILETIME), ("wQuality", WORD), ("wReserved", WORD), ("vDataValue", VARIANT)]


class OPCSERVERSTATUS(Structure):
    _fields_ = [("ftStartTime", FILETIME), ("ftCurrentTime", FILETIME), ("ftLastUpdateTime", FILETIME), ("dwServerState", DWORD),
                ("dwGroupCount", DWORD), ("dwBandWidth", DWORD), ("wMajorVersion", WORD), ("wMinorVersion", WORD),
                ("wBuildNumber", WORD), ("wReserved", WORD), ("szVendorInfo", c_void_p)]


class OPCHDA_TIME(Structure):
    _fields_ = [("bString", BOOL), ("szTime", c_wchar_p), ("ftTime", FILETIME)]


class OPCHDA_ITEM(Structure):
    _fields_ = [("hClient", OPCHANDLE), ("haAggregate", DWORD), ("dwCount", DWORD), ("pftTimeStamps", POINTER(FILETIME)),
                ("pdwQualities", POINTER(DWORD)), ("pvDataValues", POINTER(VARIANT))]


# ------------------------------------------------------------------------------------------------- interfaces
class IEnumString(IUnknown):
    _iid_ = GUID("{00000101-0000-0000-C000-000000000046}")
    _methods_ = [STDMETHOD(HRESULT, "Next", [c_ulong, POINTER(c_void_p), POINTER(c_ulong)]),
                 STDMETHOD(HRESULT, "Skip", [c_ulong]), STDMETHOD(HRESULT, "Reset", []),
                 STDMETHOD(HRESULT, "Clone", [POINTER(POINTER(IUnknown))])]


class IOPCCommon(IUnknown):
    _iid_ = GUID("{F31DFDE2-07B6-11d2-B2D8-0060083BA1FB}")
    _methods_ = [STDMETHOD(HRESULT, "SetLocaleID", [LCID]), STDMETHOD(HRESULT, "GetLocaleID", [POINTER(LCID)]),
                 STDMETHOD(HRESULT, "QueryAvailableLocaleIDs", [POINTER(DWORD), POINTER(POINTER(LCID))]),
                 STDMETHOD(HRESULT, "GetErrorString", [HRESULT, POINTER(c_void_p)]),
                 STDMETHOD(HRESULT, "SetClientName", [c_wchar_p])]


class IOPCServer(IUnknown):
    _iid_ = GUID("{39c13a4d-011e-11d0-9675-0020afd8adb3}")
    _methods_ = [STDMETHOD(HRESULT, "AddGroup", [c_wchar_p, BOOL, DWORD, OPCHANDLE, POINTER(c_long), POINTER(c_float), DWORD,
                                                 POINTER(OPCHANDLE), POINTER(DWORD), POINTER(GUID), POINTER(POINTER(IUnknown))]),
                 STDMETHOD(HRESULT, "GetErrorString", [HRESULT, LCID, POINTER(c_void_p)]),
                 STDMETHOD(HRESULT, "GetGroupByName", [c_wchar_p, POINTER(GUID), POINTER(POINTER(IUnknown))]),
                 STDMETHOD(HRESULT, "GetStatus", [POINTER(POINTER(OPCSERVERSTATUS))]),
                 STDMETHOD(HRESULT, "RemoveGroup", [OPCHANDLE, BOOL]),
                 STDMETHOD(HRESULT, "CreateGroupEnumerator", [DWORD, POINTER(GUID), POINTER(POINTER(IUnknown))])]


class IOPCItemMgt(IUnknown):
    _iid_ = GUID("{39c13a54-011e-11d0-9675-0020afd8adb3}")
    _methods_ = [STDMETHOD(HRESULT, "AddItems", [DWORD, POINTER(OPCITEMDEF), POINTER(POINTER(OPCITEMRESULT)), POINTER(POINTER(HRESULT))]),
                 STDMETHOD(HRESULT, "ValidateItems", [DWORD, POINTER(OPCITEMDEF), BOOL, POINTER(POINTER(OPCITEMRESULT)), POINTER(POINTER(HRESULT))]),
                 STDMETHOD(HRESULT, "RemoveItems", [DWORD, POINTER(OPCHANDLE), POINTER(POINTER(HRESULT))]),
                 STDMETHOD(HRESULT, "SetActiveState", [DWORD, POINTER(OPCHANDLE), BOOL, POINTER(POINTER(HRESULT))]),
                 STDMETHOD(HRESULT, "SetClientHandles", [DWORD, POINTER(OPCHANDLE), POINTER(OPCHANDLE), POINTER(POINTER(HRESULT))]),
                 STDMETHOD(HRESULT, "SetDatatypes", [DWORD, POINTER(OPCHANDLE), POINTER(VARTYPE), POINTER(POINTER(HRESULT))]),
                 STDMETHOD(HRESULT, "CreateEnumerator", [POINTER(GUID), POINTER(POINTER(IUnknown))])]


class IOPCSyncIO(IUnknown):
    _iid_ = GUID("{39c13a52-011e-11d0-9675-0020afd8adb3}")
    # Write is the second method of the interface; it is declared only to keep the vtable layout and never called
    _methods_ = [STDMETHOD(HRESULT, "Read", [DWORD, DWORD, POINTER(OPCHANDLE), POINTER(POINTER(OPCITEMSTATE)), POINTER(POINTER(HRESULT))]),
                 STDMETHOD(HRESULT, "_never_Write", [DWORD, POINTER(OPCHANDLE), POINTER(VARIANT), POINTER(POINTER(HRESULT))])]


class IOPCBrowseServerAddressSpace(IUnknown):
    _iid_ = GUID("{39c13a4f-011e-11d0-9675-0020afd8adb3}")
    _methods_ = [STDMETHOD(HRESULT, "QueryOrganization", [POINTER(DWORD)]),
                 STDMETHOD(HRESULT, "ChangeBrowsePosition", [DWORD, c_wchar_p]),
                 STDMETHOD(HRESULT, "BrowseOPCItemIDs", [DWORD, c_wchar_p, VARTYPE, DWORD, POINTER(POINTER(IEnumString))]),
                 STDMETHOD(HRESULT, "GetItemID", [c_wchar_p, POINTER(c_void_p)]),
                 STDMETHOD(HRESULT, "BrowseAccessPaths", [c_wchar_p, POINTER(POINTER(IEnumString))])]


class IOPCItemProperties(IUnknown):
    _iid_ = GUID("{39c13a72-011e-11d0-9675-0020afd8adb3}")
    _methods_ = [STDMETHOD(HRESULT, "QueryAvailableProperties", [c_wchar_p, POINTER(DWORD), POINTER(POINTER(DWORD)),
                                                                 POINTER(POINTER(c_void_p)), POINTER(POINTER(VARTYPE))]),
                 STDMETHOD(HRESULT, "GetItemProperties", [c_wchar_p, DWORD, POINTER(DWORD), POINTER(POINTER(VARIANT)), POINTER(POINTER(HRESULT))]),
                 STDMETHOD(HRESULT, "LookupItemIDs", [c_wchar_p, DWORD, POINTER(DWORD), POINTER(POINTER(c_void_p)), POINTER(POINTER(HRESULT))])]


class IOPCHDA_Browser(IUnknown):
    _iid_ = GUID("{1F1217B1-DEE0-11d2-A5E5-000086339399}")
    _methods_ = [STDMETHOD(HRESULT, "GetEnum", [DWORD, POINTER(POINTER(IEnumString))]),
                 STDMETHOD(HRESULT, "ChangeBrowsePosition", [DWORD, c_wchar_p]),
                 STDMETHOD(HRESULT, "GetItemID", [c_wchar_p, POINTER(c_void_p)]),
                 STDMETHOD(HRESULT, "GetBranchPosition", [POINTER(c_void_p)])]


class IOPCHDA_Server(IUnknown):
    _iid_ = GUID("{1F1217B0-DEE0-11d2-A5E5-000086339399}")
    _methods_ = [STDMETHOD(HRESULT, "GetItemAttributes", [POINTER(DWORD), POINTER(POINTER(DWORD)), POINTER(POINTER(c_void_p)),
                                                          POINTER(POINTER(c_void_p)), POINTER(POINTER(VARTYPE))]),
                 STDMETHOD(HRESULT, "GetAggregates", [POINTER(DWORD), POINTER(POINTER(DWORD)), POINTER(POINTER(c_void_p)), POINTER(POINTER(c_void_p))]),
                 STDMETHOD(HRESULT, "GetHistorianStatus", [POINTER(DWORD), POINTER(POINTER(FILETIME)), POINTER(POINTER(FILETIME)), POINTER(WORD),
                                                           POINTER(WORD), POINTER(WORD), POINTER(DWORD), POINTER(c_void_p), POINTER(c_void_p)]),
                 STDMETHOD(HRESULT, "GetItemHandles", [DWORD, POINTER(c_wchar_p), POINTER(OPCHANDLE), POINTER(POINTER(OPCHANDLE)), POINTER(POINTER(HRESULT))]),
                 STDMETHOD(HRESULT, "ReleaseItemHandles", [DWORD, POINTER(OPCHANDLE), POINTER(POINTER(HRESULT))]),
                 STDMETHOD(HRESULT, "ValidateItemIDs", [DWORD, POINTER(c_wchar_p), POINTER(POINTER(HRESULT))]),
                 STDMETHOD(HRESULT, "CreateBrowse", [DWORD, POINTER(DWORD), POINTER(DWORD), POINTER(VARIANT), POINTER(POINTER(IOPCHDA_Browser)),
                                                     POINTER(POINTER(HRESULT))])]


class IOPCHDA_SyncRead(IUnknown):
    _iid_ = GUID("{1F1217B2-DEE0-11d2-A5E5-000086339399}")
    _methods_ = [STDMETHOD(HRESULT, "ReadRaw", [POINTER(OPCHDA_TIME), POINTER(OPCHDA_TIME), DWORD, BOOL, DWORD, POINTER(OPCHANDLE),
                                                POINTER(POINTER(OPCHDA_ITEM)), POINTER(POINTER(HRESULT))])]


# ------------------------------------------------------------------------------------------------- helpers
def _str(p) -> str:
    """A server-allocated LPWSTR -> str, freeing it."""
    if not p:
        return ""
    s = ctypes.wstring_at(p)
    _free(p)
    return s


def _strings(enum) -> list[str]:
    out = []
    if not enum:
        return out
    buf = (c_void_p * 64)()
    while True:
        n = c_ulong(0)
        hr = enum.Next(64, buf, byref(n))
        for i in range(n.value):
            out.append(_str(buf[i]))
        if hr != S_OK or n.value == 0:
            break
    return out


def hr_text(hr: int) -> str:
    hr &= 0xFFFFFFFF
    known = {0xC0040007: "unknown item id", 0xC0040008: "invalid item id", 0xC0040006: "not readable", 0xC0040004: "bad type",
             0xC004000A: "unknown access path", 0x80070005: "access denied (DCOM permissions)", 0x800706BA: "the RPC server is unavailable",
             0x80040154: "class not registered (server not installed)", 0x800401F3: "invalid ProgID", 0x80010108: "the server disconnected",
             0xC0041009: "not available", 0x40041002: "no data in the interval", 0xC004100D: "no data exists"}
    return known.get(hr, f"HRESULT 0x{hr:08X}")


def com_error(exc: Exception, what: str) -> ConnectorError:
    hr = getattr(exc, "hresult", None)
    if hr is None and exc.args and isinstance(exc.args[0], int):
        hr = exc.args[0]
    code = "CONN_REFUSED"
    if hr is not None:
        h = hr & 0xFFFFFFFF
        if h == 0x80070005:
            code = "AUTH_FAILED"
        elif h in (0x800706BA, 0x80010108, 0x800706BE, 0x80010114):
            code = "CONN_CLOSED"
    return ConnectorError(code, f"{what}: {hr_text(hr) if hr is not None else exc}")


def clsid_of(progid: str | None, clsid: str | None) -> GUID:
    if clsid:
        return GUID(clsid if clsid.startswith("{") else "{" + clsid + "}")
    try:
        return GUID.from_progid(progid)
    except (OSError, comtypes.COMError) as exc:
        raise ConnectorError("CONN_REFUSED", f"{progid}: not registered on this computer ({exc})") from None


def create(clsid: GUID, interface, host: str | None):
    if host and host.lower() not in ("localhost", "127.0.0.1", "."):
        return comtypes.CoCreateInstanceEx(clsid, interface, CLSCTX_REMOTE_SERVER, machine=host)
    return comtypes.CoCreateInstance(clsid, interface, CLSCTX_LOCAL_SERVER)


def quality(q: int) -> int:
    """OPC DA quality word -> Opcare quality (the codes are the OPC ones; limit bits dropped)."""
    q &= 0xFC
    if q in (192, 216, 64, 68, 80, 84, 0, 4, 12, 24, 28):
        return q
    if q == 8:
        return 24                    # not connected
    if q == 16:
        return 12                    # sensor failure
    if q >= 192:
        return 192
    if q >= 64:
        return 64
    return 0


# ------------------------------------------------------------------------------------------------- DA
class ComDa:
    """One OPC DA server connection with one group for the configured items."""

    def __init__(self, progid: str | None, clsid: str | None, host: str | None, guard, locale: int = 0x0409):
        self.progid, self.clsid, self.host, self.guard, self.locale = progid, clsid, host, guard, locale
        self.server = None
        self.group = None
        self.hgroup = OPCHANDLE(0)
        self.items: dict[str, tuple[int, int]] = {}            # key -> (server handle, client handle)

    def connect(self, update_ms: int) -> dict:
        self.guard.check("CONNECT")
        try:
            self.server = create(clsid_of(self.progid, self.clsid), IOPCServer, self.host)
        except comtypes.COMError as exc:
            raise com_error(exc, f"cannot start {self.progid or self.clsid}{' on ' + self.host if self.host else ''}") from None
        try:
            common = self.server.QueryInterface(IOPCCommon)
            common.SetClientName("Opcare DAQ")
        except comtypes.COMError:
            pass
        self.guard.check("ADD_GROUP")
        punk = POINTER(IUnknown)()
        revised = DWORD(0)
        deadband = c_float(0.0)
        try:
            self.server.AddGroup("opcare-daq", True, update_ms, 1, None, byref(deadband), self.locale, byref(self.hgroup),
                                 byref(revised), byref(IOPCItemMgt._iid_), byref(punk))
        except comtypes.COMError as exc:
            raise com_error(exc, "AddGroup") from None
        self.group = punk.QueryInterface(IOPCItemMgt)
        return {**self.status(), "revised_update_ms": revised.value}

    def status(self) -> dict:
        self.guard.check("STATUS")
        p = POINTER(OPCSERVERSTATUS)()
        try:
            self.server.GetStatus(byref(p))
        except comtypes.COMError as exc:
            raise com_error(exc, "GetStatus") from None
        s = p.contents
        out = {"state": {1: "running", 2: "failed", 3: "no configuration", 4: "suspended", 5: "test", 6: "communication fault"}.get(s.dwServerState, str(s.dwServerState)),
               "vendor": _str(s.szVendorInfo), "version": f"{s.wMajorVersion}.{s.wMinorVersion}.{s.wBuildNumber}",
               "start_time": (ft_to_dt(s.ftStartTime) or dt.datetime.now(dt.timezone.utc)).isoformat(),
               "current_time": (ft_to_dt(s.ftCurrentTime) or dt.datetime.now(dt.timezone.utc)).isoformat(), "groups": s.dwGroupCount}
        _free(p)
        return out

    def add_items(self, items: list[tuple[str, str]]) -> list[tuple[int | None, str | None, int, int]]:
        """[(item id, access path)] -> [(server handle or None, error, canonical VARTYPE, access rights)]"""
        if not items:
            return []
        self.guard.check("ADD_ITEMS")
        n = len(items)
        defs = (OPCITEMDEF * n)()
        keep = []
        for i, (item, path) in enumerate(items):
            a, b = c_wchar_p(path or ""), c_wchar_p(item)
            keep += [a, b]
            defs[i].szAccessPath, defs[i].szItemID = a.value, b.value
            defs[i].bActive, defs[i].hClient, defs[i].vtRequestedDataType = 1, i + 1, 0
        res, errs = POINTER(OPCITEMRESULT)(), POINTER(HRESULT)()
        try:
            self.group.AddItems(n, defs, byref(res), byref(errs))
        except comtypes.COMError as exc:
            raise com_error(exc, "AddItems") from None
        out = []
        for i in range(n):
            e = errs[i] & 0xFFFFFFFF
            if e & 0x80000000:
                out.append((None, hr_text(e), 0, 0))
            else:
                r = res[i]
                if r.pBlob:
                    _free(r.pBlob)
                out.append((r.hServer, None, r.vtCanonicalDataType, r.dwAccessRights))
                self.items[items[i][0] + "|" + (items[i][1] or "")] = (r.hServer, i + 1)
        _free(cast(res, c_void_p))
        _free(cast(errs, c_void_p))
        return out

    def read(self, handles: list[int], device: bool = False) -> list[tuple[object, int, dt.datetime | None, str | None]]:
        if not handles:
            return []
        self.guard.check("SYNC_READ")
        sync = self.group.QueryInterface(IOPCSyncIO)
        n = len(handles)
        hs = (OPCHANDLE * n)(*handles)
        states, errs = POINTER(OPCITEMSTATE)(), POINTER(HRESULT)()
        try:
            sync.Read(2 if device else 1, n, hs, byref(states), byref(errs))
        except comtypes.COMError as exc:
            raise com_error(exc, "Read") from None
        out = []
        for i in range(n):
            e = errs[i] & 0xFFFFFFFF
            st = states[i]
            if e & 0x80000000:
                out.append((None, 0, None, hr_text(e)))
            else:
                try:
                    v = st.vDataValue.value
                except Exception:                                  # noqa: BLE001
                    v = None
                out.append((v, st.wQuality, ft_to_dt(st.ftTimeStamp), None))
            _vclear(byref(st.vDataValue))
        _free(cast(states, c_void_p))
        _free(cast(errs, c_void_p))
        return out

    def browse(self, path: list[str]) -> dict:
        """Hierarchical browse: branches and leaves (with their full item ids) at `path`."""
        self.guard.check("BROWSE")
        try:
            b = self.server.QueryInterface(IOPCBrowseServerAddressSpace)
        except comtypes.COMError:
            raise ConnectorError("OP_UNSUPPORTED", "the server does not support browsing") from None
        org = DWORD(0)
        b.QueryOrganization(byref(org))
        if org.value == 2:                                          # flat
            e = POINTER(IEnumString)()
            b.BrowseOPCItemIDs(3, "", 0, 0, byref(e))
            return {"branches": [], "leaves": [(x, x) for x in _strings(e)]}
        try:
            b.ChangeBrowsePosition(3, "")                           # OPC_BROWSE_TO the root
        except comtypes.COMError:
            while True:
                try:
                    b.ChangeBrowsePosition(1, "")
                except comtypes.COMError:
                    break
        for p in path:
            try:
                b.ChangeBrowsePosition(2, p)
            except comtypes.COMError as exc:
                raise com_error(exc, f"browse {'/'.join(path)}") from None
        e = POINTER(IEnumString)()
        b.BrowseOPCItemIDs(1, "", 0, 0, byref(e))
        branches = _strings(e)
        e = POINTER(IEnumString)()
        b.BrowseOPCItemIDs(2, "", 0, 0, byref(e))
        leaves = []
        for name in _strings(e):
            p = c_void_p()
            try:
                b.GetItemID(name, byref(p))
                leaves.append((name, _str(p.value)))
            except comtypes.COMError:
                leaves.append((name, name))
        return {"branches": branches, "leaves": leaves}

    def properties(self, item_id: str) -> dict:
        self.guard.check("PROPERTIES")
        try:
            ip = self.server.QueryInterface(IOPCItemProperties)
        except comtypes.COMError:
            return {}
        ids = (DWORD * 4)(1, 6, 100, 101)                           # data type, scan rate, engineering units, description
        vals, errs = POINTER(VARIANT)(), POINTER(HRESULT)()
        try:
            ip.GetItemProperties(item_id, 4, ids, byref(vals), byref(errs))
        except comtypes.COMError:
            return {}
        out = {}
        for i, name in enumerate(("data_type", "scan_rate", "unit", "description")):
            if not errs[i] & 0x80000000:
                try:
                    out[name] = vals[i].value
                except Exception:                                   # noqa: BLE001
                    pass
            _vclear(byref(vals[i]))
        _free(cast(vals, c_void_p))
        _free(cast(errs, c_void_p))
        return out

    def close(self) -> None:
        try:
            if self.server is not None and self.hgroup.value:
                self.guard.check("REMOVE_GROUP")
                self.server.RemoveGroup(self.hgroup, False)
        except (comtypes.COMError, ConnectorError, OSError):
            pass
        self.group = self.server = None
        self.items.clear()


# ------------------------------------------------------------------------------------------------- HDA
class ComHda:
    def __init__(self, progid: str | None, clsid: str | None, host: str | None, guard):
        self.progid, self.clsid, self.host, self.guard = progid, clsid, host, guard
        self.server = None

    def connect(self) -> dict:
        self.guard.check("HDA_CONNECT")
        try:
            self.server = create(clsid_of(self.progid, self.clsid), IOPCHDA_Server, self.host)
        except comtypes.COMError as exc:
            raise com_error(exc, f"cannot start {self.progid or self.clsid}") from None
        return self.status()

    def status(self) -> dict:
        self.guard.check("HDA_STATUS")
        st, cur, start = DWORD(0), POINTER(FILETIME)(), POINTER(FILETIME)()
        major, minor, build, maxv = WORD(0), WORD(0), WORD(0), DWORD(0)
        s1, s2 = c_void_p(), c_void_p()
        try:
            self.server.GetHistorianStatus(byref(st), byref(cur), byref(start), byref(major), byref(minor), byref(build), byref(maxv), byref(s1), byref(s2))
        except comtypes.COMError as exc:
            raise com_error(exc, "GetHistorianStatus") from None
        out = {"state": {1: "up", 2: "down", 3: "indeterminate"}.get(st.value, str(st.value)), "version": f"{major.value}.{minor.value}.{build.value}",
               "max_return_values": maxv.value, "status": _str(s1.value), "vendor": _str(s2.value)}
        for p in (cur, start):
            if p:
                _free(cast(p, c_void_p))
        return out

    def handles(self, item_ids: list[str]) -> list[tuple[int | None, str | None]]:
        if not item_ids:
            return []
        self.guard.check("HDA_HANDLES")
        n = len(item_ids)
        ids = (c_wchar_p * n)(*item_ids)
        clients = (OPCHANDLE * n)(*range(1, n + 1))
        hs, errs = POINTER(OPCHANDLE)(), POINTER(HRESULT)()
        try:
            self.server.GetItemHandles(n, ids, clients, byref(hs), byref(errs))
        except comtypes.COMError as exc:
            raise com_error(exc, "GetItemHandles") from None
        out = [(None, hr_text(errs[i])) if errs[i] & 0x80000000 else (hs[i], None) for i in range(n)]
        _free(cast(hs, c_void_p))
        _free(cast(errs, c_void_p))
        return out

    def read_raw(self, handles: list[int], start: dt.datetime, end: dt.datetime, max_values: int) -> list[tuple[list, str | None, bool]]:
        """-> per handle ([(time, value, quality word)], error, more data)"""
        if not handles:
            return []
        self.guard.check("HDA_READ_RAW")
        sync = self.server.QueryInterface(IOPCHDA_SyncRead)
        n = len(handles)
        t0, t1 = OPCHDA_TIME(0, None, dt_to_ft(start)), OPCHDA_TIME(0, None, dt_to_ft(end))
        hs = (OPCHANDLE * n)(*handles)
        items, errs = POINTER(OPCHDA_ITEM)(), POINTER(HRESULT)()
        try:
            sync.ReadRaw(byref(t0), byref(t1), max_values, 0, n, hs, byref(items), byref(errs))
        except comtypes.COMError as exc:
            raise com_error(exc, "ReadRaw") from None
        out = []
        for i in range(n):
            e = errs[i] & 0xFFFFFFFF
            it = items[i]
            rows = []
            for k in range(it.dwCount):
                try:
                    v = it.pvDataValues[k].value
                except Exception:                                   # noqa: BLE001
                    v = None
                rows.append((ft_to_dt(it.pftTimeStamps[k]), v, it.pdwQualities[k]))
                _vclear(byref(it.pvDataValues[k]))
            for p in (it.pftTimeStamps, it.pdwQualities, it.pvDataValues):
                if p:
                    _free(cast(p, c_void_p))
            err = None if not e & 0x80000000 else hr_text(e)
            out.append((rows, err, e == OPC_S_MOREDATA))
        _free(cast(items, c_void_p))
        _free(cast(errs, c_void_p))
        return out

    def browse(self, path: list[str]) -> dict:
        self.guard.check("HDA_BROWSE")
        br, errs = POINTER(IOPCHDA_Browser)(), POINTER(HRESULT)()
        try:
            self.server.CreateBrowse(0, None, None, None, byref(br), byref(errs))
        except comtypes.COMError as exc:
            raise com_error(exc, "CreateBrowse") from None
        if errs:
            _free(cast(errs, c_void_p))
        for p in path:
            br.ChangeBrowsePosition(2, p)
        e = POINTER(IEnumString)()
        br.GetEnum(1, byref(e))
        branches = _strings(e)
        e = POINTER(IEnumString)()
        br.GetEnum(2, byref(e))
        leaves = []
        for name in _strings(e):
            p = c_void_p()
            try:
                br.GetItemID(name, byref(p))
                leaves.append((name, _str(p.value)))
            except comtypes.COMError:
                leaves.append((name, name))
        return {"branches": branches, "leaves": leaves}

    def release(self, handles: list[int]) -> None:
        if not handles or self.server is None:
            return
        self.guard.check("HDA_RELEASE")
        n = len(handles)
        errs = POINTER(HRESULT)()
        try:
            self.server.ReleaseItemHandles(n, (OPCHANDLE * n)(*handles), byref(errs))
            _free(cast(errs, c_void_p))
        except comtypes.COMError:
            pass

    def close(self) -> None:
        self.server = None
