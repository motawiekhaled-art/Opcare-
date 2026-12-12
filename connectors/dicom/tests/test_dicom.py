"""DICOM connector tests (spec 15.57): data sets, the upper layer and DIMSE, a simulated PACS / RIS queried through the
connector (C-ECHO, study and worklist counts, newest study age, instance sums, the match limit, rejected associations,
a node going down), the counting storage receiver (per modality, station and sender; allowed callers; implicit and
explicit VR), and patient privacy: no person is ever queried for, matched on or published.

Independent implementations, when present (CI): pynetdicom / pydicom — a pynetdicom SCP answers the connector's queries
and a pynetdicom SCU stores objects (several transfer syntaxes, deflated included) into the receiver
(OPCARE_PYNETDICOM=1); DCMTK — echoscu and findscu query our simulator, storescu sends to the receiver, and the
connector counts the worklist of DCMTK's wlmscpfs (OPCARE_DCMTK=1, tools on PATH).

Run from the repository root:  python -m pytest connectors/dicom/tests -q
"""
import asyncio
import json
import os
import pathlib
import shutil
import socket
import subprocess
import sys
import tempfile
from datetime import datetime

ROOT = pathlib.Path(__file__).resolve().parents[3]
for p in ("connectors/sdk-python", "connectors/dicom", "tools/simulators"):
    sys.path.insert(0, str(ROOT / p))

import pytest  # noqa: E402

import dicom_node as SIM  # noqa: E402
from dicom_connector import DicomConnector  # noqa: E402
from dicom_connector import dataset as D  # noqa: E402
from dicom_connector.ul import VERIFICATION, associate, c_echo  # noqa: E402
from opcare_connector_sdk.testing import Harness  # noqa: E402

SITE = "site-a"
TODAY = {"StudyDate": "today"}
NAMES = ["HASSAN", "FARID", "SALEH", "NASSER", "GAMAL", "ADEL", "TEST^PATIENT", "P123456"]


def free_tcp() -> int:
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    port = s.getsockname()[1]
    s.close()
    return port


def config(nodes: list[dict], points: list[tuple], receiver: dict | None = None, scan: int = 1000, **acq) -> dict:
    conn = {"ae_title": "OPCARE_DAQ", "nodes": nodes, "timeout_ms": 5000, "time_zone": "UTC"}
    if receiver:
        conn["receiver"] = receiver
    return {"spec": "1.0", "revision": 1, "site": SITE, "source_id": "src-test", "type": "dicom", "name": "Imaging", "enabled": True,
            "connection": conn, "acquisition": {"default_scan_ms": scan, "batch_max_ms": 100, "integrity_s": 0, "receiver_publish_ms": 1000, **acq},
            "points": [{"tag_id": f"{SITE}.{t}", "address": a, "data_type": dt} for t, a, dt in points]}


def vals(h) -> dict:
    return {k.split(".", 1)[1]: v for k, v in h.mq.latest().items()}


def no_person_published(h) -> None:
    text = json.dumps([m for m in h.mq.published])
    for n in NAMES:
        assert n not in text, n


