"""HTTP API and live stream (Starlette; FastAPI is built on the same framework).

Auth: roles viewer < operator < engineer < admin (Architecture section 10.2). People sign in with user name and
password (POST /api/login, accounts.py) and get a session token; admins manage users under /api/users.
Machines and scripts may use static tokens (OPCARE_API_TOKENS_FILE JSON {"<token>": {"user", "role"}}).
Both are sent as "Authorization: Bearer <token>". The live stream /api/live uses Server-Sent Events and takes
?token= because browsers cannot set headers on EventSource.
"""
from __future__ import annotations

import asyncio
import json
import pathlib
import time

from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import FileResponse, JSONResponse, Response, StreamingResponse
from starlette.routing import Mount, Route
from starlette.staticfiles import StaticFiles

from .accounts import ROLE_TEXT, AccountError, Accounts
from .assets import AssetService
from .templates import TemplateService
from .catalog import TEMPLATES
from .catalog import catalog as build_catalog
from .services import ApiError, Platform
from .store import iso_to_ms, ms_to_iso, now_ms

ROLES = {"viewer": 1, "operator": 2, "engineer": 3, "admin": 4}
PASSWORD_CHANGE_ALLOWED = {"/api/me", "/api/me/password", "/api/logout"}
WEB_DIR = pathlib.Path(__file__).resolve().parent.parent / "web"
SSE_KEEPALIVE_S = 15


