"""REST connector tests against the simulated plant API (tools/simulators/rest_api.py): JSON pointers with array
filters, CSV with decimal commas, every authentication mode including OAuth 2.0 client credentials and token
renewal, HTTP errors, browse and read_now — with every published message checked against the schemas, and the
API's request log checked for anything but GET (and the token POST).

Run from the repository root:  python -m pytest connectors/rest/tests -q
"""
import asyncio
import os
import pathlib
import sys

ROOT = pathlib.Path(__file__).resolve().parents[3]
for p in ("connectors/sdk-python", "connectors/rest", "tools/simulators"):
    sys.path.insert(0, str(ROOT / p))
os.environ.setdefault("NO_PROXY", "127.0.0.1,localhost")
os.environ["no_proxy"] = os.environ["NO_PROXY"] + ",127.0.0.1,localhost"

import pytest  # noqa: E402

from opcare_connector_sdk import ALLOW, ConnectorError, ReadOnlyGuard  # noqa: E402
from opcare_connector_sdk.testing import Harness  # noqa: E402
from rest_api import RestApi  # noqa: E402
from rest_connector import RestConnector  # noqa: E402
from rest_connector.client import RestClient  # noqa: E402

SITE = "hq-cairo"


def cfg(api: RestApi, auth: dict | None = None, requests=None, points=None) -> dict:
    reqs = requests or [
        {"id": "plant", "path": "/api/v1/plant", "scan_ms": 1000},
        {"id": "tags", "path": "/api/v1/tags.csv", "format": "csv", "decimal": ",", "scan_ms": 1000},
        {"id": "broken", "path": "/api/v1/broken", "scan_ms": 1000},
        {"id": "gone", "path": "/api/v1/nothing", "scan_ms": 1000},
    ]
    pts = points or [
        ("t1-level", {"request": "plant", "pointer": "/tanks/[id=T1]/level_m", "time_pointer": "/tanks/[id=T1]/updated"}, "float"),
        ("t2-temp", {"request": "plant", "pointer": "/tanks/[id=T2]/temp_c"}, "float"),
        ("p101", {"request": "plant", "pointer": "/pumps/P101/running"}, "bool"),
        ("p101-speed", {"request": "plant", "pointer": "/pumps/P101/speed_rpm"}, "int"),
        ("energy", {"request": "plant", "pointer": "/meter/energy_kwh", "time_pointer": "/meter/ts"}, "float"),
        ("site", {"request": "plant", "pointer": "/site"}, "string"),
        ("note", {"request": "plant", "pointer": "/note"}, "string"),
        ("missing", {"request": "plant", "pointer": "/tanks/[id=T9]/level_m"}, "float"),
        ("wrong-type", {"request": "plant", "pointer": "/site"}, "float"),
        ("fic", {"request": "tags", "pointer": "/[tag=FIC101.PV]/value", "time_pointer": "/[tag=FIC101.PV]/ts"}, "float"),
        ("broken", {"request": "broken", "pointer": "/x"}, "float"),
        ("gone", {"request": "gone", "pointer": "/x"}, "float"),
    ]
    return {"spec": "1.0", "revision": 1, "site": SITE, "source_id": "src-test", "type": "rest", "name": "Plant API",
            "enabled": True, "connection": {"base_url": f"http://127.0.0.1:{api.port}", "timeout_ms": 2000, **(auth or {})},
            "acquisition": {"batch_max_ms": 100, "default_scan_ms": 1000, "requests": reqs},
            "points": [{"tag_id": f"hq-cairo.api.{n}", "address": a, "data_type": d} for n, a, d in pts]}


@pytest.fixture
def api():
    a = RestApi(auth="oauth2", client_id="daq-client", client_secret="s3cret/+&").start()
    yield a
    a.stop()


OAUTH = {"auth": "oauth2", "token_url": None, "client_id": "daq-client", "client_secret_ref": "client-secret", "scope": "read"}


