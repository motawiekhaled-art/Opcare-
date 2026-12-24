r"""Opcare DAQ on Windows Server (roadmap 7.2): the platform and the site's main edge agent as Windows services, on
pywin32 (PSF licence). deploy/windows/install.ps1 registers them:

    OpcarePlatform   python -m daq_platform.server   (HTTP on 127.0.0.1:8080, HTTPS on 8443)
    OpcareEdge       python -m edge_agent.bridge --main ...   (after the broker service "mosquitto")

Each service runs its program as a child process with the environment from C:\ProgramData\Opcare\server.json, restarts
it when it stops by itself (after 10 s), and on Stop-Service sends it Ctrl+Break (a clean shutdown) and,
after 8 s, ends it. Logs: C:\ProgramData\Opcare\logs\<service>.log (rotated, 5 x 5 MB) and the Windows event log.
"""
from __future__ import annotations

import json
import os
import pathlib
import signal
import subprocess
import sys
import threading
import time

HOME = pathlib.Path(os.environ.get("PROGRAMDATA", "C:\\ProgramData")) / "Opcare"

try:
    import servicemanager
    import win32event
    import win32service
    import win32serviceutil
except ImportError:
    win32serviceutil = None


def command(which: str) -> tuple[list[str], dict]:
    cfg = json.loads((HOME / "server.json").read_text(encoding="utf-8-sig"))
    env = {**os.environ, **cfg["env"], "PYTHONPATH": cfg["app"], "PYTHONUNBUFFERED": "1"}
    py = cfg["python"]
    if which == "platform":
        return [py, "-m", "daq_platform.server"], env
    e = cfg["edge"]
    return [py, "-m", "edge_agent.bridge", "--main", "--broker", e["broker"], "--site", e["site"], "--edge-id", e["edge_id"],
            "--username", "edge", "--password-file", e["password_file"], "--connectors", "all",
            "--data-dir", e["data_dir"], "--secrets-dir", e["secrets_dir"], "--log-level", "info"], env


class Runner:
    """The child process, kept running until stop()."""

    def __init__(self, which: str):
        self.which, self.proc, self.stopping = which, None, threading.Event()
        self._lock = threading.Lock()
        (HOME / "logs").mkdir(parents=True, exist_ok=True)

    def log(self):
        p = HOME / "logs" / f"{self.which}.log"
        if p.exists() and p.stat().st_size > 5_000_000:
            for i in range(4, 0, -1):
                old = p.with_suffix(f".log.{i}")
                if old.exists():
                    old.replace(p.with_suffix(f".log.{i + 1}"))
            p.replace(p.with_suffix(".log.1"))
        return open(p, "ab", buffering=0)

    def run(self):
        while not self.stopping.is_set():
            cmd, env = command(self.which)
            with self.log() as out:
                out.write(f"\n--- {time.strftime('%Y-%m-%d %H:%M:%S')} starting {' '.join(cmd[:3])}\n".encode())
                with self._lock:                                   # stop() never misses a child started meanwhile
                    if self.stopping.is_set():
                        break
                    self.proc = subprocess.Popen(cmd, env=env, stdout=out, stderr=subprocess.STDOUT, cwd=str(HOME),
                                                 creationflags=getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0))
                code = self.proc.wait()
                out.write(f"--- {time.strftime('%Y-%m-%d %H:%M:%S')} stopped with exit code {code}\n".encode())
            if not self.stopping.wait(10):
                if servicemanager:
                    servicemanager.LogWarningMsg(f"Opcare {self.which} stopped by itself (exit code {code}); restarting")

    def stop(self):
        """Ctrl+Break first (a clean shutdown where the child has a console), then end it after 8 s: a service has no
        console, so the polite way often cannot reach the child, and Windows expects services to stop promptly."""
        with self._lock:
            self.stopping.set()
            p = self.proc
        if p and p.poll() is None:
            try:
                p.send_signal(signal.CTRL_BREAK_EVENT)
            except Exception:                                   # noqa: BLE001
                pass
            try:
                p.wait(8)
            except subprocess.TimeoutExpired:
                p.kill()
                p.wait(10)


if win32serviceutil:
    class _Base(win32serviceutil.ServiceFramework):
        which = ""

        def __init__(self, args):
            super().__init__(args)
            self.done = win32event.CreateEvent(None, 0, 0, None)
            self.runner = Runner(self.which)

        def SvcStop(self):
            self.ReportServiceStatus(win32service.SERVICE_STOP_PENDING, waitHint=30000)   # Windows waits up to 30 s
            self.runner.stop()
            win32event.SetEvent(self.done)

        def SvcDoRun(self):
            servicemanager.LogInfoMsg(f"Opcare {self.which} starting")
            self.ReportServiceStatus(win32service.SERVICE_RUNNING)
            t = threading.Thread(target=self.runner.run, daemon=True)
            t.start()
            win32event.WaitForSingleObject(self.done, win32event.INFINITE)
            t.join(25)                                         # within the 30 s the stop asked Windows for
            servicemanager.LogInfoMsg(f"Opcare {self.which} stopped")

    class OpcarePlatform(_Base):
        _svc_name_ = "OpcarePlatform"
        _svc_display_name_ = "Opcare DAQ platform"
        _svc_description_ = "The Opcare Data Acquisition Platform: web, API, history, alarms (HTTPS on port 8443)."
        which = "platform"

    class OpcareEdge(_Base):
        _svc_name_ = "OpcareEdge"
        _svc_display_name_ = "Opcare DAQ edge agent"
        _svc_description_ = "Runs the site's data sources (connectors) for the Opcare Data Acquisition Platform."
        which = "edge"


def main(which: str) -> None:
    if win32serviceutil is None:
        sys.exit("needs Windows and pywin32")
    cls = OpcarePlatform if which == "platform" else OpcareEdge
    servicemanager.Initialize()
    servicemanager.PrepareToHostSingle(cls)
    servicemanager.StartServiceCtrlDispatcher()
