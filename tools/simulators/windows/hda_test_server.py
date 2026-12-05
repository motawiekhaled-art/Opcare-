"""Opcare's OPC HDA 1.20 test server (Windows, test-only): a COM local server written with comtypes that implements
IOPCHDA_Server and IOPCHDA_SyncRead for a few items with a value every 10 seconds, so the OPC Classic connector's
HDA client can be tested across processes (marshalled by the OPC Foundation's opchda_ps proxy/stub, built in CI from
OPC-Classic-CoreComponents, MIT). No open-source OPC HDA server exists to test against.

    python hda_test_server.py /regserver      # register (ProgID Opcare.HdaTest.1); /unregserver to remove
    (COM starts it with -Embedding when a client connects)
"""
from __future__ import annotations

import ctypes
import ctypes.wintypes
import datetime as dt
import math
import sys
import time
from ctypes import POINTER, byref, c_ulong, c_void_p, cast, sizeof

import comtypes
import comtypes.server.localserver
from comtypes import COMObject, GUID, HRESULT
from comtypes.automation import VARIANT

sys.path.insert(0, __import__("os").path.join(__import__("os").path.dirname(__file__), "../../../connectors/opcda"))
sys.path.insert(0, __import__("os").path.join(__import__("os").path.dirname(__file__), "../../../connectors/sdk-python"))
from opcda_connector.com import (FILETIME, OPCHANDLE, OPCHDA_ITEM, IOPCHDA_Server, IOPCHDA_SyncRead, dt_to_ft, ft_to_dt)  # noqa: E402

_alloc = ctypes.windll.ole32.CoTaskMemAlloc
_alloc.restype = c_void_p
_alloc.argtypes = [ctypes.c_size_t]
S_OK, E_INVALIDARG, OPC_S_MOREDATA, OPC_E_INVALIDHANDLE, OPC_E_UNKNOWNITEMID = 0, -2147024809, 0x40041003, -1073479679, -1073479673
ITEMS = ["Plant/PT101", "Plant/TT102", "Plant/FT103"]
STEP = 10.0


def value(item: str, t: float) -> float:
    i = ITEMS.index(item)
    return round([42.5, 68.0, 1250.0][i] + [1.2, 0.8, 30.0][i] * math.sin(t / [40, 60, 90][i]), 3)


def wstr(s: str) -> int:
    b = (s + "\0").encode("utf-16-le")
    p = _alloc(len(b))
    ctypes.memmove(p, b, len(b))
    return p


def array(ctype, n: int):
    p = _alloc(max(1, n) * sizeof(ctype))
    ctypes.memset(p, 0, max(1, n) * sizeof(ctype))
    return cast(p, POINTER(ctype))


LOG = __import__("os").path.join(__import__("tempfile").gettempdir(), "opcare_hda_test_server.log")


def logged(fn):
    """A Python exception inside a COM method becomes E_FAIL for the client; keep the traceback for CI diagnostics."""
    def wrap(self, this, *args):                                      # comtypes passes `this` when the 2nd parameter is named so
        try:
            return fn(self, this, *args)
        except Exception:                                              # noqa: BLE001
            import traceback
            with open(LOG, "a") as f:
                f.write(traceback.format_exc())
            return -2147467259                                         # E_FAIL
    wrap.__name__ = fn.__name__
    return wrap


