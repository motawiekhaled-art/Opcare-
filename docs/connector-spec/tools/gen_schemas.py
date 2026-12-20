"""Generates the JSON Schemas of the Opcare DAQ connector spec (spec 1.0).

Run:  python tools/gen_schemas.py      (writes schemas/ next to this tools/ folder)
Edit this file, not the generated JSON.
"""
import json
import pathlib

ROOT = pathlib.Path(__file__).resolve().parent.parent / "schemas"
BASE = "https://schemas.opcaresystems.com/daq/connector/1.0/"
D2020 = "https://json-schema.org/draft/2020-12/schema"
C = "common.schema.json#/$defs/"          # ref prefix from schemas/
PC = "../common.schema.json#/$defs/"      # ref prefix from schemas/protocols/


def ref(name, proto=False):
    return {"$ref": (PC if proto else C) + name}


def obj(props, required=(), extra=False, **kw):
    o = {"type": "object", "properties": props}
    if required:
        o["required"] = list(required)
    if not extra:
        o["additionalProperties"] = False
    o.update(kw)
    return o


def integer(mn=None, mx=None, default=None):
    o = {"type": "integer"}
    if mn is not None:
        o["minimum"] = mn
    if mx is not None:
        o["maximum"] = mx
    if default is not None:
        o["default"] = default
    return o


def enum(values, default=None):
    o = {"enum": list(values)}
    if default is not None:
        o["default"] = default
    return o


CONTROL_ROOT = ROOT.parent / "schemas-control"     # control images only (spec 12a); read-only images never copy it


def write(rel, schema, root=None):
    path = (root or ROOT) / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    schema = {"$schema": D2020, "$id": BASE + rel, **schema}
    path.write_text(json.dumps(schema, indent=2, ensure_ascii=False) + "\n")


ERROR_CODES = ["CFG_INVALID", "CFG_UNSUPPORTED_SPEC", "SECRET_MISSING", "CONN_REFUSED", "CONN_TIMEOUT",
               "CONN_CLOSED", "TLS_FAILED", "AUTH_FAILED", "ADDR_INVALID", "POINT_NOT_FOUND", "TYPE_MISMATCH",
               "DEVICE_BUSY", "OP_UNSUPPORTED", "OP_FORBIDDEN", "TIMEOUT", "PROTOCOL_ERROR", "INTERNAL"]
QUALITY = [192, 216, 64, 68, 80, 84, 0, 4, 12, 24, 28]
TYPES = ["modbus", "opcua", "mqtt", "iec61850", "iec104", "dnp3", "camera", "udp", "snmp", "bacnet", "sql", "rest", "file",
         "hl7", "astm", "sdc", "fhir", "knx", "lon", "enip", "profinet", "s7", "melsec", "fins", "coap", "lwm2m", "amqp", "dlms",
         "iec62056", "mbus", "wmbus", "hart", "wits0", "witsml", "etp", "opcda", "can", "nmea2000", "ais", "teltonika", "ocpp", "sunspec", "flow", "websocket", "grpc", "mtconnect", "iolink", "datex2", "transit", "surveillance", "redfish", "ipmi", "prometheus", "netconf", "srt", "gigevision", "dicom", "webrtc", "lorawan", "zigbee", "ble", "matter"]

# ---------------------------------------------------------------- common
common = {
    "title": "Common definitions",
    "$defs": {
        "spec": {"type": "string", "pattern": r"^1\.[0-9]+$", "description": "Spec version MAJOR.MINOR"},
        "siteId": {"type": "string", "pattern": r"^[a-z0-9][a-z0-9-]{0,62}$"},
        "sourceId": {"type": "string", "pattern": r"^[a-z0-9][a-z0-9-]{0,62}$"},
        "tagId": {"type": "string", "maxLength": 200,
                  "pattern": r"^[a-z0-9][a-z0-9-]*(\.[a-z0-9][a-z0-9-]*)*$"},
        "uuid": {"type": "string",
                 "pattern": r"^[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}$"},
        "ulid": {"type": "string", "pattern": r"^[0-9A-HJKMNP-TV-Z]{26}$"},
        "timestamp": {"type": "string",
                      "pattern": r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}\.\d{3}Z$",
                      "description": "RFC 3339 UTC with milliseconds"},
        "quality": {"type": "integer", "enum": QUALITY,
                    "description": "192 GOOD, 216 GOOD_LOCAL_OVERRIDE, 64 UNCERTAIN, 68 UNCERTAIN_LAST_USABLE, "
                                   "80 UNCERTAIN_SENSOR_NOT_ACCURATE, 84 UNCERTAIN_EU_EXCEEDED, 0 BAD, "
                                   "4 BAD_CONFIG_ERROR, 12 BAD_DEVICE_FAILURE, 24 BAD_COMM_FAILURE, 28 BAD_OUT_OF_SERVICE"},
        "dataType": enum(["bool", "int", "float", "string", "enum"]),
        "connectorType": enum(TYPES),
        "errorCode": enum(ERROR_CODES),
        "error": obj({"code": {"$ref": "#/$defs/errorCode"}, "message": {"type": "string", "maxLength": 1000},
                      "ts": {"$ref": "#/$defs/timestamp"}}, ["code", "message"]),
        "secretRef": {"type": "string", "pattern": r"^[A-Za-z0-9._-]{1,128}$",
                      "description": "File name inside OPCARE_SECRETS_DIR"},
        "host": {"type": "string", "minLength": 1, "maxLength": 253},
        "port": integer(1, 65535),
        "tls": obj({"enabled": {"type": "boolean", "default": False},
                    "client_cert_ref": {"$ref": "#/$defs/secretRef"},
                    "client_key_ref": {"$ref": "#/$defs/secretRef"},
                    "ca_cert_ref": {"$ref": "#/$defs/secretRef"},
                    "insecure_skip_verify": {"type": "boolean", "default": False}}),
        "acquisitionCommon": {
            "type": "object",
            "properties": {
                "default_scan_ms": integer(10, 86400000, 1000),
                "batch_max_values": integer(1, 5000, 500),
                "batch_max_ms": integer(10, 60000, 1000),
                "integrity_s": integer(0, 86400, 900),
                "request_timeout_ms": integer(100, 120000, 3000),
            },
        },
        "deadband": obj({"mode": enum(["abs", "pct"]), "value": {"type": "number", "minimum": 0}},
                        ["mode", "value"]),
        "scaling": obj({"gain": {"type": "number", "default": 1}, "offset": {"type": "number", "default": 0}}),
        "point": obj({
            "tag_id": {"$ref": "#/$defs/tagId"},
            "address": {"type": "object"},
            "data_type": {"$ref": "#/$defs/dataType"},
            "scaling": {"$ref": "#/$defs/scaling"},
            "unit": {"type": "string", "maxLength": 32},
            "deadband": {"$ref": "#/$defs/deadband"},
            "scan_ms": integer(10, 86400000),
            "enabled": {"type": "boolean", "default": True},
        }, ["tag_id", "address", "data_type"]),
    },
}
write("common.schema.json", common)

# ---------------------------------------------------------------- manifest
write("manifest.schema.json", {
    "title": "Connector manifest (/opcare/manifest.json)",
    **obj({
        "spec": ref("spec"), "type": ref("connectorType"),
        "name": {"type": "string", "maxLength": 100},
        "version": {"type": "string", "pattern": r"^\d+\.\d+\.\d+(-[0-9A-Za-z.-]+)?$"},
        "license": {"type": "string", "description": "SPDX expression"},
        "config_schema": {"type": "string"},
        "capabilities": obj({
            "modes": {"type": "array", "items": enum(["poll", "subscribe", "report"]), "minItems": 1,
                      "uniqueItems": True},
            "browse": {"type": "boolean"}, "read_now": {"type": "boolean"},
            "device_timestamps": {"type": "boolean"}, "tls": {"type": "boolean"},
        }, ["modes", "browse", "read_now"]),
        "limits": obj({"max_points": integer(1), "min_scan_ms": integer(10)}, ["max_points", "min_scan_ms"]),
    }, ["spec", "type", "name", "version", "license", "config_schema", "capabilities", "limits"]),
})

# ---------------------------------------------------------------- value batch
write("value-batch.schema.json", {
    "title": "Value batch (topic opcare/v1/{site}/data/{source_id})",
    **obj({
        "spec": ref("spec"), "src": ref("sourceId"), "boot": ref("uuid"),
        "seq": integer(1), "sent": ref("timestamp"),
        "values": {"type": "array", "minItems": 1, "maxItems": 5000, "items": obj({
            "t": ref("tagId"),
            "v": {"type": ["number", "integer", "boolean", "string", "null"]},
            "q": ref("quality"), "ts": ref("timestamp"), "rx": ref("timestamp"),
            "f": {"type": "array", "items": {"type": "string", "maxLength": 32}, "maxItems": 16},
        }, ["t", "v", "q", "ts", "rx"],
            **{"if": {"properties": {"q": {"enum": [0, 4, 12, 24, 28]}}},
               "else": {"properties": {"v": {"not": {"type": "null"}}}}})},
    }, ["spec", "src", "boot", "seq", "sent", "values"]),
})

# ---------------------------------------------------------------- event
write("event.schema.json", {
    "title": "Event (topic opcare/v1/{site}/event/{source_id})",
    **obj({
        "spec": ref("spec"), "id": ref("ulid"), "src": ref("sourceId"),
        "type": {"type": "string", "pattern": r"^[a-z0-9_]+(\.[a-z0-9_]+)+$"},
        "severity": enum(["info", "low", "medium", "high", "critical"]),
        "ts": ref("timestamp"),
        "message": {"type": "string", "maxLength": 1000},
        "device": {"type": "string"},
        "tag": ref("tagId"),
        "attrs": {"type": "object"},
        "camera": ref("tagId"), "zone": {"type": "string"},
        "confidence": {"type": "number", "minimum": 0, "maximum": 1},
        "bbox": {"type": "array", "items": {"type": "number", "minimum": 0, "maximum": 1},
                 "minItems": 4, "maxItems": 4, "description": "x, y, width, height as fractions of the frame"},
        "track_id": {"type": "integer"},
        "snapshot": {"type": "string"}, "clip": {"type": "string"},
    }, ["spec", "id", "src", "type", "severity", "ts", "message"]),
})

# ---------------------------------------------------------------- status
device_status = obj({"id": {"type": "string"},
                     "state": enum(["connecting", "connected", "unreachable", "disabled"]),
                     "last_ok": {"oneOf": [ref("timestamp"), {"type": "null"}]},
                     "error": ref("error")}, ["id", "state"])
write("status.schema.json", {
    "title": "Status heartbeat and Last Will (topic opcare/v1/{site}/status/{source_id}, retained)",
    "type": "object",
    "properties": {
        "spec": ref("spec"), "src": ref("sourceId"), "kind": {"const": "connector"},
        "type": ref("connectorType"), "version": {"type": "string"}, "boot": ref("uuid"),
        "state": enum(["starting", "waiting_config", "connecting", "running", "degraded", "error",
                       "stopping", "offline"]),
        "since": ref("timestamp"), "ts": ref("timestamp"), "uptime_s": integer(0),
        "config_revision": {"type": ["integer", "null"]},
        "devices": {"type": "array", "items": device_status},
        "stats": obj({"points": integer(0), "values_total": integer(0),
                      "values_per_s": {"type": "number", "minimum": 0}, "batches_total": integer(0),
                      "dropped_total": integer(0), "scan_overruns_total": integer(0)},
                     ["values_total", "batches_total", "dropped_total"]),
        "last_error": {"oneOf": [ref("error"), {"type": "null"}]},
    },
    "required": ["spec", "src", "kind", "boot", "state"],
    "additionalProperties": False,
    "if": {"properties": {"state": {"const": "offline"}}},
    "then": {"maxProperties": 5},
    "else": {"required": ["type", "version", "since", "ts", "uptime_s", "config_revision", "devices",
                          "stats", "last_error"]},
})

# ---------------------------------------------------------------- admin
OPS = ["ping", "get_diagnostics", "test_connection", "browse", "read_now", "reload_config"]
write("admin-request.schema.json", {
    "title": "Admin request (topic opcare/v1/{site}/admin/{source_id}/req)",
    **obj({
        "spec": ref("spec"), "request_id": ref("uuid"), "op": {"type": "string"},
        "args": {"type": "object", "default": {}},
        "timeout_ms": integer(100, 300000, 10000), "requested_by": {"type": "string", "maxLength": 100},
        "ts": ref("timestamp"),
    }, ["spec", "request_id", "op", "timeout_ms", "requested_by", "ts"],
        allOf=[
            {"if": {"properties": {"op": {"const": "browse"}}},
             "then": {"properties": {"args": obj({
                 "path": {"type": "string"}, "depth": integer(1, 3, 1), "max_items": integer(1, 5000, 500),
                 "cursor": {"type": "string"}, "listen_s": integer(1, 60), "config": {"type": "object"},
                 "address": {"type": "string", "maxLength": 255}})}}},
            {"if": {"properties": {"op": {"const": "read_now"}}},
             "then": {"properties": {"args": obj({
                 "tag_ids": {"type": "array", "items": ref("tagId"), "maxItems": 100},
                 "addresses": {"type": "array", "maxItems": 100, "items": obj(
                     {"address": {"type": "object"}, "data_type": ref("dataType")}, ["address", "data_type"])}},
                 minProperties=1)}}},
            {"if": {"properties": {"op": {"const": "test_connection"}}},
             "then": {"properties": {"args": obj({"config": {"type": "object"}})}}},
        ],
        description="Known ops: " + ", ".join(OPS) + ". Unknown ops must be answered with OP_UNSUPPORTED."),
})
write("admin-response.schema.json", {
    "title": "Admin response (topic opcare/v1/{site}/admin/{source_id}/res)",
    **obj({
        "spec": ref("spec"), "request_id": ref("uuid"), "src": ref("sourceId"),
        "ok": {"type": "boolean"}, "ts": ref("timestamp"),
        "done": {"type": "boolean", "default": True}, "cursor": {"type": "string"},
        "result": {"type": "object"}, "error": ref("error"),
    }, ["spec", "request_id", "src", "ok", "ts", "done"],
        **{"if": {"properties": {"ok": {"const": True}}}, "then": {"required": ["result"]},
           "else": {"required": ["error"]}}),
})

# ---------------------------------------------------------------- config envelope
write("config-envelope.schema.json", {
    "title": "Configuration envelope (topic opcare/v1/{site}/config/{source_id}, retained)",
    **obj({
        "spec": ref("spec"), "revision": integer(1), "site": ref("siteId"), "source_id": ref("sourceId"),
        "type": ref("connectorType"), "name": {"type": "string", "maxLength": 200},
        "enabled": {"type": "boolean"},
        "edge_id": {"type": "string", "pattern": "^[a-z0-9][a-z0-9-]{0,62}$",
                    "description": "The edge node that runs this source (6 rule 9); omitted: the site's main edge node"},
        "connection": {"type": "object"},
        "acquisition": ref("acquisitionCommon"),
        "points": {"type": "array", "items": ref("point"), "maxItems": 100000},
    }, ["spec", "revision", "site", "source_id", "type", "enabled", "connection", "points"]),
})


# ---------------------------------------------------------------- protocols
def protocol(type_, title, connection, address, acq_extra=None, conn_rules=None, addr_rules=None):
    conn = obj(connection[0], connection[1])
    if conn_rules:
        conn["allOf"] = conn_rules
    addr = obj(address[0], address[1])
    if addr_rules:
        addr["allOf"] = addr_rules
    acq = {"allOf": [ref("acquisitionCommon", True)], "properties": acq_extra or {},
           "unevaluatedProperties": False}
    write(f"protocols/{type_}.config.schema.json", {
        "title": title,
        "allOf": [
            {"$ref": "../config-envelope.schema.json"},
            {"properties": {
                "type": {"const": type_},
                "connection": conn,
                "acquisition": acq,
                "points": {"items": {"properties": {"address": addr}}},
            }},
        ],
    })


P = lambda n: ref(n, True)  # noqa: E731
TLS = P("tls")
SECRET = P("secretRef")

protocol("modbus", "Modbus TCP / RTU configuration",
         ({"transport": enum(["tcp", "rtu"]), "host": P("host"), "port": {**P("port"), "default": 502},
           "serial": obj({"device": {"type": "string"}, "baud": integer(300, 921600, 9600),
                          "parity": enum(["N", "E", "O"], "E"), "data_bits": enum([7, 8], 8),
                          "stop_bits": enum([1, 2], 1)}, ["device"]),
           "devices": {"type": "array", "minItems": 1, "items": obj(
               {"id": {"type": "string", "pattern": r"^[a-z0-9][a-z0-9-]{0,62}$"},
                "unit_id": integer(0, 247), "name": {"type": "string"}}, ["id", "unit_id"])},
           "max_registers_per_read": integer(1, 125, 100), "max_bits_per_read": integer(1, 2000, 1000),
           "max_gap": integer(0, 100, 10), "inter_request_delay_ms": integer(0, 10000)},
          ["transport", "devices"]),
         ({"device": {"type": "string"},
           "table": enum(["coil", "discrete_input", "holding_register", "input_register"]),
           "address": integer(0, 65535),
           "encoding": enum(["bool", "bit", "int16", "uint16", "int32", "uint32", "int64", "uint64",
                             "float32", "float64", "string"]),
           "word_order": enum(["big", "little"], "big"), "byte_order": enum(["big", "little"], "big"),
           "bit": integer(0, 15), "length": integer(1, 125)},
          ["device", "table", "address", "encoding"]),
         conn_rules=[
             {"if": {"properties": {"transport": {"const": "tcp"}}}, "then": {"required": ["host"]}},
             {"if": {"properties": {"transport": {"const": "rtu"}}}, "then": {"required": ["serial"]}}],
         addr_rules=[
             {"if": {"properties": {"encoding": {"const": "bit"}}}, "then": {"required": ["bit"]}},
             {"if": {"properties": {"encoding": {"const": "string"}}}, "then": {"required": ["length"]}},
             {"if": {"properties": {"table": {"enum": ["coil", "discrete_input"]}}},
              "then": {"properties": {"encoding": {"const": "bool"}}}}])

