"""WITSML connector tests: queries and parsers, and the connector end to end against the WITSML 1.4.1.1 store of
tools/simulators/drilling_rig.py: Basic authentication, header and data queries, partial results (result 2) followed
to the end, the back-fill window and the saved mark across restarts, a depth-indexed log, browse from wells to curves,
errors and read-only (only GetVersion, GetCap and GetFromStore reach the server).

Run from the repository root:  python -m pytest connectors/witsml/tests -q
"""
import asyncio
import datetime as dt
import json
import pathlib
import sys
import tempfile
import time

ROOT = pathlib.Path(__file__).resolve().parents[3]
for p in ("connectors/sdk-python", "connectors/witsml", "tools/simulators"):
    sys.path.insert(0, str(ROOT / p))

import pytest  # noqa: E402

from opcare_connector_sdk import ALLOW, ReadOnlyGuard  # noqa: E402
from opcare_connector_sdk.testing import Harness  # noqa: E402
from drilling_rig import PASSWORD, STEP_S, USER, WELL, WELLBORE, WitsmlStore, model  # noqa: E402
from witsml_connector import WitsmlConnector  # noqa: E402
from witsml_connector import store as S  # noqa: E402

SITE = "hq-cairo"
SECRETS = {"witsml-pw": PASSWORD, "bad-pw": "nope"}
DEVICES = [{"id": "surface", "name": "Surface time log", "uid_well": WELL, "uid_wellbore": WELLBORE, "uid_log": "log-time", "backfill_h": 1},
           {"id": "depth", "uid_well": WELL, "uid_wellbore": WELLBORE, "uid_log": "log-depth"}]
POINTS = [("surface", "hookload", "HKLD", "float"), ("surface", "wob", "WOB", "float"), ("surface", "bit-depth", "BITDEP", "float"),
          ("surface", "time", "@index", "string"), ("surface", "missing", "NOPE", "float"),
          ("depth", "depth", "@index", "float"), ("depth", "gas", "GASA", "float")]


def cfg(url, devices=DEVICES, points=POINTS, pw="witsml-pw", scan=1000, data_dir=None):
    return {"spec": "1.0", "revision": 1, "site": SITE, "source_id": "src-test", "type": "witsml", "name": "ZOHR-7 WITSML",
            "enabled": True, "connection": {"url": url, "username": USER, "password_ref": pw, "max_rows": 300, "devices": devices},
            "acquisition": {"batch_max_ms": 100, "batch_max_values": 5000, "integrity_s": 0, "default_scan_ms": scan, "request_timeout_ms": 10000},
            "points": [{"tag_id": f"{SITE}.witsml.{n}", "address": {"device": d, "mnemonic": m}, "data_type": t} for d, n, m, t in points]}


def test_queries_and_parsers():
    h = S.LogHeader(WELL, WELLBORE, "log-time", index_type="date time", index_curve="TIME")
    q = S.q_log_data(h, ["HKLD", "WOB"], "2026-12-05T10:00:00.000Z", "1.4.1.1")
    assert "<startDateTimeIndex>2026-12-05T10:00:00.000Z</startDateTimeIndex>" in q and "<mnemonicList>TIME,HKLD,WOB</mnemonicList>" in q
    d = S.LogHeader(WELL, WELLBORE, "log-depth", index_type="measured depth", index_curve="DEPTH", curves=[S.Curve("DEPTH", "m")])
    assert '<startIndex uom="m">3500</startIndex>' in S.q_log_data(d, [], "3500", "1.4.1.1") and not d.time_indexed
    assert 'xmlns="http://www.witsml.org/schemas/131" version="1.3.1.1"' in S.q_wells("1.3.1.1")
    store = WitsmlStore().start()
    try:
        code, xml, _ = store.get_from_store("log", S.q_log_headers(WELL, WELLBORE, "1.4.1.1"), "returnElements=header-only")
        hs = S.parse_log_headers(S.ET.fromstring(xml))
        assert [x.uid for x in hs] == ["log-time", "log-depth"] and hs[0].time_indexed and hs[0].index_curve == "TIME"
        assert hs[0].curves[5].mnemonic == "HKLD" and hs[0].curves[5].unit == "kN" and hs[1].index_type == "measured depth"
        code, xml, _ = store.get_from_store("log", S.q_log_data(hs[0], ["HKLD"], hs[0].end, "1.4.1.1"), "returnElements=data-only")
        ld = S.parse_log_data(S.ET.fromstring(xml))
        # from the header's last row on: that row, plus the next one if the store's 5-second clock ticked in between
        assert code == 1 and ld.mnemonics == ["TIME", "HKLD"] and ld.units == ["s", "kN"] and 1 <= len(ld.rows) <= 2
        assert S.parse_time(ld.rows[0][0]) == S.parse_time(hs[0].end)
    finally:
        store.stop()
    assert ALLOW["witsml"] == frozenset({"WMLS_GetVersion", "WMLS_GetCap", "WMLS_GetFromStore"})
    g = ReadOnlyGuard("witsml", ALLOW["witsml"])
    with pytest.raises(Exception, match="read-only"):
        S.Store("http://x", None, None, g).call("WMLS_AddToStore", [])