class HdaTestServer(COMObject):
    _com_interfaces_ = [IOPCHDA_Server, IOPCHDA_SyncRead]
    _reg_clsid_ = GUID("{5E0B6A51-6C32-4C5E-8B7E-0A9F1D2C3B41}")
    _reg_progid_ = "Opcare.HdaTest.1"
    _reg_desc_ = "Opcare OPC HDA 1.20 test server"
    _reg_clsctx_ = comtypes.CLSCTX_LOCAL_SERVER
    _regcls_ = comtypes.server.localserver.REGCLS_MULTIPLEUSE

    calls: list[str] = []

    # ---------------------------------------------------------------- IOPCHDA_Server
    @logged
    def IOPCHDA_Server_GetItemAttributes(self, this, pdwCount, ppdwAttrID, ppszAttrName, ppszAttrDesc, ppvtAttrDataType):
        pdwCount[0] = 0
        return S_OK

    @logged
    def IOPCHDA_Server_GetAggregates(self, this, pdwCount, ppdwAggrID, ppszAggrName, ppszAggrDesc):
        pdwCount[0] = 0
        return S_OK

    @logged
    def IOPCHDA_Server_GetHistorianStatus(self, this, pwStatus, pftCurrentTime, pftStartTime, pwMajor, pwMinor, pwBuild,
                                          pdwMaxReturnValues, ppszStatusString, ppszVendorInfo):
        pwStatus[0] = 1
        now = dt.datetime.now(dt.timezone.utc)
        cur, start = array(FILETIME, 1), array(FILETIME, 1)
        cur[0], start[0] = dt_to_ft(now), dt_to_ft(now - dt.timedelta(days=2))
        pftCurrentTime[0], pftStartTime[0] = cur, start
        pwMajor[0], pwMinor[0], pwBuild[0], pdwMaxReturnValues[0] = 1, 20, 0, 200
        ppszStatusString[0] = wstr("OK")
        ppszVendorInfo[0] = wstr("Opcare OPC HDA test server")
        return S_OK

    @logged
    def IOPCHDA_Server_GetItemHandles(self, this, dwCount, pszItemID, phClient, pphServer, ppErrors):
        hs, errs = array(OPCHANDLE, dwCount), array(HRESULT, dwCount)
        for i in range(dwCount):
            name = pszItemID[i]
            if name in ITEMS:
                hs[i], errs[i] = ITEMS.index(name) + 1, S_OK
            else:
                hs[i], errs[i] = 0, OPC_E_UNKNOWNITEMID
        pphServer[0], ppErrors[0] = hs, errs
        return S_OK

    @logged
    def IOPCHDA_Server_ReleaseItemHandles(self, this, dwCount, phServer, ppErrors):
        errs = array(HRESULT, dwCount)
        ppErrors[0] = errs
        return S_OK

    @logged
    def IOPCHDA_Server_ValidateItemIDs(self, this, dwCount, pszItemID, ppErrors):
        errs = array(HRESULT, dwCount)
        for i in range(dwCount):
            errs[i] = S_OK if pszItemID[i] in ITEMS else OPC_E_UNKNOWNITEMID
        ppErrors[0] = errs
        return S_OK

    @logged
    def IOPCHDA_Server_CreateBrowse(self, this, dwCount, pdwAttrID, pOperator, vFilter, pphBrowser, ppErrors):
        return -2147467263                                     # E_NOTIMPL

    # ---------------------------------------------------------------- IOPCHDA_SyncRead
    @logged
    def IOPCHDA_SyncRead_ReadRaw(self, this, htStartTime, htEndTime, dwNumValues, bBounds, dwNumItems, phServer, ppItemValues, ppErrors):
        start = ft_to_dt(htStartTime[0].ftTime) or dt.datetime.now(dt.timezone.utc) - dt.timedelta(hours=1)
        end = ft_to_dt(htEndTime[0].ftTime) or dt.datetime.now(dt.timezone.utc)
        maxv = min(dwNumValues or 200, 200)
        items, errs = array(OPCHDA_ITEM, dwNumItems), array(HRESULT, dwNumItems)
        for i in range(dwNumItems):
            h = phServer[i]
            it = items[i]
            it.hClient = h
            if not 1 <= h <= len(ITEMS):
                errs[i] = OPC_E_INVALIDHANDLE
                continue
            t = math.ceil(start.timestamp() / STEP) * STEP
            times = []
            while t <= end.timestamp() and len(times) < maxv:
                times.append(t)
                t += STEP
            n = len(times)
            fts, qs, vs = array(FILETIME, n), array(ctypes.wintypes.DWORD, n), array(VARIANT, n)
            for k, ts in enumerate(times):
                fts[k] = dt_to_ft(dt.datetime.fromtimestamp(ts, dt.timezone.utc))
                qs[k] = 0x000400C0                                  # raw, good
                vs[k].value = value(ITEMS[h - 1], ts)
            it.dwCount, it.pftTimeStamps, it.pdwQualities, it.pvDataValues = n, fts, qs, vs
            errs[i] = OPC_S_MOREDATA if t <= end.timestamp() else (S_OK if n else 0x40041002)
        ppItemValues[0], ppErrors[0] = items, errs
        return S_OK


if __name__ == "__main__":
    from comtypes.server.register import UseCommandLine
    UseCommandLine(HdaTestServer)
    _ = (byref, c_void_p, time)
