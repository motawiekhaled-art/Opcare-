"""Prometheus / OpenMetrics connector tests (spec 15.53): the exposition parser (both formats, escapes, NaN / Inf,
exemplars, time stamps), histogram quantiles, and a data-centre exporter scraped through the connector — gauges by
label, aggregates, counter rates, quantiles, stateset and info metrics, browse, errors and GET-only traffic.

Independent implementations, when present (CI): the Prometheus project's Python client writes expositions of every
metric type that our parser must read, and parses our simulator's output (OPCARE_PROMETHEUS_CLIENT=1); promtool
checks the simulator's output (OPCARE_PROMTOOL=path); the connector scrapes a real node_exporter (OPCARE_NODE_EXPORTER=url).

Run from the repository root:  python -m pytest connectors/prometheus/tests -q
"""
import asyncio
import math
import os
import pathlib
import subprocess
import sys
import time

ROOT = pathlib.Path(__file__).resolve().parents[3]
for p in ("connectors/sdk-python", "connectors/prometheus", "tools/simulators"):
    sys.path.insert(0, str(ROOT / p))

import pytest  # noqa: E402

import metrics_exporter as S  # noqa: E402
from opcare_connector_sdk.testing import Harness  # noqa: E402
from prometheus_connector import PrometheusConnector  # noqa: E402
from prometheus_connector import exposition as X  # noqa: E402

SITE = "site-a"


def config(targets: list[tuple[str, str]], points: list, auth: dict | None = None, scan: int = 1000) -> dict:
    return {"spec": "1.0", "revision": 1, "site": SITE, "source_id": "src-test", "type": "prometheus", "name": "Prometheus", "enabled": True,
            "connection": {"targets": [{"id": i, "url": u} for i, u in targets], **(auth or {}), "timeout_ms": 5000},
            "acquisition": {"default_scan_ms": scan, "batch_max_ms": 100, "integrity_s": 0},
            "points": [{"tag_id": f"{SITE}.{t}", "address": a, "data_type": dt} for t, a, dt in points]}


def test_parser_both_formats_and_edge_cases():
    row = S.Row(t0=1_800_000_000)
    now = row.t0 + 100
    a, b = X.parse(S.render(row, False, now)), X.parse(S.render(row, True, now), "application/openmetrics-text; version=1.0.0")
    assert (a.format, b.format) == ("prometheus", "openmetrics")
    key = lambda e: sorted((s.name, tuple(sorted(s.labels.items())), s.value) for s in e.samples())    # noqa: E731
    assert key(a) == key(b) and len(a.samples()) > 40
    assert b.families["node_cpu_seconds"].type == "counter" and b.families["node_cpu_seconds"].unit == "seconds"
    assert b.families["ups_status"].type == "stateset" and b.families["exporter_build"].type == "info"
    assert a.families["dcim_api_request_duration_seconds"].type == "histogram"
    text = ('# HELP weird_metric A "quoted" help\\nwith a newline \\\\ and backslash\n# TYPE weird_metric gauge\n'
            'weird_metric{path="C:\\\\dir",msg="say \\"hi\\"\\n",empty=""} NaN 1700000000123\n'
            'weird_metric{path="b"} +Inf\nweird_metric{path="c"} -Inf\nweird_metric{path="d"} 1.5e-3\n'
            '# a comment line\nno_type_metric 42\n')
    e = X.parse(text)
    s = e.families["weird_metric"].samples
    assert s[0].labels == {"path": "C:\\dir", "msg": 'say "hi"\n', "empty": ""} and math.isnan(s[0].value) and s[0].ts == 1700000000.123
    assert e.families["weird_metric"].help == 'A "quoted" help\nwith a newline \\ and backslash'
    assert [x.value for x in s[1:]] == [math.inf, -math.inf, 0.0015] and e.families["no_type_metric"].type == "unknown"
    om = ('# TYPE rq counter\nrq_total{code="200"} 7 # {trace_id="abc"} 1.0 1700000000.5\nrq_created{code="200"} 1700000000\n'
          '# TYPE t gauge\nt 3 1700000001.25\n# EOF\n')
    e = X.parse(om, "application/openmetrics-text")
    assert [(x.name, x.value) for x in e.families["rq"].samples] == [("rq_total", 7.0), ("rq_created", 1700000000.0)]
    assert e.families["t"].samples[0].ts == 1700000001.25
    for bad in ('m{a="1" 2\n', 'm{1a="x"} 2\n', "m abc\n", '# TYPE m wobble\nm 1\n', "m 1\n# EOF\nm 2\n", 'm{a="1",a="2"} 3\n'):
        with pytest.raises(X.ParseError):
            X.parse(bad)
    # histogram_quantile, as Prometheus computes it
    bk = [(0.1, 10.0), (0.5, 60.0), (1.0, 90.0), (math.inf, 100.0)]
    assert X.histogram_quantile(0.5, bk) == pytest.approx(0.1 + 0.4 * (50 - 10) / 50)
    assert X.histogram_quantile(0.95, bk) == 1.0 and X.histogram_quantile(0.05, bk) == pytest.approx(0.05)
    assert X.histogram_quantile(0.5, [(1.0, 0.0), (math.inf, 0.0)]) is None
    assert X.unpack(__import__("gzip").compress(b"x 1\n"), "gzip") == b"x 1\n"