protocol("opcua", "OPC UA client configuration",
         ({"endpoint_url": {"type": "string", "pattern": r"^opc\.tcp://"},
           "security_policy": enum(["None", "Basic256Sha256", "Aes128_Sha256_RsaOaep", "Aes256_Sha256_RsaPss"],
                                   "Basic256Sha256"),
           "security_mode": enum(["None", "Sign", "SignAndEncrypt"], "SignAndEncrypt"),
           "auth": enum(["anonymous", "username", "certificate"], "anonymous"),
           "username": {"type": "string"}, "password_ref": SECRET,
           "user_cert_ref": SECRET, "user_key_ref": SECRET,
           "client_cert_ref": SECRET, "client_key_ref": SECRET,
           "trusted_server_thumbprints": {"type": "array", "items": {"type": "string",
                                                                      "pattern": r"^[0-9A-Fa-f]{40}$"}},
           "insecure_skip_verify": {"type": "boolean", "default": False},
           "session_timeout_ms": integer(10000, 3600000, 60000)},
          ["endpoint_url"]),
         ({"node_id": {"type": "string", "pattern": r"^(ns=\d+|nsu=[^;]+);[isgb]=.+$|^i=\d+$"}, "history": {"type": "boolean", "default": False}}, ["node_id"]),
         acq_extra={"mode": enum(["subscribe", "poll"], "subscribe"),
                    "history_backfill_s": integer(60, 2592000, 3600), "history_max_values": integer(10, 100000, 1000),
                    "publishing_interval_ms": integer(50, 3600000, 1000),
                    "sampling_interval_ms": integer(-1, 3600000, -1), "queue_size": integer(1, 1000, 10),
                    "max_items_per_subscription": integer(1, 10000, 1000)},
         conn_rules=[
             {"if": {"properties": {"auth": {"const": "username"}}, "required": ["auth"]},
              "then": {"required": ["username", "password_ref"]}},
             {"if": {"properties": {"auth": {"const": "certificate"}}, "required": ["auth"]},
              "then": {"required": ["user_cert_ref", "user_key_ref"]}},
             {"if": {"not": {"properties": {"security_policy": {"const": "None"}}, "required": ["security_policy"]}},
              "then": {"required": ["client_cert_ref", "client_key_ref"]}}])

protocol("mqtt", "MQTT subscriber configuration",
         ({"broker_url": {"type": "string", "pattern": r"^mqtts?://"}, "client_id": {"type": "string"},
           "protocol_version": enum(["5", "3.1.1"], "5"),
           "auth": enum(["anonymous", "username", "certificate"], "anonymous"),
           "username": {"type": "string"}, "password_ref": SECRET, "client_cert_ref": SECRET,
           "client_key_ref": SECRET, "ca_cert_ref": SECRET,
           "insecure_skip_verify": {"type": "boolean", "default": False},
           "keepalive_s": integer(0, 3600, 60),
           "subscriptions": {"type": "array", "minItems": 1, "items": obj(
               {"topic_filter": {"type": "string", "minLength": 1}, "qos": enum([0, 1], 1)},
               ["topic_filter"])}},
          ["broker_url", "subscriptions"]),
         ({"format": enum(["json", "raw", "sparkplug_b"]), "topic": {"type": "string"},
           "value_pointer": {"type": "string", "pattern": r"^(/[^/]*)*$"},
           "timestamp_pointer": {"type": "string", "pattern": r"^(/[^/]*)*$"},
           "timestamp_format": enum(["rfc3339", "epoch_ms", "epoch_s"]),
           "group_id": {"type": "string"}, "edge_node_id": {"type": "string"},
           "device_id": {"type": "string"}, "metric": {"type": "string"}},
          ["format"]),
         addr_rules=[
             {"if": {"properties": {"format": {"const": "sparkplug_b"}}},
              "then": {"required": ["group_id", "edge_node_id", "metric"]},
              "else": {"required": ["topic"]}}])

protocol("iec61850", "IEC 61850 MMS client configuration",
         ({"host": P("host"), "port": {**P("port"), "default": 102},
           "ied_name": {"type": "string"}, "timeout_ms": integer(1000, 120000, 10000),
           "tls": TLS, "acse_auth": obj({"password_ref": SECRET}, ["password_ref"]),
           "scl_file_ref": SECRET},
          ["host", "ied_name"]),
         ({"object_ref": {"type": "string", "pattern": r"^[A-Za-z0-9_]{1,64}/[A-Za-z0-9_]+(\.[A-Za-z0-9_\[\]]+)+$"},
           "fc": enum(["MX", "ST", "CF", "DC", "EX"])},
          ["object_ref", "fc"]),
         acq_extra={"reports": {"type": "array", "items": obj({
             "rcb_ref": {"type": "string", "pattern": r"^[A-Za-z0-9_]{1,64}/[A-Za-z0-9_]+\.(BR|RP)\.[A-Za-z0-9_]+$"},
             "buffered": {"type": "boolean", "default": True},
             "trigger_options": {"type": "array", "uniqueItems": True,
                                 "items": enum(["dchg", "qchg", "dupd", "integrity", "gi"])},
             "integrity_period_ms": integer(0), "buf_time_ms": integer(0),
             "reserve": {"type": "boolean", "default": True}}, ["rcb_ref"])},
             "poll_unreported": {"type": "boolean", "default": True},
             "gi_on_connect": {"type": "boolean", "default": True}})

protocol("iec104", "IEC 60870-5-104 master configuration",
         ({"hosts": {"type": "array", "minItems": 1, "maxItems": 2, "items": obj(
             {"host": P("host"), "port": {**P("port"), "default": 2404}}, ["host"])},
           "common_addresses": {"type": "array", "minItems": 1, "items": integer(1, 65534)},
           "originator_address": integer(0, 255, 0),
           "k": integer(1, 32767, 12), "w": integer(1, 32767, 8),
           "t0_s": integer(1, 255, 30), "t1_s": integer(1, 255, 15), "t2_s": integer(1, 255, 10),
           "t3_s": integer(1, 172800, 20), "device_time_zone": {"type": "string", "default": "UTC"},
           "tls": TLS},
          ["hosts", "common_addresses"]),
         ({"ca": integer(1, 65534), "ioa": integer(1, 16777215),
           "type": enum(["M_SP_NA_1", "M_SP_TB_1", "M_DP_NA_1", "M_DP_TB_1", "M_ST_NA_1", "M_ST_TB_1",
                         "M_BO_NA_1", "M_BO_TB_1", "M_ME_NA_1", "M_ME_TD_1", "M_ME_ND_1", "M_ME_NB_1", "M_ME_TE_1",
                         "M_ME_NC_1", "M_ME_TF_1", "M_IT_NA_1", "M_IT_TB_1"])},
          ["ca", "ioa"]),
         acq_extra={"gi_on_connect": {"type": "boolean", "default": True}, "gi_period_s": integer(0, 86400, 900),
                    "counter_interrogation_period_s": integer(0, 86400, 0)})

protocol("dnp3", "DNP3 master (TCP) configuration",
         ({"host": P("host"), "port": {**P("port"), "default": 20000},
           "master_address": integer(0, 65519, 1), "outstation_address": integer(0, 65519, 10),
           "response_timeout_ms": integer(100, 120000, 5000), "keep_alive_s": integer(0, 3600, 60),
           "tls": TLS},
          ["host", "outstation_address"]),
         ({"group": enum(["binary_input", "double_bit_binary_input", "analog_input", "counter", "frozen_counter",
                          "binary_output_status", "analog_output_status"]),
           "index": integer(0, 65535)},
          ["group", "index"]),
         acq_extra={"integrity_on_connect": {"type": "boolean", "default": True},
                    "integrity_period_s": integer(0, 86400, 3600),
                    "class_polls": obj({"class1_ms": integer(0, 3600000, 5000),
                                        "class2_ms": integer(0, 3600000, 5000),
                                        "class3_ms": integer(0, 3600000, 5000)}),
                    "unsolicited": {"type": "boolean", "default": False}})

protocol("camera", "IP camera (ONVIF / RTSP) configuration",
         ({"host": P("host"), "onvif_port": {**P("port"), "default": 80}, "onvif": {"type": "boolean"},
           "username": {"type": "string"}, "password_ref": SECRET, "profile_token": {"type": "string"},
           "rtsp_url": {"type": "string", "pattern": r"^rtsps?://"},
           "rtsp_transport": enum(["tcp", "udp"], "tcp"), "tls": TLS},
          ["host", "onvif"]),
         ({"metric": enum(["online", "fps", "bitrate_kbps", "resolution", "codec", "onvif_event"]),
           "topic": {"type": "string"}},
          ["metric"]),
         acq_extra={"stream_sample_s": integer(1, 60, 5)},
         conn_rules=[{"if": {"properties": {"onvif": {"const": False}}}, "then": {"required": ["rtsp_url"]}}],
         addr_rules=[{"if": {"properties": {"metric": {"const": "onvif_event"}}}, "then": {"required": ["topic"]}}])

DEVICE_ID = {"type": "string", "pattern": r"^[a-z0-9][a-z0-9-]{0,62}$"}
IP_OR_CIDR = {"type": "string", "minLength": 2, "maxLength": 64,
              "pattern": r"^([0-9]{1,3}(\.[0-9]{1,3}){3}(/[0-9]{1,2})?|[0-9A-Fa-f:]*:[0-9A-Fa-f:.]*(/[0-9]{1,3})?)$"}
SEVERITIES = ["emergency", "alert", "critical", "error", "warning", "notice", "info", "debug"]
POINTER = {"type": "string", "pattern": r"^(/[^/]*)*$"}

protocol("udp", "UDP datagram listener configuration",
         ({"bind_host": {"type": "string", "default": "0.0.0.0", "maxLength": 64},
           "bind_port": P("port"),
           "senders": {"type": "array", "minItems": 1, "maxItems": 500, "items": obj(
               {"id": DEVICE_ID, "host": IP_OR_CIDR, "name": {"type": "string", "maxLength": 100}}, ["id", "host"])},
           "silence_timeout_s": integer(0, 86400, 60),
           "max_datagram_bytes": integer(64, 65507, 8192),
           "text_encoding": enum(["utf-8", "ascii", "latin-1"], "utf-8"),
           "syslog": obj({"min_severity": enum(SEVERITIES, "warning")})},
          ["bind_port", "senders"]),
         ({"device": {"type": "string"},
           "format": enum(["json", "delimited", "nmea", "binary", "raw", "syslog"]),
           "prefix": {"type": "string", "minLength": 1, "maxLength": 64},
           "prefix_hex": {"type": "string", "pattern": r"^([0-9a-fA-F]{2}){1,32}$"},
           "value_pointer": POINTER, "timestamp_pointer": POINTER,
           "timestamp_format": enum(["rfc3339", "epoch_ms", "epoch_s"]),
           "match_pointer": POINTER, "match_value": {"type": "string", "maxLength": 200},
           "delimiter": {"type": "string", "minLength": 1, "maxLength": 4, "default": ","},
           "field": {"oneOf": [integer(0, 1000),
                               enum(["severity", "facility", "message", "app_name", "hostname"])]},
           "sentence": {"type": "string", "pattern": r"^[A-Z0-9]{3,5}$"},
           "coordinate": {"type": "boolean", "default": False},
           "offset": integer(0, 65506),
           "encoding": enum(["bool", "bit", "int8", "uint8", "int16", "uint16", "int32", "uint32", "int64", "uint64",
                             "float32", "float64", "string"]),
           "byte_order": enum(["big", "little"], "big"),
           "bit": integer(0, 7), "length": integer(1, 1024),
           "match": {"type": "string", "minLength": 1, "maxLength": 200}},
          ["device", "format"]),
         addr_rules=[
             {"if": {"properties": {"format": {"const": "json"}}},
              "then": {"required": ["value_pointer"],
                       "dependentRequired": {"match_pointer": ["match_value"], "match_value": ["match_pointer"]}}},
             {"if": {"properties": {"format": {"const": "delimited"}}},
              "then": {"required": ["field"], "properties": {"field": {"type": "integer"}}}},
             {"if": {"properties": {"format": {"const": "nmea"}}},
              "then": {"required": ["sentence", "field"], "properties": {"field": integer(1, 100)}}},
             {"if": {"properties": {"format": {"const": "binary"}}},
              "then": {"required": ["offset", "encoding"]}},
             {"if": {"properties": {"format": {"const": "syslog"}}},
              "then": {"required": ["field"], "properties": {"field": {"type": "string"}}}},
             {"if": {"properties": {"encoding": {"const": "bit"}}, "required": ["encoding"]},
              "then": {"required": ["bit"]}},
             {"if": {"properties": {"encoding": {"const": "string"}}, "required": ["encoding"]},
              "then": {"required": ["length"]}}])

BACNET_OBJECTS = ["analog-input", "analog-output", "analog-value", "binary-input", "binary-output", "binary-value",
                  "multi-state-input", "multi-state-output", "multi-state-value", "accumulator", "pulse-converter",
                  "integer-value", "positive-integer-value", "large-analog-value", "characterstring-value", "loop", "device"]
protocol("bacnet", "BACnet/IP client configuration",
         ({"devices": {"type": "array", "minItems": 1, "maxItems": 500, "items": obj(
             {"id": DEVICE_ID, "host": P("host"), "port": {**P("port"), "default": 47808},
              "device_instance": integer(0, 4194302), "network": integer(1, 65534),
              "mac": {"type": "string", "pattern": "^([0-9a-fA-F]{2}){1,7}$"},
              "name": {"type": "string", "maxLength": 100}}, ["id", "host"],
             dependentRequired={"network": ["mac"], "mac": ["network"]})},
           "local_port": integer(0, 65535, 0),
           "apdu_timeout_ms": integer(100, 60000, 3000),
           "retries": integer(0, 5, 2),
           "max_properties_per_request": integer(1, 200, 50)},
          ["devices"]),
         ({"device": {"type": "string"},
           "object_type": enum(BACNET_OBJECTS),
           "instance": integer(0, 4194303),
           "property": {"anyOf": [{"type": "string", "pattern": "^[a-z][a-z0-9-]{1,63}$"}, {"type": "integer", "minimum": 0, "maximum": 4194303}],
                        "default": "present-value"},
           "index": integer(0, 4294967295)},
          ["device", "object_type", "instance"]),
         acq_extra={"cov": {"type": "boolean", "default": False}, "cov_lifetime_s": integer(60, 86400, 300),
                    "cov_confirmed": {"type": "boolean", "default": False},
                    "read_status_flags": {"type": "boolean", "default": True}})

protocol("enip", "EtherNet/IP client configuration (Logix tags, PCCC data files, CIP attributes; reads only)",
         ({"devices": {"type": "array", "minItems": 1, "maxItems": 200, "items": obj(
               {"id": DEVICE_ID, "host": P("host"), "port": {**P("port"), "default": 44818},
                "kind": enum(["logix", "pccc", "cip"], "logix"),
                "slot": {"type": "integer", "minimum": 0, "maximum": 31},
                "name": {"type": "string", "maxLength": 100}}, ["id", "host"])},
           "batch": {"type": "boolean", "default": True}},
          ["devices"]),
         ({"device": DEVICE_ID,
           "tag": {"type": "string", "minLength": 1, "maxLength": 255, "pattern": r"^(Program:[A-Za-z_][A-Za-z0-9_]*\.)?[A-Za-z_][A-Za-z0-9_]*(\[[0-9, ]+\])?(\.([A-Za-z_][A-Za-z0-9_]*(\[[0-9, ]+\])?|[0-9]{1,2}))*$"},
           "pccc": {"type": "string", "pattern": r"^(ST|[NFBTCSOILRnfbtcsoilr])[0-9]{0,3}:[0-9]{1,3}(\.(PRE|ACC|LEN|POS|pre|acc|len|pos))?(/[0-9]{1,2})?$"},
           "class": integer(1, 0xFFFF), "instance": integer(0, 0xFFFF), "attribute": integer(1, 0xFFFF),
           "cip_type": enum(["BOOL", "SINT", "INT", "DINT", "LINT", "USINT", "UINT", "UDINT", "ULINT", "REAL", "LREAL", "BYTE", "WORD",
                             "DWORD", "LWORD", "SHORT_STRING", "STRING"], "UINT"),
           "offset": integer(0, 65535, 0), "bit": integer(0, 63)},
          ["device"]))

protocol("profinet", "PROFINET device monitoring (DCP Identify, Read Implicit of I&M0 and diagnosis; no process data, no writes)",
         ({"interface": {"type": "string", "minLength": 1, "maxLength": 64, "pattern": r"^[A-Za-z0-9_.:@-]+$"},
           "identify_interval_s": integer(5, 3600, 30), "identify_timeout_s": {"type": "number", "minimum": 0.5, "maximum": 10, "default": 2},
           "missed_identifies": integer(1, 10, 2),
           "rpc_port": {**P("port"), "default": 34964}, "rpc_timeout_ms": integer(100, 30000, 2000), "rpc_retries": integer(0, 5, 1),
           "diagnosis_events": {"type": "boolean", "default": True},
           "devices": {"type": "array", "minItems": 1, "maxItems": 512, "items": obj(
               {"id": DEVICE_ID, "name_of_station": {"type": "string", "minLength": 1, "maxLength": 240, "pattern": r"^[a-z0-9][a-z0-9.-]*$"},
                "ip": {"type": "string", "format": "ipv4"}, "name": {"type": "string", "maxLength": 100}}, ["id", "name_of_station"])}},
          ["interface", "devices"]),
         ({"device": DEVICE_ID,
           "value": enum(["online", "name_of_station", "ip_address", "mac_address", "vendor_id", "device_id", "vendor", "type_of_station",
                          "device_role", "order_id", "serial_number", "hardware_revision", "software_revision", "revision_counter", "profile_id",
                          "diagnosis_count", "diagnosis_active", "maintenance_required", "diagnosis_text"]),
           "slot": integer(0, 0x7FFF), "subslot": integer(1, 0x9FFF)},
          ["device", "value"]))

S7_TYPES = ["BOOL", "BYTE", "USINT", "SINT", "CHAR", "WORD", "UINT", "INT", "S5TIME", "DATE", "DWORD", "UDINT", "DINT", "REAL", "TIME", "TOD",
            "LWORD", "ULINT", "LINT", "LREAL", "STRING"]