def test_backfill_partial_results_restart_and_depth_log():
    async def run():
        store = WitsmlStore(max_rows=300).start()
        data = tempfile.mkdtemp()
        try:
            async with Harness(WitsmlConnector(), site=SITE, secrets=SECRETS, data_dir=data) as h:
                res = (await h.admin("test_connection", {"config": cfg(store.url)}))["result"]["devices"]
                assert [r["ok"] for r in res] == [True, True], res
                assert res[0]["info"]["server"] == "Opcare simulated rig store" and res[0]["info"]["versions"] == "1.4.1.1,1.3.1.1"
                assert res[0]["info"]["curves"] == 15 and res[1]["info"]["index_type"] == "measured depth"
                h.config(cfg(store.url))
                rows_1h = 3600 // STEP_S
                await h.wait_for(lambda: len([m for m in h.mq.values() if m["t"].endswith(".hookload")]) >= rows_1h, 30, "back-fill")
                hk = [m for m in h.mq.values() if m["t"].endswith(".hookload")]
                times = [dt.datetime.fromisoformat(m["ts"].replace("Z", "+00:00")) for m in hk]
                assert all(b - a == dt.timedelta(seconds=STEP_S) for a, b in zip(times, times[1:]))      # no gaps, no repeats
                assert times[0] >= dt.datetime.now(dt.timezone.utc) - dt.timedelta(hours=1, seconds=STEP_S)
                assert hk[-1]["v"] == model(times[-1].timestamp())["HKLD"]
                assert any(q[2].startswith("returnElements=data-only;maxReturnNodes=300") for q in store.queries)
                diag = (await h.admin("get_diagnostics"))["result"]["connector"]
                assert diag["partial"] >= rows_1h // 300 and diag["backfilled_rows"] >= rows_1h - 1
                # the depth log is read in its own poll, after the time log's back-fill: wait for it (slow runners)
                await h.wait_for(lambda: all(any(k.endswith(f".{n}") for k in h.mq.latest()) for n in ("depth", "gas", "missing")), 30, "depth log")
                v = {k.split(".")[-1]: x for k, x in h.mq.latest().items()}
                assert v["time"]["v"].endswith("Z") and (v["missing"]["q"], v["missing"]["f"]) == (4, ["NOT_FOUND"])
                assert v["depth"]["v"] > 3000 and v["gas"]["q"] == 192
                assert h.schema_errors() == []
                mark = json.loads(next(pathlib.Path(data).glob("witsml-*.json")).read_text())["marks"]["surface"]
            # a restart continues from the saved mark: no row is published twice
            await asyncio.sleep(STEP_S + 1)
            async with Harness(WitsmlConnector(), site=SITE, secrets=SECRETS, data_dir=data) as h:
                h.config(cfg(store.url))
                await h.wait_for(lambda: any(m["t"].endswith(".hookload") for m in h.mq.values()), 15, "after restart")
                again = [m for m in h.mq.values() if m["t"].endswith(".hookload")]
                assert all(m["ts"] > mark for m in again) and len(again) <= 4
            assert set(store.calls) <= {"WMLS_GetVersion", "WMLS_GetCap", "WMLS_GetFromStore"} and not store.refused
        finally:
            store.stop()
    asyncio.run(run())


def test_browse_errors_and_read_now():
    async def run():
        store = WitsmlStore().start()
        try:
            async with Harness(WitsmlConnector(), site=SITE, secrets=SECRETS) as h:
                c = cfg(store.url)
                top = (await h.admin("browse", {"config": c, "path": ""}))["result"]["items"]
                assert f"well:{WELL}" in {i["path"] for i in top}
                wbs = (await h.admin("browse", {"config": c, "path": f"well:{WELL}"}))["result"]["items"]
                assert wbs[0]["path"] == f"wellbore:{WELL}/{WELLBORE}" and wbs[0]["info"]["active"] == "true"
                logs = (await h.admin("browse", {"config": c, "path": wbs[0]["path"]}))["result"]["items"]
                assert [lg["device_entry"]["uid_log"] for lg in logs] == ["log-time", "log-depth"] and logs[0]["info"]["known"]
                assert logs[0]["device_entry"]["id"] == "surface-time-log-5-s"
                curves = (await h.admin("browse", {"config": c, "path": "surface"}))["result"]["items"]
                byname = {x["address"]["mnemonic"]: x for x in curves}
                assert byname["@index"]["name"] == "TIME (index)" and byname["HKLD"]["info"]["unit"] == "kN"
                assert float(byname["HKLD"]["info"]["sample"]) > 0 and byname["@index"]["data_type"] == "string"
                got = (await h.admin("read_now", {"config": c, "addresses": [{"address": {"device": "surface", "mnemonic": "SPP"}},
                                                                             {"address": {"device": "depth", "mnemonic": "ROP"}}]}))["result"]["values"]
                assert [x["q"] for x in got] == [192, 192] and got[0]["v"] > 0
                bad = (await h.admin("test_connection", {"config": cfg(store.url, pw="bad-pw")}, timeout_ms=20000))["result"]["devices"]
                assert bad[0]["error"]["code"] == "AUTH_FAILED"
                missing = (await h.admin("test_connection", {"config": cfg(store.url, devices=[{**DEVICES[0], "uid_log": "nope"}], points=[])}, timeout_ms=20000))["result"]["devices"]
                assert missing[0]["error"]["code"] == "POINT_NOT_FOUND"
                down = (await h.admin("test_connection", {"config": cfg("http://127.0.0.1:9/w")}))["result"]["devices"]
                assert down[0]["error"]["code"] == "CONN_REFUSED"
            errs = await WitsmlConnector().validate(cfg(store.url, devices=[DEVICES[0], {**DEVICES[0], "id": "dup"}],
                                                        points=[("x", "p", "HKLD", "float")]))
            assert any("same log as surface" in e for e in errs) and any("unknown device 'x'" in e for e in errs)
        finally:
            store.stop()
    asyncio.run(run())
