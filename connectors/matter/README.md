# Matter / Thread connector (`matter`, 1.0.0)

Spec: `docs/connector-spec/CONNECTOR_SPEC.md` section 15.62 and 12 rule 24 (draft.22). Reads Matter devices (sensors,
plugs, thermostats, locks, blinds, bridges) through the site's Matter controller and the Thread mesh's health from
its border router.

- **Matter Server:** python-matter-server's WebSocket API (`ws://host:5580/ws`, optional bearer token behind a
  proxy). `start_listening` gives every node's attribute cache; `attribute_updated`, `node_added`, `node_updated`,
  `node_removed` keep it current.
- **Addresses:** `{device, measurement}` — temperature, humidity, pressure, illuminance, flow, occupancy, on_off,
  contact, co2, pm25, pm10, tvoc, power, voltage, current, energy, battery, battery_voltage,
  thermostat_temperature, heating / cooling setpoint, cover_position, lock_state, air_quality, level, rssi —
  converted from Matter units (hundredths, mW, mWh, half-percent …); `{device, path: "endpoint/cluster/attribute"}`
  for any raw attribute; `{device, metric}` (online, vendor, product, software_version, serial_number,
  last_update_s, updates, is_bridge); `{server}` (online, nodes, nodes_offline, sdk_version, schema_version,
  thread_credentials_set). Bridged devices are configured with their `endpoint`.
- **Thread** (`otbr.url`): OpenThread Border Router REST `GET /node` — state (role), routers, partition_id,
  leader_router_id, network_name, ext_pan_id, rloc16; event `thread.role_changed`.
- **Events:** `matter.node_offline`, `matter.node_online`, `matter.node_removed`.
- **Browse:** configured nodes with every recognised measurement per endpoint, the server, the border router, and
  nodes on the fabric that are not configured yet.
- **Read-only (12 rule 24):** `start_listening`, `get_nodes`, `get_node` only — never `device_command`,
  `write_attribute`, commissioning, credentials, ACL or node removal; border router by HTTP GET.

**All Opcare's own code** (WebSocket and HTTP from the SDK). No CHIP SDK in the image.

Tests: `python -m pytest connectors/matter/tests -q` with `tools/simulators/matter_fabric.py` (python-matter-server's
API with an Eve Weather, an Eve Energy, an Aqara door sensor and a Hue bridge; an OTBR). In CI (test-only):
python-matter-server's own client models (CHIP cluster definitions) parse the simulator's nodes and must agree,
and the connector is run against a real python-matter-server when it can start on the runner.