TSAP = {"type": "string", "pattern": r"^[0-9A-Fa-f]{2}\.?[0-9A-Fa-f]{2}$"}
protocol("s7", "Siemens S7 client configuration (S7comm over ISO-on-TCP; Read Var and Read SZL only)",
         ({"devices": {"type": "array", "minItems": 1, "maxItems": 200, "items": obj(
               {"id": DEVICE_ID, "host": P("host"), "port": {**P("port"), "default": 102},
                "cpu": enum(["s7-300", "s7-400", "s7-1200", "s7-1500", "et200", "logo", "s7-200"]),
                "rack": integer(0, 7, 0), "slot": integer(0, 31),
                "connection_type": enum(["pg", "op", "basic"], "pg"),
                "local_tsap": TSAP, "remote_tsap": TSAP,
                "name": {"type": "string", "maxLength": 100}}, ["id", "host"])},
           "pdu_size": integer(240, 960, 960)},
          ["devices"]),
         ({"device": DEVICE_ID,
           "address": {"type": "string", "minLength": 2, "maxLength": 24, "pattern": r"^\s*([Dd][Bb][0-9]+\.[Dd][Bb][XxBbWwDd][0-9]+(\.[0-7])?|[IiEeQqAaMm][BbWwDd]?[0-9]+(\.[0-7])?|[TtCcZz][0-9]+)\s*$"},
           "type": enum(S7_TYPES), "length": integer(1, 254),
           "status": enum(["cpu_state"])},
          ["device"]))

MC_TYPES = ["BOOL", "WORD", "INT", "UINT", "DINT", "UDINT", "REAL", "LREAL", "STRING", "BCD"]
protocol("melsec", "Mitsubishi MELSEC client configuration (MC protocol 3E binary frame; batch read and CPU model read only)",
         ({"devices": {"type": "array", "minItems": 1, "maxItems": 200, "items": obj(
               {"id": DEVICE_ID, "host": P("host"), "port": {**P("port"), "default": 5007},
                "transport": enum(["tcp", "udp"], "tcp"),
                "network": integer(0, 239, 0), "station": integer(0, 255, 255),
                "module_io": integer(0, 0xFFFF, 0x03FF), "module_station": integer(0, 255, 0),
                "monitoring_timer": integer(1, 0xFFFF, 4),
                "name": {"type": "string", "maxLength": 100}}, ["id", "host"])}},
          ["devices"]),
         ({"device": DEVICE_ID,
           "address": {"type": "string", "minLength": 2, "maxLength": 16, "pattern": r"^\s*[A-Za-z]{1,2}[0-9A-Fa-f]{1,7}(\.([0-9]|1[0-5]|[A-Fa-f]))?\s*$"},
           "type": enum(MC_TYPES), "length": integer(1, 960)},
          ["device", "address"]))

FINS_TYPES = ["BOOL", "WORD", "INT", "UINT", "DINT", "UDINT", "REAL", "LREAL", "STRING", "BCD", "UDINT_BCD"]
protocol("fins", "Omron FINS client configuration (FINS/UDP or FINS/TCP; memory area read and controller data read only)",
         ({"devices": {"type": "array", "minItems": 1, "maxItems": 200, "items": obj(
               {"id": DEVICE_ID, "host": P("host"), "port": {**P("port"), "default": 9600},
                "transport": enum(["udp", "tcp"], "udp"),
                "dest_net": integer(0, 127, 0), "dest_node": integer(0, 254), "dest_unit": integer(0, 255, 0),
                "src_net": integer(0, 127, 0), "src_node": integer(1, 254),
                "name": {"type": "string", "maxLength": 100}}, ["id", "host"])}},
          ["devices"]),
         ({"device": DEVICE_ID,
           "address": {"type": "string", "minLength": 2, "maxLength": 20, "pattern": r"^\s*([Dd][Mm]?|[Cc][Ii][Oo]|[Ww][Rr]?|[Hh][Rr]?|[Aa][Rr]?|[Ee][0-9A-Fa-f]{1,2}_)[0-9]{1,5}(\.(0?[0-9]|1[0-5]))?\s*$"},
           "type": enum(FINS_TYPES), "length": integer(1, 999),
           "status": enum(["run_mode"])},
          ["device"]))

PSK_IDENTITY = {"type": "string", "minLength": 1, "maxLength": 128}
protocol("coap", "CoAP client configuration (UDP or DTLS 1.2 PSK; GET and Observe only)",
         ({"devices": {"type": "array", "minItems": 1, "maxItems": 500, "items": obj(
               {"id": DEVICE_ID, "host": P("host"), "port": P("port"),
                "security": enum(["none", "psk"], "none"), "psk_identity": PSK_IDENTITY, "psk_key_ref": SECRET,
                "name": {"type": "string", "maxLength": 100}}, ["id", "host"])}},
          ["devices"]),
         ({"device": DEVICE_ID, "path": {"type": "string", "pattern": r"^/[^?#\s]*(\?[^#\s]*)?$", "maxLength": 255},
           "accept": {"oneOf": [enum(["text", "json", "cbor", "senml+json", "senml+cbor", "octets"]), integer(0, 65535)]},
           "pointer": {"type": "string", "maxLength": 255}, "observe": {"type": "boolean", "default": False}},
          ["device", "path"]))

protocol("lwm2m", "LwM2M server configuration (devices register over CoAP / DTLS 1.2 PSK; Read, Observe and Discover only)",
         ({"bind_host": {"type": "string", "default": "0.0.0.0", "maxLength": 64},
           "port": {"oneOf": [{**P("port"), "default": 5683}, {"type": "null"}]},
           "dtls_port": {"oneOf": [{**P("port"), "default": 5684}, {"type": "null"}]},
           "accept_unknown": {"type": "boolean", "default": True},
           "devices": {"type": "array", "minItems": 1, "maxItems": 5000, "items": obj(
               {"id": DEVICE_ID, "endpoint": {"type": "string", "minLength": 1, "maxLength": 128},
                "security": enum(["psk", "none"], "psk"), "psk_identity": PSK_IDENTITY, "psk_key_ref": SECRET,
                "name": {"type": "string", "maxLength": 100}}, ["id", "endpoint"])}},
          ["devices"]),
         ({"device": DEVICE_ID, "path": {"type": "string", "pattern": r"^/?[0-9]{1,5}/[0-9]{1,5}/[0-9]{1,5}(/[0-9]{1,5})?$"},
           "observe": {"type": "boolean", "default": True}},
          ["device", "path"]))

POINTER = {"type": "string", "pattern": r"^(/[^/]*)*$"}
protocol("amqp", "AMQP consumer configuration (0-9-1: RabbitMQ; 1.0: Event Hubs, Service Bus, RabbitMQ 4, Artemis)",
         ({"version": enum(["0-9-1", "1.0"], "0-9-1"),
           "host": P("host"), "port": P("port"), "tls": TLS,
           "auth": enum(["plain", "anonymous", "external"], "plain"),
           "username": {"type": "string", "maxLength": 256}, "password_ref": SECRET,
           "vhost": {"type": "string", "maxLength": 255},
           "heartbeat_s": integer(0, 3600, 30), "prefetch": integer(1, 65535, 200),
           "client_name": {"type": "string", "maxLength": 100},
           "sources": {"type": "array", "minItems": 1, "maxItems": 64, "items": obj(
               {"exchange": {"type": "string", "maxLength": 255},
                "binding_keys": {"type": "array", "maxItems": 64, "items": {"type": "string", "maxLength": 255}},
                "headers_match": {"type": "object", "additionalProperties": {"type": ["string", "number", "boolean"]}},
                "queue": {"type": "string", "minLength": 1, "maxLength": 255},
                "address": {"type": "string", "minLength": 1, "maxLength": 1024},
                "selector": {"type": "string", "maxLength": 1024},
                "browse": {"type": "boolean", "default": False}}, [])}},
          ["host", "sources"]),
         ({"format": enum(["json", "raw"]), "source": {"type": "string", "maxLength": 1024},
           "routing_key": {"type": "string", "maxLength": 255},
           "headers": {"type": "object", "additionalProperties": {"type": ["string", "number", "boolean"]}},
           "value_pointer": POINTER, "timestamp_pointer": POINTER,
           "timestamp_format": enum(["rfc3339", "epoch_ms", "epoch_s"])},
          ["format"]),
         conn_rules=[{"if": {"properties": {"auth": {"const": "plain"}}},
                      "then": {"required": ["username", "password_ref"]}}])

OBIS = {"type": "string", "pattern": r"^\s*\d{1,3}[-.]\d{1,3}[:.]\d{1,3}\.\d{1,3}\.\d{1,3}([.*]\d{1,3})?\s*$",
        "description": "OBIS code: A.B.C.D.E.F or A-B:C.D.E*F"}
SERIAL = obj({"device": {"type": "string", "minLength": 1, "maxLength": 256}, "baud": integer(300, 115200, 9600),
              "data_bits": enum([7, 8], 8), "parity": enum(["N", "E", "O"], "N"), "stop_bits": enum([1, 2], 1)}, ["device"])
LINE_RULES = [{"if": {"properties": {"transport": {"const": "serial"}}, "required": ["transport"]}, "then": {"required": ["serial"]},
               "else": {"required": ["host"]}}]
HEX16 = {"type": "string", "pattern": r"^[0-9A-Fa-f]{16}$"}
DEVICE_ID = {"type": "string", "pattern": r"^[a-z0-9][a-z0-9-]{0,62}$"}

protocol("dlms", "DLMS/COSEM meter configuration (IEC 62056: TCP wrapper or HDLC; none, low or HLS-GMAC security)",
         ({"devices": {"type": "array", "minItems": 1, "maxItems": 256, "items": {**obj(
             {"id": DEVICE_ID, "name": {"type": "string", "maxLength": 128},
              "transport": enum(["tcp", "serial"], "tcp"), "host": P("host"), "port": {**P("port"), "default": 4059}, "serial": SERIAL,
              "framing": enum(["wrapper", "hdlc"]), "client_sap": integer(1, 127, 16), "server_logical": integer(0, 16383, 1),
              "server_physical": integer(0, 16383), "auth": enum(["none", "low", "high_gmac"], "none"), "password_ref": SECRET,
              "system_title": HEX16, "encryption_key_ref": SECRET, "authentication_key_ref": SECRET,
              "invocation_counter_obis": OBIS, "time_zone": {"type": "string", "maxLength": 64},
              "deviation_convention": enum(["blue_book", "inverted"], "blue_book"), "max_pdu": integer(64, 65535, 1024),
              "hdlc_max_info": integer(32, 2030, 128), "profile_backfill_h": integer(1, 2160, 48)}, ["id"]),
             "allOf": LINE_RULES + [
                 {"if": {"properties": {"auth": {"const": "low"}}, "required": ["auth"]}, "then": {"required": ["password_ref"]}},
                 {"if": {"properties": {"auth": {"const": "high_gmac"}}, "required": ["auth"]},
                  "then": {"required": ["system_title", "encryption_key_ref", "authentication_key_ref"]}}]}}},
          ["devices"]),
         ({"device": {"type": "string", "minLength": 1}, "obis": OBIS, "class_id": integer(1, 255, 3), "attribute": integer(1, 127, 2),
           "column": OBIS, "column_attribute": integer(1, 127), "apply_scaler": {"type": "boolean", "default": True},
           "element": {"oneOf": [integer(0, 1023), {"type": "array", "maxItems": 8, "items": integer(0, 1023)}]}},
          ["device", "obis"]))

protocol("iec62056", "IEC 62056-21 (IEC 61107) readout configuration (modes A and C; optical probe, serial line or TCP gateway)",
         ({"devices": {"type": "array", "minItems": 1, "maxItems": 256, "items": {**obj(
             {"id": DEVICE_ID, "name": {"type": "string", "maxLength": 128}, "transport": enum(["tcp", "serial"], "tcp"),
              "host": P("host"), "port": P("port"), "serial": SERIAL, "address": {"type": "string", "pattern": r"^[0-9A-Za-z ]{0,32}$"},
              "mode": enum(["C", "A"], "C"), "max_baud": enum([300, 600, 1200, 2400, 4800, 9600, 19200], 19200),
              "switch_baud": {"type": "boolean"}, "readout_timeout_s": integer(5, 900, 120)}, ["id"]),
             "allOf": LINE_RULES + [{"if": {"properties": {"transport": {"const": "tcp"}}}, "then": {"required": ["port"]}}]}}},
          ["devices"]),
         ({"device": {"type": "string", "minLength": 1}, "code": {"type": "string", "pattern": r"^[0-9A-Za-z.:*&\-]{1,32}$"},
           "value_index": integer(0, 15, 0)},
          ["device", "code"]),
         acq_extra={"default_scan_ms": integer(1000, 86400000, 300000)})

MBUS_QUANTITY = {"type": "string", "pattern": r"^[a-z][a-z0-9_]{1,40}$"}
MBUS_ADDRESS = ({"device": {"type": "string", "minLength": 1}, "record": integer(0, 255), "quantity": MBUS_QUANTITY,
                 "storage": integer(0, 1023, 0), "tariff": integer(0, 63, 0), "subunit": integer(0, 15, 0),
                 "function": enum(["instantaneous", "maximum", "minimum", "error"], "instantaneous")}, ["device"])
protocol("mbus", "Wired M-Bus configuration (EN 13757-2/-3: level converter on a serial port or TCP gateway)",
         ({"transport": enum(["tcp", "serial"], "tcp"), "host": P("host"), "port": P("port"), "serial": SERIAL,
           "answer_timeout_ms": integer(100, 10000, 1000), "retries": integer(0, 5, 2),
           "devices": {"type": "array", "minItems": 1, "maxItems": 250, "items": obj(
               {"id": DEVICE_ID, "name": {"type": "string", "maxLength": 128}, "primary_address": integer(0, 250),
                "secondary_address": {"type": "string", "pattern": r"^[0-9]{8}$"},
                "manufacturer": {"type": "string", "pattern": r"^[A-Z]{3}$"}, "max_telegrams": integer(1, 32, 8)}, ["id"])}},
          ["devices"]),
         MBUS_ADDRESS, conn_rules=LINE_RULES)
protocol("wmbus", "Wireless M-Bus configuration (EN 13757-4, OMS: iM871A, Amber or raw receivers; AES modes 5 and 7)",
         ({"receiver": enum(["imst", "amber", "raw"], "imst"), "transport": enum(["tcp", "serial"], "tcp"), "host": P("host"),
           "port": P("port"), "serial": SERIAL, "link_mode": enum(["T1", "C1", "C1+T1", "S1"], "T1"),
           "configure_receiver": {"type": "boolean", "default": True},
           "devices": {"type": "array", "minItems": 1, "maxItems": 2000, "items": obj(
               {"id": DEVICE_ID, "name": {"type": "string", "maxLength": 128}, "meter_id": {"type": "string", "pattern": r"^[0-9]{8}$"},
                "key_ref": SECRET, "silence_s": integer(30, 604800, 900)}, ["id", "meter_id"])}},
          ["devices"]),
         MBUS_ADDRESS, conn_rules=LINE_RULES)

HART_UNIQUE = {"type": "string", "pattern": r"^[0-9A-Fa-f]{10}$"}
protocol("hart", "HART configuration (HART-IP over UDP or TCP, sub-devices behind gateways and multiplexers, FSK modem on a serial line)",
         ({"devices": {"type": "array", "minItems": 1, "maxItems": 512, "items": {**obj(
             {"id": DEVICE_ID, "name": {"type": "string", "maxLength": 128}, "transport": enum(["hartip", "serial"], "hartip"),
              "host": P("host"), "port": {**P("port"), "default": 5094}, "protocol": enum(["udp", "tcp"], "udp"),
              "inactivity_ms": integer(5000, 3600000, 60000), "serial": SERIAL, "preambles": integer(2, 20, 5),
              "rts_control": {"type": "boolean"}, "polling_address": integer(0, 63, 0), "unique_id": HART_UNIQUE,
              "via": DEVICE_ID, "card": integer(0, 255), "channel": integer(0, 255)}, ["id"]),
             "allOf": [{"if": {"required": ["via"]}, "then": {"required": ["unique_id"]},
                        "else": {"if": {"properties": {"transport": {"const": "serial"}}, "required": ["transport"]},
                                 "then": {"required": ["serial"]}, "else": {"required": ["host"]}}}]}}},
          ["devices"]),
         ({"device": {"type": "string", "minLength": 1},
           "variable": enum(["pv", "sv", "tv", "qv", "loop_current", "percent_range", "device_variable", "device_status"], "pv"),
           "code": integer(0, 255)},
          ["device"], ),
         acq_extra={"default_scan_ms": integer(500, 86400000, 5000)})

protocol("wits0", "WITS level 0 configuration (rig EDR / mud-logging feed: serial line, TCP client or TCP listener)",
         ({"mode": enum(["client", "listen", "serial"], "client"), "host": P("host"), "port": P("port"),
           "bind_address": {"type": "string", "maxLength": 64}, "bind_port": integer(1, 65535),
           "allowed_senders": {"type": "array", "maxItems": 16, "items": {"type": "string", "minLength": 2, "maxLength": 64}}, "serial": SERIAL,
           "heartbeat_s": integer(0, 3600, 0), "silence_s": integer(5, 86400, 60), "use_block_time": {"type": "boolean"},
           "time_zone": {"type": "string", "maxLength": 64}}, []),
         ({"item": {"type": "string", "pattern": r"^[0-9]{4}$"}}, ["item"]),
         conn_rules=[{"if": {"properties": {"mode": {"const": "serial"}}, "required": ["mode"]}, "then": {"required": ["serial"]}},
                     {"if": {"properties": {"mode": {"const": "listen"}}, "required": ["mode"]}, "then": {"required": ["bind_port", "allowed_senders"]},
                      "else": {"if": {"properties": {"mode": {"const": "serial"}}, "required": ["mode"]}, "then": {},
                               "else": {"required": ["host", "port"]}}}])
