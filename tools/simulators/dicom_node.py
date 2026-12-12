"""Simulated DICOM nodes for tests and the demo:

- `Pacs`: a PACS / RIS answering associations as SCP — Verification, Study Root and Patient Root C-FIND (STUDY and
  SERIES levels) and Modality Worklist C-FIND — from an in-memory list of studies and scheduled procedure steps with
  made-up patients (to prove the connector never asks for or publishes them). It records every DIMSE command received.
- `send_images()`: a modality (storage SCU) that sends synthetic images to a storage receiver.

Run on its own:  python tools/simulators/dicom_node.py --port 11113 [--ae OPCARE_PACS]
"""
from __future__ import annotations

import argparse
import asyncio
import fnmatch
import pathlib
import random
import struct
import sys
from datetime import datetime, timedelta, timezone

HERE = pathlib.Path(__file__).resolve().parent
for p in (HERE.parents[1] / "connectors" / "dicom", HERE.parents[1] / "connectors" / "sdk-python"):
    if str(p) not in sys.path:
        sys.path.insert(0, str(p))

from dicom_connector import dataset as D  # noqa: E402
from dicom_connector.ul import (C_CANCEL, C_ECHO, C_FIND, C_STORE, PATIENT_ROOT_FIND, RSP, STUDY_ROOT_FIND, VERIFICATION,  # noqa: E402
                                WORKLIST_FIND, DimseError, Link, ReleaseRequested, assoc_ac, associate, parse_assoc)

N = D.NAMES
CT_IMAGE, MR_IMAGE, CR_IMAGE, US_IMAGE = "1.2.840.10008.5.1.4.1.1.2", "1.2.840.10008.5.1.4.1.1.4", "1.2.840.10008.5.1.4.1.1.1", "1.2.840.10008.5.1.4.1.1.6.1"
SOP_OF = {"CT": CT_IMAGE, "MR": MR_IMAGE, "CR": CR_IMAGE, "US": US_IMAGE}
ROOT = "1.2.826.0.1.3680043.10.1374.9"
FIRST = ["AHMED", "SARA", "OMAR", "MONA", "YOUSSEF", "LAILA", "KARIM", "NOUR"]
LAST = ["HASSAN", "FARID", "SALEH", "NASSER", "GAMAL", "ADEL"]


def utcnow() -> datetime:
    """The simulator keeps its dates in UTC (the connector's default time_zone)."""
    return datetime.now(timezone.utc).replace(tzinfo=None)


def uid(*parts) -> str:
    return ".".join([ROOT, *[str(p) for p in parts]])


def make_studies(today: datetime, n_days: int = 3, seed: int = 7) -> list[dict]:
    rnd = random.Random(seed)
    studies = []
    k = 0
    for day in range(n_days):
        date = (today - timedelta(days=day)).strftime("%Y%m%d")
        for mod, count in (("CT", 6), ("MR", 4), ("CR", 9), ("US", 3)):
            for _ in range(count - day):
                k += 1
                if day:
                    when = f"{rnd.randint(7, 18):02d}{rnd.randint(0, 59):02d}{rnd.randint(0, 59):02d}"
                else:                                          # earlier today, never in the future
                    since = today.hour * 60 + today.minute
                    t = today - timedelta(minutes=rnd.randint(min(20, since), max(min(20, since), min(600, since))))
                    when = t.strftime("%H%M%S")
                series = []
                for s in range(rnd.randint(1, 3)):
                    series.append({"uid": uid(k, s + 1), "modality": mod, "instances": rnd.randint(1, 120), "number": s + 1})
                studies.append({"uid": uid(k), "date": date, "time": when,
                                "modalities": [mod] + (["SR"] if rnd.random() < 0.2 else []), "series": series,
                                "station": f"{mod}0{rnd.randint(1, 2)}", "description": f"{mod} examination",
                                "patient": f"{rnd.choice(LAST)}^{rnd.choice(FIRST)}", "patient_id": f"P{rnd.randint(100000, 999999)}",
                                "accession": f"A{k:06d}"})
    return studies


