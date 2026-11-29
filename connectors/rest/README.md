# REST / HTTP API connector (`rest`, 1.0.0)

Spec: `docs/connector-spec/CONNECTOR_SPEC.md` section 15.12 (draft.7). Reads values from JSON (or CSV) web APIs
with **GET requests only**: vendor and cloud platforms, inverter, meter and charger portals, weather and
energy-market feeds, building and fleet systems, laboratory and maintenance systems, and the REST interfaces of
historians and gateways.

Opcare code on the Python standard library (urllib, ssl, csv); no HTTP library is installed.

| File | Content |
|---|---|
| `client.py` | GET / HEAD client with TLS (CA, client certificate, skip-verify for test benches), Basic, Bearer, API key (header or query) and OAuth 2.0 client credentials with token caching and one renewal on 401; credentials are dropped on a redirect to another host; 16 MB answer limit |
| `connector.py` | The connector: request scheduling, JSON pointers, CSV answers, browse (values of an answer, or of any path you type), test_connection, read_now |

Each request in `acquisition.requests[]` (`path`, `query`, `format` json / csv, `decimal`, `scan_ms`) is fetched
on its own scan. Each point picks one value with a **JSON pointer** (RFC 6901) plus `[key=value]` filters for
arrays — `/tanks/[id=T1]/level_m` keeps working when the API changes the order — and optionally its time stamp
with `time_pointer` (ISO 8601 or Unix seconds / milliseconds). A CSV answer is a list of rows:
`/[tag=FIC101]/value`.

- **Read-only (spec 12 and 15.12):** the allow-list is GET, HEAD and the OAuth token request (a POST to the token
  URL only, carrying no plant data). Tests check the API receives nothing else.
- **Quality:** HTTP 4xx gives 4 with `HTTP_<code>` and one `config.rejected` event; 5xx and 429 give 12; a
  missing value `NOT_FOUND`, JSON `null` 0 with `NULL`; 401 / 403 is `AUTH_FAILED` and the network errors give 24.

Tests: `python -m pytest connectors/rest/tests -q` — end-to-end runs against `tools/simulators/rest_api.py`
(standard library HTTP server with every authentication mode, JSON and CSV answers, errors), including OAuth
token renewal after revocation.