protocol("witsml", "WITSML 1.4.1.1 / 1.3.1.1 store configuration (SOAP Store API, logs read incrementally with back-fill)",
         ({"url": {"type": "string", "pattern": r"^https?://", "maxLength": 512}, "version": enum(["1.4.1.1", "1.3.1.1"], "1.4.1.1"),
           "username": {"type": "string", "maxLength": 128}, "password_ref": {"type": "string", "minLength": 1, "maxLength": 128},
           "verify_tls": {"type": "boolean", "default": True}, "ca_ref": {"type": "string", "maxLength": 128},
           "max_rows": integer(10, 100000, 10000), "max_requests": integer(1, 200, 20),
           "devices": {"type": "array", "minItems": 1, "maxItems": 256, "items": obj(
               {"id": DEVICE_ID, "name": {"type": "string", "maxLength": 128}, "uid_well": {"type": "string", "minLength": 1, "maxLength": 64},
                "uid_wellbore": {"type": "string", "minLength": 1, "maxLength": 64}, "uid_log": {"type": "string", "minLength": 1, "maxLength": 64},
                "backfill_h": {"type": "number", "minimum": 0, "maximum": 720, "default": 24}}, ["id", "uid_well", "uid_wellbore", "uid_log"])}},
          ["url", "devices"]),
         ({"device": {"type": "string", "minLength": 1}, "mnemonic": {"type": "string", "minLength": 1, "maxLength": 64}},
          ["device", "mnemonic"]),
         acq_extra={"default_scan_ms": integer(1000, 86400000, 10000)})

protocol("etp", "ETP 1.2 configuration (Energistics Transfer Protocol over WebSocket: channel streaming with back-fill)",
         ({"url": {"type": "string", "pattern": r"^wss?://", "maxLength": 512}, "auth": enum(["basic", "bearer", "none"], "basic"),
           "username": {"type": "string", "maxLength": 128}, "password_ref": {"type": "string", "minLength": 1, "maxLength": 128},
           "token_ref": {"type": "string", "minLength": 1, "maxLength": 128}, "verify_tls": {"type": "boolean", "default": True},
           "ca_ref": {"type": "string", "maxLength": 128}, "dataspace_uri": {"type": "string", "pattern": r"^eml:///", "maxLength": 512},
           "devices": {"type": "array", "minItems": 1, "maxItems": 256, "items": obj(
               {"id": DEVICE_ID, "name": {"type": "string", "maxLength": 128},
                "uri": {"type": "string", "pattern": r"^eml:///", "maxLength": 512}, "backfill_h": {"type": "number", "minimum": 0, "maximum": 720, "default": 24}}, ["id", "uri"])}},
          ["url", "devices"]),
         ({"device": {"type": "string", "minLength": 1}, "mnemonic": {"type": "string", "minLength": 1, "maxLength": 128}},
          ["device", "mnemonic"]),
         conn_rules=[{"if": {"properties": {"auth": {"const": "bearer"}}, "required": ["auth"]}, "then": {"required": ["token_ref"]},
                      "else": {"if": {"properties": {"auth": {"const": "none"}}, "required": ["auth"]}, "then": {},
                               "else": {"required": ["username", "password_ref"]}}}])

PROGID = {"type": "string", "pattern": r"^[A-Za-z][A-Za-z0-9_.\-]{0,127}$"}
CLSID = {"type": "string", "pattern": r"^\{?[0-9A-Fa-f]{8}-[0-9A-Fa-f]{4}-[0-9A-Fa-f]{4}-[0-9A-Fa-f]{4}-[0-9A-Fa-f]{12}\}?$"}
protocol("opcda", "OPC Classic configuration (OPC DA 2.05a / 3.0 and OPC HDA 1.20 over COM/DCOM, through the Windows bridge)",
         ({"server_progid": PROGID, "server_clsid": CLSID, "host": {"type": "string", "maxLength": 255},
           "hda_progid": PROGID, "hda_clsid": CLSID, "read_source": enum(["cache", "device"], "cache"),
           "update_rate_ms": integer(50, 3600000), "locale_id": integer(0, 65535, 1033), "hda_scan_ms": integer(1000, 86400000, 60000),
           "hda_backfill_h": {"type": "number", "minimum": 0, "maximum": 720, "default": 24}, "hda_max_values": integer(10, 100000, 10000),
           "hda_max_requests": integer(1, 200, 20)}, []),
         ({"item_id": {"type": "string", "minLength": 1, "maxLength": 512}, "access_path": {"type": "string", "maxLength": 256},
           "source": enum(["da", "hda"], "da")}, ["item_id"]),
         conn_rules=[{"anyOf": [{"required": ["server_progid"]}, {"required": ["server_clsid"]}]}],
         acq_extra={"default_scan_ms": integer(100, 86400000, 1000)})

CAN_ADAPTER = {"adapter": enum(["socketcan", "slcan", "canet", "ydraw"], "socketcan"), "interface": {"type": "string", "pattern": r"^[A-Za-z0-9_.:-]{1,15}$"},
               "transport": enum(["tcp", "udp", "serial"], "tcp"), "host": P("host"), "port": P("port"), "local_port": integer(1024, 65535),
               "serial": SERIAL, "bitrate": enum([10000, 20000, 50000, 100000, 125000, 250000, 500000, 800000, 1000000], 250000)}
CAN_ADAPTER_RULES = [{"if": {"properties": {"adapter": {"const": "socketcan"}}}, "then": {"required": ["interface"]},
                      "else": {"if": {"properties": {"transport": {"const": "serial"}}, "required": ["transport"]}, "then": {"required": ["serial"]},
                               "else": {"required": ["host", "port"]}}}]
protocol("can", "CAN bus configuration (SAE J1939, DBC signals, CANopen; SocketCAN, SLCAN, CAN-to-Ethernet gateways)",
         ({**CAN_ADAPTER, "listen_only": {"type": "boolean"}, "own_address": integer(0, 253, 249), "stale_s": integer(1, 3600, 10),
           "sdo_timeout_ms": integer(100, 10000, 1000), "test_listen_s": integer(1, 30, 3),
           "request_pgns": {"type": "array", "maxItems": 32, "items": obj({"pgn": integer(0, 262143), "device": DEVICE_ID,
                                                                           "interval_s": integer(1, 86400, 60)}, ["pgn"])},
           "devices": {"type": "array", "minItems": 1, "maxItems": 128, "items": obj(
               {"id": DEVICE_ID, "name": {"type": "string", "maxLength": 128}, "kind": enum(["j1939", "canopen", "frames"], "j1939"),
                "source_address": integer(0, 253), "node_id": integer(1, 127), "silence_s": integer(1, 86400, 10)}, ["id"])}},
          ["devices"]),
         ({"device": {"type": "string", "minLength": 1}, "spn": integer(0, 524287), "pgn": integer(0, 262143), "dm1": enum(
             ["active_count", "dtcs", "lamp_mil", "lamp_red", "lamp_amber", "lamp_protect"]),
           "can_id": integer(0, 536870911), "extended": {"type": "boolean", "default": False}, "start_bit": integer(0, 14279), "length": integer(1, 64),
           "byte_order": enum(["little_endian", "big_endian"], "little_endian"), "signed": {"type": "boolean", "default": False},
           "float": {"type": "boolean"}, "factor": {"type": "number", "default": 1}, "offset": {"type": "number", "default": 0},
           "mux_start_bit": integer(0, 63), "mux_length": integer(1, 32), "mux_byte_order": enum(["little_endian", "big_endian"]), "mux_value": integer(0, 4294967295),
           "pdo": integer(1, 4), "index": integer(0, 65535), "subindex": integer(0, 255),
           "data_kind": enum(["u8", "i8", "u16", "i16", "u32", "i32", "u64", "i64", "f32", "f64", "string", "bytes"]), "field": enum(["state"])},
          ["device"]),
         conn_rules=CAN_ADAPTER_RULES,
         addr_rules=[{"anyOf": [{"required": ["spn"]}, {"required": ["pgn", "start_bit", "length"]}, {"required": ["dm1"]},
                                {"required": ["can_id", "start_bit", "length"]}, {"required": ["pdo", "start_bit", "length"]},
                                {"required": ["index"]}, {"required": ["field"]}]}],
         acq_extra={"default_scan_ms": integer(100, 86400000, 1000)})

protocol("nmea2000", "NMEA 2000 network configuration (through a YDWG / YDEN, Actisense, CAN-to-Ethernet or SLCAN gateway, or SocketCAN)",
         ({**CAN_ADAPTER, "adapter": enum(["ydraw", "actisense", "socketcan", "canet", "slcan"], "ydraw"), "configure_gateway": {"type": "boolean", "default": True},
           "allow_requests": {"type": "boolean", "default": False}, "own_address": integer(0, 252, 252), "silence_s": integer(2, 3600, 10),
           "stale_s": integer(1, 3600, 10), "test_listen_s": integer(1, 30, 4)}, []),
         ({"pgn": integer(0, 262143), "field": {"type": "string", "pattern": r"^[a-z0-9_]{1,40}$"}, "instance": integer(0, 255),
           "source": integer(0, 253), "match": {"type": "object", "maxProperties": 4, "additionalProperties": {"type": ["string", "number"]}},
           "start_bit": integer(0, 1784), "length": integer(1, 64), "signed": {"type": "boolean"}, "factor": {"type": "number"}, "offset": {"type": "number"}},
          ["pgn"]),
         conn_rules=[{"if": {"properties": {"adapter": {"const": "socketcan"}}, "required": ["adapter"]}, "then": {"required": ["interface"]},
                      "else": {"if": {"properties": {"transport": {"const": "serial"}}, "required": ["transport"]}, "then": {"required": ["serial"]},
                               "else": {"if": {"properties": {"adapter": {"const": "actisense"}}, "required": ["adapter"]}, "then": {},
                                        "else": {"required": ["host", "port"]}}}}],
         addr_rules=[{"anyOf": [{"required": ["field"]}, {"required": ["start_bit", "length"]}]}],
         acq_extra={"default_scan_ms": integer(100, 86400000, 1000)})

AIS_FIELDS = ["latitude", "longitude", "sog", "cog", "heading", "rot", "nav_status", "name", "callsign", "imo", "ship_type", "destination", "eta",
              "draught", "length", "beam", "class", "aid_type", "off_position", "utc", "vessels", "messages_per_min", "bad_sentences"]
protocol("ais", "AIS receiver configuration (!AIVDM / !AIVDO over TCP, UDP or a serial line)",
         ({"mode": enum(["client", "udp", "serial"], "client"), "host": P("host"), "port": P("port"), "bind_address": {"type": "string", "maxLength": 64},
           "bind_port": integer(1, 65535), "allowed_senders": {"type": "array", "maxItems": 16, "items": {"type": "string", "minLength": 2, "maxLength": 64}},
           "serial": SERIAL, "test_listen_s": integer(1, 60, 10),
           "devices": {"type": "array", "minItems": 1, "maxItems": 500, "items": obj(
               {"id": DEVICE_ID, "name": {"type": "string", "maxLength": 128}, "kind": enum(["vessel", "receiver"], "vessel"),
                "mmsi": integer(1, 999999999), "silence_s": integer(5, 604800, 600)}, ["id"])}},
          ["devices"]),
         ({"device": {"type": "string", "minLength": 1}, "field": enum(AIS_FIELDS)}, ["device", "field"]),
         conn_rules=[{"if": {"properties": {"mode": {"const": "udp"}}, "required": ["mode"]}, "then": {"required": ["bind_port", "allowed_senders"]},
                      "else": {"if": {"properties": {"mode": {"const": "serial"}}, "required": ["mode"]}, "then": {"required": ["serial"]},
                               "else": {"required": ["host", "port"]}}}])

protocol("teltonika", "Teltonika tracker configuration (AVL Codec 8 / 8E over TCP; trackers connect to the edge node)",
         ({"bind_address": {"type": "string", "maxLength": 64}, "bind_port": integer(1024, 65535, 5027),
           "allowed_networks": {"type": "array", "maxItems": 32, "items": {"type": "string", "minLength": 2, "maxLength": 64}},
           "session_timeout_s": integer(30, 86400, 600), "test_listen_s": integer(1, 600, 20),
           "devices": {"type": "array", "minItems": 1, "maxItems": 2000, "items": obj(
               {"id": DEVICE_ID, "name": {"type": "string", "maxLength": 128}, "imei": {"type": "string", "pattern": r"^[0-9]{15}$"},
                "silence_s": integer(2, 604800, 900)}, ["id", "imei"])}},
          ["devices"]),
         ({"device": {"type": "string", "minLength": 1}, "field": enum(["latitude", "longitude", "altitude", "angle", "satellites", "speed", "priority"]),
           "io": integer(0, 65535), "factor": {"type": "number"}, "offset": {"type": "number"}, "signed": {"type": "boolean"}},
          ["device"]),
         addr_rules=[{"oneOf": [{"required": ["field"]}, {"required": ["io"]}]}])

OCPP_MEASURANDS = ["Energy.Active.Import.Register", "Energy.Active.Export.Register", "Energy.Reactive.Import.Register", "Energy.Reactive.Export.Register",
                   "Energy.Active.Import.Interval", "Energy.Active.Export.Interval", "Energy.Reactive.Import.Interval", "Energy.Reactive.Export.Interval",
                   "Energy.Active.Net", "Energy.Reactive.Net", "Energy.Apparent.Net", "Energy.Apparent.Import", "Energy.Apparent.Export",
                   "Power.Active.Import", "Power.Active.Export", "Power.Reactive.Import", "Power.Reactive.Export", "Power.Offered", "Power.Factor",
                   "Current.Import", "Current.Export", "Current.Offered", "Voltage", "Frequency", "SoC", "Temperature", "RPM",
                   "Display.PresentSOC", "Display.MinimumSOC", "Display.TargetSOC", "Display.MaximumSOC", "Display.RemainingTimeMin",
                   "Display.RemainingTimeBulk", "Display.RemainingTimeFull"]
protocol("ocpp", "OCPP 1.6J / 2.0.1 read-only proxy configuration (chargers connect to the edge node, which forwards to the central system)",
         ({"bind_address": {"type": "string", "maxLength": 64}, "bind_port": integer(1024, 65535, 9000),
           "path_prefix": {"type": "string", "pattern": r"^(/[A-Za-z0-9._~-]{1,64}){0,4}/?$", "default": ""},
           "server_tls": obj({"cert_ref": SECRET, "key_ref": SECRET}, ["cert_ref", "key_ref"]),
           "upstream": obj({"url": {"type": "string", "pattern": r"^wss?://[^\s/?#]+(/[^\s?#]*)?$", "maxLength": 512},
                            "tls": TLS, "forward_authorization": {"type": "boolean", "default": True},
                            "connect_timeout_ms": integer(500, 60000, 10000)}, ["url"]),
           "unknown_chargers": enum(["forward", "refuse"], "forward"),
           "allowed_networks": {"type": "array", "maxItems": 32, "items": {"type": "string", "minLength": 2, "maxLength": 64}},
           "test_listen_s": integer(1, 600, 30),
           "devices": {"type": "array", "minItems": 1, "maxItems": 5000, "items": obj(
               {"id": DEVICE_ID, "name": {"type": "string", "maxLength": 128},
                "charge_point_id": {"type": "string", "minLength": 1, "maxLength": 64, "pattern": r"^[^/\s]([^/]*[^/\s])?$"},
                "silence_s": integer(2, 604800, 900)}, ["id", "charge_point_id"])}},
          ["upstream", "devices"]),
         ({"device": {"type": "string", "minLength": 1}, "connector": integer(0, 64),
           "field": enum(["status", "error_code", "charging", "transaction_id", "session_energy", "session_duration", "online",
                          "vendor", "model", "serial", "firmware", "boot_reason"]),
           "measurand": enum(OCPP_MEASURANDS),
           "phase": enum(["L1", "L2", "L3", "N", "L1-N", "L2-N", "L3-N", "L1-L2", "L2-L3", "L3-L1"]),
           "location": enum(["Outlet", "Inlet", "Body", "Cable", "EV", "Upstream"]),
           "factor": {"type": "number"}, "offset": {"type": "number"}},
          ["device"]),
         addr_rules=[{"oneOf": [{"required": ["field"]}, {"required": ["measurand"]}]},
                     {"if": {"required": ["field"]}, "then": {"not": {"anyOf": [{"required": ["phase"]}, {"required": ["location"]}]}}}])

protocol("sunspec", "SunSpec Modbus configuration (solar inverters, batteries, meters and other DER; models discovered on the device)",
         ({"transport": enum(["tcp", "rtu"], "tcp"), "host": P("host"), "port": {**P("port"), "default": 502},
           "serial": obj({"device": {"type": "string"}, "baud": integer(300, 921600, 9600),
                          "parity": enum(["N", "E", "O"], "N"), "data_bits": enum([7, 8], 8),
                          "stop_bits": enum([1, 2], 1)}, ["device"]),
           "devices": {"type": "array", "minItems": 1, "maxItems": 247, "items": obj(
               {"id": DEVICE_ID, "unit_id": integer(0, 247), "name": {"type": "string", "maxLength": 128},
                "base_address": {"enum": [0, 40000, 50000]}}, ["id", "unit_id"])},
           "max_registers_per_read": integer(1, 125, 125), "inter_request_delay_ms": integer(0, 10000)},
          ["devices"]),
         ({"device": {"type": "string", "minLength": 1}, "model": integer(1, 65534), "instance": integer(1, 32, 1),
           "point": {"type": "string", "pattern": r"^([A-Za-z0-9_]{1,40}(\[[0-9]{1,4}\])?\.){0,4}[A-Za-z0-9_]{1,40}$"}},
          ["device", "model", "point"]),
         conn_rules=[
             {"if": {"not": {"properties": {"transport": {"const": "rtu"}}, "required": ["transport"]}}, "then": {"required": ["host"]}},
             {"if": {"properties": {"transport": {"const": "rtu"}}, "required": ["transport"]}, "then": {"required": ["serial"]}}])

FLOW_FILTER = obj({"protocol": {"anyOf": [{"type": "string", "pattern": r"^[a-z0-9-]{1,16}$"}, integer(0, 255)]},
                   "src": {"type": "string", "maxLength": 64}, "dst": {"type": "string", "maxLength": 64}, "host": {"type": "string", "maxLength": 64},
                   "port": integer(0, 65535), "src_port": integer(0, 65535), "dst_port": integer(0, 65535),
                   "in_interface": integer(0, 4294967295), "out_interface": integer(0, 4294967295), "interface": integer(0, 4294967295)})