def make_worklist(today: datetime, seed: int = 11) -> list[dict]:
    rnd = random.Random(seed)
    out = []
    for i, (mod, ae) in enumerate([("CT", "CT01")] * 5 + [("CT", "CT02")] * 3 + [("MR", "MR01")] * 4 + [("US", "US01")] * 2):
        out.append({"modality": mod, "station_ae": ae, "date": today.strftime("%Y%m%d"), "time": f"{8 + i // 2:02d}{(i % 2) * 30:02d}00",
                    "status": "SCHEDULED", "patient": f"{rnd.choice(LAST)}^{rnd.choice(FIRST)}", "patient_id": f"P{rnd.randint(100000, 999999)}",
                    "description": f"{mod} scheduled exam", "station_name": f"{ae}-ROOM"})
    return out


def _match(value: str, key) -> bool:
    """DICOM matching: empty = universal; '*' / '?' wildcards; 'A-B' date / time ranges; multi-value contains."""
    if key in (None, "", b""):
        return True
    key = str(key)
    if isinstance(value, list):
        return any(_match(v, key) for v in value)
    value = str(value)
    if "-" in key and key.replace("-", "").isdigit():
        lo, _, hi = key.partition("-")
        return (not lo or value >= lo) and (not hi or value <= hi)
    if "*" in key or "?" in key:
        return fnmatch.fnmatchcase(value, key)
    return value == key