def test_datasets():
    ds = {D.NAMES["QueryRetrieveLevel"]: "STUDY", D.NAMES["StudyDate"]: "20261201-20261211", D.NAMES["Modality"]: "CT",
          D.NAMES["NumberOfStudyRelatedInstances"]: "", 0x00280010: ("US", 512), D.NAMES["PatientName"]: "DOE^JANE",
          D.NAMES["ScheduledProcedureStepSequence"]: ("SQ", [{D.NAMES["Modality"]: "MR", D.NAMES["ScheduledStationAETitle"]: "MR01"}])}
    for explicit in (True, False):
        back = D.decode(D.encode(ds, explicit), explicit)
        assert back[D.NAMES["StudyDate"]] == "20261201-20261211" and back[0x00280010] == 512 and back[D.NAMES["Modality"]] == "CT"
        assert back[D.NAMES["ScheduledProcedureStepSequence"]][0][D.NAMES["ScheduledStationAETitle"]] == "MR01"
        assert D.NAMES["PatientName"] not in D.scrub(back)
    # undefined-length sequence and item, then pixel data that is never read
    und = (b"\x40\x00\x00\x01SQ\x00\x00\xff\xff\xff\xff" + b"\xfe\xff\x00\xe0\xff\xff\xff\xff" + b"\x08\x00\x60\x00CS\x02\x00US"
           + b"\xfe\xff\x0d\xe0\x00\x00\x00\x00" + b"\xfe\xff\xdd\xe0\x00\x00\x00\x00" + b"\xe0\x7f\x10\x00OB\x00\x00\x10\x00\x00\x00" + b"\x00" * 16)
    back = D.decode(und)
    assert back[0x00400100] == [{0x00080060: "US"}] and D.PIXEL_DATA not in back
    with pytest.raises(D.DicomError):
        D.decode(b"\x08\x00\x60\x00CS\x40\x00US")                  # runs past the end
    cmd = D.decode(D.command({0x00000100: 0x0030, 0x00000110: 7, 0x00000002: VERIFICATION}), explicit=False)
    assert cmd[0x00000000] == 26 + 10 + 10 and cmd[0x00000100] == 0x0030 and cmd[0x00000002] == VERIFICATION


def test_pacs_through_the_connector():
    async def run():
        pacs = await SIM.Pacs(ae_title="OPCARE_PACS").start()
        node = {"id": "pacs-main", "name": "Main PACS", "host": "127.0.0.1", "port": pacs.port, "called_ae": "OPCARE_PACS"}
        q = lambda **m: {"node": "pacs-main", "query": {"model": "study", "match": {"StudyDate": "today", **m}}}   # noqa: E731
        pts = [("online", {"node": "pacs-main", "metric": "online"}, "bool"),
               ("echo", {"node": "pacs-main", "metric": "echo_ms"}, "float"),
               ("studies-today", {"node": "pacs-main", "query": {"model": "study", "match": TODAY}}, "int"),
               ("ct-today", q(ModalitiesInStudy="CT"), "int"),
               ("mr-today", q(ModalitiesInStudy="MR"), "int"),
               ("ct-instances", {**q(ModalitiesInStudy="CT"), "result": "instances"}, "int"),
               ("newest-age", {**q(), "result": "newest_age_min"}, "float"),
               ("week", {"node": "pacs-main", "query": {"model": "study", "match": {"StudyDate": "last_7_days"}}}, "int"),
               ("ct-series", {"node": "pacs-main", "query": {"model": "study", "level": "SERIES", "match": {"StudyDate": "today", "Modality": "CT"}}}, "int"),
               ("wl-ct01", {"node": "pacs-main", "query": {"model": "worklist", "match": {"ScheduledStationAETitle": "CT01",
                                                                                        "ScheduledProcedureStepStartDate": "today"}}}, "int"),
               ("wl-mr", {"node": "pacs-main", "query": {"model": "worklist", "match": {"Modality": "MR"}}}, "int"),
               ("patient-root", {"node": "pacs-main", "query": {"model": "patient", "match": {"StudyDate": "yesterday"}}}, "int")]
        async with Harness(DicomConnector(), site=SITE) as h:
            h.config(config([node], pts))
            await h.wait_for(lambda: len(vals(h)) == len(pts), timeout=8, what="all values")
            v = {k: x["v"] for k, x in vals(h).items()}
            ct = [s for s in pacs.studies if s["date"] == SIM.utcnow().strftime("%Y%m%d") and "CT" in s["modalities"]]
            assert v["online"] is True and 0 <= v["echo"] < 500 and v["studies-today"] == 22 and v["ct-today"] == 6 and v["mr-today"] == 4
            assert v["ct-instances"] == sum(x["instances"] for s in ct for x in s["series"]) and v["week"] == 22 + 18 + 14
            assert v["ct-series"] == sum(len(s["series"]) for s in ct) and v["wl-ct01"] == 5 and v["wl-mr"] == 4 and v["patient-root"] == 18
            assert 0 <= v["newest-age"] < 700
            pacs.add_study("CT", minutes_ago=0.5)
            await h.wait_for(lambda: vals(h)["ct-today"]["v"] == 7 and vals(h)["newest-age"]["v"] < 1.5, timeout=5, what="new study")
            # browse: node metrics, today's counts per modality
            items = {i["path"]: i for i in (await h.admin("browse", {"path": "pacs-main"}))["result"]["items"]}
            assert items["pacs-main/studies_today/CT"]["info"]["sample"] == "7" and items["pacs-main/worklist_today"]["info"]["sample"] == "14"
            assert items["pacs-main/studies_today/MR"]["address"]["query"] == {"model": "study", "match": {"StudyDate": "today", "ModalitiesInStudy": "MR"}}
            t = (await h.admin("test_connection"))["result"]["devices"][0]
            assert t["ok"] and t["info"]["studies_today"] == 23 and t["info"]["worklist_today"] == 14 and "Modality Worklist" in t["info"]["services"]
            r = (await h.admin("read_now", {"addresses": [{"address": q(ModalitiesInStudy="US"), "data_type": "int"}]}))["result"]["values"][0]
            assert r["v"] == 3 and r["q"] == 192
            assert h.schema_errors() == []
            # the PACS stops answering: node down event, online false
            pacs.down = True
            await h.wait_for(lambda: vals(h)["online"]["v"] is False and vals(h)["ct-today"]["q"] == 24, timeout=8, what="node down")
            assert any(e["type"] == "dicom.node_down" for e in h.mq.msgs("event"))
            no_person_published(h)
        # only C-ECHO and C-FIND were sent, and no query matched or asked for a person
        assert set(pacs.commands) <= {"C-ECHO-RQ", "C-FIND-RQ", "C-CANCEL-RQ"} and "C-FIND-RQ" in pacs.commands
        for ident in pacs.identifiers:
            flat = json.dumps({str(k): str(v) for k, v in ident.items()})
            assert not set(ident) & D.PERSONAL and "1048592" not in flat           # (0010,0010) PatientName
        await pacs.stop()
    asyncio.run(run())