protocol("flow", "Flow collector configuration (NetFlow v5 / v9, IPFIX, sFlow v5 exported to the edge node)",
         ({"bind_address": {"type": "string", "maxLength": 64}, "bind_port": integer(1024, 65535, 2055), "sflow_port": integer(1024, 65535),
           "window_s": integer(10, 3600, 60), "top_n": integer(1, 50, 5), "test_listen_s": integer(1, 300, 10),
           "devices": {"type": "array", "minItems": 1, "maxItems": 500, "items": obj(
               {"id": DEVICE_ID, "name": {"type": "string", "maxLength": 128}, "host": {"type": "string", "minLength": 2, "maxLength": 64},
                "source_id": {"anyOf": [integer(0, 4294967295), {"type": "string", "maxLength": 64}]},
                "sampling_rate": integer(1, 1000000), "silence_s": integer(5, 86400, 120)}, ["id", "host"])}},
          ["devices"]),
         ({"device": {"type": "string", "minLength": 1},
           "metric": enum(["bytes_per_s", "bits_per_s", "packets_per_s", "flows_per_s", "conversations", "top_sources", "top_destinations",
                           "top_conversations", "top_ports"]),
           "filter": FLOW_FILTER, "top_n": integer(1, 50),
           "interface": integer(0, 4294967295),
           "counter": enum(["in_bps", "out_bps", "in_pps", "out_pps", "in_utilization", "out_utilization", "in_errors", "out_errors",
                            "in_discards", "out_discards", "status", "speed"])},
          ["device"]),
         addr_rules=[{"oneOf": [{"required": ["metric"]}, {"required": ["interface", "counter"]}]}])

JSON_POINTER = {"type": "string", "pattern": r"^(/[^/]*)*$", "maxLength": 512}
protocol("websocket", "WebSocket API configuration (JSON messages pushed over ws:// or wss://; fixed subscribe messages)",
         ({"url": {"type": "string", "pattern": r"^wss?://[^\s/?#]+(/[^\s]*)?$", "maxLength": 1024},
           "headers": {"type": "object", "maxProperties": 20, "additionalProperties": {"type": "string", "maxLength": 1024},
                       "propertyNames": {"pattern": r"^[A-Za-z0-9-]{1,64}$", "not": {"enum": ["Authorization", "authorization"]}}},
           "subprotocol": {"type": "string", "maxLength": 128},
           "auth": enum(["none", "basic", "bearer", "api_key"], "none"), "username": {"type": "string", "maxLength": 256},
           "password_ref": SECRET, "token_ref": SECRET, "api_key_name": {"type": "string", "pattern": r"^[A-Za-z0-9_-]{1,64}$"},
           "api_key_ref": SECRET, "api_key_in": enum(["header", "query"], "header"), "tls": TLS,
           "subscribe": {"type": "array", "maxItems": 10, "items": {"type": "string", "minLength": 1, "maxLength": 65536}},
           "split_arrays": {"type": "boolean", "default": True}, "ping_s": integer(0, 3600, 30), "silence_s": integer(5, 86400, 60),
           "connect_timeout_ms": integer(500, 60000, 10000), "test_listen_s": integer(1, 120, 10), "time_zone": {"type": "string", "default": "UTC", "maxLength": 64}},
          ["url"]),
         ({"pointer": JSON_POINTER, "time_pointer": JSON_POINTER,
           "match": {"type": "array", "maxItems": 5, "items": obj({"pointer": JSON_POINTER, "equals": {"type": ["string", "number", "boolean"]}}, ["pointer"])}},
          ["pointer"]),
         conn_rules=[{"if": {"properties": {"auth": {"const": "basic"}}, "required": ["auth"]}, "then": {"required": ["username", "password_ref"]}},
                     {"if": {"properties": {"auth": {"const": "bearer"}}, "required": ["auth"]}, "then": {"required": ["token_ref"]}},
                     {"if": {"properties": {"auth": {"const": "api_key"}}, "required": ["auth"]}, "then": {"required": ["api_key_name", "api_key_ref"]}}])

GNMI_PATH = {"type": "string", "minLength": 2, "maxLength": 1024, "pattern": r"^([A-Za-z][A-Za-z0-9_-]*:)?/"}
GRPC_READ_VERBS = "Get|List|Read|Query|Search|Watch|Subscribe|Stream|Fetch|Describe|Lookup|Find|Count|Check|Monitor"   # spec 12 rule 10
GRPC_METHOD = {"type": "string", "maxLength": 256,
               "pattern": r"^/?[A-Za-z_][A-Za-z0-9_]*(\.[A-Za-z_][A-Za-z0-9_]*)*/(" + GRPC_READ_VERBS + r")([A-Z0-9_][A-Za-z0-9_]*)?$"}
protocol("grpc", "gRPC configuration (gNMI streaming telemetry, or generic gRPC services read through server reflection)",
         ({"mode": enum(["gnmi", "generic"], "gnmi"), "host": P("host"), "port": P("port"),
           "tls": TLS, "authority": {"type": "string", "maxLength": 260},
           "auth": enum(["none", "password", "bearer"], "none"), "username": {"type": "string", "maxLength": 256},
           "password_ref": SECRET, "token_ref": SECRET,
           "metadata": {"type": "object", "maxProperties": 20, "additionalProperties": {"type": "string", "maxLength": 1024},
                        "propertyNames": {"pattern": r"^[a-z0-9][a-z0-9_.-]{0,63}$",
                                          "not": {"enum": ["authorization", "username", "password", "te", "content-type"]}}},
           "encoding": enum(["JSON_IETF", "JSON", "PROTO", "ASCII"], "JSON_IETF"),
           "gnmi_method": enum(["subscribe", "get"], "subscribe"), "data_type": enum(["ALL", "CONFIG", "STATE", "OPERATIONAL"], "ALL"),
           "target": {"type": "string", "maxLength": 256}, "updates_only": {"type": "boolean", "default": False},
           "silence_s": integer(0, 86400, 0), "call_timeout_ms": integer(500, 120000, 10000)},
          ["host", "port"]),
         ({"path": GNMI_PATH, "mode": enum(["sample", "on_change", "target_defined"], "sample"), "sample_interval_ms": integer(100, 86400000),
           "rate": {"type": "boolean", "default": False}, "rate_factor": {"type": "number", "exclusiveMinimum": 0, "default": 1},
           "method": GRPC_METHOD, "request": {"type": "object", "maxProperties": 50}, "pointer": JSON_POINTER},
          []),
         conn_rules=[{"if": {"properties": {"auth": {"const": "password"}}, "required": ["auth"]}, "then": {"required": ["username", "password_ref"]}},
                     {"if": {"properties": {"auth": {"const": "bearer"}}, "required": ["auth"]}, "then": {"required": ["token_ref"]}}],
         addr_rules=[{"oneOf": [{"required": ["path"], "not": {"anyOf": [{"required": ["method"]}, {"required": ["pointer"]}]}},
                                {"required": ["method", "pointer"], "not": {"anyOf": [{"required": ["path"]}, {"required": ["mode"]}, {"required": ["rate"]}]}}]}])

MTC_REF = {"type": "string", "minLength": 1, "maxLength": 128}
protocol("mtconnect", "MTConnect configuration (an agent's REST interface, or an SHDR adapter)",
         ({"mode": enum(["agent", "adapter"], "agent"),
           "url": {"type": "string", "pattern": r"^https?://[^\s/?#]+(/[^\s?#]*)?$", "maxLength": 512}, "device": MTC_REF,
           "streaming": {"type": "boolean", "default": True}, "interval_ms": integer(0, 600000, 1000), "heartbeat_ms": integer(100, 600000, 10000),
           "count": integer(1, 100000, 1000), "auth": enum(["none", "basic", "bearer"], "none"), "username": {"type": "string", "maxLength": 256},
           "password_ref": SECRET, "token_ref": SECRET, "tls": obj({"ca_cert_ref": SECRET, "insecure_skip_verify": {"type": "boolean", "default": False}}),
           "host": P("host"), "port": P("port"), "timeout_ms": integer(500, 120000, 10000), "test_listen_s": integer(1, 60, 3)},
          []),
         ({"device": MTC_REF, "data_item": MTC_REF, "key": MTC_REF, "kind": enum(["value", "condition", "message", "time_series", "data_set", "table"], "value"),
           "field": enum(["value", "level", "message", "native_code", "active"]), "entry": {"type": "string", "maxLength": 128},
           "cell": {"type": "string", "maxLength": 128}, "series": enum(["last", "mean", "min", "max"], "last")},
          []),
         conn_rules=[{"if": {"properties": {"mode": {"const": "adapter"}}, "required": ["mode"]}, "then": {"required": ["host"]}, "else": {"required": ["url"]}},
                     {"if": {"properties": {"auth": {"const": "basic"}}, "required": ["auth"]}, "then": {"required": ["username", "password_ref"]}},
                     {"if": {"properties": {"auth": {"const": "bearer"}}, "required": ["auth"]}, "then": {"required": ["token_ref"]}}],
         addr_rules=[{"oneOf": [{"required": ["device", "data_item"], "not": {"anyOf": [{"required": ["key"]}, {"required": ["kind"]}]}},
                                {"required": ["key"], "not": {"anyOf": [{"required": ["device"]}, {"required": ["data_item"]}]}}]},
                     {"if": {"required": ["cell"]}, "then": {"required": ["entry"]}}])

protocol("iolink", "IO-Link configuration (an IO-Link master's JSON REST API or ifm IoT Core)",
         ({"api": enum(["json", "iotcore"], "json"), "url": {"type": "string", "pattern": r"^https?://[^\s/?#]+(/[^\s?#]*)?$", "maxLength": 512},
           "auth": enum(["none", "basic"], "none"), "username": {"type": "string", "maxLength": 256}, "password_ref": SECRET,
           "tls": obj({"ca_cert_ref": SECRET, "insecure_skip_verify": {"type": "boolean", "default": False}}), "timeout_ms": integer(200, 60000, 5000),
           "devices": {"type": "array", "minItems": 1, "maxItems": 64, "items": obj({
               "id": DEVICE_ID, "name": {"type": "string", "maxLength": 128}, "master": integer(1, 255, 1), "port": integer(1, 64),
               "iodd_ref": SECRET}, ["id", "port"])}},
          ["url", "devices"]),
         ({"device": DEVICE_ID, "item": {"type": "string", "minLength": 1, "maxLength": 128},
           "bit_offset": integer(0, 2047), "bit_length": integer(1, 2048), "type": enum(["uint", "int", "float32", "bool", "string", "octets"]),
           "gradient": {"type": "number"}, "offset": {"type": "number"},
           "index": integer(0, 65535), "subindex": integer(0, 255), "status": {"const": True}},
          ["device"]),
         conn_rules=[{"if": {"properties": {"auth": {"const": "basic"}}, "required": ["auth"]}, "then": {"required": ["username", "password_ref"]}}],
         addr_rules=[{"oneOf": [{"required": ["status"], "not": {"anyOf": [{"required": ["item"]}, {"required": ["bit_offset"]}, {"required": ["index"]}]}},
                                {"required": ["index"], "not": {"anyOf": [{"required": ["status"]}, {"required": ["item"]}, {"required": ["bit_offset"]}]}},
                                {"required": ["item"], "not": {"anyOf": [{"required": ["index"]}, {"required": ["status"]}, {"required": ["bit_offset"]}]}},
                                {"required": ["bit_offset", "type"], "not": {"anyOf": [{"required": ["index"]}, {"required": ["status"]}, {"required": ["item"]}]}}]}])

HTTP_URL = {"type": "string", "pattern": r"^https?://[^\s/?#]+(/[^\s]*)?$", "maxLength": 1024}
HTTP_AUTH = {"auth": enum(["none", "basic", "bearer", "header"], "none"), "username": {"type": "string", "maxLength": 256},
             "password_ref": SECRET, "token_ref": SECRET, "header_name": {"type": "string", "pattern": r"^[A-Za-z0-9-]{1,64}$"},
             "header_value_ref": SECRET,
             "tls": obj({"ca_cert_ref": SECRET, "client_cert_ref": SECRET, "client_key_ref": SECRET,
                         "insecure_skip_verify": {"type": "boolean", "default": False}})}
HTTP_AUTH_RULES = [{"if": {"properties": {"auth": {"const": "basic"}}, "required": ["auth"]}, "then": {"required": ["username", "password_ref"]}},
                   {"if": {"properties": {"auth": {"const": "bearer"}}, "required": ["auth"]}, "then": {"required": ["token_ref"]}},
                   {"if": {"properties": {"auth": {"const": "header"}}, "required": ["auth"]}, "then": {"required": ["header_name", "header_value_ref"]}}]
FEED_ID = {"type": "string", "pattern": r"^[a-z0-9][a-z0-9_-]{0,62}$"}
protocol("datex2", "DATEX II configuration (road traffic and travel information feeds, v2 and v3, read by HTTP GET)",
         ({"feeds": {"type": "array", "minItems": 1, "maxItems": 20, "items": obj({"id": FEED_ID, "url": HTTP_URL,
                                                                                   "name": {"type": "string", "maxLength": 128}}, ["id", "url"])},
           **HTTP_AUTH, "lang": {"type": "string", "pattern": r"^[a-z]{2}$"}, "timeout_ms": integer(1000, 300000, 30000),
           "max_bytes": integer(1024, 268435456, 67108864), "situation_events": {"type": "boolean", "default": True},
           "max_events_per_poll": integer(0, 10000, 200)},
          ["feeds"]),
         ({"feed": FEED_ID, "site": {"type": "string", "minLength": 1, "maxLength": 256},
           "index": {"anyOf": [integer(0, 100000), {"type": "string", "minLength": 1, "maxLength": 32}]},
           "quantity": {"type": "string", "pattern": r"^[A-Za-z_][A-Za-z0-9_]{0,63}$"},
           "aggregate": enum(["first", "sum", "mean", "min", "max"]),
           "situation": enum(["active", "count", "max_severity"]),
           "record_type": {"type": "string", "pattern": r"^[A-Za-z]{1,64}$"},
           "vms_unit": {"type": "string", "minLength": 1, "maxLength": 256}, "vms": {"anyOf": [integer(1, 1000), {"type": "string", "maxLength": 32}]},
           "field": enum(["text", "working"])},
          []),
         conn_rules=HTTP_AUTH_RULES,
         addr_rules=[{"oneOf": [{"required": ["site"], "not": {"anyOf": [{"required": ["situation"]}, {"required": ["vms_unit"]}]}},
                                {"required": ["situation"], "not": {"anyOf": [{"required": ["site"]}, {"required": ["vms_unit"]}]}},
                                {"required": ["vms_unit"], "not": {"anyOf": [{"required": ["site"]}, {"required": ["situation"]}]}}]},
                     {"if": {"required": ["site"]}, "then": {"anyOf": [{"required": ["quantity"]}, {"required": ["index"]}]}}])

TRANSIT_AUTH = {**HTTP_AUTH, "auth": enum(["none", "basic", "bearer", "header", "query"], "none"),
                "query_name": {"type": "string", "pattern": r"^[A-Za-z0-9_.-]{1,64}$"}, "query_value_ref": SECRET}
protocol("transit", "Public transport configuration (GTFS Realtime and SIRI feeds)",
         ({"feeds": {"type": "array", "minItems": 1, "maxItems": 20, "items": obj({
             "id": FEED_ID, "url": HTTP_URL, "name": {"type": "string", "maxLength": 128}, "format": enum(["auto", "gtfs-rt", "siri"], "auto"),
             "siri_request": obj({"type": enum(["vm", "et", "sm", "sx"]), "requestor": {"type": "string", "minLength": 1, "maxLength": 128},
                                  "stop": {"type": "string", "maxLength": 128}, "line": {"type": "string", "maxLength": 128}}, ["type"],
                                 allOf=[{"if": {"properties": {"type": {"const": "sm"}}}, "then": {"required": ["stop"]}}])}, ["id", "url"])},
           **TRANSIT_AUTH, "lang": {"type": "string", "pattern": r"^[a-z]{2}$"}, "timeout_ms": integer(1000, 300000, 20000),
           "max_bytes": integer(1024, 268435456, 67108864), "alert_events": {"type": "boolean", "default": True},
           "max_events_per_poll": integer(0, 10000, 100)},
          ["feeds"]),
         ({"feed": FEED_ID, "vehicle": {"type": "string", "minLength": 1, "maxLength": 128}, "trip": {"type": "string", "minLength": 1, "maxLength": 256},
           "route": {"type": "string", "minLength": 1, "maxLength": 128}, "stop": {"type": "string", "minLength": 1, "maxLength": 128},
           "at_stop": {"type": "string", "minLength": 1, "maxLength": 128},
           "alerts": enum(["active", "count"]), "summary": enum(["entities", "vehicles", "trips", "alerts", "age"]),
           "field": enum(["lat", "lon", "bearing", "speed", "status", "stop", "route", "trip", "occupancy", "delay", "label", "age", "arrival",
                          "departure", "vehicle", "vehicles", "mean_delay", "max_delay", "alerts", "canceled_trips", "next_arrival", "next_route",
                          "next_trip", "arrivals_next_hour"])},
          []),
         conn_rules=HTTP_AUTH_RULES + [{"if": {"properties": {"auth": {"const": "query"}}, "required": ["auth"]},
                                        "then": {"required": ["query_name", "query_value_ref"]}}],
         addr_rules=[{"oneOf": [{"required": ["vehicle"], "not": {"anyOf": [{"required": k} for k in (["trip"], ["alerts"], ["summary"])]}},
                                {"required": ["trip"], "not": {"anyOf": [{"required": k} for k in (["vehicle"], ["alerts"], ["summary"])]}},
                                {"required": ["route"], "not": {"anyOf": [{"required": k} for k in (["vehicle"], ["trip"], ["stop"], ["alerts"], ["summary"])]}},
                                {"required": ["stop"], "not": {"anyOf": [{"required": k} for k in (["vehicle"], ["trip"], ["alerts"], ["summary"])]}},
                                {"required": ["alerts"], "not": {"anyOf": [{"required": k} for k in (["vehicle"], ["trip"], ["stop"], ["summary"])]}},
                                {"required": ["summary"], "not": {"anyOf": [{"required": k} for k in (["vehicle"], ["trip"], ["route"], ["stop"], ["alerts"])]}}]}])

LATLON = obj({"lat": {"type": "number", "minimum": -90, "maximum": 90}, "lon": {"type": "number", "minimum": -180, "maximum": 180},
               "elevation_m": {"type": "number"}}, ["lat", "lon"])
