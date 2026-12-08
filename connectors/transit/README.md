# Public transport connector (`transit`, 1.0.0)

Spec: `docs/connector-spec/CONNECTOR_SPEC.md` section 15.49 and 12 rule 12 (draft.19). Real-time data of bus, tram,
metro and rail operators.

- **GTFS Realtime 2.0** (protocol buffers, our own decoder): vehicle positions, trip updates (delays and predicted
  times per stop, cancellations), service alerts; full and differential feeds.
- **SIRI 1.x / 2.x** (XML): Vehicle Monitoring, Estimated Timetable, Stop Monitoring, Situation Exchange — by GET
  (SIRI Lite and most open endpoints) or request/response (`siri_request`: a ServiceRequest, never a subscription).
- **Points:** a vehicle (position, status, stop, occupancy, delay), a trip (delay, predicted arrival at a stop), a
  route (vehicles in service, mean / max delay, alerts, cancelled trips), a stop (seconds to the next arrival) or the
  feed (entities, age). **Events:** `transit.alert` when an alert starts, changes or ends.
- **Auth:** none, Basic, bearer, API-key header or API key in the query string (stored as a secret).

| Module | Contents |
|---|---|
| `gtfsrt.py` | GTFS Realtime schema, protocol buffers wire decoding (and an encoder for tests) |
| `siri.py` | SIRI VM / ET / SM / SX parsing, xs:duration, the ServiceRequest |
| `model.py` | one snapshot for both, values per address, differential merge |
| `connector.py` | feeds, events, browse, test_connection, read_now |

**All Opcare's own code**, standard library only.

Tests: `python -m pytest connectors/transit/tests -q` with `tools/simulators/transit_operator.py` (three bus
routes, delays, a cancelled trip, a detour; GTFS Realtime and SIRI). In CI (test-only): Google's
gtfs-realtime-bindings decode the simulator's feeds and encode feeds our decoder reads byte for byte; SIRI
documents are validated against the SIRI 2.0 XSD; live open GTFS Realtime feeds (MBTA) are read.
