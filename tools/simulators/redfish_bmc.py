"""A Redfish service (a server's BMC) for the connector tests and the demo (Opcare DAQ): service root, a computer
system, a chassis with sensors, a manager with an event log, and the SessionService — over HTTP or HTTPS (a
self-signed certificate, as BMCs ship with).

style="legacy": temperatures, fans, voltages and power supplies in the older Thermal and Power resources (as many
installed BMCs); style="sensors": the Sensors collection with $expand support (current Redfish); "both".
Fan 3 wears out and goes to Warning after `fan_fails_after` seconds; a log entry is added when it does.
Everything but GET, the session login (POST .../Sessions) and logout (DELETE of that session) is refused (405) and
recorded in `writes`, so tests can prove the client only reads.

    python tools/simulators/redfish_bmc.py --port 8443 --tls      # https://127.0.0.1:8443/redfish/v1/  (root / calvin)
"""
from __future__ import annotations

import argparse
import asyncio
import base64
import datetime
import json
import math
import secrets
import ssl
import tempfile
import time


def self_signed(cn: str = "bmc.opcare.local") -> tuple[str, str]:
    """-> (cert PEM path, key PEM path) of a fresh self-signed certificate."""
    from cryptography import x509
    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.asymmetric import ec
    from cryptography.x509.oid import NameOID
    key = ec.generate_private_key(ec.SECP256R1())
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, cn)])
    now = datetime.datetime.now(datetime.timezone.utc)
    cert = (x509.CertificateBuilder().subject_name(name).issuer_name(name).public_key(key.public_key())
            .serial_number(x509.random_serial_number()).not_valid_before(now - datetime.timedelta(days=1))
            .not_valid_after(now + datetime.timedelta(days=365)).sign(key, hashes.SHA256()))
    d = tempfile.mkdtemp()
    cp, kp = f"{d}/cert.pem", f"{d}/key.pem"
    open(cp, "wb").write(cert.public_bytes(serialization.Encoding.PEM))
    open(kp, "wb").write(key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()))
    return cp, kp