protocol("surveillance", "Air traffic surveillance configuration (ADS-B / Mode S receivers: Beast, AVR, SBS-1; ASTERIX CAT021/048/062 over UDP)",
         ({"input": enum(["beast", "avr", "sbs", "asterix"]), "host": P("host"), "port": P("port"),
           "bind_host": {"type": "string", "default": "0.0.0.0", "maxLength": 64},
           "multicast_group": {"type": "string", "pattern": r"^2(2[4-9]|3[0-9])(\.[0-9]{1,3}){3}$"},
           "interface": {"type": "string", "default": "0.0.0.0", "maxLength": 64},
           "senders": {"type": "array", "maxItems": 50, "items": {"type": "string", "maxLength": 64}},
           "receiver": LATLON, "radar": LATLON, "max_range_km": integer(10, 2000, 500), "max_age_s": integer(5, 3600, 60),
           "idle_timeout_s": integer(5, 3600, 60), "timeout_ms": integer(200, 60000, 5000), "test_listen_s": integer(1, 30, 5),
           "watch": {"type": "array", "maxItems": 200, "items": {"type": "string", "pattern": r"^[A-Za-z0-9*?]{1,10}$"}}},
          ["input"]),
         ({"aircraft": {"type": "string", "pattern": r"^[0-9A-Fa-f]{6}$"}, "callsign": {"type": "string", "pattern": r"^[A-Za-z0-9]{1,8}$"},
           "track": {"type": "string", "pattern": r"^[0-9]{1,3}/[0-9]{1,3}/[0-9]{1,5}$"},
           "field": enum(["callsign", "lat", "lon", "altitude", "geo_altitude", "ground_speed", "track", "heading", "vertical_rate", "squawk",
                          "emergency", "on_ground", "category", "age", "distance", "messages"]),
           "summary": enum(["aircraft", "positions", "messages", "messages_per_s", "max_range_km", "emergencies"])},
          []),
         conn_rules=[{"if": {"properties": {"input": {"enum": ["beast", "avr", "sbs"]}}}, "then": {"required": ["host"]}}],
         addr_rules=[{"oneOf": [{"required": ["aircraft", "field"], "not": {"anyOf": [{"required": ["callsign"]}, {"required": ["track"]}, {"required": ["summary"]}]}},
                                {"required": ["callsign", "field"], "not": {"anyOf": [{"required": ["aircraft"]}, {"required": ["track"]}, {"required": ["summary"]}]}},
                                {"required": ["track", "field"], "not": {"anyOf": [{"required": ["aircraft"]}, {"required": ["callsign"]}, {"required": ["summary"]}]}},
                                {"required": ["summary"], "not": {"anyOf": [{"required": ["aircraft"]}, {"required": ["callsign"]}, {"required": ["track"]}, {"required": ["field"]}]}}]}])

# ------------------------------------------------------------------ data centres and telecom (15.51-15.54)
BMC_CRED = {"username": {"type": "string", "minLength": 1, "maxLength": 64}, "password_ref": SECRET}
protocol("redfish", "Redfish configuration (server BMCs and chassis managers: DMTF Redfish over HTTPS, read with GET)",
         ({"devices": {"type": "array", "minItems": 1, "maxItems": 500, "items": obj({
             "id": DEVICE_ID, "name": {"type": "string", "maxLength": 128},
             "url": {"type": "string", "pattern": r"^https?://[^\s/?#]+/?$", "maxLength": 256}, **BMC_CRED}, ["id", "url"])},
           **BMC_CRED, "auth": enum(["session", "basic"], "session"),
           "tls": obj({"ca_cert_ref": SECRET, "insecure_skip_verify": {"type": "boolean", "default": False}}),
           "timeout_ms": integer(1000, 120000, 15000), "log_events": {"type": "boolean", "default": True},
           "health_events": {"type": "boolean", "default": True}, "log_scan_ms": integer(5000, 3600000, 60000),
           "max_events_per_poll": integer(0, 10000, 100)},
          ["devices"]),
         ({"device": DEVICE_ID, "system": {"type": "string", "minLength": 1, "maxLength": 128}, "chassis": {"type": "string", "minLength": 1, "maxLength": 128},
           "sensor": {"type": "string", "minLength": 1, "maxLength": 256},
           "field": enum(["reading", "health", "state", "upper_warning", "upper_critical", "upper_fatal", "lower_warning", "lower_critical", "units"]),
           "summary": enum(["system_health", "rollup_health", "chassis_health", "power_state", "power_watts", "power_capacity_watts", "model",
                            "serial", "bios_version", "firmware_version", "manager_health", "log_entries"]),
           "resource": {"type": "string", "pattern": r"^/redfish/v1(/[^\s?#]*)?$", "maxLength": 512}, "pointer": JSON_POINTER},
          ["device"]),
         addr_rules=[{"oneOf": [{"required": ["sensor"], "not": {"anyOf": [{"required": ["summary"]}, {"required": ["resource"]}]}},
                                {"required": ["summary"], "not": {"anyOf": [{"required": ["sensor"]}, {"required": ["resource"]}, {"required": ["field"]}]}},
                                {"required": ["resource", "pointer"], "not": {"anyOf": [{"required": ["sensor"]}, {"required": ["summary"]}, {"required": ["field"]}]}}]}])

protocol("ipmi", "IPMI configuration (BMCs over IPMI 2.0 RMCP+ on UDP 623; read commands only)",
         ({"devices": {"type": "array", "minItems": 1, "maxItems": 500, "items": obj({
             "id": DEVICE_ID, "name": {"type": "string", "maxLength": 128}, "host": P("host"), "port": {**P("port"), "default": 623},
             **BMC_CRED, "kg_ref": SECRET}, ["id", "host"])},
           **BMC_CRED, "kg_ref": SECRET, "privilege": enum(["user", "operator"], "user"), "cipher_suite": {"enum": [3, 17]},
           "timeout_ms": integer(200, 30000, 2000), "retries": integer(0, 5, 2), "sel_events": {"type": "boolean", "default": True},
           "sel_scan_ms": integer(5000, 3600000, 30000), "max_events_per_poll": integer(0, 10000, 100)},
          ["devices"]),
         ({"device": DEVICE_ID, "sensor": {"type": "string", "minLength": 1, "maxLength": 64}, "sensor_number": integer(0, 255),
           "owner": integer(0, 255), "lun": integer(0, 3), "field": enum(["reading", "state", "status"]),
           "chassis": enum(["power_on", "power_overload", "power_interlock", "power_fault", "power_control_fault", "restore_policy",
                            "last_power_event", "intrusion", "front_panel_lockout", "drive_fault", "cooling_fault"]),
           "summary": enum(["power_watts", "sel_entries", "sel_free_bytes", "sdr_records", "firmware", "manufacturer_id", "product_id"])},
          ["device"]),
         addr_rules=[{"oneOf": [{"required": ["sensor"], "not": {"anyOf": [{"required": k} for k in (["sensor_number"], ["chassis"], ["summary"])]}},
                                {"required": ["sensor_number"], "not": {"anyOf": [{"required": k} for k in (["sensor"], ["chassis"], ["summary"])]}},
                                {"required": ["chassis"], "not": {"anyOf": [{"required": k} for k in (["sensor"], ["sensor_number"], ["summary"], ["field"])]}},
                                {"required": ["summary"], "not": {"anyOf": [{"required": k} for k in (["sensor"], ["sensor_number"], ["chassis"], ["field"])]}}]}])

PROM_NAME = {"type": "string", "pattern": r"^[a-zA-Z_:][a-zA-Z0-9_:]{0,199}$"}
protocol("prometheus", "Prometheus / OpenMetrics configuration (scraping exporters' metrics endpoints with HTTP GET)",
         ({"targets": {"type": "array", "minItems": 1, "maxItems": 200, "items": obj({"id": FEED_ID, "url": HTTP_URL,
                                                                                     "name": {"type": "string", "maxLength": 128}}, ["id", "url"])},
           **HTTP_AUTH, "timeout_ms": integer(500, 120000, 10000), "max_bytes": integer(1024, 268435456, 16777216)},
          ["targets"]),
         ({"target": FEED_ID, "metric": PROM_NAME,
           "labels": {"type": "object", "maxProperties": 30, "propertyNames": {"pattern": r"^[a-zA-Z_][a-zA-Z0-9_]{0,99}$"},
                      "additionalProperties": {"type": "string", "maxLength": 1024}},
           "aggregate": enum(["first", "sum", "mean", "min", "max", "count"]), "rate": {"type": "boolean", "default": False},
           "quantile": {"type": "number", "exclusiveMinimum": 0, "maximum": 1},
           "summary": enum(["up", "series", "families", "bytes", "scrape_duration_s", "age_s"])},
          []),
         conn_rules=HTTP_AUTH_RULES,
         addr_rules=[{"oneOf": [{"required": ["metric"], "not": {"required": ["summary"]}},
                                {"required": ["summary"], "not": {"anyOf": [{"required": k} for k in (["metric"], ["labels"], ["aggregate"], ["rate"], ["quantile"])]}}]},
                     {"not": {"required": ["rate", "quantile"]}}])

protocol("netconf", "NETCONF configuration (routers, optical and telecom equipment: RFC 6241 over SSH; get and get-config only)",
         ({"devices": {"type": "array", "minItems": 1, "maxItems": 500, "items": obj({
             "id": DEVICE_ID, "name": {"type": "string", "maxLength": 128}, "host": P("host"), "port": {**P("port"), "default": 830},
             **BMC_CRED, "private_key_ref": SECRET,
             "host_key_fingerprint": {"type": "string", "pattern": r"^SHA256:[A-Za-z0-9+/]{43}=?$"}}, ["id", "host"])},
           **BMC_CRED, "private_key_ref": SECRET,
           "namespaces": {"type": "object", "maxProperties": 100, "propertyNames": {"pattern": r"^[A-Za-z_][A-Za-z0-9_.-]{0,63}$"},
                          "additionalProperties": {"type": "string", "minLength": 1, "maxLength": 512}},
           "timeout_ms": integer(1000, 300000, 30000), "max_bytes": integer(1024, 268435456, 33554432),
           "notifications": {"type": "boolean", "default": False}, "stream": {"type": "string", "minLength": 1, "maxLength": 128, "default": "NETCONF"},
           "max_events_per_poll": integer(0, 10000, 100)},
          ["devices"]),
         ({"device": DEVICE_ID,
           "path": {"type": "string", "pattern": r"^/[A-Za-z_][A-Za-z0-9_.-]*:[A-Za-z_][^\s]*$", "maxLength": 1024},
           "datastore": enum(["operational", "running"], "operational"),
           "aggregate": enum(["first", "sum", "mean", "min", "max", "count"]), "rate": {"type": "boolean", "default": False}},
          ["device", "path"]),
         addr_rules=[{"not": {"required": ["rate", "aggregate"], "properties": {"rate": {"const": True}, "aggregate": {"const": "count"}}}}])

# ------------------------------------------------------------------ video and imaging (15.55-15.58)
NETWORK = {"type": "string", "minLength": 2, "maxLength": 64, "pattern": r"^[0-9A-Fa-f.:]+(/[0-9]{1,3})?$"}
SRT_METRICS = ["online", "bitrate_kbps", "packets_received", "packets_lost", "packets_dropped", "packets_retransmitted", "loss_pct", "rtt_ms",
               "latency_ms", "codec", "resolution", "width", "height", "fps", "audio_codec", "programs", "cc_errors", "encrypted",
               "peer_version", "stream_id", "uptime_s"]
SRT_STREAM = obj({
    "id": DEVICE_ID, "name": {"type": "string", "maxLength": 128},
    "mode": enum(["caller", "listener"], "caller"), "host": P("host"), "port": {**P("port"), "default": 9000},
    "bind_host": {"type": "string", "default": "0.0.0.0", "maxLength": 64},
    "allowed_senders": {"type": "array", "minItems": 1, "maxItems": 16, "items": NETWORK},
    "stream_id": {"type": "string", "minLength": 1, "maxLength": 512},
    "passphrase_ref": SECRET, "key_length": {"enum": [16, 24, 32], "default": 16},
    "latency_ms": integer(20, 8000, 120), "monitor": enum(["continuous", "sample"], "continuous")}, ["id"])
SRT_STREAM["allOf"] = [{"if": {"properties": {"mode": {"const": "listener"}}, "required": ["mode"]},
                        "then": {"required": ["port", "allowed_senders"], "properties": {"monitor": {"const": "continuous"}}},
                        "else": {"required": ["host"]}}]
protocol("srt", "SRT stream configuration (contribution and distribution streams: an SRT receiver that measures the stream, no decoding)",
         ({"streams": {"type": "array", "minItems": 1, "maxItems": 64, "items": SRT_STREAM}}, ["streams"]),
         ({"stream": DEVICE_ID, "metric": enum(SRT_METRICS)}, ["stream", "metric"]),
         acq_extra={"sample_s": integer(1, 60, 5)})

GIGE_INFO = ["online", "manufacturer", "model", "device_version", "serial", "user_name", "mac", "ip", "spec_version", "control",
             "controller_ip", "heartbeat_timeout_ms", "stream_destination", "stream_packet_size", "xml_url"]
GIGE_STREAM = ["streaming", "fps", "frames", "frames_incomplete", "frames_skipped", "packets_lost", "bandwidth_mbps", "width", "height",
               "pixel_format", "payload_type"]
protocol("gigevision", "GigE Vision configuration (machine vision cameras: GVCP reads with monitor access and the multicast GVSP stream)",
         ({"cameras": {"type": "array", "minItems": 1, "maxItems": 64, "items": obj({
             "id": DEVICE_ID, "name": {"type": "string", "maxLength": 128}, "host": P("host"), "port": {**P("port"), "default": 3956},
             "stream": obj({"group": {"type": "string", "pattern": r"^[0-9]{1,3}(\.[0-9]{1,3}){3}$"}, "port": integer(1024, 65535),
                            "interface": {"type": "string", "default": "0.0.0.0", "pattern": r"^[0-9]{1,3}(\.[0-9]{1,3}){3}$"}}, ["group", "port"])},
             ["id", "host"])},
           "timeout_ms": integer(100, 10000, 1000), "retries": integer(0, 5, 2), "xml_cache": {"type": "boolean", "default": True}},
          ["cameras"]),
         ({"camera": DEVICE_ID, "feature": {"type": "string", "pattern": r"^[A-Za-z_][A-Za-z0-9_]{0,127}$"},
           "info": enum(GIGE_INFO), "stream": enum(GIGE_STREAM), "register": integer(0, 0xFFFFFFFC)},
          ["camera"]),
         acq_extra={"stream_window_s": integer(1, 60, 5)},
         addr_rules=[{"oneOf": [{"required": [k], "not": {"anyOf": [{"required": [o]} for o in ("feature", "info", "stream", "register") if o != k]}}
                                for k in ("feature", "info", "stream", "register")]}])

AE_TITLE = {"type": "string", "pattern": r"^[ -\[\]-~]{0,15}[!-\[\]-~]$"}
DICOM_MATCH = ["Modality", "ModalitiesInStudy", "StudyDate", "StudyTime", "SeriesDate", "StationName", "InstitutionName", "StudyDescription",
               "SeriesDescription", "BodyPartExamined", "ScheduledStationAETitle", "ScheduledProcedureStepStartDate", "ScheduledProcedureStepStartTime",
               "ScheduledProcedureStepStatus", "ScheduledStationName", "ScheduledProcedureStepDescription"]
protocol("dicom", "DICOM configuration (PACS, modalities and worklists: C-ECHO and C-FIND counts, and a counting storage receiver)",
         ({"ae_title": {**AE_TITLE, "default": "OPCARE_DAQ"},
           "nodes": {"type": "array", "maxItems": 100, "items": obj({
               "id": DEVICE_ID, "name": {"type": "string", "maxLength": 128}, "host": P("host"), "port": {**P("port"), "default": 104},
               "called_ae": AE_TITLE,
               "tls": obj({"enabled": {"type": "boolean", "default": False}, "ca_cert_ref": SECRET, "client_cert_ref": SECRET,
                           "client_key_ref": SECRET, "insecure_skip_verify": {"type": "boolean", "default": False}})},
               ["id", "host", "called_ae"])},
           "timeout_ms": integer(1000, 120000, 10000), "max_pdu": integer(4096, 1048576, 16384),
           "time_zone": {"type": "string", "default": "UTC", "maxLength": 64, "pattern": r"^[A-Za-z0-9_+\-/]+$"},
           "receiver": obj({"bind_host": {"type": "string", "default": "0.0.0.0", "maxLength": 64}, "port": {**P("port"), "default": 11112},
                            "ae_title": AE_TITLE, "max_pdu": integer(4096, 1048576, 65536),
                            "allowed_callers": {"type": "array", "minItems": 1, "maxItems": 100,
                                                "items": obj({"host": NETWORK, "ae_title": AE_TITLE}, ["host"])}},
                           ["allowed_callers"])},
          []),
         ({"node": DEVICE_ID, "metric": enum(["online", "echo_ms"]),
           "query": obj({"model": enum(["study", "patient", "worklist"], "study"), "level": enum(["STUDY", "SERIES"]),
                         "match": {"type": "object", "maxProperties": 10, "propertyNames": {"enum": DICOM_MATCH},
                                   "additionalProperties": {"type": "string", "maxLength": 64, "pattern": r"^[^\\]*$"}}}),
           "result": enum(["count", "instances", "newest_age_min"], "count"),
           "receiver": enum(["images", "studies", "series", "images_today", "studies_today", "bytes", "images_per_min", "last_age_s",
                             "associations", "rejected"]),
           "modality": {"type": "string", "pattern": r"^[A-Z0-9 _]{0,16}$"}, "calling_ae": AE_TITLE,
           "station": {"type": "string", "maxLength": 16}},
          []),
         acq_extra={"max_matches": integer(1, 100000, 5000), "receiver_publish_ms": integer(1000, 3600000, 5000)},
         addr_rules=[{"oneOf": [{"required": ["node", "metric"], "not": {"anyOf": [{"required": [k]} for k in ("query", "result", "receiver", "modality", "calling_ae", "station")]}},
                                {"required": ["node", "query"], "not": {"anyOf": [{"required": [k]} for k in ("metric", "receiver", "modality", "calling_ae", "station")]}},
                                {"required": ["receiver"], "not": {"anyOf": [{"required": [k]} for k in ("node", "metric", "query", "result")]}}]}])