def test_limits_and_refusals():
    async def run():
        pacs = await SIM.Pacs(ae_title="PACS2", allowed_calling={"OPCARE_DAQ"}, worklist=False).start()
        c = DicomConnector()
        res = await c.test_connection(config([{"id": "wrong-ae", "host": "127.0.0.1", "port": pacs.port, "called_ae": "NOT_PACS"},
                                              {"id": "ok", "host": "127.0.0.1", "port": pacs.port, "called_ae": "PACS2"},
                                              {"id": "closed", "host": "127.0.0.1", "port": free_tcp(), "called_ae": "X"}], []))
        got = {d["id"]: d for d in res["devices"]}
        assert got["wrong-ae"]["error"]["code"] == "AUTH_FAILED" and "called AE title not recognised" in got["wrong-ae"]["error"]["message"]
        assert got["ok"]["ok"] and "worklist_today" not in got["ok"]["info"] and got["closed"]["error"]["code"] == "CONN_REFUSED"
        node = {"id": "p2", "host": "127.0.0.1", "port": pacs.port, "called_ae": "PACS2"}
        async with Harness(DicomConnector(), site=SITE) as h:
            h.config(config([node], [("all", {"node": "p2", "query": {"model": "study", "match": {}}}, "int"),
                                     ("wl", {"node": "p2", "query": {"model": "worklist", "match": {}}}, "int")], max_matches=10))
            await h.wait_for(lambda: len(vals(h)) == 2, timeout=6, what="values")
            assert vals(h)["all"] == {**vals(h)["all"], "v": 10, "q": 64, "f": ["LIMIT"]}
            assert vals(h)["wl"]["q"] == 4 and vals(h)["wl"]["f"] == ["NOT_SUPPORTED"]
        assert "C-CANCEL-RQ" in pacs.commands
        errs = await c.validate(config([{"id": "receiver", "host": "h", "called_ae": "A"}],
                                       [("x", {"node": "p", "query": {"model": "study", "match": {"PatientName": "DOE*"}}}, "int"),
                                        ("y", {"receiver": "images"}, "int")]))
        assert any("'receiver' is the storage receiver" in e for e in errs) and any("no patient or person keys" in e for e in errs)
        assert any("need connection.receiver" in e for e in errs)
        await pacs.stop()
    asyncio.run(run())


