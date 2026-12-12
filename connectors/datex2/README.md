# DATEX II connector (`datex2`, 1.0.0)

Spec: `docs/connector-spec/CONNECTOR_SPEC.md` section 15.48 and 12 rule 12 (draft.19). Road traffic and travel
information from traffic centres and national access points (NAPs), in DATEX II v2 (CEN/TS 16157) and v3 (EN 16157).

- **Publications:** measured data (flow, speed, occupancy per site and lane), elaborated data (travel times,
  traffic status), measurement site tables (names, lanes, positions), situations (accidents, roadworks,
  abnormal traffic …) and VMS (sign texts). v2 and v3 are read by the same code (local names and `xsi:type`).
- **Feeds:** one or more HTTP(S) URLs per source; gzip / deflate; ETag and If-Modified-Since, so an unchanged
  publication costs one 304. Basic, bearer, API-key header or client certificate (some NAPs require one).
- **Points:** a site's quantity combined over its lanes (`{site, quantity: flow}` = sum, speed = mean) or one indexed
  value; situation counters (`{situation: active, record_type: Accident}`); a sign's text. Values carry the
  publisher's measurement time; `dataError` values are bad, a site with some lanes in error is "partial".
- **Events:** `datex2.situation` when a situation record starts, changes version or ends.
- **Read-only (12 rule 12):** HTTP GET only.

| Module | Contents |
|---|---|
| `model.py` | DATEX II v2 / v3 parsing: publications, sites, values, situations, VMS, site tables; gzip |
| `connector.py` | feeds, aggregation, events, browse, test_connection, read_now |

**All Opcare's own code**, standard library only; XML with a DOCTYPE or ENTITY is refused.

Tests: `python -m pytest connectors/datex2/tests -q` with `tools/simulators/traffic_centre.py` (a ring road with
lanes, a data error, travel times, an accident that clears, roadworks, a VMS; v2.3 and v3). In CI (test-only): the
simulator's documents are validated against the official DATEX II 2.3 and 3.3 XSDs, and the connector reads the
live open data of the Dutch national access point (NDW).
