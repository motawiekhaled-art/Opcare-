"""A Prometheus exporter for the connector tests and the demo (Opcare DAQ): a data-centre row — a server's node
metrics, a UPS, a cooling unit (CRAH), a rack PDU, a histogram, a summary, an info and a stateset metric — served
in the Prometheus text format 0.0.4 or OpenMetrics 1.0, as the client's Accept header asks (or /metrics?format=).

The text is written here by hand from the format specifications (not with a client library), so CI can check it
with the Prometheus project's own parser and promtool, and the connector is tested against independent output.

    python tools/simulators/metrics_exporter.py --port 9100        # http://127.0.0.1:9100/metrics
"""
from __future__ import annotations

import argparse
import asyncio
import math
import pathlib
import sys
import time

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))
from http_feeds import HttpFeeds  # noqa: E402

BUCKETS = [0.005, 0.01, 0.025, 0.05, 0.1, 0.25, 0.5, 1.0, 2.5]


class Row:
    """Deterministic data-centre values that move with time."""

    def __init__(self, t0: float | None = None):
        self.t0 = time.time() if t0 is None else t0
        self.on_battery_from = self.t0 + 10 ** 9              # tests can move a mains failure into view

    def t(self, now: float | None = None) -> float:
        return (time.time() if now is None else now) - self.t0

    def values(self, now: float | None = None) -> dict:
        t = self.t(now)
        on_batt = (time.time() if now is None else now) >= self.on_battery_from
        reqs = int(1000 + 37 * t)
        obs = []                                              # cumulative bucket counts for a fixed latency mix
        for le in BUCKETS:
            frac = 1 - math.exp(-le / 0.08)
            obs.append(int(reqs * frac))
        return {
            "cpu": {(c, m): round(base * (t + 5000) * (1 + 0.1 * c), 2) for c in range(2)
                    for m, base in (("idle", 0.7), ("user", 0.2), ("system", 0.08), ("iowait", 0.02))},
            "mem_total": 68719476736, "mem_avail": int(41231686041 + 2e9 * math.sin(t / 60)),
            "fs": {"/": (512110190592, int(301000000000 - 1e6 * t)), "/var": (1099511627776, int(822000000000 - 5e5 * t))},
            "load1": round(1.8 + 0.6 * math.sin(t / 20), 2),
            "ups_charge": 100.0 if not on_batt else max(20.0, 100 - (time.time() - self.on_battery_from) / 6),
            "ups_load": round(41 + 3 * math.sin(t / 30), 1), "ups_runtime": 1860 if not on_batt else 1200,
            "ups_on_battery": on_batt, "ups_input_v": 0.0 if on_batt else round(229 + 2 * math.sin(t / 15), 1),
            "crah": {"crah-1": (round(18.5 + 0.4 * math.sin(t / 40), 2), round(27.0 + 0.8 * math.sin(t / 45), 2), 62),
                     "crah-2": (round(18.9 + 0.3 * math.sin(t / 50), 2), round(28.1 + 0.6 * math.sin(t / 35), 2), 71)},
            "pdu": {str(o): round(120 + 35 * o + 10 * math.sin(t / 25 + o), 1) for o in range(1, 9)},
            "pdu_energy": round(18234.5 + 0.0012 * t * 1500, 3),
            "reqs": reqs, "buckets": obs, "latency_sum": round(reqs * 0.083, 3),
            "q": {0.5: 0.055, 0.9: 0.18, 0.99: 0.41},
        }


def _labels(d: dict) -> str:
    if not d:
        return ""
    esc = lambda v: str(v).replace("\\", "\\\\").replace("\n", "\\n").replace('"', '\\"')    # noqa: E731
    return "{" + ",".join(f'{k}="{esc(v)}"' for k, v in d.items()) + "}"