def test_storage_receiver():
    async def run():
        port = free_tcp()
        receiver = {"bind_host": "127.0.0.1", "port": port, "ae_title": "OPCARE_RX",
                    "allowed_callers": [{"host": "127.0.0.1", "ae_title": "CT01"}, {"host": "127.0.0.1", "ae_title": "MR_SCANNER"},
                                        {"host": "127.0.0.0/8", "ae_title": "ROUTER"}]}
        pts = [("images", {"receiver": "images"}, "int"), ("studies", {"receiver": "studies"}, "int"),
               ("ct-today", {"receiver": "images_today", "modality": "CT"}, "int"),
               ("mr-studies", {"receiver": "studies_today", "modality": "MR"}, "int"),
               ("from-router", {"receiver": "images", "calling_ae": "ROUTER"}, "int"),
               ("station-ct01", {"receiver": "images", "station": "CT01"}, "int"),
               ("rate", {"receiver": "images_per_min"}, "float"), ("age", {"receiver": "last_age_s"}, "float"),
               ("assoc", {"receiver": "associations"}, "int"), ("rejected", {"receiver": "rejected"}, "int")]
        with tempfile.TemporaryDirectory() as d:
            async with Harness(DicomConnector(), site=SITE, data_dir=d) as h:
                h.config(config([], pts, receiver))
                await asyncio.sleep(0.5)
                assert await SIM.send_images("127.0.0.1", port, "CT01", "OPCARE_RX", count=12, modality="CT", station="CT01", studies=3) == [0] * 12
                assert await SIM.send_images("127.0.0.1", port, "MR_SCANNER", "OPCARE_RX", count=5, modality="MR", station="MR01",
                                             transfer_syntax=D.IMPLICIT_LE) == [0] * 5
                assert await SIM.send_images("127.0.0.1", port, "ROUTER", "OPCARE_RX", count=4, modality="CR", station="CR02", studies=2) == [0] * 4
                link = await associate("127.0.0.1", port, "CT01", "OPCARE_RX", [(VERIFICATION, [D.IMPLICIT_LE])])
                assert await c_echo(link) == 0
                await link.release()
                with pytest.raises(Exception) as e:                          # not an allowed calling AE
                    await SIM.send_images("127.0.0.1", port, "UNKNOWN", "OPCARE_RX", count=1)
                assert e.value.code == "AUTH_FAILED"
                with pytest.raises(Exception) as e:                          # wrong called AE title
                    await SIM.send_images("127.0.0.1", port, "CT01", "SOMEONE_ELSE", count=1)
                assert e.value.code == "AUTH_FAILED"
                await h.wait_for(lambda: vals(h).get("images", {}).get("v") == 21 and vals(h)["rejected"]["v"] == 2, timeout=5, what="counts")
                v = {k: x["v"] for k, x in vals(h).items()}
                assert v["studies"] == 3 + 1 + 2 and v["ct-today"] == 12 and v["mr-studies"] == 1 and v["from-router"] == 4 and v["station-ct01"] == 12
                assert v["assoc"] == 4 and 0 < v["rate"] <= 21 / 5 and 0 <= v["age"] < 5
                ev = [e for e in h.mq.msgs("event") if e["type"] == "dicom.association_rejected"]
                assert {e["attrs"]["calling_ae"] for e in ev} == {"UNKNOWN", "CT01"}
                items = {i["name"]: i for i in (await h.admin("browse", {"path": "receiver"}))["result"]["items"]}
                assert items["MR from MR_SCANNER (MR01)"]["address"] == {"receiver": "images_today", "calling_ae": "MR_SCANNER", "modality": "MR",
                                                                        "station": "MR01"}
                t = (await h.admin("test_connection"))["result"]["devices"][0]
                assert t["id"] == "receiver" and t["ok"] and t["info"]["objects"] == 21
                no_person_published(h)
                assert h.schema_errors() == []
            # today's counts survive a restart (kept in /data)
            async with Harness(DicomConnector(), site=SITE, data_dir=d) as h:
                h.config(config([], pts, receiver))
                await h.wait_for(lambda: vals(h).get("ct-today", {}).get("v") == 12 and vals(h)["images"]["v"] == 0, timeout=5, what="kept today")
    asyncio.run(run())


