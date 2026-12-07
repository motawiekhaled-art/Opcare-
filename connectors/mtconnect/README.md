# MTConnect connector (`mtconnect`, 1.0.0)

Spec: `docs/connector-spec/CONNECTOR_SPEC.md` section 15.46 and 12 rule 11 (draft.18). MTConnect (ANSI/MTC1.4,
versions 1.1–2.x) for CNC machine tools and other production machines, in two modes:

- **`agent`** — an MTConnect agent's REST interface (cppagent, MTConnect.NET, a machine's built-in agent):
  `probe` for the device model, `current` for a snapshot, then a multipart `sample` stream (long poll with
  `interval` and `heartbeat`), or one `sample` request per scan with `streaming: false`. Points name a device and a
  data item (`{device: "VMC-3Axis", data_item: "Sspeed"}`); DATA_SET / TABLE entries, CONDITION level, message,
  native code or active count.
- **`adapter`** — an SHDR adapter directly over TCP 7878, for machines without an agent (`{key: "Xact"}`).
- Agent restarts (`instanceId`) and buffer overruns (`OUT_OF_RANGE`, sequence gaps) are detected: the connector
  re-reads `current` and raises `mtconnect.agent_restarted` / `mtconnect.gap`.
- Raw values only: execution, mode, part count, spindle speed, positions, alarms as the machine reports them.
  OEE and other derived figures are left to the platform's analytics.
- **Read-only (12 rule 11):** HTTP GET of probe / current / sample only; to an adapter only `* PING`.

| Module | Contents |
|---|---|
| `model.py` | probe and streams XML (1.x and 2.x namespaces), MTConnectError, conditions, SHDR line parsing |
| `connector.py` | the connector (agent and adapter modes, browse, test_connection, read_now) |
| `../sdk-python/opcare_connector_sdk/http.py` | the SDK's HTTP/1.1 client with chunked and multipart streams |

**All Opcare's own code**, standard library only. XML with a DOCTYPE or ENTITY is refused.

Tests: `python -m pytest connectors/mtconnect/tests -q` with `tools/simulators/mtconnect_agent.py` (an agent with a
3-axis VMC and a lathe, restarts and a small buffer, and an SHDR adapter). Interoperability, as in CI (test-only, never
in the image): the official MTConnect C++ agent (`mtconnect/agent` image, Apache-2.0) fed by the simulator's SHDR
adapter, read by the connector (`OPCARE_MTCONNECT_CPPAGENT=http://127.0.0.1:5000/`).
