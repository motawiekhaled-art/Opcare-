"""Write and Call (OPC UA Part 4 5.10.4 and 5.11.2) for the control image.

The read-only encoder (opcua_connector/uabin.py) has no Write or Call structures at all (spec 12 rule 2), and its file
stays unchanged. This module, which only the control image contains, adds them to the encoder's tables for the
duration of a control request (`with registered():`), together with the guard names Write and Call, and takes them
out again afterwards, so that even in the control image the tables hold them only while a command is being sent.
"""
import contextlib

from opcua_connector import client as _client
from opcua_connector import uabin as U

STRUCTS = {
    "WriteValue": [("node_id", "NodeId"), ("attribute_id", "UInt32"), ("index_range", "String"), ("value", "DataValue")],
    "WriteRequest": [("header", "RequestHeader"), ("nodes_to_write", "[WriteValue]")],
    "WriteResponse": [("header", "ResponseHeader"), ("results", "[StatusCode]"), ("diagnostic_infos", "[DiagnosticInfo]")],
    "CallMethodRequest": [("object_id", "NodeId"), ("method_id", "NodeId"), ("input_arguments", "[Variant]")],
    "CallMethodResult": [("status_code", "StatusCode"), ("input_argument_results", "[StatusCode]"),
                         ("input_argument_diagnostic_infos", "[DiagnosticInfo]"), ("output_arguments", "[Variant]")],
    "CallRequest": [("header", "RequestHeader"), ("methods_to_call", "[CallMethodRequest]")],
    "CallResponse": [("header", "ResponseHeader"), ("results", "[CallMethodResult]"), ("diagnostic_infos", "[DiagnosticInfo]")],
}
ENCODING_IDS = {"WriteRequest": 673, "WriteResponse": 676, "CallRequest": 712, "CallResponse": 715}

GUARD = {"WriteRequest": "Write", "CallRequest": "Call"}
_depth = 0


@contextlib.contextmanager
def registered():
    global _depth
    if _depth == 0:
        U.STRUCTS.update(STRUCTS)
        U.ENCODING_IDS.update(ENCODING_IDS)
        U.BY_ENCODING_ID.update({v: k for k, v in ENCODING_IDS.items()})
        _client.GUARD_NAMES.update(GUARD)
    _depth += 1
    try:
        yield
    finally:
        _depth -= 1
        if _depth == 0:
            for k in STRUCTS:
                U.STRUCTS.pop(k, None)
            for k, v in ENCODING_IDS.items():
                U.ENCODING_IDS.pop(k, None)
                U.BY_ENCODING_ID.pop(v, None)
            for k in GUARD:
                _client.GUARD_NAMES.pop(k, None)


_client.STATUS_NAMES.update({0x803B0000: "Bad_NotWritable", 0x80740000: "Bad_TypeMismatch", 0x80750000: "Bad_MethodInvalid",
                             0x80760000: "Bad_ArgumentsMissing", 0x80AB0000: "Bad_InvalidArgument",
                             0x801F0000: "Bad_UserAccessDenied", 0x80E50000: "Bad_TooManyArguments",
                             0x803C0000: "Bad_OutOfRange"})