WEBRTC_METRICS = ["online", "receiving", "resolution", "video_codec", "video_width", "video_height", "video_fps", "video_bitrate_kbps",
                  "video_packets_lost", "video_loss_pct", "video_jitter_ms", "video_freezes", "audio_codec", "audio_bitrate_kbps",
                  "audio_packets_lost", "audio_loss_pct", "audio_jitter_ms", "connect_ms", "ice_ms", "dtls_ms", "uptime_s"]
protocol("webrtc", "WebRTC configuration (live streams by WHEP: a receive-only viewer that measures the session and its media)",
         ({"endpoints": {"type": "array", "minItems": 1, "maxItems": 64, "items": obj({
             "id": DEVICE_ID, "name": {"type": "string", "maxLength": 128}, "url": HTTP_URL, "token_ref": SECRET,
             "video": {"type": "boolean", "default": True}, "audio": {"type": "boolean", "default": True},
             "video_codecs": {"type": "array", "minItems": 1, "maxItems": 6, "uniqueItems": True, "items": {"enum": ["H264", "VP8", "VP9", "H265", "AV1"]}},
             "monitor": enum(["continuous", "sample"], "continuous")}, ["id", "url"])},
           "tls": obj({"ca_cert_ref": SECRET, "insecure_skip_verify": {"type": "boolean", "default": False}}),
           "timeout_ms": integer(1000, 60000, 10000)},
          ["endpoints"]),
         ({"endpoint": DEVICE_ID, "metric": enum(WEBRTC_METRICS)}, ["endpoint", "metric"]),
         acq_extra={"sample_s": integer(1, 60, 5), "stream_window_s": integer(1, 60, 5)})

# ------------------------------------------------------------------ wireless IoT (15.59-15.62)
HEX16 = {"type": "string", "pattern": r"^[0-9A-Fa-f]{16}$"}
HEX8 = {"type": "string", "pattern": r"^[0-9A-Fa-f]{8}$"}
MQTT_SIDE = {"broker_url": {"type": "string", "pattern": r"^mqtts?://[^\s/]+(:[0-9]+)?/?$"}, "protocol_version": enum(["3.1.1", "5.0"], "3.1.1"),
             "client_id": {"type": "string", "maxLength": 128}, "username": {"type": "string", "maxLength": 256}, "password_ref": SECRET,
             "tls": obj({"ca_cert_ref": SECRET, "insecure_skip_verify": {"type": "boolean", "default": False}}),
             "keepalive_s": integer(5, 3600, 60)}
LORA_DEVICE_METRICS = ["online", "last_seen_s", "uplinks", "joins", "rssi", "snr", "sf", "frequency_mhz", "gateways", "fcnt", "frames_lost",
                       "loss_pct", "fport", "confirmed", "adr", "battery", "margin", "airtime_ms", "mic_ok"]
LORA_GATEWAY_METRICS = ["online", "last_seen_s", "uplinks", "rx_packets", "rx_ok", "rx_forwarded", "ack_pct", "latitude", "longitude"]
LAYOUT_FIELD = obj({"name": {"type": "string", "pattern": r"^[A-Za-z_][A-Za-z0-9_.-]{0,63}$"}, "offset": integer(0, 241),
                    "type": enum(["u8", "s8", "u16", "s16", "u24", "s24", "u32", "s32", "f32"], "u8"), "endian": enum(["big", "little"], "big"),
                    "scale": {"type": "number", "default": 1}, "add": {"type": "number", "default": 0}, "fport": integer(1, 223),
                    "bit": integer(0, 31), "bits": integer(1, 32)}, ["name", "offset"])
protocol("lorawan", "LoRaWAN configuration (uplinks from ChirpStack or The Things Stack over MQTT, or from Semtech UDP packet forwarders)",
         ({"source": enum(["chirpstack", "tts", "semtech_udp"]), **MQTT_SIDE,
           "chirpstack": obj({"application_ids": {"type": "array", "minItems": 1, "maxItems": 50,
                                                  "items": {"type": "string", "pattern": r"^([0-9a-fA-F-]{36}|\+)$"}}}),
           "tts": obj({"application_id": {"type": "string", "pattern": r"^[a-z0-9](-?[a-z0-9]){1,35}$"}, "tenant": {"type": "string", "default": "ttn", "maxLength": 64}},
                      ["application_id"]),
           "semtech_udp": obj({"bind_host": {"type": "string", "default": "0.0.0.0", "maxLength": 64}, "port": {**P("port"), "default": 1700},
                               "allowed_senders": {"type": "array", "minItems": 1, "maxItems": 64, "items": NETWORK},
                               "gateways": {"type": "array", "maxItems": 500, "items": HEX16}}, ["allowed_senders"]),
           "devices": {"type": "array", "maxItems": 5000, "items": obj({
               "id": DEVICE_ID, "name": {"type": "string", "maxLength": 128}, "dev_eui": HEX16, "dev_addr": HEX8,
               "decoder": enum(["network", "cayenne", "layout", "none"]), "layout": {"type": "array", "minItems": 1, "maxItems": 64, "items": LAYOUT_FIELD},
               "app_s_key_ref": SECRET, "nwk_s_key_ref": SECRET, "offline_after_s": integer(60, 604800)}, ["id"])}},
          ["source"]),
         ({"device": DEVICE_ID, "metric": enum(sorted(set(LORA_DEVICE_METRICS) | set(LORA_GATEWAY_METRICS))),
           "field": {"type": "string", "minLength": 1, "maxLength": 128, "pattern": r"^[^\s]+$"}, "gateway": HEX16},
          []),
         acq_extra={"offline_after_s": integer(60, 604800, 3600), "gateway_offline_s": integer(30, 3600, 120), "listen_s": integer(1, 30, 3)},
         conn_rules=[{"if": {"properties": {"source": {"const": "chirpstack"}}}, "then": {"required": ["broker_url", "chirpstack"]}},
                     {"if": {"properties": {"source": {"const": "tts"}}}, "then": {"required": ["broker_url", "tts"]}},
                     {"if": {"properties": {"source": {"const": "semtech_udp"}}}, "then": {"required": ["semtech_udp"]}}],
         addr_rules=[{"oneOf": [{"required": ["device", "metric"], "not": {"anyOf": [{"required": ["field"]}, {"required": ["gateway"]}]},
                                 "properties": {"metric": {"enum": LORA_DEVICE_METRICS}}},
                                {"required": ["device", "field"], "not": {"anyOf": [{"required": ["metric"]}, {"required": ["gateway"]}]}},
                                {"required": ["gateway", "metric"], "not": {"required": ["device"]}, "properties": {"metric": {"enum": LORA_GATEWAY_METRICS}}}]}])

ZB_DEVICE_METRICS = ["online", "last_seen_s", "messages", "linkquality", "battery", "interview_ok", "supported", "model", "vendor", "power_source"]
ZB_NETWORK_METRICS = ["bridge_online", "devices", "devices_offline", "permit_join", "channel", "pan_id", "version"]
protocol("zigbee", "Zigbee configuration (devices through Zigbee2MQTT over MQTT, or deCONZ / Phoscon REST and event WebSocket)",
         ({"source": enum(["zigbee2mqtt", "deconz"]), **MQTT_SIDE,
           "zigbee2mqtt": obj({"base_topic": {"type": "string", "default": "zigbee2mqtt", "pattern": r"^[^#+\s]{1,128}$"}}),
           "deconz": obj({"url": HTTP_URL, "api_key_ref": SECRET, "poll_s": integer(5, 3600, 60),
                          "websocket_url": {"type": "string", "pattern": r"^wss?://[^\s]+$"},
                          "tls": obj({"ca_cert_ref": SECRET, "insecure_skip_verify": {"type": "boolean", "default": False}})}, ["url", "api_key_ref"]),
           "devices": {"type": "array", "maxItems": 2000, "items": obj({
               "id": DEVICE_ID, "name": {"type": "string", "maxLength": 128}, "friendly_name": {"type": "string", "minLength": 1, "maxLength": 128},
               "ieee_address": {"type": "string", "pattern": r"^0x[0-9a-fA-F]{16}$"},
               "mac": {"type": "string", "pattern": r"^([0-9a-fA-F]{2}:){7}[0-9a-fA-F]{2}$"}}, ["id"])}},
          ["source"]),
         ({"device": DEVICE_ID, "property": {"type": "string", "minLength": 1, "maxLength": 128, "pattern": r"^[^\s]+$"},
           "metric": enum(ZB_DEVICE_METRICS), "network": enum(ZB_NETWORK_METRICS)}, []),
         acq_extra={"offline_after_s": integer(60, 604800), "listen_s": integer(1, 30, 2)},
         conn_rules=[{"if": {"properties": {"source": {"const": "zigbee2mqtt"}}}, "then": {"required": ["broker_url"]}},
                     {"if": {"properties": {"source": {"const": "deconz"}}}, "then": {"required": ["deconz"]}}],
         addr_rules=[{"oneOf": [{"required": ["device", "property"], "not": {"anyOf": [{"required": ["metric"]}, {"required": ["network"]}]}},
                                {"required": ["device", "metric"], "not": {"anyOf": [{"required": ["property"]}, {"required": ["network"]}]}},
                                {"required": ["network"], "not": {"anyOf": [{"required": ["device"]}, {"required": ["property"]}, {"required": ["metric"]}]}}]}])

BLE_DEVICE_METRICS = ["online", "last_seen_s", "rssi", "gateway", "gateways", "adverts", "tx_power", "distance_m", "format", "decode_errors"]
BLE_GATEWAY_METRICS = ["online", "last_seen_s", "adverts", "devices"]
MAC48 = {"type": "string", "pattern": r"^([0-9A-Fa-f]{2}[:-]?){5}[0-9A-Fa-f]{2}$"}
UUID = {"type": "string", "pattern": r"^[0-9A-Fa-f]{8}-?[0-9A-Fa-f]{4}-?[0-9A-Fa-f]{4}-?[0-9A-Fa-f]{4}-?[0-9A-Fa-f]{12}$"}
protocol("ble", "Bluetooth LE sensor configuration (advertisements heard by gateways that publish them over MQTT)",
         ({**MQTT_SIDE,
           "gateways": {"type": "array", "minItems": 1, "maxItems": 200, "items": obj({
               "id": DEVICE_ID, "kind": enum(["ruuvi_gateway", "theengs", "raw_json"]), "mac": MAC48,
               "topic": {"type": "string", "minLength": 1, "maxLength": 256, "pattern": r"^[^\s]+$"},
               "mac_field": {"type": "string", "maxLength": 64}, "rssi_field": {"type": "string", "maxLength": 64},
               "data_field": {"type": "string", "maxLength": 64}, "gateway_field": {"type": "string", "maxLength": 64}}, ["id", "kind"])},
           "devices": {"type": "array", "maxItems": 5000, "items": obj({
               "id": DEVICE_ID, "name": {"type": "string", "maxLength": 128}, "mac": MAC48,
               "ibeacon": obj({"uuid": UUID, "major": integer(0, 65535), "minor": integer(0, 65535)}, ["uuid"]),
               "eddystone": obj({"namespace": {"type": "string", "pattern": r"^[0-9A-Fa-f]{20}$"}, "instance": {"type": "string", "pattern": r"^[0-9A-Fa-f]{12}$"}},
                                ["namespace"]),
               "decoder": enum(["auto", "bthome", "ruuvi", "ibeacon", "eddystone"], "auto"), "bindkey_ref": SECRET,
               "offline_after_s": integer(10, 86400)}, ["id"])}},
          ["broker_url", "gateways"]),
         ({"device": DEVICE_ID, "field": {"type": "string", "minLength": 1, "maxLength": 128, "pattern": r"^[^\s]+$"},
           "metric": enum(sorted(set(BLE_DEVICE_METRICS) | set(BLE_GATEWAY_METRICS))),
           "gateway": {"type": "string", "minLength": 1, "maxLength": 64}}, []),
         acq_extra={"offline_after_s": integer(10, 86400, 300), "gateway_offline_s": integer(10, 3600, 120), "rssi_window_s": integer(1, 600, 30),
                    "path_loss_exponent": {"type": "number", "minimum": 1.5, "maximum": 5, "default": 2}, "listen_s": integer(1, 30, 3)},
         addr_rules=[{"oneOf": [{"required": ["device", "field"], "not": {"anyOf": [{"required": ["metric"]}, {"required": ["gateway"]}]}},
                                {"required": ["device", "metric"], "not": {"anyOf": [{"required": ["field"]}, {"required": ["gateway"]}]},
                                 "properties": {"metric": {"enum": BLE_DEVICE_METRICS}}},
                                {"required": ["gateway", "metric"], "not": {"required": ["device"]}, "properties": {"metric": {"enum": BLE_GATEWAY_METRICS}}}]}])

MATTER_MEASUREMENTS = ['air_quality', 'battery', 'battery_voltage', 'co2', 'contact', 'cooling_setpoint', 'cover_position', 'current', 'energy', 'flow', 'heating_setpoint', 'humidity', 'illuminance', 'level', 'lock_state', 'occupancy', 'on_off', 'pm10', 'pm25', 'power', 'pressure', 'rssi', 'temperature', 'thermostat_temperature', 'tvoc', 'voltage']
MATTER_NODE_METRICS = ['online', 'vendor', 'product', 'software_version', 'serial_number', 'last_update_s', 'updates', 'is_bridge']
MATTER_SERVER_METRICS = ['online', 'nodes', 'nodes_offline', 'sdk_version', 'schema_version', 'thread_credentials_set']
THREAD_METRICS = ['online', 'state', 'routers', 'partition_id', 'leader_router_id', 'network_name', 'ext_pan_id', 'rloc16']
protocol("matter", "Matter / Thread configuration (nodes through python-matter-server's WebSocket API, Thread health from an OpenThread Border Router's REST API)",
         ({"url": {"type": "string", "pattern": r"^wss?://[^\s/]+(/[^\s]*)?$", "maxLength": 1024}, "token_ref": SECRET,
           "tls": obj({"ca_cert_ref": SECRET, "insecure_skip_verify": {"type": "boolean", "default": False}}),
           "otbr": obj({"url": HTTP_URL, "poll_s": integer(5, 3600, 30)}, ["url"]),
           "devices": {"type": "array", "maxItems": 1000, "items": obj({
               "id": DEVICE_ID, "name": {"type": "string", "maxLength": 128}, "node_id": integer(1, 2 ** 53),
               "endpoint": integer(0, 65534)}, ["id", "node_id"])}},
          ["url"]),
         ({"device": DEVICE_ID, "measurement": enum(MATTER_MEASUREMENTS), "endpoint": integer(0, 65534),
           "path": {"type": "string", "pattern": r"^[0-9]{1,5}/[0-9]{1,10}/[0-9]{1,10}$"}, "metric": enum(MATTER_NODE_METRICS),
           "server": enum(MATTER_SERVER_METRICS), "thread": enum(THREAD_METRICS)}, []),
         addr_rules=[{"oneOf": [{"required": ["device", "measurement"], "not": {"anyOf": [{"required": ["path"]}, {"required": ["metric"]}, {"required": ["server"]}, {"required": ["thread"]}]}},
                                {"required": ["device", "path"], "not": {"anyOf": [{"required": ["measurement"]}, {"required": ["endpoint"]}, {"required": ["metric"]}, {"required": ["server"]}, {"required": ["thread"]}]}},
                                {"required": ["device", "metric"], "not": {"anyOf": [{"required": ["measurement"]}, {"required": ["path"]}, {"required": ["endpoint"]}, {"required": ["server"]}, {"required": ["thread"]}]}},
                                {"required": ["server"], "maxProperties": 1},
                                {"required": ["thread"], "maxProperties": 1}]}])

INDIVIDUAL ={"type": "string", "pattern": r"^(1[0-5]|[0-9])\.(1[0-5]|[0-9])\.([0-9]{1,3})$"}
protocol("knx", "KNX IP client configuration (KNXnet/IP tunnelling or routing; group value reads only)",
         ({"mode": enum(["tunnel", "routing"], "tunnel"),
           "host": P("host"), "port": {**P("port"), "default": 3671},
           "nat": {"type": "boolean", "default": True},
           "multicast_group": {"type": "string", "default": "224.0.23.12", "pattern": r"^2(2[4-9]|3[0-9])(\.[0-9]{1,3}){3}$"},
           "interface": {"type": "string", "default": "0.0.0.0", "maxLength": 64},
           "individual_address": {**INDIVIDUAL, "default": "15.15.250"},
           "reads_per_s": {"type": "number", "minimum": 0.1, "maximum": 50, "default": 5},
           "heartbeat_s": integer(10, 120, 60)},
          [], ),
         ({"group_address": {"anyOf": [{"type": "string", "pattern": r"^[0-9]{1,2}/[0-9]{1,4}(/[0-9]{1,3})?$"},
                                       {"type": "integer", "minimum": 1, "maximum": 65535}]},
           "dpt": {"type": "string", "pattern": r"^([0-9]{1,3}(\.[0-9]{1,5})?|DPS?T-[0-9]{1,3}(-[0-9]{1,5})?)$"},
           "read": enum(["start", "poll", "never"], "start"),
           "source": INDIVIDUAL},
          ["group_address", "dpt"]),
         conn_rules=[{"if": {"not": {"properties": {"mode": {"const": "routing"}}, "required": ["mode"]}},
                      "then": {"required": ["host"]}}])

