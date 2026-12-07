"""OCPP-J message handling for the read-only proxy (Opcare's own code): RPC framing (OCPP-J: CALL / CALLRESULT /
CALLERROR) and a ChargerState that follows one charge point's messages in both directions — OCPP 1.6J and 2.0.1 —
and turns them into values: boot information, connector / EVSE status and error code, charging state, transactions
and meter values (measurand, phase, location; units normalised to Wh, W, A, V, var, varh, Hz, %, °C).

Nothing here builds a message: the proxy forwards the original frames unchanged (spec 12 rule 8).
"""
from __future__ import annotations

import datetime as dt
import json
from dataclasses import dataclass, field

CALL, RESULT, ERROR = 2, 3, 4
VERSIONS = {"ocpp1.6": "1.6", "ocpp2.0.1": "2.0.1"}
SUBPROTOCOLS = ("ocpp2.0.1", "ocpp1.6")

# unit -> (base unit, factor). OCPP 1.6 UnitOfMeasure values and 2.0.1 unitOfMeasure.unit (with a 10^multiplier)
UNITS = {"Wh": ("Wh", 1), "kWh": ("Wh", 1000), "varh": ("varh", 1), "kvarh": ("varh", 1000), "W": ("W", 1), "kW": ("W", 1000),
         "VA": ("VA", 1), "kVA": ("VA", 1000), "var": ("var", 1), "kvar": ("var", 1000), "A": ("A", 1), "V": ("V", 1),
         "Celsius": ("°C", 1), "Fahrenheit": ("°F", 1), "K": ("K", 1), "Percent": ("%", 1), "Hz": ("Hz", 1), "deg": ("°", 1)}
DEFAULT_UNIT = {"Energy": "Wh", "Power": "W", "Current": "A", "Voltage": "V", "Frequency": "Hz", "SoC": "Percent",
                "Temperature": "Celsius", "RPM": "", "Power.Factor": ""}
MEASURANDS = ["Energy.Active.Import.Register", "Energy.Active.Export.Register", "Energy.Reactive.Import.Register", "Energy.Reactive.Export.Register",
              "Energy.Active.Import.Interval", "Energy.Active.Export.Interval", "Energy.Active.Net", "Energy.Apparent.Net",
              "Power.Active.Import", "Power.Active.Export", "Power.Reactive.Import", "Power.Reactive.Export", "Power.Offered", "Power.Factor",
              "Current.Import", "Current.Export", "Current.Offered", "Voltage", "Frequency", "SoC", "Temperature", "RPM",
              "Display.PresentSOC", "Display.MinimumSOC", "Display.TargetSOC", "Display.MaximumSOC", "Display.RemainingTimeMin",
              "Display.RemainingTimeBulk", "Display.RemainingTimeFull", "Energy.Apparent.Import", "Energy.Apparent.Export"]
FIELDS = {"status": ("Status", "string"), "error_code": ("Error code", "string"), "charging": ("Charging", "bool"),
          "transaction_id": ("Transaction ID", "string"), "session_energy": ("Energy of the current / last session", "float"),
          "session_duration": ("Duration of the current / last session", "float"), "online": ("Connected", "bool"),
          "vendor": ("Vendor", "string"), "model": ("Model", "string"), "serial": ("Serial number", "string"), "firmware": ("Firmware", "string"),
          "boot_reason": ("Last boot reason (2.0.1)", "string")}
STATION_FIELDS = {"online", "vendor", "model", "serial", "firmware", "boot_reason"}
FIELD_UNITS = {"session_energy": "Wh", "session_duration": "s"}
# requests the CSMS sends that change a charger or a session: reported as events (the proxy forwards them unchanged)
CSMS_CHANGES = {"RemoteStartTransaction", "RemoteStopTransaction", "RequestStartTransaction", "RequestStopTransaction", "Reset", "ChangeConfiguration",
                "SetVariables", "ChangeAvailability", "UnlockConnector", "UpdateFirmware", "SetChargingProfile", "ClearChargingProfile",
                "ClearCache", "SendLocalList", "ReserveNow", "CancelReservation", "TriggerMessage", "SetNetworkProfile", "InstallCertificate",
                "DeleteCertificate", "CertificateSigned", "SetMonitoringBase", "SetVariableMonitoring", "DataTransfer"}