def iso(t: float) -> str:
    return datetime.datetime.fromtimestamp(t, datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


class RedfishBmc:
    def __init__(self, name: str = "srv-r740-07", username: str = "root", password: str = "calvin", style: str = "legacy",
                 fan_fails_after: float = 10 ** 9, t0: float | None = None, serial: str = "OPC7R4007"):
        self.name, self.username, self.password, self.style, self.serial = name, username, password, style, serial
        self.t0 = time.time() if t0 is None else t0
        self.fan_fails_after = fan_fails_after
        self.sessions: dict[str, str] = {}                 # token -> session id
        self.requests: list[tuple[str, str]] = []
        self.writes: list[str] = []
        self.logins = self.logouts = 0
        self.log = [("1", iso(self.t0 - 86400), "OK", "Event log cleared.", "Event Log"),
                    ("2", iso(self.t0 - 3600), "OK", "The system was powered on.", "System Event")]
        self.fan_logged = False
        self.server = None
        self.port = 0
        self.url = ""
        self.down = False

    # ------------------------------------------------------------ the model
    def t(self) -> float:
        return time.time() - self.t0

    def fan_failed(self) -> bool:
        failed = self.t() >= self.fan_fails_after
        if failed and not self.fan_logged:
            self.fan_logged = True
            self.log.append((str(len(self.log) + 1), iso(time.time()), "Warning", "Fan 3 speed is below the lower warning threshold.", "Fan"))
        return failed

    def readings(self) -> dict:
        t = self.t()
        fan3 = 1800 if self.fan_failed() else 7200 + int(200 * math.sin(t / 7))
        return {"cpu1": round(52 + 6 * math.sin(t / 30), 1), "cpu2": round(49 + 5 * math.sin(t / 33), 1), "inlet": round(23.5 + 0.8 * math.sin(t / 90), 1),
                "exhaust": round(38 + 2 * math.sin(t / 40), 1), "fans": [7440 + int(150 * math.sin(t / 5 + i)) for i in range(2)] + [fan3, 7320],
                "psu": [round(212 + 15 * math.sin(t / 20), 1), round(208 + 15 * math.sin(t / 20 + 1), 1)], "v12": round(12.08 + 0.03 * math.sin(t / 9), 2),
                "power": int(420 + 30 * math.sin(t / 20))}

    def resources(self) -> dict[str, dict]:
        r = self.readings()
        fan_bad = self.fan_failed()
        C, S, M = "/redfish/v1/Chassis/System.Embedded.1", "/redfish/v1/Systems/System.Embedded.1", "/redfish/v1/Managers/iDRAC.Embedded.1"
        ok = {"State": "Enabled", "Health": "OK"}
        out = {
            "/redfish/v1": {"@odata.id": "/redfish/v1", "@odata.type": "#ServiceRoot.v1_15_0.ServiceRoot", "Id": "RootService", "Name": "Root Service",
                            "RedfishVersion": "1.17.0", "Vendor": "Opcare (simulated)", "Product": "Opcare BMC simulator",
                            "Systems": {"@odata.id": "/redfish/v1/Systems"}, "Chassis": {"@odata.id": "/redfish/v1/Chassis"},
                            "Managers": {"@odata.id": "/redfish/v1/Managers"}, "SessionService": {"@odata.id": "/redfish/v1/SessionService"},
                            "Links": {"Sessions": {"@odata.id": "/redfish/v1/SessionService/Sessions"}},
                            "ProtocolFeaturesSupported": {"ExpandQuery": {"Levels": self.style != "legacy", "MaxLevels": 1, "NoLinks": False, "Links": False}}},
            "/redfish/v1/Systems": {"@odata.id": "/redfish/v1/Systems", "Name": "Computer System Collection", "Members@odata.count": 1, "Members": [{"@odata.id": S}]},
            S: {"@odata.id": S, "@odata.type": "#ComputerSystem.v1_20_0.ComputerSystem", "Id": "System.Embedded.1", "Name": self.name,
                "Manufacturer": "Opcare", "Model": "OPC R740 (simulated)", "SerialNumber": self.serial, "BiosVersion": "2.19.1", "PowerState": "On",
                "Status": {"State": "Enabled", "Health": "OK", "HealthRollup": "Warning" if fan_bad else "OK"},
                "LogServices": {"@odata.id": S + "/LogServices"}, "Links": {"Chassis": [{"@odata.id": C}]}},
            S + "/LogServices": {"@odata.id": S + "/LogServices", "Members": []},
            "/redfish/v1/Chassis": {"@odata.id": "/redfish/v1/Chassis", "Name": "Chassis Collection", "Members@odata.count": 1, "Members": [{"@odata.id": C}]},
            C: {"@odata.id": C, "@odata.type": "#Chassis.v1_23_0.Chassis", "Id": "System.Embedded.1", "Name": "Computer System Chassis",
                "ChassisType": "RackMount", "Model": "OPC R740", "PowerState": "On", "Status": {"State": "Enabled", "Health": "Warning" if fan_bad else "OK"}},
            "/redfish/v1/Managers": {"@odata.id": "/redfish/v1/Managers", "Members@odata.count": 1, "Members": [{"@odata.id": M}]},
            M: {"@odata.id": M, "@odata.type": "#Manager.v1_17_0.Manager", "Id": "iDRAC.Embedded.1", "Name": "Manager", "ManagerType": "BMC",
                "FirmwareVersion": "7.10.30.00", "Status": ok, "LogServices": {"@odata.id": M + "/LogServices"}},
            M + "/LogServices": {"@odata.id": M + "/LogServices", "Members": [{"@odata.id": M + "/LogServices/Sel"}]},
            M + "/LogServices/Sel": {"@odata.id": M + "/LogServices/Sel", "Id": "Sel", "Name": "SEL Log", "Entries": {"@odata.id": M + "/LogServices/Sel/Entries"}},
            M + "/LogServices/Sel/Entries": {"@odata.id": M + "/LogServices/Sel/Entries", "Name": "Log Entry Collection",
                                             "Members@odata.count": len(self.log),
                                             "Members": [{"@odata.id": f"{M}/LogServices/Sel/Entries/{i}", "Id": i, "Created": c, "Severity": sev,
                                                          "Message": msg, "EntryType": "SEL", "SensorType": st, "Name": "Log Entry"}
                                                         for i, c, sev, msg, st in self.log]},
            "/redfish/v1/SessionService": {"@odata.id": "/redfish/v1/SessionService", "SessionTimeout": 1800,
                                           "Sessions": {"@odata.id": "/redfish/v1/SessionService/Sessions"}},
            "/redfish/v1/SessionService/Sessions": {"@odata.id": "/redfish/v1/SessionService/Sessions",
                                                    "Members": [{"@odata.id": f"/redfish/v1/SessionService/Sessions/{i}"} for i in self.sessions.values()]},
        }
        temps = [("CPU1 Temp", "CPU1Temp", r["cpu1"], 85, 95, "CPU"), ("CPU2 Temp", "CPU2Temp", r["cpu2"], 85, 95, "CPU"),
                 ("System Board Inlet Temp", "InletTemp", r["inlet"], 38, 42, "Intake"), ("System Board Exhaust Temp", "ExhaustTemp", r["exhaust"], 70, 75, "Exhaust")]
        fans = [(f"Fan {i + 1}", f"Fan{i + 1}", rpm, "Warning" if (i == 2 and fan_bad) else "OK") for i, rpm in enumerate(r["fans"])]
        if self.style in ("legacy", "both"):
            out[C]["Thermal"] = {"@odata.id": C + "/Thermal"}
            out[C]["Power"] = {"@odata.id": C + "/Power"}
            out[C + "/Thermal"] = {"@odata.id": C + "/Thermal", "@odata.type": "#Thermal.v1_7_0.Thermal", "Id": "Thermal", "Name": "Thermal",
                                   "Temperatures": [{"MemberId": mid, "Name": n, "ReadingCelsius": v, "UpperThresholdNonCritical": w,
                                                     "UpperThresholdCritical": c, "Status": ok, "PhysicalContext": pc} for n, mid, v, w, c, pc in temps],
                                   "Fans": [{"MemberId": mid, "Name": n, "Reading": rpm, "ReadingUnits": "RPM", "LowerThresholdCritical": 600,
                                             "LowerThresholdNonCritical": 2400, "Status": {"State": "Enabled", "Health": h}} for n, mid, rpm, h in fans]}
            out[C + "/Power"] = {"@odata.id": C + "/Power", "@odata.type": "#Power.v1_7_0.Power", "Id": "Power", "Name": "Power",
                                 "PowerControl": [{"MemberId": "0", "Name": "System Power Control", "PowerConsumedWatts": r["power"],
                                                   "PowerCapacityWatts": 1100, "Status": ok}],
                                 "Voltages": [{"MemberId": "0", "Name": "PS1 Voltage 12V", "ReadingVolts": r["v12"], "Status": ok}],
                                 "PowerSupplies": [{"MemberId": str(i), "Name": f"PS{i + 1} Status", "PowerOutputWatts": w, "LineInputVoltage": 230,
                                                    "PowerCapacityWatts": 750, "Status": ok} for i, w in enumerate(r["psu"])]}
        if self.style in ("sensors", "both"):
            out[C]["Sensors"] = {"@odata.id": C + "/Sensors"}
            sens = [(sid, n, v, "Cel", "Temperature", {"UpperCaution": {"Reading": w}, "UpperCritical": {"Reading": c}}, "OK") for n, sid, v, w, c, _ in temps]
            sens += [(sid, n, rpm, "RPM", "Rotational", {"LowerCaution": {"Reading": 2400}, "LowerCritical": {"Reading": 600}}, h) for n, sid, rpm, h in fans]
            sens += [("TotalPower", "Total Power", r["power"], "W", "Power", {}, "OK"), ("PS1Voltage", "PS1 Voltage 12V", r["v12"], "V", "Voltage", {}, "OK")]
            members = []
            for sid, n, v, u, rt, th, h in sens:
                d = {"@odata.id": f"{C}/Sensors/{sid}", "@odata.type": "#Sensor.v1_7_0.Sensor", "Id": sid, "Name": n, "Reading": v, "ReadingUnits": u,
                     "ReadingType": rt, "Thresholds": th, "Status": {"State": "Enabled", "Health": h}}
                out[d["@odata.id"]] = d
                members.append(d)
            out[C + "/Sensors"] = {"@odata.id": C + "/Sensors", "Name": "Sensors", "Members@odata.count": len(members),
                                   "Members": [{"@odata.id": m["@odata.id"]} for m in members], "__expanded__": members}
        return out

    # ------------------------------------------------------------ HTTP
    def _auth(self, h: dict) -> bool:
        tok = h.get("x-auth-token")
        if tok and tok in self.sessions:
            return True
        return h.get("authorization") == "Basic " + base64.b64encode(f"{self.username}:{self.password}".encode()).decode()

    async def _conn(self, r: asyncio.StreamReader, w: asyncio.StreamWriter) -> None:
        try:
            line = (await r.readline()).decode("latin-1")
            if not line.strip():                    # a connection closed (or a TLS close) before any request: not a request
                return
            h = {}
            while True:
                x = await r.readline()
                if x in (b"\r\n", b"\n", b""):
                    break
                k, _, v = x.decode("latin-1").partition(":")
                h[k.strip().lower()] = v.strip()
            body = await r.readexactly(int(h["content-length"])) if "content-length" in h else b""
            method, target, _ = (line.split(" ", 2) + ["", ""])[:3]
            path, _, qs = target.partition("?")
            path = path.rstrip("/") or "/"
            self.requests.append((method, target))
            if self.down:
                return
            if method == "POST" and path == "/redfish/v1/SessionService/Sessions":
                try:
                    cred = json.loads(body)
                except ValueError:
                    cred = {}
                if cred.get("UserName") != self.username or cred.get("Password") != self.password:
                    return self._send(w, 401, {"error": {"code": "Base.1.8.NoValidSession", "message": "Invalid credentials"}})
                tok, sid = secrets.token_hex(16), str(len(self.sessions) + self.logins + 1)
                self.sessions[tok] = sid
                self.logins += 1
                loc = f"/redfish/v1/SessionService/Sessions/{sid}"
                return self._send(w, 201, {"@odata.id": loc, "Id": sid, "UserName": self.username}, {"X-Auth-Token": tok, "Location": loc})
            if method == "DELETE" and path.startswith("/redfish/v1/SessionService/Sessions/"):
                tok = h.get("x-auth-token")
                if tok in self.sessions and path.endswith("/" + self.sessions[tok]):
                    del self.sessions[tok]
                    self.logouts += 1
                    return self._send(w, 204, None)
                self.writes.append(f"{method} {target}")
                return self._send(w, 401, {"error": {"message": "not your session"}})
            if method != "GET":
                self.writes.append(f"{method} {target}")
                return self._send(w, 405, {"error": {"code": "Base.1.8.OperationNotAllowed", "message": "read-only simulator"}}, {"Allow": "GET"})
            if path == "/redfish/v1":
                return self._send(w, 200, self.resources()["/redfish/v1"])          # the service root needs no authentication
            if not self._auth(h):
                return self._send(w, 401, {"error": {"code": "Base.1.8.NoValidSession", "message": "authentication required"}},
                                  {"WWW-Authenticate": 'Basic realm="Redfish"'})
            res = self.resources().get(path)
            if res is None:
                return self._send(w, 404, {"error": {"code": "Base.1.8.ResourceMissingAtURI", "message": f"{path} not found"}})
            res = dict(res)
            exp = res.pop("__expanded__", None)
            if exp is not None and "$expand" in qs:
                res["Members"] = exp
            self._send(w, 200, res)
        except (ConnectionError, asyncio.IncompleteReadError, ssl.SSLError):
            pass
        finally:
            try:
                await w.drain()
            except (ConnectionError, ssl.SSLError):
                pass
            w.close()

    @staticmethod
    def _send(w, status: int, doc, headers: dict | None = None) -> None:
        body = b"" if doc is None else json.dumps(doc).encode()
        reason = {200: "OK", 201: "Created", 204: "No Content", 401: "Unauthorized", 404: "Not Found", 405: "Method Not Allowed"}[status]
        head = f"HTTP/1.1 {status} {reason}\r\nContent-Length: {len(body)}\r\nConnection: close\r\nOData-Version: 4.0\r\n" + \
               ("Content-Type: application/json; charset=utf-8\r\n" if body else "") + "".join(f"{k}: {v}\r\n" for k, v in (headers or {}).items()) + "\r\n"
        w.write(head.encode("latin-1") + body)

    async def start(self, host: str = "127.0.0.1", port: int = 0, tls: bool = False) -> "RedfishBmc":
        ctx = None
        if tls:
            ctx = ssl.create_default_context(ssl.Purpose.CLIENT_AUTH)
            ctx.load_cert_chain(*self_signed())
        self.server = await asyncio.start_server(self._conn, host, port, ssl=ctx)
        self.port = self.server.sockets[0].getsockname()[1]
        self.url = f"{'https' if tls else 'http'}://{host}:{self.port}"
        return self

    def stop(self) -> None:
        if self.server:
            self.server.close()


async def _main(port: int, tls: bool, style: str) -> None:
    b = await RedfishBmc(style=style).start("0.0.0.0", port, tls)
    print(f"Redfish BMC on {b.url.replace('0.0.0.0', '127.0.0.1')}/redfish/v1/ (root / calvin)")
    await asyncio.Event().wait()


if __name__ == "__main__":
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--port", type=int, default=8443)
    ap.add_argument("--tls", action="store_true")
    ap.add_argument("--style", choices=["legacy", "sensors", "both"], default="legacy")
    a = ap.parse_args()
    asyncio.run(_main(a.port, a.tls, a.style))
