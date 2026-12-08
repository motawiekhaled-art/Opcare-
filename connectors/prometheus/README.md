# Prometheus / OpenMetrics connector (`prometheus`, 1.0.0)

Spec: `docs/connector-spec/CONNECTOR_SPEC.md` section 15.53 and 12 rule 13 (draft.20). Scrapes exporters — node, SNMP,
Redfish, IPMI, UPS, cooling, PDU and application exporters, or a Prometheus server's `/federate` endpoint — and turns
chosen series into tags.

- **Formats:** Prometheus text 0.0.4 and OpenMetrics 1.0 (negotiated with Accept; gzip); HELP, TYPE, UNIT, escapes,
  NaN / ±Inf, time stamps, exemplars, counters, gauges, histograms, summaries, info and stateset metrics.
- **Points:** a series by metric name and a label subset (`{metric, labels: {ups: "ups-a"}}`); several series
  combined (sum, mean, min, max, count — several matches without an aggregate are refused as ambiguous); a counter's
  per-second rate (with counter resets); a quantile from a histogram's buckets (as PromQL `histogram_quantile`,
  summed by `le` across series) or a summary; scrape counters (`up`, series, duration).
- **Read-only (12 rule 13):** HTTP GET of the metrics path only.

**All Opcare's own code**, standard library only.

Tests: `python -m pytest connectors/prometheus/tests -q` with `tools/simulators/metrics_exporter.py` (a data-centre
row: node metrics, UPS, cooling, PDU, histogram, summary, info, stateset; both formats). In CI (test-only): the
Prometheus Python client writes expositions our parser must read and parses the simulator; promtool checks the
simulator; the connector scrapes a real node_exporter.