class Pacs:
    def __init__(self, host: str = "127.0.0.1", port: int = 0, ae_title: str = "OPCARE_PACS", *, today: datetime | None = None,
                 worklist: bool = True, allowed_calling: set | None = None):
        self.host, self.port, self.ae_title = host, port, ae_title
        self.today = today or utcnow()
        self.studies = make_studies(self.today)
        self.worklist = make_worklist(self.today)
        self.worklist_enabled = worklist
        self.allowed_calling = allowed_calling
        self.server = None
        self.commands: list[str] = []                 # DIMSE commands received: C-ECHO-RQ, C-FIND-RQ, C-CANCEL-RQ, ...
        self.identifiers: list[dict] = []             # every C-FIND identifier received (decoded)
        self.associations = 0
        self.down = False

    async def start(self) -> "Pacs":
        self.server = await asyncio.start_server(self._conn, self.host, self.port)
        self.port = self.server.sockets[0].getsockname()[1]
        return self

    async def stop(self) -> None:
        if self.server:
            self.server.close()
            await self.server.wait_closed()

    def add_study(self, modality: str, minutes_ago: float = 0.0) -> dict:
        t = utcnow() - timedelta(minutes=minutes_ago)
        s = {"uid": uid(9000 + len(self.studies)), "date": t.strftime("%Y%m%d"), "time": t.strftime("%H%M%S"), "modalities": [modality],
             "series": [{"uid": uid(9000 + len(self.studies), 1), "modality": modality, "instances": 10, "number": 1}],
             "station": f"{modality}01", "description": f"{modality} examination", "patient": "NEW^PATIENT", "patient_id": "P000001",
             "accession": "A999999"}
        self.studies.append(s)
        return s

    async def _conn(self, r, w) -> None:
        link = Link(r, w, None, 30)
        try:
            if self.down:
                w.close()
                return
            t, body = await link.read_pdu()
            rq = parse_assoc(body)
            if rq["called"] != self.ae_title or (self.allowed_calling is not None and rq["calling"] not in self.allowed_calling):
                reason = 7 if rq["called"] != self.ae_title else 3
                await link.write(struct.pack(">BBI", 0x03, 0, 4) + bytes([0, 1, 1, reason]))
                return
            supported = {VERIFICATION, STUDY_ROOT_FIND, PATIENT_ROOT_FIND} | ({WORKLIST_FIND} if self.worklist_enabled else set())
            results = {}
            for pc in rq["contexts"]:
                if pc["abstract"] in supported:
                    ts = next((x for x in (D.EXPLICIT_LE, D.IMPLICIT_LE) if x in pc["ts"]), None)
                    results[pc["id"]] = (0, ts) if ts else (4, None)
                else:
                    results[pc["id"]] = (3, None)
                if results[pc["id"]][0] == 0:
                    link.contexts[pc["id"]] = (pc["abstract"], results[pc["id"]][1])
            link.peer_max = rq["max_pdu"]
            await link.write(assoc_ac(rq, results, 32768))
            self.associations += 1
            while True:
                try:
                    pc, cmd, data = await link.receive()
                except ReleaseRequested:
                    await link.write(struct.pack(">BBI", 0x06, 0, 4) + b"\x00" * 4)
                    return
                field = cmd.get(0x00000100)
                self.commands.append({C_ECHO: "C-ECHO-RQ", C_FIND: "C-FIND-RQ", C_CANCEL: "C-CANCEL-RQ", C_STORE: "C-STORE-RQ"}.get(field, f"0x{field:04x}"))
                mid = cmd.get(0x00000110, 0)
                abstract, ts = link.contexts.get(pc, (None, None))
                if field == C_ECHO:
                    await link.send(pc, {0x00000002: VERIFICATION, 0x00000100: C_ECHO | RSP, 0x00000120: mid, 0x00000900: 0})
                elif field == C_FIND:
                    ident = D.decode_ts(data or b"", ts)
                    self.identifiers.append(ident)
                    for m in self._find(abstract, ident):
                        await link.send(pc, {0x00000002: abstract, 0x00000100: C_FIND | RSP, 0x00000120: mid, 0x00000900: 0xFF00},
                                        D.encode(m, ts != D.IMPLICIT_LE))
                    await link.send(pc, {0x00000002: abstract, 0x00000100: C_FIND | RSP, 0x00000120: mid, 0x00000900: 0x0000})
                elif field == C_CANCEL:
                    pass
                else:
                    await link.send(pc, {0x00000100: (field or 0) | RSP, 0x00000120: mid, 0x00000900: 0x0211})
        except (DimseError, ConnectionError, OSError, asyncio.IncompleteReadError):
            pass
        finally:
            w.close()

    def _find(self, abstract: str, ident: dict):
        if abstract == WORKLIST_FIND:
            sps_key = (ident.get(N["ScheduledProcedureStepSequence"]) or [{}])[0]
            for e in self.worklist:
                vals = {N["Modality"]: e["modality"], N["ScheduledStationAETitle"]: e["station_ae"], N["ScheduledProcedureStepStartDate"]: e["date"],
                        N["ScheduledProcedureStepStartTime"]: e["time"], N["ScheduledProcedureStepStatus"]: e["status"],
                        N["ScheduledStationName"]: e["station_name"], N["ScheduledProcedureStepDescription"]: e["description"]}
                if not all(_match(vals.get(t, ""), v) for t, v in sps_key.items() if t in vals):
                    continue
                top = {N["PatientName"]: e["patient"], N["PatientID"]: e["patient_id"]}
                if not all(_match(top.get(t, ""), v) for t, v in ident.items() if t in top):
                    continue
                item = {t: vals[t] for t in sps_key if t in vals}
                out = {t: top[t] for t in ident if t in top}
                out[N["ScheduledProcedureStepSequence"]] = ("SQ", [item])
                yield out
            return
        level = ident.get(N["QueryRetrieveLevel"], "STUDY")
        for s in self.studies:
            st = {N["StudyInstanceUID"]: s["uid"], N["StudyDate"]: s["date"], N["StudyTime"]: s["time"], N["ModalitiesInStudy"]: s["modalities"],
                  N["StationName"]: s["station"], N["StudyDescription"]: s["description"], N["PatientName"]: s["patient"],
                  N["PatientID"]: s["patient_id"], N["AccessionNumber"]: s["accession"],
                  N["NumberOfStudyRelatedInstances"]: str(sum(x["instances"] for x in s["series"])),
                  N["NumberOfStudyRelatedSeries"]: str(len(s["series"]))}
            keys = {t: v for t, v in ident.items() if t != N["QueryRetrieveLevel"]}
            if level == "STUDY":
                if all(_match(st.get(t, ""), v) for t, v in keys.items() if t in st):
                    yield self._reply(level, ident, st)
            else:
                for se in s["series"]:
                    row = {**st, N["SeriesInstanceUID"]: se["uid"], N["Modality"]: se["modality"], N["SeriesDate"]: s["date"],
                           N["SeriesTime"]: s["time"], N["SeriesNumber"]: str(se["number"]), N["NumberOfSeriesRelatedInstances"]: str(se["instances"])}
                    if all(_match(row.get(t, ""), v) for t, v in keys.items() if t in row):
                        yield self._reply(level, ident, row)

    @staticmethod
    def _reply(level: str, ident: dict, row: dict) -> dict:
        out = {N["QueryRetrieveLevel"]: level}
        for t in ident:
            if t in row:
                v = row[t]
                out[t] = "\\".join(v) if isinstance(v, list) else v
        return out