def test_exporter_through_the_connector():
    async def run():
        srv = await S.exporter(bearer="scrape-token").start()
        row = srv.row
        v0 = row.values()
        pts = [("ups-charge", {"metric": "ups_battery_charge_percent", "labels": {"ups": "ups-a"}}, "float"),
               ("crah-1-supply", {"metric": "crah_supply_air_temperature_celsius", "labels": {"unit": "crah-1"}}, "float"),
               ("supply-mean", {"metric": "crah_supply_air_temperature_celsius", "aggregate": "mean"}, "float"),
               ("pdu-total", {"metric": "pdu_outlet_power_watts", "labels": {"pdu": "pdu-b07-a"}, "aggregate": "sum"}, "float"),
               ("outlets", {"metric": "pdu_outlet_power_watts", "aggregate": "count"}, "int"),
               ("ambiguous", {"metric": "pdu_outlet_power_watts"}, "float"),
               ("cpu0-idle-rate", {"metric": "node_cpu_seconds_total", "labels": {"cpu": "0", "mode": "idle"}, "rate": True}, "float"),
               ("energy-om-family", {"metric": "pdu_energy_kilowatthours"}, "float"),
               ("api-p90", {"metric": "dcim_api_request_duration_seconds", "quantile": 0.9}, "float"),
               ("poll-p99", {"metric": "dcim_poll_duration_seconds", "quantile": 0.99}, "float"),
               ("on-battery", {"metric": "ups_status", "labels": {"ups_status": "on_battery"}}, "bool"),
               ("build", {"metric": "exporter_build_info"}, "int"),
               ("up", {"summary": "up"}, "int"),
               ("missing", {"metric": "no_such_metric"}, "float")]
        cfg = config([("row-b", srv.url + "/metrics")], pts, {"auth": "bearer", "token_ref": "tok"})
        async with Harness(PrometheusConnector(), site=SITE, secrets={"tok": "scrape-token\n"}) as h:
            h.config(cfg)
            await h.wait_for(lambda: len(h.mq.latest()) == len(pts) and h.mq.latest()[f"{SITE}.cpu0-idle-rate"]["q"] == 192,
                             timeout=12, what="all values and a rate")
            v = {k.split(".", 1)[1]: x for k, x in h.mq.latest().items()}
            assert v["ups-charge"]["v"] == 100.0 and v["ups-charge"]["q"] == 192
            assert 17 < v["crah-1-supply"]["v"] < 20 and 17 < v["supply-mean"]["v"] < 20
            assert v["pdu-total"]["v"] == pytest.approx(sum(v0["pdu"].values()), rel=0.05) and v["outlets"]["v"] == 8
            assert v["ambiguous"]["q"] == 4 and v["ambiguous"]["f"] == ["AMBIGUOUS_8_SERIES"]
            assert 0.6 < v["cpu0-idle-rate"]["v"] < 0.8                                # seconds of idle per second, from the counter
            assert v["energy-om-family"]["v"] > 18000                                  # OpenMetrics family name -> its _total sample
            assert 0.1 < v["api-p90"]["v"] < 0.25 and v["poll-p99"]["v"] == 0.41
            assert v["on-battery"]["v"] is False and v["build"]["v"] == 1 and v["up"]["v"] == 1
            assert v["missing"]["q"] == 4 and v["missing"]["f"] == ["SERIES_NOT_FOUND"]
            assert any("openmetrics" in r[2].get("accept", "") for r in srv.requests)
            row.on_battery_from = time.time()                                          # mains failure
            await h.wait_for(lambda: h.mq.latest()[f"{SITE}.on-battery"]["v"] is True, timeout=5, what="on battery")
            # browse: families, then series with rate and quantile items
            fams = {i["path"]: i for i in (await h.admin("browse", {"path": "row-b"}))["result"]["items"]}
            assert fams["row-b/node_cpu_seconds"]["name"] == "node_cpu_seconds · counter · 8 series"
            series = {i["name"]: i for i in (await h.admin("browse", {"path": "row-b/node_cpu_seconds"}))["result"]["items"]}
            assert series['rate(node_cpu_seconds_total) {cpu="1", mode="user"} /s']["address"] == {
                "metric": "node_cpu_seconds_total", "labels": {"cpu": "1", "mode": "user"}, "rate": True}
            hist = {i["name"]: i for i in (await h.admin("browse", {"path": "row-b/dcim_api_request_duration_seconds"}))["result"]["items"]}
            assert hist["p99"]["address"] == {"metric": "dcim_api_request_duration_seconds", "quantile": 0.99}
            t = (await h.admin("test_connection"))["result"]["devices"][0]
            assert t["ok"] and t["info"]["format"] == "OpenMetrics 1.0" and t["info"]["families"] == 19 and t["info"]["points_found"] == "12 of 14"
            r = (await h.admin("read_now", {"addresses": [{"address": {"metric": "node_load1"}, "data_type": "float"}]}))["result"]["values"][0]
            assert r["q"] == 192 and 1 < r["v"] < 3
            assert h.schema_errors() == []
            srv.down = True                                                            # the exporter goes away
            await h.wait_for(lambda: h.mq.latest()[f"{SITE}.up"]["v"] == 0 and h.mq.latest()[f"{SITE}.ups-charge"]["q"] == 24,
                             timeout=6, what="up 0 and comm failure")
        assert {m for m, _, _ in srv.requests} == {"GET"} and srv.writes == []
        srv.stop()
    asyncio.run(run())