protocol("lon", "LonWorks / LON over IP (ISO/IEC 14908-4, CEA-852) client configuration (network variable fetch only)",
         ({"bind_port": integer(0, 65535, 1628),
           "routers": {"type": "array", "minItems": 1, "maxItems": 50, "items": obj(
               {"id": DEVICE_ID, "host": P("host"), "port": {**P("port"), "default": 1628},
                "name": {"type": "string", "maxLength": 100}}, ["host"])},
           "domain": obj({"id": {"type": "string", "pattern": r"^([0-9a-fA-F]{2}|[0-9a-fA-F]{6}|[0-9a-fA-F]{12})?$", "default": ""},
                          "subnet": integer(1, 255), "node": integer(1, 127)}, ["subnet", "node"]),
           "devices": {"type": "array", "minItems": 1, "maxItems": 1000, "items": obj(
               {"id": DEVICE_ID, "subnet": integer(1, 255), "node": integer(1, 127),
                "neuron_id": {"type": "string", "pattern": r"^[0-9a-fA-F]{12}$"},
                "name": {"type": "string", "maxLength": 100}}, ["id"],
               anyOf=[{"required": ["subnet", "node"]}, {"required": ["neuron_id"]}])},
           "response_timeout_ms": integer(100, 30000, 2000),
           "retries": integer(0, 5, 2)},
          ["routers", "domain", "devices"]),
         ({"device": DEVICE_ID, "index": integer(0, 4095),
           "type": {"type": "string", "pattern": r"^(SNVT_[a-z0-9_]{1,40}|raw:(u8|s8|u16|s16|u32|s32|f32|hex))$"},
           "field": {"type": "string", "pattern": r"^[a-z_]{1,32}$"}},
          ["device", "index", "type"]))

RECORD_ID = {"type": "string", "pattern": r"^[a-z0-9][a-z0-9_-]{0,62}$"}
COLUMN = {"type": "string", "minLength": 1, "maxLength": 128}
TIME_ZONE = {"type": "string", "default": "UTC", "maxLength": 64}
SCAN = integer(1000, 86400000)

protocol("sql", "SQL database client configuration (read-only queries)",
         ({"engine": enum(["sqlserver", "postgresql", "mysql", "oracle"]), "host": P("host"), "port": P("port"),
           "database": {"type": "string", "minLength": 1, "maxLength": 128}, "username": {"type": "string", "minLength": 1},
           "password_ref": SECRET, "tls": TLS, "time_zone": TIME_ZONE,
           "login_timeout_s": integer(1, 120, 15), "query_timeout_s": integer(1, 600, 30)},
          ["engine", "host", "database", "username", "password_ref"]),
         ({"query": RECORD_ID, "column": COLUMN, "key": {"type": "string", "maxLength": 256}},
          ["query"]),
         acq_extra={"queries": {"type": "array", "minItems": 1, "maxItems": 100, "items": obj(
             {"id": RECORD_ID, "sql": {"type": "string", "minLength": 6, "maxLength": 20000},
              "shape": enum(["wide", "narrow", "history"], "wide"), "key_column": COLUMN, "value_column": COLUMN,
              "time_column": COLUMN, "quality_column": COLUMN, "scan_ms": SCAN,
              "history_backfill_s": integer(0, 2592000, 3600), "max_rows": integer(1, 100000, 10000)},
             ["id", "sql"])}})

protocol("rest", "REST / HTTP JSON API client configuration (GET only)",
         ({"base_url": {"type": "string", "pattern": r"^https?://[^\s]+$", "maxLength": 2048},
           "auth": enum(["none", "basic", "bearer", "api_key", "oauth2"], "none"),
           "username": {"type": "string"}, "password_ref": SECRET, "token_ref": SECRET,
           "api_key_name": {"type": "string", "pattern": r"^[A-Za-z0-9_.-]{1,64}$"}, "api_key_in": enum(["header", "query"], "header"),
           "api_key_ref": SECRET, "token_url": {"type": "string", "pattern": r"^https?://[^\s]+$"},
           "client_id": {"type": "string"}, "client_secret_ref": SECRET, "scope": {"type": "string", "maxLength": 512},
           "headers": {"type": "object", "maxProperties": 20, "additionalProperties": {"type": "string", "maxLength": 1024}},
           "tls": TLS, "time_zone": TIME_ZONE, "timeout_ms": integer(100, 120000, 10000)},
          ["base_url"]),
         ({"request": RECORD_ID, "pointer": {"type": "string", "pattern": r"^(/.*)?$", "maxLength": 512},
           "time_pointer": {"type": "string", "pattern": r"^(/.*)?$", "maxLength": 512}},
          ["request", "pointer"]),
         acq_extra={"requests": {"type": "array", "minItems": 1, "maxItems": 100, "items": obj(
             {"id": RECORD_ID, "path": {"type": "string", "maxLength": 2048, "pattern": r"^(/[^\s]*)?$"},
              "query": {"type": "object", "maxProperties": 30, "additionalProperties": {"type": "string", "maxLength": 1024}},
              "format": enum(["json", "csv"], "json"), "decimal": enum([".", ","], "."), "scan_ms": SCAN},
             ["id", "path"])}})

protocol("file", "File reader configuration (CSV / JSON from folders, FTP, FTPS, SFTP, S3 object storage; read-only)",
         ({"kind": enum(["local", "ftp", "ftps", "sftp", "s3"], "local"), "root": {"type": "string", "minLength": 1, "maxLength": 1024},
           "host": P("host"), "port": P("port"), "username": {"type": "string"}, "password_ref": SECRET,
           "private_key_ref": SECRET, "host_key_fingerprint": {"type": "string", "pattern": r"^SHA256:[A-Za-z0-9+/]{43}=?$"},
           "tls": TLS, "time_zone": TIME_ZONE, "timeout_ms": integer(100, 120000, 15000),
           "bucket": {"type": "string", "pattern": r"^[a-z0-9][a-z0-9.-]{1,61}[a-z0-9]$"}, "region": {"type": "string", "pattern": r"^[a-z0-9-]{2,32}$", "default": "us-east-1"},
           "endpoint": {"type": "string", "pattern": r"^https?://[^\s/]+/?$", "maxLength": 512}, "path_style": {"type": "boolean"},
           "access_key_id": {"type": "string", "pattern": r"^[A-Za-z0-9+/=_-]{3,128}$"}, "secret_access_key_ref": SECRET, "session_token_ref": SECRET},
          ["kind", "root"]),
         ({"file": RECORD_ID, "column": COLUMN, "key": {"type": "string", "maxLength": 256},
           "pointer": {"type": "string", "pattern": r"^(/.*)?$", "maxLength": 512}},
          ["file"]),
         acq_extra={"files": {"type": "array", "minItems": 1, "maxItems": 100, "items": obj(
             {"id": RECORD_ID, "pattern": {"type": "string", "minLength": 1, "maxLength": 512},
              "format": enum(["csv", "json", "jsonl"], "csv"), "mode": enum(["latest", "new_rows"], "latest"),
              "delimiter": {"type": "string", "enum": [",", ";", "\t", "|", " "], "default": ","},
              "header": {"type": "boolean", "default": True},
              "columns": {"type": "array", "maxItems": 500, "items": COLUMN},
              "decimal": enum([".", ","], "."), "encoding": enum(["utf-8", "utf-8-sig", "latin-1", "cp1252", "utf-16"], "utf-8"),
              "skip_rows": integer(0, 100, 0), "key_column": COLUMN, "value_column": COLUMN, "time_column": COLUMN,
              "time_format": {"type": "string", "maxLength": 64}, "scan_ms": SCAN, "max_file_mb": integer(1, 1024, 64)},
             ["id", "pattern"])}},
         conn_rules=[{"if": {"properties": {"kind": {"enum": ["ftp", "ftps", "sftp"]}}}, "then": {"required": ["host"]}},
                     {"if": {"properties": {"kind": {"const": "s3"}}}, "then": {"required": ["bucket", "access_key_id", "secret_access_key_ref"]}}])

# ---- clinical profiles (draft.8, sections 14a and 15.14-15.17)
PRIVACY = obj({"mode": enum(["pseudonymize", "drop", "keep"], "pseudonymize"), "key_ref": SECRET})
SENDERS = {"type": "array", "minItems": 1, "maxItems": 500, "items": obj(
    {"id": DEVICE_ID, "host": IP_OR_CIDR, "name": {"type": "string", "maxLength": 100}}, ["id", "host"])}
TEXT_ENC = enum(["utf-8", "latin-1", "cp1252", "ascii"], "utf-8")
LISTEN_OR_CONNECT = [
    {"if": {"properties": {"mode": {"const": "connect"}}, "required": ["mode"]}, "then": {"required": ["host", "port"]},  # mode defaults to listen
     "else": {"required": ["bind_port", "senders"]}}]

protocol("hl7", "HL7 v2 over MLLP receiver configuration (observations and alarms; acknowledgements only)",
         ({"mode": enum(["listen", "connect"], "listen"),
           "bind_host": {"type": "string", "default": "0.0.0.0", "maxLength": 64}, "bind_port": P("port"),
           "senders": SENDERS, "host": P("host"), "port": P("port"), "tls": TLS,
           "encoding": TEXT_ENC, "time_zone": TIME_ZONE, "ack": enum(["original", "none"], "original"),
           "silence_timeout_s": integer(0, 86400, 300), "max_message_kb": integer(1, 16384, 1024),
           "privacy": PRIVACY},
          [], ),
         ({"code": {"type": "string", "minLength": 1, "maxLength": 200},
           "sender": DEVICE_ID, "location": {"type": "string", "maxLength": 200},
           "device": {"type": "string", "maxLength": 200}, "sub_id": {"type": "string", "maxLength": 64},
           "field": enum(["value", "abnormal_flags", "status", "alarm"], "value")},
          ["code"]),
         conn_rules=LISTEN_OR_CONNECT)

protocol("astm", "ASTM E1394 / CLSI LIS2-A2 laboratory analyzer receiver configuration (results; acknowledgements only)",
         ({"transport": enum(["tcp_listen", "tcp_connect", "serial"], "tcp_listen"),
           "bind_host": {"type": "string", "default": "0.0.0.0", "maxLength": 64}, "bind_port": P("port"),
           "senders": SENDERS, "host": P("host"), "port": P("port"),
           "serial": obj({"device": {"type": "string", "minLength": 1, "maxLength": 256}, "baud": integer(300, 115200, 9600),
                          "parity": enum(["N", "E", "O"], "N"), "data_bits": enum([7, 8], 8), "stop_bits": enum([1, 2], 1)},
                         ["device"]),
           "framing": enum(["e1381", "none"], "e1381"), "encoding": enum(["latin-1", "utf-8", "cp1252", "ascii"], "latin-1"),
           "time_zone": TIME_ZONE, "silence_timeout_s": integer(0, 86400, 0), "privacy": PRIVACY},
          ["transport"]),
         ({"test": {"type": "string", "minLength": 1, "maxLength": 100}, "sender": DEVICE_ID,
           "instrument": {"type": "string", "maxLength": 100},
           "field": enum(["value", "abnormal_flag", "status", "units"], "value")},
          ["test"]),
         conn_rules=[
             {"if": {"properties": {"transport": {"const": "tcp_connect"}}}, "then": {"required": ["host", "port"]}},
             {"if": {"properties": {"transport": {"const": "serial"}}}, "then": {"required": ["serial"]}},
             {"if": {"properties": {"transport": {"const": "tcp_listen"}}}, "then": {"required": ["bind_port", "senders"]}}])

protocol("sdc", "IEEE 11073 SDC consumer configuration (BICEPS over MDPWS; Get services only)",
         ({"devices": {"type": "array", "minItems": 1, "maxItems": 200, "items": obj(
              {"id": DEVICE_ID, "epr": {"type": "string", "maxLength": 256, "pattern": r"^(urn:uuid:[0-9a-fA-F-]{36}|[a-z][a-z0-9+.-]*:\S+)$"},
               "address": {"type": "string", "maxLength": 1024, "pattern": r"^https?://\S+$"},
               "name": {"type": "string", "maxLength": 100}}, ["id"],
              anyOf=[{"required": ["epr"]}, {"required": ["address"]}])},
           "tls": TLS, "discovery_timeout_s": integer(1, 30, 3)},
          ["devices"]),
         ({"device": DEVICE_ID, "handle": {"type": "string", "minLength": 1, "maxLength": 256},
           "field": enum(["value", "validity", "presence"], "value")},
          ["device", "handle"]))

protocol("fhir", "HL7 FHIR R4 client configuration (search and read only)",
         ({"base_url": {"type": "string", "pattern": r"^https?://[^\s?#]+$", "maxLength": 2048},
           "auth": enum(["none", "basic", "bearer", "oauth2", "smart_backend"], "none"),
           "username": {"type": "string"}, "password_ref": SECRET, "token_ref": SECRET,
           "token_url": {"type": "string", "pattern": r"^https?://[^\s]+$"}, "client_id": {"type": "string"},
           "client_secret_ref": SECRET, "private_key_ref": SECRET, "key_id": {"type": "string", "maxLength": 200},
           "scope": {"type": "string", "maxLength": 1024}, "tls": TLS, "time_zone": TIME_ZONE,
           "timeout_ms": integer(100, 120000, 15000), "privacy": PRIVACY},
          ["base_url"]),
         ({"search": RECORD_ID, "code": {"type": "string", "minLength": 1, "maxLength": 300},
           "component": {"type": "string", "maxLength": 300}, "device": {"type": "string", "maxLength": 300},
           "field": enum(["value", "status", "interpretation"], "value")},
          ["search", "code"]),
         acq_extra={"searches": {"type": "array", "minItems": 1, "maxItems": 100, "items": obj(
             {"id": RECORD_ID, "resource": enum(["Observation"], "Observation"),
              "params": {"type": "object", "maxProperties": 30, "additionalProperties": {"type": "string", "maxLength": 1024}},
              "mode": enum(["latest", "history"], "latest"), "scan_ms": SCAN, "max_pages": integer(1, 50, 5),
              "history_backfill_s": integer(0, 2592000, 3600)},
             ["id"])}})

protocol("snmp", "SNMP manager configuration",
         ({"version": enum(["1", "2c", "3"], "2c"),
           "port": {**P("port"), "default": 161},
           "community_ref": SECRET,
           "v3": obj({"username": {"type": "string", "minLength": 1, "maxLength": 32},
                      "security_level": enum(["noAuthNoPriv", "authNoPriv", "authPriv"], "authPriv"),
                      "auth_protocol": enum(["MD5", "SHA", "SHA-224", "SHA-256", "SHA-384", "SHA-512"], "SHA-256"),
                      "auth_password_ref": SECRET,
                      "priv_protocol": enum(["AES"], "AES"),
                      "priv_password_ref": SECRET,
                      "context_name": {"type": "string", "maxLength": 32, "default": ""}},
                     ["username"],
                     allOf=[{"if": {"not": {"properties": {"security_level": {"const": "noAuthNoPriv"}},
                                            "required": ["security_level"]}},
                             "then": {"required": ["auth_password_ref"]}},
                            {"if": {"not": {"properties": {"security_level": {"enum": ["noAuthNoPriv", "authNoPriv"]}},
                                            "required": ["security_level"]}},
                             "then": {"required": ["priv_password_ref"]}}]),
           "devices": {"type": "array", "minItems": 1, "maxItems": 500, "items": obj(
               {"id": DEVICE_ID, "host": P("host"), "port": P("port"),
                "name": {"type": "string", "maxLength": 100}}, ["id", "host"])},
           "max_oids_per_request": integer(1, 100, 20),
           "max_repetitions": integer(1, 100, 25),
           "retries": integer(0, 5, 1),
           "traps": obj({"bind_host": {"type": "string", "default": "0.0.0.0", "maxLength": 64},
                         "bind_port": P("port"), "community_ref": SECRET}, ["bind_port"])},
          ["version", "devices"]),
         ({"device": {"type": "string"},
           "oid": {"type": "string", "maxLength": 300, "pattern": r"^\.?[0-2](\.(0|[1-9][0-9]{0,9}))+$"},
           "transform": enum(["none", "rate", "multi", "message_id"], "none"),
           "bit": integer(0, 63)},
          ["device", "oid"]),
         conn_rules=[
             {"if": {"properties": {"version": {"enum": ["1", "2c"]}}}, "then": {"required": ["community_ref"]}},
             {"if": {"properties": {"version": {"const": "3"}}}, "then": {"required": ["v3"]}}])

# ---------------------------------------------------------------- control profile (spec 12a, draft.23)
# Written to schemas-control/, which only the control images copy, so the read-only images stay unchanged.
CONTROL_TYPES = ["modbus", "opcua", "iec104", "dnp3"]
CC = "../common.schema.json#/$defs/"      # from schemas-control/control/ to the shared common schema
CREF = lambda n: {"$ref": CC + n}         # noqa: E731
write("control/control-config.schema.json", {
    "title": "Control document (topic opcare/v1/{site}/control/{source_id}, retained; control images only)",
    "description": "Which points a control connector may write, and how. A point not listed here cannot be written.",
    **obj({
        "spec": CREF("spec"), "revision": integer(1), "source_id": CREF("sourceId"),
        "enabled": {"type": "boolean", "description": "false: every write is refused, as if the image were read-only"},
        "select_timeout_ms": integer(500, 60000, 10000),
        "points": {"type": "array", "maxItems": 2000, "items": obj({
            "tag_id": CREF("tagId"),
            "mode": enum(["direct", "sbo"], "direct"),
            "min": {"type": "number"}, "max": {"type": "number"},
            "values": {"type": "array", "minItems": 1, "maxItems": 64, "items": {"type": ["number", "boolean", "string"]}},
            "pulse_ms": integer(1, 60000),
            "readback": {"type": "boolean", "default": True},
            "command": {"type": "object", "maxProperties": 10,
                        "description": "Where the command goes when it is not the point's own address, protocol by protocol (spec 12a): "
                                       "iec104 {ioa, ca?, type: C_SC_NA_1|C_DC_NA_1|C_SE_NA_1|C_SE_NB_1|C_SE_NC_1, qu?}; "
                                       "dnp3 {index, group: 12|41, variation?}; opcua {node_id}; modbus: not used"},
            "call": obj({"object_node": {"type": "string", "maxLength": 1000}, "method_node": {"type": "string", "maxLength": 1000}},
                        ["object_node", "method_node"]),
            "label": {"type": "string", "maxLength": 200},
        }, ["tag_id"])},
    }, ["spec", "revision", "source_id", "enabled", "points"]),
}, CONTROL_ROOT)
write("control/control-request.schema.json", {
    "title": "Write request: the args of admin op 'write' (control images only)",
    **obj({
        "command_id": CREF("uuid"), "tag_id": CREF("tagId"),
        "value": {"type": ["number", "boolean", "string", "array"]},
        "reason": {"type": "string", "minLength": 3, "maxLength": 500},
        "expires": CREF("timestamp"),
    }, ["command_id", "tag_id", "value", "reason", "expires"]),
}, CONTROL_ROOT)

print("schemas written to", ROOT, "and", CONTROL_ROOT)