class OcppError(ValueError):
    pass


def parse(text: str) -> tuple:
    """An OCPP-J frame -> (CALL, id, action, payload) | (RESULT, id, payload) | (ERROR, id, code, description, details)."""
    try:
        m = json.loads(text)
    except (TypeError, ValueError) as exc:
        raise OcppError(f"not JSON: {exc}") from None
    if not isinstance(m, list) or len(m) < 3 or m[0] not in (CALL, RESULT, ERROR) or not isinstance(m[1], str):
        raise OcppError("not an OCPP-J message")
    if m[0] == CALL:
        if len(m) != 4 or not isinstance(m[2], str) or not isinstance(m[3], dict):
            raise OcppError("malformed CALL")
        return CALL, m[1], m[2], m[3]
    if m[0] == RESULT:
        if not isinstance(m[2], dict):
            raise OcppError("malformed CALLRESULT")
        return RESULT, m[1], m[2]
    return ERROR, m[1], m[2] if len(m) > 2 else "", m[3] if len(m) > 3 else "", m[4] if len(m) > 4 else {}


def parse_time(s) -> dt.datetime | None:
    if not isinstance(s, str):
        return None
    try:
        t = dt.datetime.fromisoformat(s.replace("Z", "+00:00"))
    except ValueError:
        return None
    return t if t.tzinfo else t.replace(tzinfo=dt.timezone.utc)