def create_app(platform: Platform, tokens: dict[str, dict], demo_info: dict | None = None,
               schema_types: set[str] | None = None, login_hint: dict | str | None = None,
               accounts: Accounts | None = None) -> Starlette:
    """demo_info: shown on the configuration screen when running the demo (simulated devices to try).
    schema_types: connector types that have a configuration schema (spec), for the catalog status."""
    store = platform.store
    specified = schema_types or {"modbus", "opcua", "mqtt", "iec61850", "iec104", "dnp3", "camera", "udp", "snmp", "bacnet", "sql", "rest", "file", "hl7", "astm", "sdc", "fhir", "knx", "lon", "enip", "profinet", "s7", "melsec", "fins", "coap", "lwm2m", "amqp", "dlms", "iec62056", "mbus", "wmbus", "hart", "wits0", "witsml", "etp", "opcda", "can", "nmea2000", "ais", "teltonika", "ocpp", "sunspec", "flow", "websocket", "grpc", "mtconnect", "iolink", "datex2", "transit", "surveillance", "redfish", "ipmi", "prometheus", "netconf", "srt", "gigevision", "dicom", "webrtc", "lorawan", "zigbee", "ble", "matter"}

    accounts = accounts or Accounts(store)
    templates = TemplateService(store)
    assets = AssetService(store, templates)

    def bearer(request: Request) -> str:
        header = request.headers.get("authorization", "")
        return header[7:].strip() if header.lower().startswith("bearer ") else request.query_params.get("token", "")

    async def auth(request: Request, need: str) -> dict:
        token = bearer(request)
        who = tokens.get(token)
        if who:
            who = {**who, "kind": "token"}
        else:
            user = await accounts.session(token)
            if not user:
                raise ApiError(401, "UNAUTHORIZED", "please sign in")
            who = {**Accounts.me(user), "token": token}
            if user["must_change_password"] and request.url.path not in PASSWORD_CHANGE_ALLOWED:
                raise ApiError(403, "PASSWORD_CHANGE_REQUIRED", "change your password first")
        if ROLES.get(who["role"], 0) < ROLES[need]:
            raise ApiError(403, "FORBIDDEN", f"role {who['role']} cannot do this (needs {need})")
        return who

    async def body(request: Request) -> dict:
        try:
            return await request.json()
        except (json.JSONDecodeError, UnicodeDecodeError) as exc:
            raise ApiError(400, "BAD_REQUEST", "body is not valid JSON") from exc

    # -------------------------------------------------------------- endpoints
    async def health(request):
        res = {"status": "ok", "time": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()), "db": store.dialect}
        if login_hint:          # demo only (run_demo.py --login-hint): the sign-in box shows the demo user
            res["login_hint"] = login_hint
        return JSONResponse(res)

    async def me(request):
        who = await auth(request, "viewer")
        return JSONResponse({k: v for k, v in who.items() if k != "token"})

    # -------------------------------------------------------------- sign in, sign out, own password
    async def login(request):
        data = await body(request)
        if not isinstance(data, dict):
            raise ApiError(400, "BAD_REQUEST", "body must be {username, password}")
        return JSONResponse(await accounts.login(data.get("username"), data.get("password")))

    async def logout(request):
        who = await auth(request, "viewer")
        if who.get("kind") == "session":
            await accounts.logout(who["token"])
            await store.run(store.audit, who["user"], "logout", who["user"], "")
        return Response(status_code=204)

    async def change_password(request):
        who = await auth(request, "viewer")
        if who.get("kind") != "session":
            raise ApiError(400, "BAD_REQUEST", "access tokens have no password")
        data = await body(request)
        data = data if isinstance(data, dict) else {}
        await accounts.change_own_password({"username": who["user"]}, who["token"], data.get("current"), data.get("new"))
        return Response(status_code=204)

    # -------------------------------------------------------------- users (admins)
    async def list_users(request):
        await auth(request, "admin")
        return JSONResponse({"users": await accounts.list_users(), "roles": ROLE_TEXT})

    async def create_user(request):
        who = await auth(request, "admin")
        return JSONResponse(await accounts.create_user(who["user"], await body(request)), status_code=201)

    async def update_user(request):
        who = await auth(request, "admin")
        return JSONResponse(await accounts.update_user(who["user"], request.path_params["name"], await body(request)))

    async def reset_password(request):
        who = await auth(request, "admin")
        data = await body(request)
        await accounts.reset_password(who["user"], request.path_params["name"], data.get("password") if isinstance(data, dict) else None)
        return Response(status_code=204)

    async def delete_user(request):
        who = await auth(request, "admin")
        await accounts.delete_user(who["user"], request.path_params["name"])
        return Response(status_code=204)

    async def list_sources(request):
        await auth(request, "viewer")
        return JSONResponse(await store.run(store.list_sources))

    async def get_source(request):
        await auth(request, "viewer")
        sid = request.path_params["sid"]
        cfg = await store.run(store.get_source, sid)
        if not cfg:
            raise ApiError(404, "NOT_FOUND", f"source {sid} not found")
        status = next((s["status"] for s in await store.run(store.list_sources) if s["source_id"] == sid), None)
        return JSONResponse({"config": cfg, "status": status})

    async def create_source(request):
        who = await auth(request, "engineer")
        doc = await platform.save_source(await body(request), who["user"], create=True)
        return JSONResponse(doc, status_code=201)

    async def update_source(request):
        who = await auth(request, "engineer")
        doc = await platform.save_source(await body(request), who["user"], create=False,
                                         source_id=request.path_params["sid"])
        return JSONResponse(doc)

    async def delete_source(request):
        who = await auth(request, "admin")
        await platform.delete_source(request.path_params["sid"], who["user"])
        return Response(status_code=204)

    async def admin_op(request):
        op = request.path_params["op"]
        who = await auth(request, "viewer" if op in ("ping", "get_diagnostics") else "engineer")
        args = await body(request) if (await request.body()) else {}
        res = await platform.admin(request.path_params["sid"], op, args, who["user"],
                                   int(request.query_params.get("timeout_ms", 10000)))
        return JSONResponse(res, status_code=200 if res.get("ok") else 502)

    async def get_catalog(request):
        await auth(request, "viewer")
        available = platform.available_types if platform.available_types is not None else specified
        return JSONResponse({"types": build_catalog(set(available), specified), "available": sorted(available),
                             "templates": TEMPLATES, "secrets": platform.secrets_dir is not None, "demo": demo_info})

    async def check_source(request):
        await auth(request, "engineer")
        qp = request.query_params
        doc = await platform.check_source(await body(request), create=qp.get("mode", "create") == "create",
                                          source_id=qp.get("source_id"))
        return JSONResponse({"ok": True, "config": doc})

    async def test_unsaved(request):
        who = await auth(request, "engineer")
        qp = request.query_params
        res = await platform.test_unsaved(await body(request), who["user"], create=qp.get("mode", "create") == "create",
                                          source_id=qp.get("source_id"))
        return JSONResponse(res, status_code=200 if res.get("ok") else 502)

    async def browse_unsaved(request):
        who = await auth(request, "engineer")
        qp = request.query_params
        res = await platform.browse_unsaved(await body(request), who["user"],
                                            create=qp.get("mode", "create") == "create", source_id=qp.get("source_id"))
        return JSONResponse(res, status_code=200 if res.get("ok") else 502)

    async def list_secrets(request):
        await auth(request, "engineer")
        return JSONResponse({"names": platform.secret_names(), "managed_here": platform.secrets_dir is not None})

    async def put_secret(request):
        who = await auth(request, "engineer")
        name = request.path_params["name"]
        data = await body(request)
        platform.store_secret(name, data.get("value") if isinstance(data, dict) else None)
        await store.run(store.audit, who["user"], "store_secret", name, "")   # never the value
        return Response(status_code=204)

    async def opcua_certificate(request):
        who = await auth(request, "engineer")
        data = await body(request) if request.method == "POST" else {}
        name = (data or {}).get("name") or request.query_params.get("name") or "opcua-client"
        regenerate = request.method == "POST" and bool((data or {}).get("regenerate"))
        res = platform.opcua_certificate(name, regenerate, create=request.method == "POST")
        if res.get("created"):
            await store.run(store.audit, who["user"], "create_opcua_certificate", name, res["thumbprint"])
        return JSONResponse(res)

    async def tags(request):
        await auth(request, "viewer")
        qp = request.query_params
        return JSONResponse(await store.run(store.list_tags, qp.get("source"), qp.get("q"),
                                            min(int(qp.get("limit", 5000)), 20000)))

    async def history(request):
        await auth(request, "viewer")
        qp = request.query_params
        to_ms = iso_to_ms(qp["to"]) if "to" in qp else now_ms()
        from_ms = iso_to_ms(qp["from"]) if "from" in qp else to_ms - int(qp.get("minutes", 60)) * 60000
        rows = await store.run(store.history, request.path_params["tag"], from_ms, to_ms,
                               min(int(qp.get("limit", 2000)), 20000))
        return JSONResponse(rows)

    # -------------------------------------------------------------- history queries, retention, calculated tags (step 1.3)
    async def history_query(request):
        await auth(request, "viewer")
        res = await platform.history.query(request.query_params)
        if request.query_params.get("format") == "csv":
            return Response(platform.history.to_csv(res), media_type="text/csv; charset=utf-8",
                            headers={"Content-Disposition": 'attachment; filename="opcare-history.csv"'})
        return JSONResponse(res)

    async def history_settings(request):
        await auth(request, "viewer")
        return JSONResponse(await platform.history.settings())

    async def update_history_settings(request):
        who = await auth(request, "admin")
        return JSONResponse(await platform.history.update_settings(await body(request), who["user"]))

    def calc_view(doc: dict, latest: dict) -> dict:
        lv = latest.get(doc["tag_id"])
        return {**doc, "v": lv[0] if lv else None, "q": lv[1] if lv else None, "ts": ms_to_iso(lv[2]) if lv else None,
                "error": platform.calcs.errors.get(doc["tag_id"])}

    async def list_calcs(request):
        await auth(request, "viewer")
        docs = await store.run(store.list_calcs)
        latest = await store.run(store.latest_of, [d["tag_id"] for d in docs])
        latest.update({t: v for t, v in platform.calcs.cache.items() if t in platform.calcs.calcs})
        return JSONResponse({"calcs": [calc_view(d, latest) for d in docs]})

    async def get_calc(request):
        await auth(request, "viewer")
        tid = request.path_params["tag"]
        doc = next((d for d in await store.run(store.list_calcs) if d["tag_id"] == tid), None)
        if doc is None:
            raise ApiError(404, "NOT_FOUND", f"calculation {tid} not found")
        return JSONResponse(calc_view(doc, {tid: platform.calcs.cache[tid]} if tid in platform.calcs.cache else {}))

    async def save_calc(request, create: bool):
        who = await auth(request, "engineer")
        data = await body(request)
        tid = None if create else request.path_params["tag"]
        if not create and tid not in platform.calcs.calcs:
            raise ApiError(404, "NOT_FOUND", f"calculation {tid} not found")
        doc, calc = await platform.calcs.clean(data, create, tid)
        derived = await platform.calcs.save(doc, calc, who["user"])
        await platform.publish_derived(derived)
        await store.run(store.audit, who["user"], "calcs.create" if create else "calcs.update", doc["tag_id"], doc["expression"][:500])
        filled = 0
        days = data.get("backfill_days") if isinstance(data, dict) else None
        if isinstance(days, int) and not isinstance(days, bool) and 0 < days <= 3650:
            filled = await platform.calcs.backfill(doc["tag_id"], now_ms() - days * 86400000, now_ms())
        out = calc_view(doc, {doc["tag_id"]: platform.calcs.cache[doc["tag_id"]]} if doc["tag_id"] in platform.calcs.cache else {})
        return JSONResponse({**out, "backfilled": filled}, status_code=201 if create else 200)

    async def create_calc(request):
        return await save_calc(request, True)

    async def update_calc(request):
        return await save_calc(request, False)

    async def delete_calc(request):
        who = await auth(request, "admin")
        tid = request.path_params["tag"]
        if tid not in platform.calcs.calcs:
            raise ApiError(404, "NOT_FOUND", f"calculation {tid} not found")
        await platform.calcs.delete(tid)
        await store.run(store.audit, who["user"], "calcs.delete", tid, "")
        return JSONResponse({"deleted": tid})

    async def check_calc(request):
        await auth(request, "engineer")
        data = await body(request)
        data = data if isinstance(data, dict) else {}
        return JSONResponse(await platform.calcs.preview(str(data.get("expression") or ""), str(data.get("data_type") or "float")))

    async def backfill_calc(request):
        who = await auth(request, "engineer")
        tid = request.path_params["tag"]
        data = await body(request)
        data = data if isinstance(data, dict) else {}
        try:
            to_ms = iso_to_ms(data["to"]) if data.get("to") else now_ms()
            from_ms = iso_to_ms(data["from"]) if data.get("from") else to_ms - int(data.get("days") or 1) * 86400000
        except (ValueError, TypeError) as exc:
            raise ApiError(400, "BAD_REQUEST", f"from / to: ISO 8601 times, or days ({exc})") from None
        if to_ms <= from_ms or to_ms - from_ms > 3650 * 86400000:
            raise ApiError(400, "BAD_REQUEST", "from must be before to, at most 10 years apart")
        n = await platform.calcs.backfill(tid, from_ms, to_ms)
        await store.run(store.audit, who["user"], "calcs.backfill", tid, f"{n} values {ms_to_iso(from_ms)} – {ms_to_iso(to_ms)}")
        return JSONResponse({"tag_id": tid, "written": n})

    # -------------------------------------------------------------- alarms (roadmap step 2.1)
    async def list_alarms(request):
        await auth(request, "viewer")
        return JSONResponse(platform.alarms.list(request.query_params))

    async def alarm_summary(request):
        await auth(request, "viewer")
        return JSONResponse(platform.alarms.summary())

    async def ack_alarms(request):
        who = await auth(request, "operator")
        data = await body(request)
        data = data if isinstance(data, dict) else {}
        if data.get("all"):
            ids = [a["alarm_id"] for a in platform.alarms.list({**{k: v for k, v in data.items() if k in ("priority", "area", "asset", "rule", "tag", "state", "q")}, "limit": 10000})["alarms"]
                   if not a["acked"]]
        else:
            ids = data.get("ids")
            if not isinstance(ids, list) or not ids:
                raise ApiError(400, "BAD_REQUEST", "ids: a list of alarm ids, or all: true")
        n = await platform.alarms.ack([str(i) for i in ids][:10000], who["user"], str(data.get("comment") or "")[:500] or None)
        return JSONResponse({"acknowledged": n})

    async def shelve_alarm(request):
        who = await auth(request, "operator")
        data = await body(request)
        data = data if isinstance(data, dict) else {}
        return JSONResponse(await platform.alarms.shelve(request.path_params["aid"], data.get("minutes"), data.get("reason"), who["user"]))

    async def unshelve_alarm(request):
        who = await auth(request, "operator")
        return JSONResponse(await platform.alarms.unshelve(request.path_params["aid"], who["user"]))

    async def comment_alarm(request):
        who = await auth(request, "operator")
        data = await body(request)
        await platform.alarms.comment(request.path_params["aid"], (data or {}).get("text") if isinstance(data, dict) else None, who["user"])
        return JSONResponse({"ok": True})

    async def alarm_history(request):
        await auth(request, "viewer")
        qp = request.query_params
        to_ms = iso_to_ms(qp["to"]) if qp.get("to") else now_ms() + 1
        from_ms = iso_to_ms(qp["from"]) if qp.get("from") else to_ms - int(float(qp.get("hours") or 24) * 3600_000)
        return JSONResponse(await store.run(store.alarm_events, from_ms, to_ms, qp.get("alarm"), qp.get("tag"), qp.get("asset"), qp.get("event"),
                                            min(int(qp.get("limit") or 1000), 20000)))

    async def alarm_kpis(request):
        await auth(request, "viewer")
        return JSONResponse(await platform.alarms.kpis(max(0.1, min(float(request.query_params.get("hours") or 24), 24 * 31))))

    async def list_alarm_rules(request):
        await auth(request, "viewer")
        counts: dict[str, int] = {}
        for entries in platform.alarms.index.values():
            for r, _ in entries:
                counts[r.id] = counts.get(r.id, 0) + 1
        return JSONResponse({"rules": [{**r.doc, "tags": counts.get(rid, 0)} for rid, r in sorted(platform.alarms.rules.items())]})

    async def save_alarm_rule(request, create: bool):
        who = await auth(request, "engineer")
        rid = None if create else request.path_params["rid"]
        if not create and rid not in platform.alarms.rules:
            raise ApiError(404, "NOT_FOUND", f"alarm rule {rid} not found")
        doc = await platform.alarms.clean(await body(request), rid, templates)
        if create and doc["rule_id"] in platform.alarms.rules:
            raise ApiError(409, "EXISTS", f"alarm rule {doc['rule_id']} already exists")
        out = await platform.alarms.save_rule(doc, who["user"])
        await store.run(store.audit, who["user"], "alarm_rules.create" if create else "alarm_rules.update", doc["rule_id"], doc["name"])
        return JSONResponse(out, status_code=201 if create else 200)

    async def create_alarm_rule(request):
        return await save_alarm_rule(request, True)

    async def update_alarm_rule(request):
        return await save_alarm_rule(request, False)

    async def delete_alarm_rule(request):
        who = await auth(request, "engineer")
        await platform.alarms.delete_rule(request.path_params["rid"])
        await store.run(store.audit, who["user"], "alarm_rules.delete", request.path_params["rid"], "")
        return JSONResponse({"deleted": request.path_params["rid"]})

    async def events(request):
        await auth(request, "viewer")
        qp = request.query_params
        since = iso_to_ms(qp["since"]) if "since" in qp else 0
        return JSONResponse(await store.run(store.events, min(int(qp.get("limit", 100)), 1000), since))

    async def audit(request):
        await auth(request, "admin")
        return JSONResponse(await store.run(store.audit_log))

    async def stats(request):
        await auth(request, "viewer")
        return JSONResponse({"ingest": platform.stats, "sequences": await store.run(store.seq_stats),
                             "live_clients": len(platform.hub.clients), "dropped_clients": platform.hub.dropped_clients})

    async def live(request):
        await auth(request, "viewer")
        q = platform.hub.subscribe()

        async def stream():
            try:
                yield "retry: 3000\n\nevent: hello\ndata: {}\n\n"
                while q in platform.hub.clients:
                    try:
                        msg = await asyncio.wait_for(q.get(), SSE_KEEPALIVE_S)
                        yield f"data: {json.dumps(msg, separators=(',', ':'))}\n\n"
                    except asyncio.TimeoutError:
                        yield ": keep-alive\n\n"
            finally:
                platform.hub.unsubscribe(q)

        return StreamingResponse(stream(), media_type="text/event-stream",
                                 headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})

    # -------------------------------------------------------------- assets (ISA-95 hierarchy, roadmap step 1.1)
    async def list_assets(request):
        await auth(request, "viewer")
        return JSONResponse(await assets.tree())

    async def get_asset(request):
        await auth(request, "viewer")
        return JSONResponse(await assets.detail(request.path_params["aid"]))

    async def create_asset(request):
        who = await auth(request, "engineer")
        return JSONResponse(await assets.create(await body(request), who["user"]), status_code=201)

    async def update_asset(request):
        who = await auth(request, "engineer")
        return JSONResponse(await assets.update(request.path_params["aid"], await body(request), who["user"]))

    async def set_asset_tags(request):
        who = await auth(request, "engineer")
        data = await body(request)
        return JSONResponse(await assets.set_tags(request.path_params["aid"], data.get("tags") if isinstance(data, dict) else None, who["user"]))

    async def delete_asset(request):
        who = await auth(request, "admin")
        n = await assets.delete(request.path_params["aid"], who["user"], request.query_params.get("recursive") in ("1", "true"))
        return JSONResponse({"deleted": n})

    async def export_assets(request):
        await auth(request, "viewer")
        return JSONResponse(await assets.export())

    async def import_assets(request):
        who = await auth(request, "engineer")
        return JSONResponse(await assets.import_(await body(request), who["user"]))

    # -------------------------------------------------------------- asset templates (roadmap step 1.2)
    async def list_templates(request):
        await auth(request, "viewer")
        return JSONResponse(await templates.list())

    async def get_template(request):
        await auth(request, "viewer")
        return JSONResponse(await templates.detail(request.path_params["tid"]))

    async def create_template(request):
        who = await auth(request, "engineer")
        return JSONResponse(await templates.create(await body(request), who["user"]), status_code=201)

    async def update_template(request):
        who = await auth(request, "engineer")
        return JSONResponse(await templates.update(request.path_params["tid"], await body(request), who["user"]))

    async def delete_template(request):
        who = await auth(request, "admin")
        await templates.delete(request.path_params["tid"], who["user"])
        return JSONResponse({"deleted": request.path_params["tid"]})

    async def instantiate_template(request):
        who = await auth(request, "engineer")
        return JSONResponse(await assets.instantiate(request.path_params["tid"], await body(request), who["user"]), status_code=201)

    async def auto_bind(request):
        who = await auth(request, "viewer")
        data = await body(request)
        if isinstance(data, dict) and data.get("apply"):
            who = await auth(request, "engineer")
        return JSONResponse(await assets.auto_bind(request.path_params["aid"], data, who["user"]))

    async def index(request):
        return FileResponse(WEB_DIR / "index.html")

    # -------------------------------------------------------------- errors
    async def account_error(request, exc: AccountError):
        return JSONResponse({"error": {"code": exc.code, "message": exc.message}}, status_code=exc.status)

    async def api_error(request, exc: ApiError):
        err = {"code": exc.code, "message": exc.message}
        if exc.details is not None:
            err["details"] = exc.details
        return JSONResponse({"error": err}, status_code=exc.status)

    async def bad_value(request, exc: ValueError):
        return JSONResponse({"error": {"code": "BAD_REQUEST", "message": str(exc)[:300]}}, status_code=400)

    routes = [
        Route("/api/health", health),
        Route("/api/me", me),
        Route("/api/login", login, methods=["POST"]),
        Route("/api/logout", logout, methods=["POST"]),
        Route("/api/me/password", change_password, methods=["POST"]),
        Route("/api/users", list_users, methods=["GET"]),
        Route("/api/users", create_user, methods=["POST"]),
        Route("/api/users/{name}", update_user, methods=["PUT"]),
        Route("/api/users/{name}", delete_user, methods=["DELETE"]),
        Route("/api/users/{name}/password", reset_password, methods=["POST"]),
        Route("/api/sources", list_sources, methods=["GET"]),
        Route("/api/sources", create_source, methods=["POST"]),
        Route("/api/catalog", get_catalog),
        Route("/api/sources-check", check_source, methods=["POST"]),
        Route("/api/sources-test", test_unsaved, methods=["POST"]),
        Route("/api/sources-browse", browse_unsaved, methods=["POST"]),
        Route("/api/secrets", list_secrets, methods=["GET"]),
        Route("/api/secrets/{name}", put_secret, methods=["PUT"]),
        Route("/api/opcua-certificate", opcua_certificate, methods=["GET", "POST"]),
        Route("/api/sources/{sid}", get_source, methods=["GET"]),
        Route("/api/sources/{sid}", update_source, methods=["PUT"]),
        Route("/api/sources/{sid}", delete_source, methods=["DELETE"]),
        Route("/api/sources/{sid}/admin/{op}", admin_op, methods=["POST"]),
        Route("/api/assets", list_assets, methods=["GET"]),
        Route("/api/assets", create_asset, methods=["POST"]),
        Route("/api/assets-export", export_assets, methods=["GET"]),
        Route("/api/assets-import", import_assets, methods=["POST"]),
        Route("/api/assets/{aid}", get_asset, methods=["GET"]),
        Route("/api/assets/{aid}", update_asset, methods=["PUT"]),
        Route("/api/assets/{aid}", delete_asset, methods=["DELETE"]),
        Route("/api/assets/{aid}/tags", set_asset_tags, methods=["PUT"]),
        Route("/api/assets/{aid}/auto-bind", auto_bind, methods=["POST"]),
        Route("/api/alarms", list_alarms, methods=["GET"]),
        Route("/api/alarms-summary", alarm_summary, methods=["GET"]),
        Route("/api/alarms-ack", ack_alarms, methods=["POST"]),
        Route("/api/alarms/{aid:path}/shelve", shelve_alarm, methods=["POST"]),
        Route("/api/alarms/{aid:path}/unshelve", unshelve_alarm, methods=["POST"]),
        Route("/api/alarms/{aid:path}/comment", comment_alarm, methods=["POST"]),
        Route("/api/alarm-history", alarm_history, methods=["GET"]),
        Route("/api/alarm-kpis", alarm_kpis, methods=["GET"]),
        Route("/api/alarm-rules", list_alarm_rules, methods=["GET"]),
        Route("/api/alarm-rules", create_alarm_rule, methods=["POST"]),
        Route("/api/alarm-rules/{rid}", update_alarm_rule, methods=["PUT"]),
        Route("/api/alarm-rules/{rid}", delete_alarm_rule, methods=["DELETE"]),
        Route("/api/history", history_query, methods=["GET"]),
        Route("/api/history-settings", history_settings, methods=["GET"]),
        Route("/api/history-settings", update_history_settings, methods=["PUT"]),
        Route("/api/calcs", list_calcs, methods=["GET"]),
        Route("/api/calcs", create_calc, methods=["POST"]),
        Route("/api/calcs-check", check_calc, methods=["POST"]),
        Route("/api/calcs/{tag}", get_calc, methods=["GET"]),
        Route("/api/calcs/{tag}", update_calc, methods=["PUT"]),
        Route("/api/calcs/{tag}", delete_calc, methods=["DELETE"]),
        Route("/api/calcs/{tag}/backfill", backfill_calc, methods=["POST"]),
        Route("/api/templates", list_templates, methods=["GET"]),
        Route("/api/templates", create_template, methods=["POST"]),
        Route("/api/templates/{tid}", get_template, methods=["GET"]),
        Route("/api/templates/{tid}", update_template, methods=["PUT"]),
        Route("/api/templates/{tid}", delete_template, methods=["DELETE"]),
        Route("/api/templates/{tid}/instantiate", instantiate_template, methods=["POST"]),
        Route("/api/tags", tags),
        Route("/api/tags/{tag}/history", history),
        Route("/api/events", events),
        Route("/api/audit", audit),
        Route("/api/stats", stats),
        Route("/api/live", live),
        Route("/", index),
        Mount("/static", StaticFiles(directory=WEB_DIR), name="static"),
    ]
    return Starlette(routes=routes, exception_handlers={ApiError: api_error, AccountError: account_error, ValueError: bad_value})