def render(row: Row, openmetrics: bool, now: float | None = None) -> bytes:
    v = row.values(now)
    out: list[str] = []

    def fam(name: str, typ: str, help_: str, unit: str | None = None) -> None:
        out.append(f"# HELP {name} {help_}")
        out.append(f"# TYPE {name} {typ}")
        if unit and openmetrics:
            out.append(f"# UNIT {name} {unit}")

    def s(name: str, labels: dict, value) -> None:
        if isinstance(value, bool):
            value = 1 if value else 0
        out.append(f"{name}{_labels(labels)} {value}")

    # node metrics (names and labels as node_exporter's)
    cname = "node_cpu_seconds" if openmetrics else "node_cpu_seconds_total"
    fam(cname, "counter", "Seconds the CPUs spent in each mode.", "seconds")
    for (c, m), x in sorted(v["cpu"].items()):
        s("node_cpu_seconds_total", {"cpu": str(c), "mode": m}, x)
    fam("node_memory_total_bytes", "gauge", "Total memory in bytes.")
    s("node_memory_total_bytes", {}, v["mem_total"])
    fam("node_memory_available_bytes", "gauge", "Available memory in bytes.")
    s("node_memory_available_bytes", {}, v["mem_avail"])
    fam("node_filesystem_size_bytes", "gauge", "Filesystem size in bytes.")
    for mp, (size, _) in v["fs"].items():
        s("node_filesystem_size_bytes", {"device": "/dev/sda1" if mp == "/" else "/dev/sdb1", "fstype": "ext4", "mountpoint": mp}, size)
    fam("node_filesystem_avail_bytes", "gauge", "Filesystem space available to non-root users in bytes.")
    for mp, (_, avail) in v["fs"].items():
        s("node_filesystem_avail_bytes", {"device": "/dev/sda1" if mp == "/" else "/dev/sdb1", "fstype": "ext4", "mountpoint": mp}, avail)
    fam("node_load1", "gauge", "1m load average.")
    s("node_load1", {}, v["load1"])

    # UPS (names in the style of the NUT / APC exporters)
    fam("ups_battery_charge_percent", "gauge", "Battery charge.")
    s("ups_battery_charge_percent", {"ups": "ups-a"}, round(v["ups_charge"], 1))
    fam("ups_load_percent", "gauge", "Output load.")
    s("ups_load_percent", {"ups": "ups-a"}, v["ups_load"])
    fam("ups_battery_runtime_seconds", "gauge", "Estimated runtime on battery.", "seconds")
    s("ups_battery_runtime_seconds", {"ups": "ups-a"}, v["ups_runtime"])
    fam("ups_input_voltage_volts", "gauge", "Input voltage.", "volts")
    s("ups_input_voltage_volts", {"ups": "ups-a"}, v["ups_input_v"])
    fam("ups_status", "stateset" if openmetrics else "gauge", "UPS status.")
    for st in ("online", "on_battery", "low_battery"):
        on = (st == "on_battery") == v["ups_on_battery"] if st != "low_battery" else v["ups_charge"] < 25
        s("ups_status", {"ups": "ups-a", "ups_status": st}, 1 if on else 0)

    # cooling unit and PDU
    fam("crah_supply_air_temperature_celsius", "gauge", "Supply air temperature.", "celsius")
    for u, (sup, _, _) in v["crah"].items():
        s("crah_supply_air_temperature_celsius", {"unit": u, "row": "B"}, sup)
    fam("crah_return_air_temperature_celsius", "gauge", "Return air temperature.", "celsius")
    for u, (_, ret, _) in v["crah"].items():
        s("crah_return_air_temperature_celsius", {"unit": u, "row": "B"}, ret)
    fam("crah_fan_speed_percent", "gauge", "Fan speed.")
    for u, (_, _, fan) in v["crah"].items():
        s("crah_fan_speed_percent", {"unit": u, "row": "B"}, fan)
    fam("pdu_outlet_power_watts", "gauge", "Active power per outlet.", "watts")
    for o, w in v["pdu"].items():
        s("pdu_outlet_power_watts", {"pdu": "pdu-b07-a", "outlet": o}, w)
    ename = "pdu_energy_kilowatthours" if openmetrics else "pdu_energy_kilowatthours_total"
    fam(ename, "counter", "Energy delivered by the PDU.", "kilowatthours")
    s("pdu_energy_kilowatthours_total", {"pdu": "pdu-b07-a"}, v["pdu_energy"])

    # a histogram, a summary, an info metric
    fam("dcim_api_request_duration_seconds", "histogram", "DCIM API request latency.", "seconds")
    for le, c in zip(BUCKETS, v["buckets"]):
        s("dcim_api_request_duration_seconds_bucket", {"le": str(le)}, c)
    s("dcim_api_request_duration_seconds_bucket", {"le": "+Inf"}, v["reqs"])
    s("dcim_api_request_duration_seconds_sum", {}, v["latency_sum"])
    s("dcim_api_request_duration_seconds_count", {}, v["reqs"])
    fam("dcim_poll_duration_seconds", "summary", "DCIM poller cycle time.", "seconds")
    for q, x in v["q"].items():
        s("dcim_poll_duration_seconds", {"quantile": str(q)}, x)
    s("dcim_poll_duration_seconds_sum", {}, 812.5)
    s("dcim_poll_duration_seconds_count", {}, 9000)
    if openmetrics:
        fam("exporter_build", "info", "Exporter build.")
        s("exporter_build_info", {"version": "1.4.2", "revision": "opcare-sim"}, 1)
        out.append("# EOF")
    else:
        fam("exporter_build_info", "gauge", "Exporter build.")
        s("exporter_build_info", {"version": "1.4.2", "revision": "opcare-sim"}, 1)
    return ("\n".join(out) + "\n").encode()


def exporter(row: Row | None = None, **auth) -> HttpFeeds:
    row = row or Row()
    srv = HttpFeeds(**auth)

    def metrics(q: dict) -> tuple[str, bytes]:
        om = q.get("format") == "openmetrics" or (q.get("format") != "prometheus" and "openmetrics" in srv.headers.get("accept", ""))
        if om:
            return "application/openmetrics-text; version=1.0.0; charset=utf-8", render(row, True)
        return "text/plain; version=0.0.4; charset=utf-8", render(row, False)
    srv.routes["/metrics"] = metrics
    srv.row = row
    return srv


async def _main(port: int) -> None:
    srv = await exporter().start("0.0.0.0", port)
    print(f"Prometheus exporter on {srv.url.replace('0.0.0.0', '127.0.0.1')}/metrics")
    await asyncio.Event().wait()


if __name__ == "__main__":
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--port", type=int, default=9100)
    asyncio.run(_main(ap.parse_args().port))