# ---------------------------------------------------------------------------------------------- independent implementations
@pytest.mark.skipif(not os.environ.get("OPCARE_PYNETDICOM"), reason="needs pynetdicom and pydicom (OPCARE_PYNETDICOM=1, CI)")
def test_pynetdicom_scp_and_scu():
    from pydicom.dataset import Dataset, FileMetaDataset
    from pydicom.uid import DeflatedExplicitVRLittleEndian, ExplicitVRLittleEndian, ImplicitVRLittleEndian, generate_uid
    from pynetdicom import AE, evt
    from pynetdicom.sop_class import (CTImageStorage, ModalityWorklistInformationFind, MRImageStorage, StudyRootQueryRetrieveInformationModelFind,
                                      Verification)
    today = SIM.utcnow().strftime("%Y%m%d")
    studies = [("CT", today, "101500", 40), ("CT", today, "091000", 12), ("MR", today, "083000", 300), ("CT", "20200101", "120000", 5)]
    seen = []

    def on_find(event):
        ident = event.identifier
        seen.append(ident)
        if ident.QueryRetrieveLevel == "STUDY" if "QueryRetrieveLevel" in ident else False:
            for mod, date, time_, n in studies:
                if (not ident.get("StudyDate") or ident.StudyDate == date) and (not ident.get("ModalitiesInStudy") or ident.ModalitiesInStudy == mod):
                    r = Dataset()
                    r.QueryRetrieveLevel, r.StudyInstanceUID, r.StudyDate, r.StudyTime = "STUDY", generate_uid(), date, time_
                    r.NumberOfStudyRelatedInstances = n
                    yield 0xFF00, r
        else:
            for i in range(3):
                r = Dataset()
                item = Dataset()
                item.Modality, item.ScheduledStationAETitle, item.ScheduledProcedureStepStartDate = "CT", "CT09", today
                r.ScheduledProcedureStepSequence = [item]
                yield 0xFF00, r

    scp = AE(ae_title="PYNET_PACS")
    for c in (Verification, StudyRootQueryRetrieveInformationModelFind, ModalityWorklistInformationFind):
        scp.add_supported_context(c, [ExplicitVRLittleEndian, ImplicitVRLittleEndian])
    port = free_tcp()
    server = scp.start_server(("127.0.0.1", port), block=False, evt_handlers=[(evt.EVT_C_FIND, on_find)])

    async def run():
        rport = free_tcp()
        node = {"id": "py", "host": "127.0.0.1", "port": port, "called_ae": "PYNET_PACS"}
        pts = [("online", {"node": "py", "metric": "online"}, "bool"),
               ("ct", {"node": "py", "query": {"model": "study", "match": {"StudyDate": "today", "ModalitiesInStudy": "CT"}}}, "int"),
               ("ct-inst", {"node": "py", "query": {"model": "study", "match": {"StudyDate": "today", "ModalitiesInStudy": "CT"}}, "result": "instances"}, "int"),
               ("all-today", {"node": "py", "query": {"model": "study", "match": {"StudyDate": "today"}}}, "int"),
               ("wl", {"node": "py", "query": {"model": "worklist", "match": {"ScheduledStationAETitle": "CT09"}}}, "int"),
               ("rx", {"receiver": "images"}, "int"), ("rx-mr", {"receiver": "studies", "modality": "MR"}, "int")]
        receiver = {"bind_host": "127.0.0.1", "port": rport, "ae_title": "OPCARE_RX", "allowed_callers": [{"host": "127.0.0.1"}]}
        async with Harness(DicomConnector(), site=SITE) as h:
            h.config(config([node], pts, receiver))
            await h.wait_for(lambda: vals(h).get("wl", {}).get("v") == 3, timeout=8, what="pynetdicom answers")
            v = {k: x["v"] for k, x in vals(h).items()}
            assert v["online"] is True and v["ct"] == 2 and v["ct-inst"] == 52 and v["all-today"] == 3

            def store():
                scu = AE(ae_title="PYNET_MOD")
                scu.add_requested_context(Verification)
                for cls in (CTImageStorage, MRImageStorage):
                    for ts in (ExplicitVRLittleEndian, ImplicitVRLittleEndian, DeflatedExplicitVRLittleEndian):
                        scu.add_requested_context(cls, ts)
                assoc = scu.associate("127.0.0.1", rport, ae_title="OPCARE_RX")
                assert assoc.is_established
                assert assoc.send_c_echo().Status == 0
                out = []
                study = generate_uid()
                for i, (cls, mod, ts) in enumerate([(CTImageStorage, "CT", ExplicitVRLittleEndian), (MRImageStorage, "MR", ImplicitVRLittleEndian),
                                                    (MRImageStorage, "MR", DeflatedExplicitVRLittleEndian)] * 2):
                    ds = Dataset()
                    ds.SOPClassUID, ds.SOPInstanceUID, ds.Modality, ds.StudyInstanceUID = cls, generate_uid(), mod, study if mod == "MR" else generate_uid()
                    ds.SeriesInstanceUID, ds.PatientName, ds.PatientID, ds.StationName = generate_uid(), "TEST^PATIENT", "P123456", f"{mod}77"
                    ds.Rows = ds.Columns = 16
                    ds.BitsAllocated, ds.PixelData = 8, bytes(256)
                    ds.file_meta = FileMetaDataset()
                    ds.file_meta.TransferSyntaxUID = ts
                    ctx = next(c for c in assoc.accepted_contexts if c.abstract_syntax == cls and c.transfer_syntax[0] == ts)
                    ds.set_original_encoding(ts == ImplicitVRLittleEndian, True)
                    out.append(assoc.send_c_store(ds, originator_aet=None).Status if ctx else None)
                assoc.release()
                return out
            statuses = await asyncio.get_running_loop().run_in_executor(None, store)
            assert statuses == [0] * 6
            await h.wait_for(lambda: vals(h).get("rx", {}).get("v") == 6, timeout=5, what="stored objects counted")
            assert vals(h)["rx-mr"]["v"] == 1
            no_person_published(h)
        assert all("PatientName" not in s for s in seen)
    try:
        asyncio.run(run())
    finally:
        server.shutdown()