def test_errors():
    async def run():
        srv = await S.exporter(basic=("prom", "pw")).start()
        c = PrometheusConnector()
        c.secrets_dir = None
        res = await c.test_connection(config([("a", srv.url + "/metrics"), ("b", srv.url + "/nothing")], []))
        assert [d["error"]["code"] for d in res["devices"]] == ["AUTH_FAILED", "AUTH_FAILED"]
        srv.basic = None
        res = await c.test_connection(config([("a", srv.url + "/metrics"), ("b", srv.url + "/nothing"), ("c", "http://127.0.0.1:9/metrics")], []))
        assert [d.get("error", {}).get("code") for d in res["devices"]] == [None, "ADDR_INVALID", "CONN_REFUSED"]
        srv.routes["/html"] = lambda q: ("text/html", b"<html><body>login</body></html>")
        res = await c.test_connection(config([("h", srv.url + "/html")], []))
        assert res["devices"][0]["error"]["code"] == "PROTOCOL_ERROR"
        srv.stop()
    asyncio.run(run())


@pytest.mark.skipif(not os.environ.get("OPCARE_PROMETHEUS_CLIENT"), reason="needs prometheus_client (OPCARE_PROMETHEUS_CLIENT=1, CI)")
def test_against_the_prometheus_python_client():
    from prometheus_client import CollectorRegistry, Counter, Enum, Gauge, Histogram, Info, Summary, generate_latest
    from prometheus_client.openmetrics.exposition import generate_latest as om_latest
    from prometheus_client.openmetrics.parser import text_string_to_metric_families as om_parse
    from prometheus_client.parser import text_string_to_metric_families
    reg = CollectorRegistry()
    c = Counter("jobs", "Jobs done.", ["queue"], registry=reg)
    c.labels("a\\b").inc(3)
    c.labels('say "x"').inc(5)
    Gauge("temperature_celsius", "Temp.\nMultiline", registry=reg).set(21.5)
    hst = Histogram("latency_seconds", "Latency.", buckets=(0.1, 0.5, 1.0), registry=reg)
    for x in (0.05, 0.2, 0.3, 0.7, 2.0):
        hst.observe(x)
    sm = Summary("size_bytes", "Size.", registry=reg)
    sm.observe(10)
    Info("build", "Build.", registry=reg).info({"version": "2.1"})
    Enum("state", "State.", states=["up", "down"], registry=reg).state("down")
    for text, ctype in ((generate_latest(reg), "text/plain; version=0.0.4"), (om_latest(reg), "application/openmetrics-text; version=1.0.0")):
        e = X.parse(text, ctype)
        got = {(s.name, tuple(sorted(s.labels.items()))): s.value for s in e.samples()}
        assert got[("jobs_total", (("queue", "a\\b"),))] == 3 and got[("jobs_total", (("queue", 'say "x"'),))] == 5
        assert got[("temperature_celsius", ())] == 21.5 and got[("latency_seconds_bucket", (("le", "0.5"),))] == 3
        assert got[("latency_seconds_count", ())] == 5 and got[("build_info", (("version", "2.1"),))] == 1
        assert got[("state", (("state", "down"),))] == 1 and e.families["temperature_celsius"].help == "Temp.\nMultiline"
        bk = [(X._value(s.labels["le"]), s.value) for s in e.samples() if s.name == "latency_seconds_bucket"]
        assert X.histogram_quantile(0.5, bk) == pytest.approx(0.1 + 0.4 * (2.5 - 1) / 2)
    # and the client's parsers read our simulator in both formats, with the same values as ours
    row = S.Row()
    now = time.time()
    theirs = {(s.name, tuple(sorted(s.labels.items()))): s.value for f in text_string_to_metric_families(S.render(row, False, now).decode()) for s in f.samples}
    ours = {(s.name, tuple(sorted(s.labels.items()))): s.value for s in X.parse(S.render(row, False, now)).samples()}
    assert theirs == ours
    om = {f.name: f.type for f in om_parse(S.render(row, True, now).decode())}
    assert om["ups_status"] == "stateset" and om["exporter_build"] == "info" and om["dcim_api_request_duration_seconds"] == "histogram"