async def send_images(host: str, port: int, calling: str, called: str, *, count: int = 5, modality: str = "CT", station: str = "CT01",
                      studies: int = 1, transfer_syntax: str = D.EXPLICIT_LE, rows: int = 64) -> list[int]:
    """A modality sending `count` images over `studies` studies; returns the C-STORE statuses."""
    sop = SOP_OF.get(modality, CT_IMAGE)
    link = await associate(host, port, calling, called, [(sop, [transfer_syntax]), (VERIFICATION, [D.IMPLICIT_LE])], timeout=10)
    statuses = []
    base = random.randint(1, 10 ** 8)
    try:
        pc = next(i for i, (a, _) in link.contexts.items() if a == sop)
        explicit = link.contexts[pc][1] != D.IMPLICIT_LE
        for i in range(count):
            study = uid(base, i % studies)
            inst = uid(base, i % studies, 1, i + 1)
            ds = {N["SOPClassUID"]: sop, N["SOPInstanceUID"]: inst, N["StudyDate"]: utcnow().strftime("%Y%m%d"),
                  N["Modality"]: modality, N["StationName"]: station, N["PatientName"]: "TEST^PATIENT", N["PatientID"]: "P123456",
                  N["StudyInstanceUID"]: study, N["SeriesInstanceUID"]: uid(base, i % studies, 1),
                  0x00280010: ("US", rows), 0x00280011: ("US", rows), 0x00280100: ("US", 8), D.PIXEL_DATA: ("OB" if explicit else "OB", bytes(rows * rows))}
            mid = link.next_id()
            await link.send(pc, {0x00000002: sop, 0x00000100: C_STORE, 0x00000110: mid, 0x00000700: 0, 0x00001000: inst}, D.encode(ds, explicit))
            _, rsp, _ = await link.receive()
            statuses.append(rsp.get(0x00000900))
        await link.release()
    except BaseException:
        await link.abort()
        raise
    return statuses


async def _main() -> None:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--host", default="127.0.0.1")
    ap.add_argument("--port", type=int, default=11113)
    ap.add_argument("--ae", default="OPCARE_PACS")
    a = ap.parse_args()
    pacs = await Pacs(a.host, a.port, a.ae).start()
    print(f"DICOM PACS {a.ae} on {a.host}:{pacs.port}: {len(pacs.studies)} studies, {len(pacs.worklist)} worklist entries", flush=True)
    try:
        while True:
            await asyncio.sleep(3600)
    finally:
        await pacs.stop()


if __name__ == "__main__":
    try:
        asyncio.run(_main())
    except KeyboardInterrupt:
        pass