def iso(t: dt.datetime) -> str:
    return t.astimezone(dt.timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z")


def sampled(version: str, sv: dict) -> tuple[str, str | None, str, float, str] | None:
    """One sampledValue -> (measurand, phase, location, value in base units, unit); None if not numeric."""
    measurand = sv.get("measurand") or "Energy.Active.Import.Register"
    raw = sv.get("value")
    if version == "1.6" and sv.get("format") == "SignedData":
        return None
    try:
        v = float(raw)
    except (TypeError, ValueError):
        return None
    if version == "1.6":
        unit = sv.get("unit") or DEFAULT_UNIT.get(measurand, DEFAULT_UNIT.get(measurand.split(".")[0], ""))
        mult = 0
    else:
        um = sv.get("unitOfMeasure") or {}
        unit = um.get("unit") or DEFAULT_UNIT.get(measurand, DEFAULT_UNIT.get(measurand.split(".")[0], ""))
        mult = int(um.get("multiplier") or 0)
    base, factor = UNITS.get(unit, (unit, 1))
    return measurand, sv.get("phase"), sv.get("location") or "Outlet", v * factor * 10 ** mult, base


@dataclass
class Sample:
    value: object
    ts: str
    unit: str = ""
    record: bool = False


@dataclass
class ChargerState:
    """What one charge point has told (and been told) so far. update_* return the changed keys:
    (connector, key) with key = a FIELDS name or ('m', measurand, phase, location)."""
    version: str = "1.6"
    boot: dict = field(default_factory=dict)
    values: dict = field(default_factory=dict)            # (connector, key) -> Sample
    pending: dict = field(default_factory=dict)           # message id -> (action, payload, connector) of calls in flight
    tx: dict = field(default_factory=dict)                # connector -> {"id", "start_wh", "start", "active"}
    tx_conn: dict = field(default_factory=dict)           # transaction id -> connector
    actions: dict = field(default_factory=dict)           # action -> count, both directions
    connectors: set = field(default_factory=set)

    def _set(self, out: list, conn: int, key, value, ts: str, unit: str = "", record: bool = False) -> None:
        self.values[(conn, key)] = Sample(value, ts, unit, record)
        self.connectors.add(conn)
        out.append((conn, key))

    # ---------------------------------------------------------------- charger -> CSMS
    def from_charger(self, frame: tuple, now: str) -> tuple[list, list]:
        """A frame the charger sent. Returns (changed keys, events [(type, severity, message, attrs)])."""
        out, events = [], []
        if frame[0] == CALL:
            _, mid, action, p = frame
            self.actions[action] = self.actions.get(action, 0) + 1
            self.pending[mid] = (action, p)
            getattr(self, f"_c_{action}", lambda *a: None)(p, now, out, events)
        elif frame[0] in (RESULT, ERROR):
            self.pending.pop(frame[1], None)                      # the charger answered a CSMS request
        return out, events

    def from_csms(self, frame: tuple, now: str) -> tuple[list, list]:
        out, events = [], []
        if frame[0] == CALL:
            _, mid, action, p = frame
            self.actions[f"csms:{action}"] = self.actions.get(f"csms:{action}", 0) + 1
            if action in CSMS_CHANGES:
                attrs = {"action": action}
                for k in ("connectorId", "evseId", "type", "requestedMessage"):
                    if isinstance(p.get(k), (int, str)):
                        attrs[k] = p[k]
                if action == "ChangeConfiguration" and isinstance(p.get("key"), str):
                    attrs["key"] = p["key"]                       # the value is not reported (it may be a password)
                events.append(("ocpp.csms_request", "info", f"The central system sent {action}", attrs))
            return out, events
        call = self.pending.pop(frame[1], None)
        if call is None:
            return out, events
        action, req = call
        if frame[0] == ERROR:
            events.append(("ocpp.call_error", "low", f"The central system answered {action} with {frame[2]}", {"action": action, "code": frame[2]}))
            return out, events
        getattr(self, f"_r_{action}", lambda *a: None)(req, frame[2], now, out, events)
        return out, events

    # ---------------------------------------------------------------- 1.6 and 2.0.1 requests from the charger
    def _c_BootNotification(self, p: dict, now: str, out: list, events: list) -> None:
        cs = p.get("chargingStation") if self.version != "1.6" else None
        info = {"vendor": (cs or {}).get("vendorName") if cs else p.get("chargePointVendor"),
                "model": (cs or {}).get("model") if cs else p.get("chargePointModel"),
                "serial": (cs or {}).get("serialNumber") if cs else p.get("chargePointSerialNumber") or p.get("chargeBoxSerialNumber"),
                "firmware": (cs or {}).get("firmwareVersion") if cs else p.get("firmwareVersion")}
        if self.version != "1.6":
            info["boot_reason"] = p.get("reason")
        for k, v in info.items():
            if v is not None:
                self.boot[k] = v
                self._set(out, 0, k, v, now)
        events.append(("ocpp.boot", "info", f"Boot notification: {info.get('vendor')} {info.get('model')} firmware {info.get('firmware')}",
                       {k: v for k, v in info.items() if v is not None}))

    def _c_StatusNotification(self, p: dict, now: str, out: list, events: list) -> None:
        ts = iso(parse_time(p.get("timestamp")) or parse_time(now))
        if self.version == "1.6":
            conn, status, err = int(p.get("connectorId", 0)), p.get("status"), p.get("errorCode")
            info = p.get("info") or p.get("vendorErrorCode")
        else:
            conn, status, err, info = int(p.get("evseId", 0)), p.get("connectorStatus"), None, None
        prev = self.values.get((conn, "status"))
        if status is not None:
            self._set(out, conn, "status", status, ts)
        if err is not None:
            self._set(out, conn, "error_code", err, ts)
        if self.version == "1.6" and status is not None:
            self._set(out, conn, "charging", status == "Charging", ts)
        if status == "Faulted" and (prev is None or prev.value != "Faulted"):
            events.append(("ocpp.fault", "high", f"Connector {conn} faulted{': ' + err if err and err != 'NoError' else ''}{' (' + str(info) + ')' if info else ''}",
                           {"connector": conn, **({"error_code": err} if err else {})}))

    def _meter(self, conn: int, mvs, out: list, record: bool = True) -> None:
        for mv in mvs if isinstance(mvs, list) else []:
            t = parse_time(mv.get("timestamp"))
            ts = iso(t) if t else None
            for sv in mv.get("sampledValue") or []:
                s = sampled(self.version, sv)
                if s is None or ts is None:
                    continue
                m, ph, loc, v, unit = s
                key = ("m", m, ph, loc)
                prev = self.values.get((conn, key))
                if prev is None or prev.ts <= ts:
                    self._set(out, conn, key, v, ts, unit, record)
                if m == "Energy.Active.Import.Register" and ph is None and loc == "Outlet":
                    self._session_energy(conn, v, ts, out)

    def _session_energy(self, conn: int, wh: float, ts: str, out: list) -> None:
        t = self.tx.get(conn)
        if t and t.get("start_wh") is not None and t.get("active"):
            self._set(out, conn, "session_energy", max(0.0, wh - t["start_wh"]), ts, "Wh", True)
            st = parse_time(t.get("start"))
            if st:
                self._set(out, conn, "session_duration", max(0.0, (parse_time(ts) - st).total_seconds()), ts, "s", True)

    def _c_MeterValues(self, p: dict, now: str, out: list, events: list) -> None:
        conn = int(p.get("connectorId" if self.version == "1.6" else "evseId", 0))
        self._meter(conn, p.get("meterValue"), out)

    def _c_StartTransaction(self, p: dict, now: str, out: list, events: list) -> None:   # 1.6: the id comes in the answer
        conn = int(p.get("connectorId", 1))
        ts = iso(parse_time(p.get("timestamp")) or parse_time(now))
        self.tx[conn] = {"id": None, "start_wh": float(p.get("meterStart", 0)), "start": ts, "active": True}
        self._set(out, conn, "session_energy", 0.0, ts, "Wh", True)
        self._set(out, conn, "session_duration", 0.0, ts, "s", True)

    def _r_StartTransaction(self, req: dict, res: dict, now: str, out: list, events: list) -> None:
        conn = int(req.get("connectorId", 1))
        tid = res.get("transactionId")
        accepted = (res.get("idTagInfo") or {}).get("status") == "Accepted"
        t = self.tx.setdefault(conn, {"start_wh": float(req.get("meterStart", 0)), "start": iso(parse_time(req.get("timestamp")) or parse_time(now))})
        t["id"] = str(tid) if tid is not None else None
        t["active"] = accepted
        if tid is not None:
            self.tx_conn[str(tid)] = conn
            self._set(out, conn, "transaction_id", str(tid), t["start"])
        events.append(("ocpp.transaction_started" if accepted else "ocpp.transaction_refused", "info" if accepted else "low",
                       f"Transaction {tid} {'started' if accepted else 'refused by the central system'} on connector {conn}",
                       {"connector": conn, "transaction_id": str(tid), "meter_start_wh": t["start_wh"]}))   # no idTag (personal data)

    def _c_StopTransaction(self, p: dict, now: str, out: list, events: list) -> None:
        tid = str(p.get("transactionId"))
        conn = self.tx_conn.get(tid) or next((c for c, t in self.tx.items() if t.get("id") == tid), None) or 1
        ts = iso(parse_time(p.get("timestamp")) or parse_time(now))
        for td in p.get("transactionData") or []:
            self._meter(conn, [td], out)
        t = self.tx.get(conn) or {}
        if p.get("meterStop") is not None:
            self._session_energy(conn, float(p["meterStop"]), ts, out)
        t["active"] = False
        self._set(out, conn, "charging", False, ts)
        e = self.values.get((conn, "session_energy"))
        events.append(("ocpp.transaction_ended", "info", f"Transaction {tid} ended on connector {conn}{': ' + p['reason'] if p.get('reason') else ''}",
                       {"connector": conn, "transaction_id": tid, **({"energy_wh": e.value} if e else {}), **({"reason": p["reason"]} if p.get("reason") else {})}))

    def _c_TransactionEvent(self, p: dict, now: str, out: list, events: list) -> None:      # 2.0.1
        info = p.get("transactionInfo") or {}
        tid = str(info.get("transactionId"))
        evse = p.get("evse") or {}
        conn = int(evse.get("id") or self.tx_conn.get(tid) or 1)
        ts = iso(parse_time(p.get("timestamp")) or parse_time(now))
        kind = p.get("eventType")
        if kind == "Started" or conn not in self.tx or self.tx[conn].get("id") != tid:
            start_wh = None
            for mv in p.get("meterValue") or []:
                for sv in mv.get("sampledValue") or []:
                    s = sampled("2.0.1", sv)
                    if s and s[0] == "Energy.Active.Import.Register" and s[1] is None:
                        start_wh = s[3]
            self.tx[conn] = {"id": tid, "start_wh": start_wh, "start": ts, "active": True}
            self.tx_conn[tid] = conn
            self._set(out, conn, "transaction_id", tid, ts)
            self._set(out, conn, "session_energy", 0.0, ts, "Wh", True)
            self._set(out, conn, "session_duration", 0.0, ts, "s", True)
            if kind == "Started":
                events.append(("ocpp.transaction_started", "info", f"Transaction {tid} started on EVSE {conn}",
                               {"connector": conn, "transaction_id": tid, "trigger": p.get("triggerReason")}))
        t = self.tx[conn]
        if t.get("start_wh") is None:
            for mv in p.get("meterValue") or []:
                for sv in mv.get("sampledValue") or []:
                    s = sampled("2.0.1", sv)
                    if s and s[0] == "Energy.Active.Import.Register" and s[1] is None:
                        t["start_wh"] = s[3]
        self._meter(conn, p.get("meterValue"), out)
        if "chargingState" in info:
            self._set(out, conn, "charging", info["chargingState"] == "Charging", ts)
        if kind == "Ended":
            t["active"] = False
            self._set(out, conn, "charging", False, ts)
            e = self.values.get((conn, "session_energy"))
            events.append(("ocpp.transaction_ended", "info", f"Transaction {tid} ended on EVSE {conn}{': ' + info['stoppedReason'] if info.get('stoppedReason') else ''}",
                           {"connector": conn, "transaction_id": tid, **({"energy_wh": e.value} if e else {}),
                            **({"reason": info["stoppedReason"]} if info.get("stoppedReason") else {})}))

    def _c_NotifyEvent(self, p: dict, now: str, out: list, events: list) -> None:          # 2.0.1 problems and monitoring
        for ev in p.get("eventData") or []:
            if ev.get("trigger") == "Alerting" or ev.get("eventNotificationType") == "HardWiredNotification" or "Problem" in str(ev.get("variable", {}).get("name", "")):
                comp, var = (ev.get("component") or {}).get("name", "?"), (ev.get("variable") or {}).get("name", "?")
                events.append(("ocpp.notify_event", "medium" if ev.get("cleared") is not True else "info",
                               f"{comp}.{var} = {ev.get('actualValue')}{' (cleared)' if ev.get('cleared') else ''}",
                               {"component": comp, "variable": var, "value": str(ev.get("actualValue"))[:200]}))

    def _c_FirmwareStatusNotification(self, p: dict, now: str, out: list, events: list) -> None:
        events.append(("ocpp.firmware_status", "info", f"Firmware status: {p.get('status')}", {"status": p.get("status")}))


def measurand_label(m: str, phase, loc) -> str:
    return m + (f" · {phase}" if phase else "") + (f" · {loc}" if loc and loc != "Outlet" else "")