@pytest.mark.skipif(not os.environ.get("OPCARE_PROMTOOL"), reason="needs promtool (OPCARE_PROMTOOL=path, CI)")
def test_simulator_output_passes_promtool():
    out = subprocess.run([os.environ["OPCARE_PROMTOOL"], "check", "metrics"], input=S.render(S.Row(), False), capture_output=True)
    assert out.returncode == 0, (out.stdout + out.stderr).decode()


@pytest.mark.skipif(not os.environ.get("OPCARE_NODE_EXPORTER"), reason="needs a running node_exporter (OPCARE_NODE_EXPORTER=url, CI)")
def test_real_node_exporter():
    async def run():
        url = os.environ["OPCARE_NODE_EXPORTER"]
        pts = [("load1", {"metric": "node_load1"}, "float"), ("cpus", {"metric": "node_cpu_seconds_total", "labels": {"mode": "idle"}, "aggregate": "count"}, "int"),
               ("idle", {"metric": "node_cpu_seconds_total", "labels": {"mode": "idle"}, "aggregate": "sum", "rate": True}, "float"),
               ("mem", {"metric": "node_memory_MemTotal_bytes"}, "float")]
        async with Harness(PrometheusConnector(), site=SITE) as h:
            h.config(config([("node", url)], pts, scan=1000))
            await h.wait_for(lambda: len(h.mq.latest()) == 4 and h.mq.latest()[f"{SITE}.idle"]["q"] == 192, timeout=15, what="node values")
            v = {k.split(".", 1)[1]: x for k, x in h.mq.latest().items()}
            assert v["load1"]["v"] >= 0 and v["cpus"]["v"] >= 1 and 0 <= v["idle"]["v"] <= v["cpus"]["v"] * 1.1 and v["mem"]["v"] > 2 ** 28
            t = (await h.admin("test_connection"))["result"]["devices"][0]
            assert t["ok"] and t["info"]["families"] > 50
    asyncio.run(run())