def test_end_to_end_with_oauth2(api):
    async def run():
        auth = {**OAUTH, "token_url": f"http://127.0.0.1:{api.port}/oauth/token"}
        async with Harness(RestConnector(), site=SITE, secrets={"client-secret": "s3cret/+&"}) as h:
            h.config(cfg(api, auth))
            await h.wait_for(lambda: len(h.mq.latest()) == 12, timeout=10, what="12 tags")
            v = h.mq.latest()
            assert v["hq-cairo.api.t1-level"]["v"] == 3.25 and v["hq-cairo.api.t1-level"]["ts"] == api.state["tanks"][0]["updated"]
            assert v["hq-cairo.api.t2-temp"]["v"] == 22.0 and v["hq-cairo.api.p101"]["v"] is True
            assert v["hq-cairo.api.p101-speed"]["v"] == 1480 and v["hq-cairo.api.site"]["v"] == "Cairo plant"
            assert v["hq-cairo.api.energy"]["ts"].endswith("Z") and v["hq-cairo.api.energy"]["v"] == 125034.5
            assert v["hq-cairo.api.note"]["f"] == ["NULL"] and v["hq-cairo.api.missing"]["f"] == ["NOT_FOUND"]
            assert v["hq-cairo.api.wrong-type"]["f"] == ["TYPE_MISMATCH"]
            assert v["hq-cairo.api.fic"]["v"] == 42.5                                     # decimal comma CSV
            assert (v["hq-cairo.api.broken"]["q"], v["hq-cairo.api.broken"]["f"]) == (12, ["HTTP_500"])
            assert (v["hq-cairo.api.gone"]["q"], v["hq-cairo.api.gone"]["f"]) == (4, ["HTTP_404"])
            api.set(lambda s: s["tanks"][0].update(level_m=3.5))
            await h.wait_for(lambda: h.mq.latest()["hq-cairo.api.t1-level"]["v"] == 3.5, timeout=5, what="new level")
            # a revoked token is renewed once, without errors on the values
            api.revoke_tokens()
            api.set(lambda s: s["tanks"][0].update(level_m=3.75))
            await h.wait_for(lambda: h.mq.latest()["hq-cairo.api.t1-level"]["v"] == 3.75, timeout=5, what="after renewal")
            assert api.token_requests == 2

            res = (await h.admin("read_now", {"tag_ids": ["hq-cairo.api.p101-speed", "hq-cairo.api.fic"]}))["result"]
            assert [(x["v"], x["q"]) for x in res["values"]] == [(1480, 192), (42.5, 192)]
            unsaved = (await h.admin("read_now", {"addresses": [{"address": {"request": "plant", "pointer": "/site"}, "data_type": "string"},
                                                                {"address": {"request": "zz", "pointer": "/x"}, "data_type": "float"}]}))["result"]
            assert [(x["v"], x["q"], "address" in x) for x in unsaved["values"]] == [("Cairo plant", 192, True), (None, 4, True)]
            t = (await h.admin("test_connection", {}))["result"]["devices"][0]
            assert not t["ok"] and "broken: HTTP 500" in t["error"]["message"] and t["info"]["server"].startswith("PlantAPI")
            reqs = (await h.admin("browse", {}))["result"]["items"]
            assert [i["name"] for i in reqs] == ["plant", "tags", "broken", "gone"]
            items = (await h.admin("browse", {"path": "plant"}))["result"]["items"]
            by = {i["address"]["pointer"]: i for i in items}
            assert by["/tanks/[id=T1]/level_m"]["data_type"] == "float" and by["/pumps/P101/running"]["data_type"] == "bool"
            adhoc = (await h.admin("browse", {"address": "/api/v1/alarms?limit=5"}))["result"]["items"]
            assert adhoc[0]["request"] == {"id": "alarms", "path": "/api/v1/alarms", "format": "json", "query": {"limit": "5"}}
            assert any(i["address"]["pointer"] == "/[id=1]/text" for i in adhoc)
            assert h.schema_errors() == []
        assert h.schema_errors() == []
    asyncio.run(run())
    assert {m for m, _ in api.requests} <= {"GET", "POST"}
    assert {p for m, p in api.requests if m == "POST"} == {"/oauth/token"}


@pytest.mark.parametrize("mode", ["basic", "bearer", "api_key-header", "api_key-query"])
def test_auth_modes(mode):
    auth_mode = mode.split("-")[0]
    api = RestApi(auth=auth_mode, password="pw", token="tok", api_key="key").start()
    conn = {"basic": {"auth": "basic", "username": "daq", "password_ref": "s"},
            "bearer": {"auth": "bearer", "token_ref": "s"},
            "api_key": {"auth": "api_key", "api_key_name": "X-API-Key" if mode.endswith("header") else "api_key",
                        "api_key_in": mode.split("-")[1] if "-" in mode else "header", "api_key_ref": "s"}}[auth_mode]
    secret = {"basic": "pw", "bearer": "tok", "api_key": "key"}[auth_mode]
    try:
        async def run(sec):
            c = RestConnector()
            c.secret = lambda ref: sec
            return (await c.test_connection(cfg(api, conn, requests=[{"id": "plant", "path": "/api/v1/plant"}], points=[])))["devices"][0]
        ok = asyncio.run(run(secret))
        assert ok["ok"], ok
        bad = asyncio.run(run("wrong"))
        assert bad["error"]["code"] == "AUTH_FAILED", bad
    finally:
        api.stop()


def test_guard_validation_and_unreachable(api):
    blocked = []
    c = RestClient({"base_url": "http://127.0.0.1:1"}, lambda r: "", lambda r: "",
                   ReadOnlyGuard("rest", ALLOW["rest"], on_block=blocked.append))
    for m in ("POST", "PUT", "DELETE", "PATCH"):
        with pytest.raises(ConnectorError) as e:
            c.get("/x", method=m)
        assert e.value.code == "OP_FORBIDDEN"
    assert blocked == ["POST", "PUT", "DELETE", "PATCH"] and ALLOW["rest"] == {"GET", "HEAD", "OAUTH_TOKEN"}
    with pytest.raises(ConnectorError) as e:
        c.get("/x")
    assert e.value.code == "CONN_REFUSED"

    bad = cfg(api, {"auth": "oauth2", "time_zone": "Mars/Base"},
              requests=[{"id": "a", "path": "/x", "format": "csv"}, {"id": "a", "path": "/y"}],
              points=[("x", {"request": "zz", "pointer": "/a"}, "float"), ("y", {"request": "a", "pointer": "/a"}, "float")])
    errs = asyncio.run(RestConnector().validate(bad))
    for frag in ("IANA", "token_url", "client_id", "used twice", "unknown request 'zz'"):
        assert any(frag in e for e in errs), (frag, errs)

    async def down():
        async with Harness(RestConnector(), site=SITE) as h:
            h.config(cfg(api, requests=[{"id": "plant", "path": "/api/v1/plant"}],
                         points=[("x", {"request": "plant", "pointer": "/site"}, "string")]) | {
                "connection": {"base_url": "http://127.0.0.1:1", "timeout_ms": 500}})
            await h.wait_for(lambda: "hq-cairo.api.x" in h.mq.latest(), timeout=10, what="value")
            assert h.mq.latest()["hq-cairo.api.x"]["q"] == 24
            # Linux refuses at once; Windows retries the connection and times out first
            assert any(e["type"] == "conn.lost" and e["attrs"]["error"] in ("CONN_REFUSED", "CONN_TIMEOUT") for e in h.mq.msgs("event"))
            assert h.schema_errors() == []
    asyncio.run(down())
