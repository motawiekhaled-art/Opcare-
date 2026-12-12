"""A small client of the platform's HTTP API for the install check and the soak test (standard library only)."""
from __future__ import annotations

import json
import time
import urllib.error
import urllib.request


class Api:
    def __init__(self, base: str, username: str, password: str):
        self.base, self.username, self.password = base.rstrip("/"), username, password
        self.token: str | None = None

    def _call(self, method: str, path: str, body=None, timeout: float = 30):
        req = urllib.request.Request(self.base + path, method=method, data=json.dumps(body).encode() if body is not None else None,
                                     headers={"Content-Type": "application/json", **({"Authorization": f"Bearer {self.token}"} if self.token else {})})
        try:
            with urllib.request.urlopen(req, timeout=timeout) as r:
                raw = r.read()
                return r.status, json.loads(raw) if raw else None
        except urllib.error.HTTPError as e:
            raw = e.read()
            try:
                return e.code, json.loads(raw) if raw else None
            except ValueError:
                return e.code, {"raw": raw[:200].decode("utf-8", "replace")}

    def login(self) -> None:
        st, r = self._call("POST", "/api/login", {"username": self.username, "password": self.password})
        if st != 200:
            raise RuntimeError(f"sign-in failed: {st} {r}")
        self.token = r["token"]

    def call(self, method: str, path: str, body=None, timeout: float = 30):
        if self.token is None:
            self.login()
        st, r = self._call(method, path, body, timeout)
        if st == 401:
            self.login()
            st, r = self._call(method, path, body, timeout)
        return st, r

    def wait_health(self, timeout: float = 300) -> None:
        end = time.time() + timeout
        while time.time() < end:
            try:
                st, _ = self._call("GET", "/api/health", timeout=5)
                if st == 200:
                    return
            except OSError:
                pass
            time.sleep(2)
        raise RuntimeError(f"{self.base} did not become healthy in {timeout:.0f} s")

    def tags(self, source: str) -> dict:
        st, r = self.call("GET", f"/api/tags?source={source}")
        if st != 200:
            raise RuntimeError(f"tags: {st} {r}")
        return {t["tag_id"]: t for t in (r if isinstance(r, list) else r.get("tags", []))}


def soak_sources(site: str, modbus_port: int = 15020, udp_port: int = 15514) -> list[dict]:
    """The two sources the install check and the soak test configure against tools/soak/devices.py."""
    reg = lambda unit, addr: {"device": f"unit-{unit}", "table": "holding_register", "address": addr, "encoding": "uint16"}  # noqa: E731
    return [
        {"site": site, "source_id": "soak-modbus", "name": "Soak test Modbus device", "type": "modbus", "enabled": True,
         "connection": {"transport": "tcp", "host": "127.0.0.1", "port": modbus_port,
                        "devices": [{"id": f"unit-{u}", "unit_id": u} for u in (1, 2, 3)]},
         "acquisition": {"default_scan_ms": 1000, "request_timeout_ms": 2000, "batch_max_ms": 500, "integrity_s": 900},
         "points": [p for u in (1, 2, 3) for p in (
             {"tag_id": f"{site}.soak.unit-{u}.counter", "address": reg(u, 0), "data_type": "int"},
             {"tag_id": f"{site}.soak.unit-{u}.load", "address": reg(u, 1), "data_type": "float", "unit": "kW"})]},
        {"site": site, "source_id": "soak-udp", "name": "Soak test UDP sender", "type": "udp", "enabled": True,
         "connection": {"bind_host": "127.0.0.1", "bind_port": udp_port, "senders": [{"id": "sender", "host": "127.0.0.1"}],
                        "silence_timeout_s": 10},
         "acquisition": {"default_scan_ms": 1000, "batch_max_ms": 500, "integrity_s": 900},
         "points": [{"tag_id": f"{site}.soak.udp.counter", "address": {"device": "sender", "format": "json", "value_pointer": "/counter"}, "data_type": "int"},
                    {"tag_id": f"{site}.soak.udp.temp", "address": {"device": "sender", "format": "json", "value_pointer": "/temp"}, "data_type": "float"}]},
    ]