@pytest.mark.skipif(not (os.environ.get("OPCARE_DCMTK") and shutil.which("findscu")), reason="needs DCMTK (OPCARE_DCMTK=1, CI)")
def test_dcmtk():
    async def run():
        # DCMTK tools against our simulator: echo and study / worklist queries
        pacs = await SIM.Pacs(ae_title="OPCARE_PACS").start()
        today = SIM.utcnow().strftime("%Y%m%d")

        async def tool(*args):
            p = await asyncio.create_subprocess_exec(*args, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.STDOUT)
            out, _ = await asyncio.wait_for(p.communicate(), 30)
            return p.returncode, out.decode("utf-8", "replace")
        rc, _ = await tool("echoscu", "-aec", "OPCARE_PACS", "127.0.0.1", str(pacs.port))
        assert rc == 0
        rc, out = await tool("findscu", "-v", "-S", "-aec", "OPCARE_PACS", "-k", "QueryRetrieveLevel=STUDY", "-k", f"StudyDate={today}",
                             "-k", "ModalitiesInStudy=MR", "-k", "StudyInstanceUID", "127.0.0.1", str(pacs.port))
        assert rc == 0 and out.count("(Pending)") == 4, out
        rc, out = await tool("findscu", "-v", "-W", "-aec", "OPCARE_PACS", "-k", "ScheduledProcedureStepSequence[0].ScheduledStationAETitle=CT02",
                             "127.0.0.1", str(pacs.port))
        assert rc == 0 and out.count("(Pending)") == 3, out
        await pacs.stop()
        # DCMTK storescu into the receiver, and DCMTK's worklist server counted by the connector
        with tempfile.TemporaryDirectory() as d:
            dump = pathlib.Path(d, "img.dump")
            dump.write_text("(0008,0016) UI =CTImageStorage\n(0008,0018) UI [1.2.3.4.5.6.7]\n(0008,0060) CS [CT]\n(0008,1010) SH [CT55]\n"
                            "(0010,0010) PN [TEST^PATIENT]\n(0020,000d) UI [1.2.3.4.5]\n(0020,000e) UI [1.2.3.4.5.6]\n")
            rc, out = await tool("dump2dcm", "-g", str(dump), str(pathlib.Path(d, "img.dcm")))
            assert rc == 0, out
            wl = pathlib.Path(d, "wl", "OPCARE_WL")
            wl.mkdir(parents=True)
            for i in range(4):
                w = pathlib.Path(d, f"wl{i}.dump")
                w.write_text(f"(0008,0005) CS [ISO_IR 100]\n(0008,0050) SH [A000{i}]\n(0008,0090) PN [REF^DOC]\n(0010,0010) PN [TEST^PATIENT]\n"
                             f"(0010,0020) LO [P123456]\n(0010,0030) DA [19700101]\n(0010,0040) CS [M]\n(0020,000d) UI [1.2.3.4.5.{i}]\n"
                             f"(0032,1060) LO [MR brain]\n(0040,0100) SQ (Sequence with explicit length #=1)\n(fffe,e000) na (Item with explicit length #=1)\n"
                             f"(0008,0060) CS [MR]\n(0040,0001) AE [MR0{1 + i % 2}]\n(0040,0002) DA [{today}]\n(0040,0003) TM [0{8 + i}0000]\n"
                             f"(0040,0006) PN [PERF^DOC]\n(0040,0007) LO [MR brain scan]\n(0040,0009) SH [SPS{i}]\n(0040,0010) SH [MR-ROOM]\n"
                             f"(0040,0011) SH [ROOM1]\n(fffe,e00d) na (ItemDelimitationItem)\n(fffe,e0dd) na (SequenceDelimitationItem)\n"
                             f"(0040,1001) SH [RP{i}]\n(0040,1003) SH [ROUTINE]\n")
                rc, out = await tool("dump2dcm", str(w), str(wl / f"e{i}.wl"))
                assert rc == 0, out
            pathlib.Path(wl, "lockfile").write_text("")
            wport, rport = free_tcp(), free_tcp()
            wlm = await asyncio.create_subprocess_exec("wlmscpfs", "-dfp", str(pathlib.Path(d, "wl")), str(wport),
                                                       stdout=asyncio.subprocess.DEVNULL, stderr=asyncio.subprocess.DEVNULL)
            try:
                await asyncio.sleep(1)
                node = {"id": "wlm", "host": "127.0.0.1", "port": wport, "called_ae": "OPCARE_WL"}
                pts = [("wl-mr01", {"node": "wlm", "query": {"model": "worklist", "match": {"ScheduledStationAETitle": "MR01",
                                                                                          "ScheduledProcedureStepStartDate": "today"}}}, "int"),
                       ("wl-all", {"node": "wlm", "query": {"model": "worklist", "match": {"Modality": "MR"}}}, "int"),
                       ("rx", {"receiver": "images", "modality": "CT"}, "int")]
                receiver = {"bind_host": "127.0.0.1", "port": rport, "ae_title": "OPCARE_RX", "allowed_callers": [{"host": "127.0.0.1", "ae_title": "STORESCU"}]}
                async with Harness(DicomConnector(), site=SITE) as h:
                    h.config(config([node], pts, receiver))
                    await h.wait_for(lambda: vals(h).get("wl-all", {}).get("v") == 4, timeout=10, what="wlmscpfs worklist")
                    assert vals(h)["wl-mr01"]["v"] == 2
                    rc, out = await tool("storescu", "-aet", "STORESCU", "-aec", "OPCARE_RX", "127.0.0.1", str(rport), str(pathlib.Path(d, "img.dcm")))
                    assert rc == 0, out
                    await h.wait_for(lambda: vals(h).get("rx", {}).get("v") == 1, timeout=5, what="storescu object counted")
                    no_person_published(h)
            finally:
                wlm.kill()
                await wlm.wait()
    asyncio.run(run())


def test_simulator_cli_is_quiet_without_args():
    assert subprocess.run([sys.executable, str(ROOT / "tools/simulators/dicom_node.py"), "--help"], capture_output=True).returncode == 0
