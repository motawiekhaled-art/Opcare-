r"""The Opcare edge bridge as a Windows service ("OpcareBridge"), on pywin32 (PSF licence).

    bridges/opc-classic/install-bridge.ps1        # installs and starts the service (as administrator)
    Stop-Service OpcareBridge; sc.exe delete OpcareBridge     # removes it

The service is hosted by python.exe itself (servicemanager.StartServiceCtrlDispatcher, as frozen Python services do), so
it works from a virtual environment. Its log is C:\ProgramData\Opcare\bridge\bridge.log.

The service reads its settings from C:\\ProgramData\\Opcare\\bridge\\bridge.json:
    {"broker": "mqtts://edge-01:8883", "site": "ss-cairo", "edge_id": "opc-host-01", "username": "bridge-opc-host-01",
     "password_file": "...\\mqtt_password", "ca_file": "...\\site-ca.pem", "connectors": "opcda"}

OPC DA / HDA servers usually expect their clients in the interactive user's or a named account's DCOM permissions:
run the service under that account (sc.exe config OpcareBridge obj= ...) rather than LocalSystem.
"""
from __future__ import annotations

import asyncio
import json
import os
import pathlib
import sys
import threading

HOME = pathlib.Path(os.environ.get("PROGRAMDATA", "C:\\ProgramData")) / "Opcare" / "bridge"

try:
    import servicemanager
    import win32event
    import win32service
    import win32serviceutil
except ImportError:                                                  # not Windows, or pywin32 missing
    win32serviceutil = None


def settings() -> list[str]:
    cfg = json.loads((HOME / "bridge.json").read_text(encoding="utf-8-sig"))     # PowerShell 5 writes a BOM
    args = ["--broker", cfg["broker"], "--site", cfg["site"], "--edge-id", cfg["edge_id"], "--username", cfg["username"],
            "--password-file", cfg.get("password_file", str(HOME / "mqtt_password")),
            "--data-dir", cfg.get("data_dir", str(HOME / "data")), "--secrets-dir", cfg.get("secrets_dir", str(HOME / "secrets")),
            "--connectors", cfg.get("connectors", "opcda"), "--log-level", cfg.get("log_level", "info")]
    if cfg.get("ca_file"):
        args += ["--ca-file", cfg["ca_file"]]
    return args


if win32serviceutil:
    class OpcareBridgeService(win32serviceutil.ServiceFramework):
        _svc_name_ = "OpcareBridge"
        _svc_display_name_ = "Opcare DAQ edge bridge (OPC Classic)"
        _svc_description_ = "Reads OPC DA / HDA servers on this computer for the Opcare Data Acquisition Platform (read-only)."

        def __init__(self, args):
            super().__init__(args)
            self.stop_event = win32event.CreateEvent(None, 0, 0, None)
            self.loop = None
            self.stop = None

        def SvcStop(self):
            self.ReportServiceStatus(win32service.SERVICE_STOP_PENDING)
            if self.loop and self.stop:
                self.loop.call_soon_threadsafe(self.stop.set)
            win32event.SetEvent(self.stop_event)

        def SvcDoRun(self):
            import logging
            import logging.handlers
            import traceback
            log = logging.getLogger("opcare.bridge.service")
            try:
                HOME.mkdir(parents=True, exist_ok=True)
                logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s",
                                    handlers=[logging.handlers.RotatingFileHandler(HOME / "bridge.log", maxBytes=5_000_000, backupCount=3)])
                servicemanager.LogInfoMsg("Opcare bridge starting")
                from .bridge import parse, run
                a = parse(settings())
            except BaseException:                          # a start-up failure must be visible: log file and Windows event log
                msg = traceback.format_exc()
                try:
                    log.error("the bridge could not start:\n%s", msg)
                finally:
                    servicemanager.LogErrorMsg(f"Opcare bridge could not start: {msg[-1500:]}")
                return
            self.ReportServiceStatus(win32service.SERVICE_RUNNING)

            def go():
                try:
                    self.loop = asyncio.new_event_loop()
                    self.stop = asyncio.Event()
                    self.loop.run_until_complete(run(a, self.stop))
                except BaseException:                      # the worker died: say why, and stop the service so its status tells the truth
                    msg = traceback.format_exc()
                    log.error("the bridge stopped with an error:\n%s", msg)
                    servicemanager.LogErrorMsg(f"Opcare bridge stopped with an error: {msg[-1500:]}")
                finally:
                    win32event.SetEvent(self.stop_event)
            t = threading.Thread(target=go, daemon=True)
            t.start()
            win32event.WaitForSingleObject(self.stop_event, win32event.INFINITE)
            t.join(20)
            servicemanager.LogInfoMsg("Opcare bridge stopped")


def main() -> None:
    if win32serviceutil is None:
        sys.exit("the Windows service needs Windows and pywin32 (pip install pywin32)")
    if len(sys.argv) == 1:
        servicemanager.Initialize()
        servicemanager.PrepareToHostSingle(OpcareBridgeService)
        servicemanager.StartServiceCtrlDispatcher()
    else:
        win32serviceutil.HandleCommandLine(OpcareBridgeService)


if __name__ == "__main__":
    main()
