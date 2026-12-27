"""HTTP API and live stream (Starlette; FastAPI is built on the same framework).

Auth: roles viewer < operator < engineer < admin (Architecture section 10.2). People sign in with user name and
password (POST /api/login, accounts.py) and get a session token; admins manage users under /api/users.
Machines and scripts may use static tokens (OPCARE_API_TOKENS_FILE JSON {"<token>": {"user", "role"}}).
Both are sent as "Authorization: Bearer <token>"; tokens are taken from a URL nowhere else. The live stream /api/live
uses Server-Sent Events, which browsers cannot give headers: the screen fetches a one-use 30-second ticket
(POST /api/live/ticket) and opens /api/live?ticket=...; scripts may still use /api/live?token=.
Every response carries the security headers of security.py, and bodies over OPCARE_MAX_BODY_MB are refused (5.3).
"""
from __future__ import annotations

import asyncio
import json
import os
import re
import pathlib
import time
import urllib.parse
from datetime import date, datetime, timedelta

from starlette.applications import Starlette
from starlette.middleware import Middleware
from starlette.requests import Request
from starlette.responses import FileResponse, HTMLResponse, JSONResponse, PlainTextResponse, RedirectResponse, Response, StreamingResponse
from starlette.routing import Mount, Route
from starlette.staticfiles import StaticFiles

from .accounts import ROLE_TEXT, AccountError, Accounts
from .assets import AssetService
from .templates import TemplateService
from .catalog import TEMPLATES
from .catalog import catalog as build_catalog
from .security import LoginThrottle, SecurityMiddleware, StreamTickets
from .services import ApiError, Platform
from .tenancy import ALL, alarm_visible, insight_visible
from .sso import SSO
from .manuals import CUSTOMER_MANUALS, MANUALS, Library
from .partners import Partners, partner_of
from .training import Training
from .store import iso_to_ms, ms_to_iso, now_ms

ROLES = {"viewer": 1, "operator": 2, "engineer": 3, "admin": 4}
PASSWORD_CHANGE_ALLOWED = {"/api/me", "/api/me/password", "/api/logout"}
WEB_DIR = pathlib.Path(__file__).resolve().parent.parent / "web"
SSE_KEEPALIVE_S = 15
LIVE_RECHECK_S = 30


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

    throttle, tickets = LoginThrottle(), StreamTickets()
    login_banner = os.environ.get("OPCARE_LOGIN_BANNER", "").strip()[:1000]

    def bearer(request: Request) -> str:
        header = request.headers.get("authorization", "")
        if header.lower().startswith("bearer "):
            return header[7:].strip()
        if request.url.path == "/api/live":            # EventSource cannot send headers: a one-use ticket (or a script's token)
            ticket = request.query_params.get("ticket")
            return (tickets.redeem(ticket) or "") if ticket else request.query_params.get("token", "")
        return ""

    def client_ip(request: Request) -> str:
        return request.client.host if request.client else "?"

    async def auth(request: Request, need: str, tenant: bool = False) -> dict:
        """The caller, or 401/403. tenant=True: the route filters by tenant (7.1) and serves customer accounts too;
        every other route serves only Opcare staff and machines (deny by default)."""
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
        who["scope"] = await platform.tenancy.scope_async(who.get("user"), who.get("kind", "user"))
        if not who["scope"].everything and not tenant:
            raise ApiError(403, "TENANT_FORBIDDEN", "this part of the platform is for Opcare staff, not for customer accounts")
        if ROLES.get(who["role"], 0) < ROLES[need]:
            raise ApiError(403, "FORBIDDEN", f"role {who['role']} cannot do this (needs {need})")
        platform.pilot.seen(who, request.method)          # daily use, for the pilot's gate (people only, not tokens)
        return who

    def scope_of(who):
        return who.get("scope") or ALL

    def visible_asset(who, aid, need="viewer"):
        """404 for what the caller's tenant cannot see, 403 for a role too low there."""
        sc = scope_of(who)
        if sc.everything:
            return
        if not sc.asset(aid, "viewer"):
            raise ApiError(404, "NOT_FOUND", f"asset {aid} not found")
        if not sc.asset(aid, need):
            raise ApiError(403, "FORBIDDEN", f"your role on {aid} cannot do this (needs {need})")

    def wo_visible(sc, w, need="viewer"):
        if sc.everything:
            return True
        if w.get("asset_id"):
            return sc.asset(w["asset_id"], need)
        return sc.site(next(iter(sc.sites), None), need) and w.get("created_by") in {u for u, x in platform.tenancy.access.items() if x.get("tenant") == sc.tenant_id}

    async def body(request: Request) -> dict:
        try:
            return await request.json()
        except (json.JSONDecodeError, UnicodeDecodeError) as exc:
            raise ApiError(400, "BAD_REQUEST", "body is not valid JSON") from exc

    async def body_obj(request: Request) -> dict:
        """A JSON object body ({} when empty); anything else is a 400, not a crash (found by the pen test, 5.3)."""
        if not await request.body():
            return {}
        data = await body(request)
        if data is None:
            return {}
        if not isinstance(data, dict):
            raise ApiError(400, "BAD_REQUEST", "body must be a JSON object")
        return data

    # -------------------------------------------------------------- endpoints
    # -------------------------------------------------------------- measured benefit and Gate 6
    async def bn_month(request):
        await auth(request, "viewer")
        return JSONResponse(await platform.benefit.month(request.query_params.get("month") or None))

    async def bn_pdf(request):
        await auth(request, "viewer")
        m = request.query_params.get("month") or None
        data = await platform.benefit.pdf(m)
        name = f"benefit-{m or 'this-month'}.pdf"
        return Response(data, media_type="application/pdf", headers={"Content-Disposition": f'attachment; filename="{name}"'})

    async def bn_settings(request):
        who = await auth(request, "admin")
        return JSONResponse(await platform.benefit.save_settings(await body_obj(request), who["user"]))

    async def bn_gate(request):
        await auth(request, "viewer")
        return JSONResponse(platform.benefit.gate())

    async def bn_ab(request):
        who = await auth(request, "admin")
        return JSONResponse(await platform.benefit.save_ab(await body_obj(request), who["user"]))

    async def bn_sign(request):
        who = await auth(request, "engineer")
        return JSONResponse(await platform.benefit.sign(await body_obj(request), who["user"], who["role"]))

    # -------------------------------------------------------------- operations assistant (6.3)
    async def as_ask(request):
        who = await auth(request, "viewer", tenant=True)
        d = await body_obj(request)
        return JSONResponse(await platform.assistant.ask(d.get("question"), who["user"], d.get("conversation"), scope=scope_of(who)))

    async def as_conversations(request):
        who = await auth(request, "viewer", tenant=True)
        return JSONResponse({"conversations": await platform.assistant.conversations(who["user"])})

    async def as_feedback(request):
        who = await auth(request, "viewer", tenant=True)
        p = request.path_params
        return JSONResponse(await platform.assistant.feedback(p["cid"], p["tid"], await body_obj(request), who["user"]))

    async def as_settings_get(request):
        await auth(request, "engineer")
        return JSONResponse(platform.assistant.view_settings())

    async def as_settings_put(request):
        who = await auth(request, "admin")
        return JSONResponse(await platform.assistant.save_settings(await body_obj(request), who["user"]))

    # -------------------------------------------------------------- AI operations: drafts a person approves (9.3)
    async def ai_drafts(request):
        who = await auth(request, "viewer")
        q = request.query_params
        return JSONResponse({"drafts": await platform.aiops.drafts(scope_of(who), q.get("status") or None, q.get("kind") or None),
                             "settings": platform.aiops.view_settings()})

    async def ai_make(request):                                # make a draft now
        who = await auth(request, "operator")
        b = await body_obj(request)
        ao, kind = platform.aiops, b.get("kind")
        if kind == "triage":
            d = await ao.triage(who["user"])
        elif kind == "handover":
            d = await ao.handover(who["user"], area=b.get("area") or None)
        elif kind == "work_order":
            d = await ao.work_order(str(b.get("alarm_id") or ""), who["user"])
        elif kind == "schedule":
            if ROLES.get(who["role"], 0) < ROLES["engineer"]:
                raise ApiError(403, "FORBIDDEN", "an engineer asks for energy and pump schedules")
            days = b.get("days", 7)
            if not isinstance(days, int) or not 1 <= days <= 31:
                raise ApiError(400, "BAD_REQUEST", "days: 1 to 31")
            d = await ao.schedule(who["user"], days)
        else:
            raise ApiError(400, "BAD_REQUEST", "kind: triage, handover, work_order or schedule")
        return JSONResponse(d, status_code=201)

    async def ai_draft(request):
        who = await auth(request, "viewer")
        return JSONResponse(await platform.aiops.get(request.path_params["did"], scope_of(who)))

    async def ai_edit(request):
        who = await auth(request, "operator")
        return JSONResponse(await platform.aiops.edit(request.path_params["did"], await body_obj(request), who["user"], scope_of(who)))

    async def ai_approve(request):
        who = await auth(request, "operator")
        return JSONResponse(await platform.aiops.approve(request.path_params["did"], await body_obj(request), who["user"],
                                                         ROLES.get(who["role"], 0) >= ROLES["engineer"], scope_of(who)))

    async def ai_reject(request):
        who = await auth(request, "operator")
        b = await body_obj(request)
        return JSONResponse(await platform.aiops.reject(request.path_params["did"], b.get("reason"), who["user"], scope_of(who)))

    async def ai_settings_get(request):
        await auth(request, "viewer")
        return JSONResponse(platform.aiops.view_settings())

    async def ai_settings_put(request):
        who = await auth(request, "admin")
        return JSONResponse(await platform.aiops.save_settings(await body_obj(request), who["user"]))

    # -------------------------------------------------------------- predictive maintenance (6.2)
    def pm():
        if not platform.predictive:
            raise ApiError(503, "UNAVAILABLE", "predictive maintenance needs NumPy on the platform computer")
        return platform.predictive

    async def pm_list(request):
        who = await auth(request, "viewer", tenant=True)
        out = pm().list()
        sc = scope_of(who)
        if not sc.everything:
            items = [a for a in out["assets"] if sc.asset(a["asset_id"])]
            out = {"assets": items, "last_run": out["last_run"], "counts": {b: sum(a["band"] == b for a in items) for b in out["counts"]}}
        return JSONResponse(out)

    async def pm_get(request):
        who = await auth(request, "viewer", tenant=True)
        visible_asset(who, request.path_params["aid"])
        return JSONResponse(pm().get(request.path_params["aid"]))

    async def pm_run(request):
        await auth(request, "engineer")
        return JSONResponse(await pm().run("manual"))

    async def pm_settings_get(request):
        await auth(request, "engineer")
        return JSONResponse(pm().view_settings())

    async def pm_settings_put(request):
        who = await auth(request, "admin")
        return JSONResponse(await pm().save_settings(await body_obj(request), who["user"]))

    async def pm_backtest_get(request):
        await auth(request, "viewer")
        return JSONResponse(await pm().backtest() or {})

    async def pm_backtest_post(request):
        who = await auth(request, "admin")
        return JSONResponse(await pm().save_backtest(await body_obj(request), who["user"]))

    # -------------------------------------------------------------- insights and forecasts (6.1)
    async def insights_list(request):
        who = await auth(request, "viewer", tenant=True)
        q = request.query_params
        out = platform.analytics.list(q.get("state") or "open", q.get("use_case") or None)
        sc = scope_of(who)
        if not sc.everything:
            out = {"insights": [i for i in out["insights"] if insight_visible(sc, i)], "last_run": out.get("last_run")}
            out["open"] = sum(i["state"] == "open" for i in out["insights"])
            judged = [i for i in out["insights"] if i.get("verdict") in ("confirmed", "dismissed")]
            out.update(judged=len(judged), confirmed=sum(i["verdict"] == "confirmed" for i in judged),
                       live_precision=round(sum(i["verdict"] == "confirmed" for i in judged) / len(judged), 3) if judged else None)
        return JSONResponse(out)

    async def insight_get(request):
        who = await auth(request, "viewer", tenant=True)
        iid = request.path_params["iid"]
        if not insight_visible(scope_of(who), platform.analytics.get(iid)):
            raise ApiError(404, "NOT_FOUND", f"no insight {iid}")
        return JSONResponse({**platform.analytics.get(iid), "series": await platform.analytics.series(iid)})

    async def insight_feedback(request):
        who = await auth(request, "operator", tenant=True)
        if not insight_visible(scope_of(who), platform.analytics.get(request.path_params["iid"])):
            raise ApiError(404, "NOT_FOUND", "no such insight")
        return JSONResponse(await platform.analytics.feedback(request.path_params["iid"], await body_obj(request), who["user"]))

    async def forecasts_list(request):
        who = await auth(request, "viewer", tenant=True)
        return JSONResponse({"forecasts": [f for f in platform.analytics.forecasts.values() if scope_of(who).tag(f["target"])]})

    async def analytics_settings_get(request):
        await auth(request, "engineer")
        return JSONResponse(platform.analytics.view_settings())

    async def analytics_settings_put(request):
        who = await auth(request, "admin")
        return JSONResponse(await platform.analytics.save_settings(await body_obj(request), who["user"]))

    async def analytics_run(request):
        await auth(request, "engineer")
        return JSONResponse(await platform.analytics.run("manual"))

    async def analytics_backtest_get(request):
        await auth(request, "viewer")
        return JSONResponse(await platform.analytics.backtest() or {})

    async def analytics_backtest_post(request):
        who = await auth(request, "admin")
        return JSONResponse(await platform.analytics.save_backtest(await body_obj(request), who["user"]))

    # -------------------------------------------------------------- site acceptance test (Gate 5)
    async def sat_list(request):
        await auth(request, "viewer")
        return JSONResponse([platform.sat.summary(d) for d in platform.sat.docs.values()])

    async def sat_create(request):
        who = await auth(request, "engineer")
        return JSONResponse(await platform.sat.create(await body_obj(request), who["user"]), status_code=201)

    async def sat_get(request):
        await auth(request, "viewer")
        return JSONResponse(platform.sat.get(request.path_params["sid"]))

    async def sat_update(request):
        who = await auth(request, "engineer")
        return JSONResponse(await platform.sat.update(request.path_params["sid"], await body_obj(request), who["user"]))

    async def sat_delete(request):
        who = await auth(request, "admin")
        await platform.sat.delete(request.path_params["sid"], who["user"])
        return Response(status_code=204)

    async def sat_action(request):
        sid, act = request.path_params["sid"], request.path_params["act"]
        who = await auth(request, "engineer")
        if act not in ("start", "evaluate", "issue", "reopen"):
            raise ApiError(404, "NOT_FOUND", f"no action {act}")
        if act in ("issue", "reopen"):
            who = await auth(request, "admin")
        s = platform.sat
        res = await (s.begin(sid, who["user"]) if act == "start" else s.evaluate(sid, who["user"]) if act == "evaluate"
                     else s.issue(sid, who["user"]) if act == "issue" else s.reopen(sid, await body_obj(request), who["user"]))
        return JSONResponse(res)

    async def sat_record(request):
        who = await auth(request, "engineer")
        return JSONResponse(await platform.sat.record(request.path_params["sid"], request.path_params["tid"], await body_obj(request), who["user"]))

    async def sat_punch_add(request):
        who = await auth(request, "engineer")
        return JSONResponse(await platform.sat.punch(request.path_params["sid"], await body_obj(request), who["user"]))

    async def sat_punch_update(request):
        who = await auth(request, "engineer")
        return JSONResponse(await platform.sat.punch(request.path_params["sid"], await body_obj(request), who["user"], request.path_params["pid"]))

    async def sat_pdf(request):
        await auth(request, "viewer")
        data, name = await platform.sat.pdf(request.path_params["sid"])
        return Response(data, media_type="application/pdf", headers={"Content-Disposition": f'attachment; filename="{name}"'})

    async def sat_signed(request):
        who = await auth(request, "admin")
        data = await request.body()
        return JSONResponse(await platform.sat.upload_signed(request.path_params["sid"], data, who["user"]))

    async def sat_gate(request):
        await auth(request, "viewer")
        return JSONResponse(platform.sat.gate(request.path_params["sid"]))

    # -- single sign-on for customers' people (7.1). Public by design: the identity provider vouches for the person
    sso = SSO(platform, accounts) if accounts else None

    def base_url(request) -> str:
        return (platform.notify.public_url or str(request.base_url)).rstrip("/")

    def sso_landing(code: str | None = None, error: str | None = None):
        frag = f"sso={code}" if code else "sso-error=" + urllib.parse.quote(str(error or "sign-in failed")[:300])
        return RedirectResponse(f"/#{frag}", status_code=303)

    async def sso_options(request):
        """The sign-in choices of one organization (its tenant id, typed on the sign-in page): none for an unknown one."""
        tid = (request.query_params.get("tenant") or "").strip().lower()
        if not sso:
            return JSONResponse({"providers": []})
        return JSONResponse({"providers": [{k: p[k] for k in ("id", "kind", "name", "tenant_name", "tenant_name_ar")} for p in sso.public_options() if p["tenant"] == tid]})

    async def sso_start(request):
        if not sso:
            raise ApiError(404, "NOT_FOUND", "single sign-on is not set up")
        tid, pid = request.path_params["tid"], request.path_params["pid"]
        _, prov = sso.provider(tid, pid)
        if prov["kind"] == "oidc":
            return RedirectResponse(sso.oidc_start(tid, pid, base_url(request) + "/api/sso/oidc/callback"), status_code=302)
        if prov["kind"] == "saml":
            return RedirectResponse(sso.saml_start(tid, pid, base_url(request)), status_code=302)
        raise ApiError(400, "BAD_REQUEST", "a directory (LDAP) sign-in takes a user name and password: POST /api/sso/ldap")

    async def sso_oidc_callback(request):
        q = request.query_params
        try:
            session = await sso.oidc_callback(q.get("state"), q.get("code"), q.get("error"), client_ip(request))
        except ApiError as e:
            return sso_landing(error=e.message)
        return sso_landing(sso.issue_code(session))

    async def sso_saml_acs(request):
        form = dict(urllib.parse.parse_qsl((await request.body()).decode("utf-8", "replace"), keep_blank_values=True))   # no multipart package needed
        try:
            session = await sso.saml_acs(str(form.get("SAMLResponse") or ""), str(form.get("RelayState") or ""), client_ip(request))
        except ApiError as e:
            return sso_landing(error=e.message)
        return sso_landing(sso.issue_code(session))

    async def sso_saml_metadata(request):
        return Response(sso.saml_metadata(base_url(request)), media_type="application/samlmetadata+xml")

    async def sso_ldap(request):
        ip = client_ip(request)
        if throttle.blocked(ip):
            raise ApiError(429, "LOCKED", "too many failed sign-ins from this address; try again in 5 minutes")
        d = await body_obj(request)
        try:
            return JSONResponse(await sso.ldap_login(str(d.get("tenant") or ""), str(d.get("provider") or ""), d.get("username"), d.get("password"), ip))
        except ApiError as e:
            if e.status == 401:
                throttle.failed(ip)
            raise

    async def sso_redeem(request):
        d = await body_obj(request)
        return JSONResponse(sso.redeem(d.get("code")))

    async def health(request):
        res = {"status": "ok", "time": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()), "db": store.dialect}
        if login_hint:          # demo only (run_demo.py --login-hint): the sign-in box shows the demo user
            res["login_hint"] = login_hint
        if login_banner:        # system use notification shown above the sign-in box (IEC 62443-3-3 SR 1.12)
            res["banner"] = login_banner
        return JSONResponse(res)

    async def me(request):
        who = await auth(request, "viewer", tenant=True)
        from . import __version__
        out = {k: v for k, v in who.items() if k not in ("token", "scope")}
        if who.get("kind") != "token":
            out["version"] = __version__                          # signed-in people only: health does not tell the version
        sc = scope_of(who)
        if not sc.everything:
            out["tenant"] = {"tenant_id": sc.tenant_id, "name": sc.tenant.get("name"), "name_ar": sc.tenant.get("name_ar")}
            if partner_of(who):                                    # a partner's person (7.3): their partner's name
                p = await platform.partners.get(partner_of(who)) if getattr(platform, "partners", None) else None
                out["tenant"].update(name=(p or {}).get("name"), partner=partner_of(who))
            out["roles"] = sc.assignments
        elif who.get("kind") != "token":                         # Opcare's staff see the licence banner (7.2); customers and machines do not
            st = await platform.licensing.status()
            out["licence"] = {"state": st["state"], "banner": st["banner"], "development": st["development"], "evaluation": st["evaluation"]}
        return JSONResponse(out)

    # -------------------------------------------------------------- sign in, sign out, own password
    async def login(request):
        data = await body(request)
        if not isinstance(data, dict):
            raise ApiError(400, "BAD_REQUEST", "body must be {username, password}")
        ip = client_ip(request)
        if throttle.blocked(ip):
            raise ApiError(429, "LOCKED", "too many failed sign-ins from this address; try again in 5 minutes")
        try:
            return JSONResponse(await accounts.login(data.get("username"), data.get("password"), client=ip))
        except AccountError as exc:
            if exc.status == 401:
                throttle.failed(ip)
                if throttle.blocked(ip):
                    await store.run(store.audit, "?", "address_blocked", ip, f"{throttle.limit} failed sign-ins in 5 min")
            raise

    async def logout(request):
        who = await auth(request, "viewer", tenant=True)
        if who.get("kind") == "session":
            await accounts.logout(who["token"])
            await store.run(store.audit, who["user"], "logout", who["user"], "")
        return Response(status_code=204)

    async def change_password(request):
        who = await auth(request, "viewer", tenant=True)
        if who.get("kind") != "session":
            raise ApiError(400, "BAD_REQUEST", "access tokens have no password")
        data = await body(request)
        data = data if isinstance(data, dict) else {}
        await accounts.change_own_password({"username": who["user"]}, who["token"], data.get("current"), data.get("new"))
        return Response(status_code=204)

    # -------------------------------------------------------------- users (admins)
    # -- people. Opcare's admins manage everyone; an admin of a whole tenant ("*") manages that tenant's people (7.1)
    def tenant_admin(who) -> bool:
        sc = scope_of(who)
        return sc.everything or any(a["asset"] == "*" and a["role"] == "admin" for a in sc.assignments)

    async def people_admin(request, target: str | None = None):
        who = await auth(request, "admin", tenant=True)
        sc = scope_of(who)
        if not tenant_admin(who):
            raise ApiError(403, "FORBIDDEN", "only an admin of the whole tenant manages its people")
        if target is not None and not sc.everything:
            acc = platform.tenancy.access.get(target)
            if not acc or acc.get("tenant") != sc.tenant_id:
                raise ApiError(404, "NOT_FOUND", f"user {target} not found")
        return who

    def with_access(u: dict) -> dict:
        acc = platform.tenancy.access.get(u["username"])
        return {**u, "tenant": acc and acc["tenant"], "roles": acc and acc["assignments"], "source": (acc or {}).get("source") or "local"}

    async def list_users(request):
        who = await people_admin(request)
        sc = scope_of(who)
        users = [with_access(u) for u in await accounts.list_users()]
        if not sc.everything:
            users = [u for u in users if u["tenant"] == sc.tenant_id]
        return JSONResponse({"users": users, "roles": ROLE_TEXT, "tenants": [{"tenant_id": t["tenant_id"], "name": t["name"]} for t in platform.tenancy.tenants.values()]
                             if sc.everything else [{"tenant_id": sc.tenant_id, "name": sc.tenant.get("name")}]})

    async def create_user(request):
        who = await people_admin(request)
        sc = scope_of(who)
        data = await body(request)
        data = data if isinstance(data, dict) else {}
        tenant = data.get("tenant") or None if sc.everything else sc.tenant_id
        roles = None
        if tenant:                                         # check the roles before the account exists
            t = platform.tenancy.tenants.get(tenant)
            if not t:
                raise ApiError(400, "BAD_REQUEST", f"no tenant {tenant}")
            await platform.tenancy.tree.ready()
            roles = platform.tenancy.check_assignments(t, data.get("roles"))
            data = {**data, "role": platform.tenancy.top_role(roles)}
        u = await accounts.create_user(who["user"], data)
        if tenant:
            await platform.tenancy.set_access(u["username"], tenant, roles, who["user"], sc)
        return JSONResponse(with_access(u), status_code=201)

    async def update_user(request):
        name = request.path_params["name"]
        who = await people_admin(request, name)
        data = await body(request)
        data = data if isinstance(data, dict) else {}
        acc = platform.tenancy.access.get(name)
        if acc:                                            # a customer's person: the role follows their roles on assets
            data = {**data, "role": platform.tenancy.top_role(acc["assignments"])}
        return JSONResponse(with_access(await accounts.update_user(who["user"], name, data)))

    async def set_user_access(request):
        """PUT {tenant: id | null, roles: [{asset, role}]}: which customer a person belongs to and their roles on assets."""
        name = request.path_params["name"]
        who = await auth(request, "admin", tenant=True)
        sc = scope_of(who)
        if not tenant_admin(who):
            raise ApiError(403, "FORBIDDEN", "only an admin of the whole tenant manages its people")
        u = await store.run(store.get_user, name)
        cur = platform.tenancy.access.get(name)
        if not u or (not sc.everything and (cur or {}).get("tenant") != sc.tenant_id):
            raise ApiError(404, "NOT_FOUND", f"user {name} not found")
        data = await body_obj(request)
        tenant = data.get("tenant") if sc.everything else sc.tenant_id
        if name == who["user"] and not sc.everything and not any(a.get("asset") == "*" and a.get("role") == "admin" for a in data.get("roles") or []):
            raise ApiError(400, "SELF", "you cannot remove your own admin role on the whole tenant")
        if not tenant and u["role"] == "admin" and not sc.everything:
            raise ApiError(403, "FORBIDDEN", "only Opcare's admins make someone Opcare staff")
        doc = await platform.tenancy.set_access(name, tenant or None, data.get("roles"), who["user"], sc, (cur or {}).get("source") or "local", (cur or {}).get("external_id"))
        role = platform.tenancy.top_role(doc["assignments"]) if doc else ("viewer" if cur else u["role"])
        if role != u["role"]:
            await store.run(store.update_user, name, u["name"], u["email"], role, u["active"])
        await store.run(store.delete_user_sessions, name, None)   # the new roles apply from the next sign-in
        return JSONResponse(with_access(await accounts._public(name)))

    async def reset_password(request):
        who = await people_admin(request, request.path_params["name"])
        data = await body(request)
        await accounts.reset_password(who["user"], request.path_params["name"], data.get("password") if isinstance(data, dict) else None)
        return Response(status_code=204)

    async def end_sessions(request):
        who = await people_admin(request, request.path_params["name"])
        await accounts.end_sessions(who["user"], request.path_params["name"])
        return Response(status_code=204)

    async def delete_user(request):
        name = request.path_params["name"]
        who = await people_admin(request, name)
        await accounts.delete_user(who["user"], name)
        if name in platform.tenancy.access:
            await store.run(store.delete_access, name)
            platform.tenancy.access.pop(name, None)
        return Response(status_code=204)

    # -- the manuals (7.3): operator, administrator, integrator; customers' people get the first two
    manuals = Library()
    manual_pdfs: dict = {}

    def manuals_allowed(who):
        """Staff and partners' people: every manual; customers' people: the operator and administrator manuals."""
        return MANUALS if scope_of(who).everything or partner_of(who) else {m: MANUALS[m] for m in CUSTOMER_MANUALS}

    async def docs_index(request):
        who = await auth(request, "viewer", tenant=True)
        return JSONResponse({"manuals": await asyncio.to_thread(manuals.index, manuals_allowed(who))})

    async def docs_chapter(request):
        who = await auth(request, "viewer", tenant=True)
        pp = request.path_params
        if pp["manual"] not in manuals_allowed(who):
            raise ApiError(404, "NOT_FOUND", "no such manual")
        ch = await asyncio.to_thread(manuals.chapter, pp["manual"], pp["lang"], pp["chapter"])
        if not ch:
            raise ApiError(404, "NOT_FOUND", "no such chapter")
        return JSONResponse(ch)

    async def docs_search(request):
        who = await auth(request, "viewer", tenant=True)
        q = request.query_params
        lang = q.get("lang") if q.get("lang") in ("en", "ar") else "en"
        return JSONResponse({"hits": await asyncio.to_thread(manuals.search, str(q.get("q") or "")[:200], lang, manuals_allowed(who))})

    async def docs_pdf(request):
        who = await auth(request, "viewer", tenant=True)
        m, lang = request.path_params["manual"], request.path_params["lang"]
        if m not in manuals_allowed(who) or lang not in ("en", "ar") or not manuals.chapters(m, lang):
            raise ApiError(404, "NOT_FOUND", "no such manual")
        key = (m, lang, max((f.stat().st_mtime for f in (manuals.root / m / lang).glob("*.md")), default=0))
        if key not in manual_pdfs:
            manual_pdfs[key] = await asyncio.to_thread(manuals.pdf, m, lang)
        return Response(manual_pdfs[key], media_type="application/pdf",
                        headers={"Content-Disposition": f'attachment; filename="opcare-{m}-manual-{lang}.pdf"'})

    # -- industry packs (step 8.1): a whole building type set up in one step
    async def packs_list(request):
        await auth(request, "engineer")
        return JSONResponse({"packs": [platform.industry.catalogue()]})

    async def pack_preview(request):
        await auth(request, "engineer")
        if request.path_params["pack"] != "buildings":
            raise ApiError(404, "NOT_FOUND", "no such pack")
        return JSONResponse(await platform.industry.preview(request.path_params["kind"], await body(request)))

    async def pack_apply(request):
        who = await auth(request, "engineer")
        if request.path_params["pack"] != "buildings":
            raise ApiError(404, "NOT_FOUND", "no such pack")
        return JSONResponse(await platform.industry.apply(request.path_params["kind"], await body(request), who["user"]))

    # -- the real pilot site kit (step 8.2): tag mapping, commissioning, Gate 8; remote support
    kit = platform.sitekit

    async def taglists_get(request):
        await auth(request, "engineer")
        return JSONResponse({"lists": await kit.lists(request.query_params.get("site"))})

    async def taglists_post(request):
        who = await auth(request, "engineer")
        return JSONResponse(await kit.import_list(await body_obj(request), who["user"]), status_code=201)

    async def taglist_get(request):
        await auth(request, "engineer")
        doc = await kit.get_list(request.path_params["lid"])
        if request.path_params.get("fmt") == "csv":
            return Response(kit.to_csv(doc), media_type="text/csv; charset=utf-8",
                            headers={"Content-Disposition": f'attachment; filename="tag-mapping-{doc["site"]}-{doc["list_id"]}.csv"'})
        return JSONResponse(kit.view(doc))

    async def taglist_delete(request):
        who = await auth(request, "engineer")
        await kit.delete_list(request.path_params["lid"], who["user"])
        return JSONResponse({"deleted": request.path_params["lid"]})

    async def taglist_apply(request):
        who = await auth(request, "engineer")
        return JSONResponse(await kit.apply(request.path_params["lid"], await body_obj(request), who["user"]))

    async def commissioning_list(request):
        await auth(request, "engineer")
        return JSONResponse({"sites": await kit.live_sites()})

    async def commissioning_get(request):
        await auth(request, "engineer")
        return JSONResponse(await kit.commissioning(request.path_params["site"]))

    async def commissioning_mark(request):
        who = await auth(request, "engineer")
        return JSONResponse(await kit.mark(request.path_params["site"], await body_obj(request), who["user"]))

    async def commissioning_live(request):
        who = await auth(request, "admin")
        return JSONResponse(await kit.go_live(request.path_params["site"], await body_obj(request), who["user"]))

    async def gate8_get(request):
        await auth(request, "engineer")
        return JSONResponse(await kit.gate8(request.path_params["site"]))

    async def gate8_sign(request):
        who = await auth(request, "admin")
        return JSONResponse(await kit.sign8(request.path_params["site"], await body_obj(request), who))

    sup = platform.support

    async def support_link_get(request):
        await auth(request, "admin")
        return JSONResponse(sup.link_status())

    async def support_link_put(request):
        who = await auth(request, "admin")
        return JSONResponse(await sup.save_link(await body_obj(request), who["user"]))

    async def support_link_send(request):
        await auth(request, "admin")
        return JSONResponse(await sup.send())

    async def support_link_bundle(request):
        who = await auth(request, "admin")
        if request.method == "GET":
            data = await sup.bundle()
            await store.run(store.audit, who["user"], "support.bundle-download", "", f"{len(data)} bytes")
            return Response(data, media_type="application/zip", headers={"Content-Disposition": 'attachment; filename="opcare-support-bundle.zip"'})
        return JSONResponse(await sup.send_bundle(who["user"]))

    # -- the residents' app (step 9.2): the association's side, the gate, and the residents' own routes
    rs = platform.residents

    def site_admin(who, site):
        sc = scope_of(who)
        if not (sc.everything or sc.site(site, "admin")):
            raise ApiError(403, "FORBIDDEN", f"needs admin of site {site}")

    async def residents_list(request):
        who = await auth(request, "admin", tenant=True)
        if request.method == "POST":
            b = await body_obj(request)
            await platform.tenancy.tree.ready()
            site_admin(who, platform.tenancy.tree.root_of(str(b.get("villa") or "")) or "")
            return JSONResponse(await rs.save(None, b, who["user"]), status_code=201)
        sc = scope_of(who)
        return JSONResponse({"residents": [r for r in await rs.list(request.query_params.get("site")) if sc.everything or sc.site(r["site"], "admin")]})

    async def resident_one(request):
        who = await auth(request, "admin", tenant=True)
        rid = request.path_params["rid"]
        cur = await store.run(store.get_record, "resident", rid)
        if not cur:
            raise ApiError(404, "NOT_FOUND", f"no resident {rid}")
        site_admin(who, cur["site"])
        if request.method == "DELETE":
            await rs.delete(rid, who["user"])
            return JSONResponse({"deleted": rid})
        b = await body_obj(request)
        if "villa" in b:
            await platform.tenancy.tree.ready()
            site_admin(who, platform.tenancy.tree.root_of(str(b["villa"])) or "")
        return JSONResponse(await rs.save(rid, b, who["user"]))

    async def resident_invite_send(request):
        who = await auth(request, "admin", tenant=True)
        cur = await store.run(store.get_record, "resident", request.path_params["rid"])
        if not cur:
            raise ApiError(404, "NOT_FOUND", "no such resident")
        site_admin(who, cur["site"])
        return JSONResponse(await rs.invite(cur["resident_id"], who["user"]))

    async def residents_welcome(request):
        """The residents' welcome letter (PDF, English or Arabic) for the owners' association to print and hand out."""
        who = await auth(request, "admin", tenant=True)
        q = request.query_params
        lang, site = q.get("lang", "en"), q.get("site") or ""
        if lang not in ("en", "ar"):
            raise ApiError(400, "BAD_REQUEST", "lang: en or ar")
        sc = scope_of(who)
        if not sc.everything and not sc.site(site, "admin"):
            raise ApiError(404, "NOT_FOUND", f"no site {site}")
        a = await store.run(store.get_asset, site) if site else None
        if site and not a:
            raise ApiError(404, "NOT_FOUND", f"no site {site}")
        name = ((a.get("name_ar") or a.get("name")) if lang == "ar" else a.get("name")) if a else ""
        base = platform.notify.public_url or str(request.base_url).rstrip("/")
        from .residents import welcome_pdf
        pdf = await asyncio.to_thread(welcome_pdf, name or ("المجمع" if lang == "ar" else "the compound"), f"{base}/resident/", lang, (q.get("contact") or "")[:200])
        return Response(pdf, media_type="application/pdf", headers={"Content-Disposition": f'attachment; filename="residents-welcome-{site or "site"}-{lang}.pdf"'})

    async def residents_import(request):
        who = await auth(request, "admin", tenant=True)
        sc = scope_of(who)
        await platform.tenancy.tree.ready()
        allow = None if sc.everything else (lambda villa: sc.site(platform.tenancy.tree.root_of(villa) or "", "admin"))
        return JSONResponse(await rs.import_csv((await body_obj(request)).get("csv"), who["user"], allow))

    async def resident_notices(request):
        who = await auth(request, "admin", tenant=True)
        if request.method == "POST":
            b = await body_obj(request)
            site_admin(who, str(b.get("site") or ""))
            return JSONResponse(await rs.save_notice(b, who["user"]), status_code=201)
        sc = scope_of(who)
        return JSONResponse({"notices": [x for x in await rs.notices(request.query_params.get("site")) if sc.everything or sc.site_visible(x["site"])]})

    async def resident_notice_delete(request):
        who = await auth(request, "admin", tenant=True)
        n = await store.run(store.get_record, "resident_notice", request.path_params["nid"])
        if not n:
            raise ApiError(404, "NOT_FOUND", "no such notice")
        site_admin(who, n["site"])
        await rs.delete_notice(n["notice_id"], who["user"])
        return JSONResponse({"deleted": n["notice_id"]})

    async def gate_pass_check(request):
        who = await auth(request, "operator", tenant=True)
        b = await body_obj(request)
        res = await rs.check_pass(b.get("code"), who["user"], use=b.get("use", True) is not False)
        sc = scope_of(who)
        if res.get("villa") and not sc.everything:
            await platform.tenancy.tree.ready()
            if not sc.site_visible(platform.tenancy.tree.root_of(res["villa"])):
                return JSONResponse({"valid": False, "why": "unknown pass"})
        return JSONResponse(res)

    async def resident_auth(request):
        return await rs.session(bearer(request))

    # -- residents' fees: the association issues charges, residents pay by Paymob or Fawry, the gateways' signed callbacks
    pay = platform.payments

    villas_of_site = pay.villas_of_site
    bills = platform.bills

    async def tariff_get(request):
        who = await auth(request, "admin", tenant=True)
        site_admin(who, request.path_params["site"])
        return JSONResponse(await bills.tariff(request.path_params["site"]))

    async def tariff_put(request):
        who = await auth(request, "admin", tenant=True)
        site_admin(who, request.path_params["site"])
        platform.licensing.require("residents")
        return JSONResponse(await bills.save_tariff(request.path_params["site"], await body_obj(request), who["user"]))

    async def bill_runs(request):
        who = await auth(request, "admin", tenant=True)
        if request.method == "POST":
            b = await body_obj(request)
            site_admin(who, str(b.get("site") or ""))
            platform.licensing.require("residents")
            if not b.get("site"):
                raise ApiError(400, "BAD_REQUEST", "site: required")
            return JSONResponse(await bills.draft(str(b["site"]), b.get("month"), who["user"], villas_of_site), status_code=201)
        sc = scope_of(who)
        runs = [r for r in await bills.runs(request.query_params.get("site")) if sc.everything or sc.site(r["site"], "admin")]
        return JSONResponse({"runs": [{k: r.get(k) for k in ("run_id", "site", "month", "state", "to_date", "totals", "created", "issued_at")} for r in runs]})

    async def bill_run_get(request):
        who = await auth(request, "admin", tenant=True)
        r = await bills.get(request.path_params["rid"])
        site_admin(who, r["site"])
        return JSONResponse(r)

    async def bill_run_delete(request):
        who = await auth(request, "admin", tenant=True)
        r = await bills.get(request.path_params["rid"])
        site_admin(who, r["site"])
        await bills.discard(r["run_id"], who["user"])
        return JSONResponse({"deleted": r["run_id"]})

    async def bill_run_line(request):
        who = await auth(request, "admin", tenant=True)
        r = await bills.get(request.path_params["rid"])
        site_admin(who, r["site"])
        return JSONResponse(await bills.edit_line(r["run_id"], await body_obj(request), who["user"]))

    fees = platform.fees

    async def recurring_list(request):
        who = await auth(request, "admin", tenant=True)
        if request.method == "POST":
            b = await body_obj(request)
            site_admin(who, str(b.get("site") or ""))
            platform.licensing.require("residents")
            return JSONResponse(await fees.save_recurring(None, b, who["user"], villas_of_site), status_code=201)
        sc = scope_of(who)
        return JSONResponse({"recurring": [r for r in await fees.recurring(request.query_params.get("site")) if sc.everything or sc.site(r["site"], "admin")]})

    async def recurring_one(request):
        who = await auth(request, "admin", tenant=True)
        rid = request.path_params["rid"]
        cur = await store.run(store.get_record, "recurring_charge", rid)
        if not cur:
            raise ApiError(404, "NOT_FOUND", f"no recurring charge {rid}")
        site_admin(who, cur["site"])
        if request.method == "DELETE":
            await fees.delete_recurring(rid, who["user"])
            return JSONResponse({"deleted": rid})
        b = await body_obj(request)
        b.pop("site", None)
        return JSONResponse(await fees.save_recurring(rid, b, who["user"], villas_of_site))

    async def fees_settings_get(request):
        who = await auth(request, "admin", tenant=True)
        site_admin(who, request.path_params["site"])
        return JSONResponse(await fees.settings(request.path_params["site"]))

    async def fees_settings_put(request):
        who = await auth(request, "admin", tenant=True)
        site_admin(who, request.path_params["site"])
        return JSONResponse(await fees.save_settings(request.path_params["site"], await body_obj(request), who["user"]))

    async def collections(request):
        who = await auth(request, "admin", tenant=True)
        q = request.query_params
        site = q.get("site") or ""
        site_admin(who, site)
        rep = await fees.collections(site, q.get("from"), q.get("to"))
        rep.pop("_charges")
        return JSONResponse(rep)

    async def collections_xlsx(request):
        who = await auth(request, "admin", tenant=True)
        q = request.query_params
        site = q.get("site") or ""
        site_admin(who, site)
        rep = await fees.collections(site, q.get("from"), q.get("to"))
        name = (await store.run(store.get_asset, site) or {}).get("name") or site
        data = await asyncio.to_thread(fees.workbook, rep, name, platform.performance.tz)
        await store.run(store.audit, who["user"], "fees.collections-export", site, f"{rep['from']}..{rep['to']}")
        return Response(data, media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                        headers={"Content-Disposition": f'attachment; filename="collections-{site}-{rep["from"]}-{rep["to"]}.xlsx"'})

    # -- the board's view: money, utilities and service, and the monthly board pack
    board = platform.board

    def board_site(who, site, need="viewer"):
        sc = scope_of(who)
        if sc.everything:
            return
        if not sc.site(site, "viewer"):
            raise ApiError(404, "NOT_FOUND", f"no site {site}")
        if need == "admin" and not sc.site(site, "admin"):
            raise ApiError(403, "FORBIDDEN", f"needs admin of site {site}")

    async def board_month(request):
        who = await auth(request, "viewer", tenant=True)
        board_site(who, request.path_params["site"])
        return JSONResponse(await board.month(request.path_params["site"], request.query_params.get("month")))

    async def board_pack(request):
        who = await auth(request, "viewer", tenant=True)
        site = request.path_params["site"]
        board_site(who, site)
        rep = await board.month(site, request.query_params.get("month"))
        lang = "ar" if request.query_params.get("lang") == "ar" else "en"
        a = await store.run(store.get_asset, site) or {}
        name = (a.get("name_ar") if lang == "ar" else None) or a.get("name") or site
        data = await asyncio.to_thread(board.pack_pdf, rep, name, lang)
        await store.run(store.audit, who["user"], "board.pack", site, f"{rep['month']} {lang}")
        return Response(data, media_type="application/pdf", headers={"Content-Disposition": f'attachment; filename="board-pack-{site}-{rep["month"]}-{lang}.pdf"'})

    async def board_settings_get(request):
        who = await auth(request, "viewer", tenant=True)
        board_site(who, request.path_params["site"])
        return JSONResponse(await board.settings(request.path_params["site"]))

    async def board_settings_put(request):
        who = await auth(request, "admin", tenant=True)
        board_site(who, request.path_params["site"], "admin")
        return JSONResponse(await board.save_settings(request.path_params["site"], await body_obj(request), who["user"]))

    async def board_budget_get(request):
        who = await auth(request, "viewer", tenant=True)
        board_site(who, request.path_params["site"])
        try:
            year = int(request.path_params["year"])
        except ValueError:
            raise ApiError(400, "BAD_REQUEST", "year") from None
        return JSONResponse(await board.budget(request.path_params["site"], year))

    async def board_budget_put(request):
        who = await auth(request, "admin", tenant=True)
        board_site(who, request.path_params["site"], "admin")
        try:
            year = int(request.path_params["year"])
        except ValueError:
            raise ApiError(400, "BAD_REQUEST", "year") from None
        return JSONResponse(await board.save_budget(request.path_params["site"], year, await body_obj(request), who["user"]))

    async def board_expenses(request):
        site = request.path_params["site"]
        who = await auth(request, "viewer", tenant=True)
        board_site(who, site)
        return JSONResponse({"expenses": await board.expenses(site, request.query_params.get("month"))})

    async def board_expense_add(request):
        site = request.path_params["site"]
        who = await auth(request, "admin", tenant=True)
        board_site(who, site, "admin")
        return JSONResponse(await board.add_expense(site, await body_obj(request), who["user"]), status_code=201)

    async def board_expense_delete(request):
        who = await auth(request, "admin", tenant=True)
        doc = await store.run(store.get_record, "board_expense", request.path_params["eid"])
        if not doc:
            raise ApiError(404, "NOT_FOUND", "no such expense")
        board_site(who, doc["site"], "admin")
        await board.delete_expense(doc["expense_id"], who["user"])
        return JSONResponse({"deleted": doc["expense_id"]})

    async def bill_run_issue(request):
        who = await auth(request, "admin", tenant=True)
        r = await bills.get(request.path_params["rid"])
        site_admin(who, r["site"])
        return JSONResponse(await bills.issue(r["run_id"], who["user"]))

    async def payment_settings_get(request):
        who = await auth(request, "admin", tenant=True)
        site = request.path_params["site"]
        site_admin(who, site)
        return JSONResponse(await pay.settings(site))

    async def payment_settings_put(request):
        who = await auth(request, "admin", tenant=True)
        site = request.path_params["site"]
        site_admin(who, site)
        platform.licensing.require("residents")
        return JSONResponse(await pay.save_settings(site, await body_obj(request), who["user"]))

    async def charges_list(request):
        who = await auth(request, "admin", tenant=True)
        if request.method == "POST":
            b = await body_obj(request)
            site_admin(who, str(b.get("site") or ""))
            platform.licensing.require("residents")
            return JSONResponse(await pay.issue(b, who["user"], villas_of_site), status_code=201)
        site = request.query_params.get("site")
        sc = scope_of(who)
        rows = [c for c in await pay.charges(site) if sc.everything or sc.site(c["site"], "admin")]
        state = request.query_params.get("state")
        if state:
            rows = [c for c in rows if c["state"] == state]
        return JSONResponse({"summary": pay.summary(rows), "charges": [{**c, "amount": f"{c['amount_pt'] / 100:.2f}"} for c in rows[:5000]]})

    async def charge_change(request):
        who = await auth(request, "admin", tenant=True)
        c = await pay.get(request.path_params["cid"])
        site_admin(who, c["site"])
        return JSONResponse(await pay.change(c["charge_id"], await body_obj(request), who["user"]))

    async def r_charges(request):
        r = await resident_auth(request)
        rows = await pay.charges(villa=r["villa"])
        return JSONResponse({"charges": [pay.resident_view(c) for c in rows if c["state"] != "cancelled"],
                             "gateways": [g for g in ("paymob", "fawry") if (await pay.settings(r["site"]))[g].get("enabled")]})

    async def r_charge_pay(request):
        r = await resident_auth(request)
        b = await body_obj(request)
        return JSONResponse(await pay.pay(r, request.path_params["cid"], str(b.get("gateway") or "")))

    async def r_charge_receipt(request):
        r = await resident_auth(request)
        c = await pay.get(request.path_params["cid"])
        if c["villa"] != r["villa"]:
            raise ApiError(404, "NOT_FOUND", "no such charge")
        if c["state"] != "paid":
            raise ApiError(409, "CONFLICT", "a receipt is made once the charge is paid")
        from .payments import receipt_pdf
        lang = "ar" if request.query_params.get("lang", r.get("language")) == "ar" else "en"
        name = (await rs.me(r)).get("site_name") or c["site"]
        data = await asyncio.to_thread(receipt_pdf, c, name, platform.performance.tz, lang)
        return Response(data, media_type="application/pdf", headers={"Content-Disposition": f'attachment; filename="receipt-{c["charge_id"]}.pdf"'})

    async def paymob_callback(request):
        try:
            body = json.loads(await request.body() or b"{}")
        except ValueError:
            raise ApiError(403, "FORBIDDEN", "bad signature") from None
        return JSONResponse(await pay.paymob_callback(body, request.query_params.get("hmac", "")))

    async def fawry_callback(request):
        try:
            body = json.loads(await request.body() or b"{}")
        except ValueError:
            raise ApiError(403, "FORBIDDEN", "bad signature") from None
        return JSONResponse(await pay.fawry_callback(body))

    # residents' sign-in (Gate 9 security review): 20 failed sign-ins from one address in 5 minutes block it, across the
    # four routes; a wrong password 5 times locks that e-mail (Residents.login_password)
    resident_throttle = LoginThrottle()

    async def resident_signin(request, fn):
        ip = client_ip(request)
        if resident_throttle.blocked(ip):
            raise ApiError(429, "LOCKED", "too many failed sign-ins from this address: try again in 5 minutes")
        try:
            return JSONResponse(await fn(await body_obj(request)))
        except ApiError as exc:
            if exc.status in (400, 401):
                resident_throttle.failed(ip)
                await store.run(store.audit, f"resident-signin@{ip}", "resident.signin-failed", request.url.path.rsplit("/", 1)[-1], exc.message[:120])
            raise

    async def r_code(request):
        return await resident_signin(request, lambda b: rs.send_code(b.get("phone")))

    async def r_verify(request):
        return await resident_signin(request, lambda b: rs.verify_code(b.get("phone"), b.get("code")))

    async def r_password_login(request):
        return await resident_signin(request, lambda b: rs.login_password(b.get("email"), b.get("password")))

    async def r_invite_accept(request):
        return await resident_signin(request, lambda b: rs.accept_invite(b.get("token"), b.get("password")))

    async def r_logout(request):
        await resident_auth(request)
        await rs.logout(bearer(request))
        return JSONResponse({"signed_out": True})

    async def r_password(request):
        r = await resident_auth(request)
        return JSONResponse(await rs.change_password(r, await body_obj(request)))

    async def r_me(request):
        return JSONResponse(await rs.me(await resident_auth(request)))

    async def r_meters(request):
        return JSONResponse(await rs.meters(await resident_auth(request)))

    async def r_alerts(request):
        r = await resident_auth(request)
        return JSONResponse({"alerts": [{**a, "read": r["resident_id"] in (a.get("read_by") or [])} | {"read_by": None} for a in await rs.alerts(r)]})

    async def r_alert_read(request):
        r = await resident_auth(request)
        await rs.read_alert(r, request.path_params["aid"])
        return JSONResponse({"read": True})

    async def r_requests(request):
        r = await resident_auth(request)
        if request.method == "POST":
            return JSONResponse(await rs.request(r, await body_obj(request)), status_code=201)
        return JSONResponse({"requests": await rs.requests(r)})

    async def r_notices(request):
        r = await resident_auth(request)
        return JSONResponse({"notices": await rs.notices(r["site"])})

    async def r_passes(request):
        r = await resident_auth(request)
        if request.method == "POST":
            return JSONResponse(await rs.make_pass(r, await body_obj(request)), status_code=201)
        return JSONResponse({"passes": await rs.passes(r)})

    async def r_pass_one(request):
        r = await resident_auth(request)
        code = request.path_params["code"]
        if request.method == "DELETE":
            await rs.cancel_pass(r, code)
            return JSONResponse({"cancelled": code})
        p = await store.run(store.get_record, "resident_pass", code)
        if not p or p["villa"] != r["villa"]:
            raise ApiError(404, "NOT_FOUND", "no such pass")
        return Response(await asyncio.to_thread(rs.qr_svg, code), media_type="image/svg+xml")

    async def r_push_native(request):
        r = await resident_auth(request)
        await rs.subscribe_native(r, await body_obj(request))
        return JSONResponse({"subscribed": True})

    async def r_push_key(request):
        await resident_auth(request)
        return JSONResponse({"public_key": (await platform.notify.vapid())["public"]})

    async def r_push_subscribe(request):
        r = await resident_auth(request)
        await rs.subscribe(r, (await body_obj(request)).get("subscription"))
        return JSONResponse({"subscribed": True})

    async def resident_page(request):
        """The residents' app: an installable web app with its own start page, manifest and service worker."""
        return FileResponse(WEB_DIR / "resident" / "index.html", headers={"Cache-Control": "no-cache"})

    async def resident_file(request):
        name = request.path_params["name"]
        if name not in ("sw.js", "manifest.webmanifest", "resident.js", "resident.css", "icon-192.png", "icon-512.png", "icon.svg", "logo.png", "privacy.html"):
            raise ApiError(404, "NOT_FOUND", "no such file")
        media = {"sw.js": "text/javascript", "resident.js": "text/javascript", "resident.css": "text/css", "privacy.html": "text/html",
                 "manifest.webmanifest": "application/manifest+json", "icon.svg": "image/svg+xml"}.get(name)
        headers = {"Cache-Control": "no-cache"}
        if name == "sw.js":
            headers["Service-Worker-Allowed"] = "/resident/"
        return FileResponse(WEB_DIR / "resident" / name, media_type=media, headers=headers)

    # -- portfolio and multi-site (step 9.1)
    pf = platform.portfolio

    async def portfolio_view(request):
        who = await auth(request, "viewer", tenant=True)
        return JSONResponse(await pf.view(scope_of(who)))

    async def portfolio_month(request):
        who = await auth(request, "viewer", tenant=True)
        q = request.query_params
        if q.get("format") == "pdf":
            lang = q.get("lang") if q.get("lang") in ("en", "ar") else "en"
            try:
                data = await pf.pdf(scope_of(who), q.get("month"), lang)
            except ImportError:
                raise ApiError(501, "NOT_AVAILABLE", "PDF needs reportlab (pip install reportlab)") from None
            name = f"portfolio-{pf.month_bounds(q.get('month'))[0]}-{lang}.pdf"
            return Response(data, media_type="application/pdf", headers={"Content-Disposition": f'attachment; filename="{name}"'})
        return JSONResponse(await pf.month(scope_of(who), q.get("month")))

    async def portfolio_report_in(request):        # from a compound: signed with its key, no account
        try:
            if int(request.headers.get("content-length") or 0) > 512 * 1024:
                raise ApiError(413, "TOO_LARGE", "a portfolio report is at most 512 KB")
        except ValueError:
            raise ApiError(400, "BAD_REQUEST", "content-length") from None
        return JSONResponse(await pf.receive(request.headers.get("x-opcare-member"), request.headers.get("x-opcare-signature"), await request.body(),
                                             request.headers.get("x-opcare-time")))

    async def portfolio_members(request):
        who = await auth(request, "admin")
        if request.method == "POST":
            return JSONResponse(await pf.register(await body_obj(request), who["user"]), status_code=201)
        return JSONResponse({"members": [pf._member_view(d) for d in await pf.members()]})

    async def portfolio_member(request):
        who = await auth(request, "admin")
        mid = request.path_params["mid"]
        if request.method == "DELETE":
            await pf.delete_member(mid, who["user"])
            return JSONResponse({"deleted": mid})
        return JSONResponse(await pf.update_member(mid, await body_obj(request), who["user"]))

    async def portfolio_links(request):
        who = await auth(request, "admin")
        if request.method == "PUT":
            return JSONResponse(await pf.save_link(await body_obj(request), who["user"]))
        return JSONResponse({"links": [pf.link_view(x) for x in pf.settings["links"]]})

    async def portfolio_link_delete(request):
        who = await auth(request, "admin")
        await pf.delete_link(request.path_params["lid"], who["user"])
        return JSONResponse({"deleted": request.path_params["lid"]})

    async def portfolio_links_send(request):
        await auth(request, "admin")
        return JSONResponse({"links": await pf.send(request.query_params.get("link"))})

    async def portfolio_reports(request):
        who = await auth(request, "admin")
        if request.method == "PUT":
            return JSONResponse({"reports": await pf.save_reports(await body_obj(request), who["user"])})
        return JSONResponse({"reports": pf.settings["reports"]})

    async def portfolio_reports_send(request):
        await auth(request, "admin")
        return JSONResponse({"sent": await pf.send_reports(request.query_params.get("month") or pf.month_bounds(None)[0])})

    async def portfolio_rollout_template(request):
        await auth(request, "engineer")
        return JSONResponse(await pf.rollout_template(request.path_params["site"]))

    async def portfolio_rollout(request):
        who = await auth(request, "engineer")
        return JSONResponse(await pf.rollout(await body_obj(request), who["user"], preview=request.query_params.get("preview") == "1"))

    async def support_heartbeat(request):          # from a site: signed with its key, no account
        try:
            if int(request.headers.get("content-length") or 0) > 256 * 1024:
                raise ApiError(413, "TOO_LARGE", "a heartbeat is at most 256 KB")
        except ValueError:
            raise ApiError(400, "BAD_REQUEST", "content-length") from None
        return JSONResponse(await sup.desk_heartbeat(request.headers.get("x-opcare-key"), request.headers.get("x-opcare-signature"), await request.body(),
                                                     request.headers.get("x-opcare-time")))

    async def support_bundle_in(request):          # from a site: signed with its key, no account
        raw = await request.body()
        return JSONResponse(await sup.desk_bundle(request.headers.get("x-opcare-key"), request.headers.get("x-opcare-signature"),
                                                  request.query_params.get("request"), raw, request.headers.get("x-opcare-time")))

    async def support_sites(request):
        who = await auth(request, "admin")
        if request.method == "POST":
            return JSONResponse(await sup.desk_register(await body_obj(request), who["user"]), status_code=201)
        return JSONResponse({"sites": await sup.desk_sites_list()})

    async def support_site_delete(request):
        who = await auth(request, "admin")
        await sup.desk_delete(request.path_params["kid"], who["user"])
        return JSONResponse({"deleted": request.path_params["kid"]})

    async def support_site_request(request):
        who = await auth(request, "admin")
        return JSONResponse(await sup.desk_request_bundle(request.path_params["kid"], await body_obj(request), who["user"]))

    async def support_desk_status(request):
        await auth(request, "admin")
        return JSONResponse(await sup.desk_status())

    async def support_site_rotate(request):
        who = await auth(request, "admin")
        return JSONResponse(await sup.desk_rotate(request.path_params["kid"], who["user"]))

    async def support_site_bundle(request):
        who = await auth(request, "admin")
        data = await sup.desk_get_bundle(request.path_params["kid"], request.path_params["bid"])
        await store.run(store.audit, who["user"], "support.bundle-download", request.path_params["bid"], request.path_params["kid"])
        return Response(data, media_type="application/zip",
                        headers={"Content-Disposition": f'attachment; filename="support-{request.path_params["kid"]}-{request.path_params["bid"]}.zip"'})

    # -- the v1.x update channel (step 8.3)
    upd = platform.updates

    async def updates_get(request):
        await auth(request, "admin")
        await upd.read_result()
        return JSONResponse(await upd.status())

    async def updates_put(request):
        who = await auth(request, "admin")
        return JSONResponse(await upd.save(await body_obj(request), who["user"]))

    async def updates_check(request):
        await auth(request, "admin")
        return JSONResponse(await upd.check())

    async def updates_install(request):
        who = await auth(request, "admin")
        return JSONResponse(await upd.install(await body_obj(request), who["user"]))

    async def updates_feed_get(request):            # public: a feed is signed and holds nothing secret
        return JSONResponse(await upd.desk_get(request.path_params["channel"]))

    async def updates_feed_put(request):
        who = await auth(request, "admin")
        return JSONResponse(await upd.desk_put(request.path_params["channel"], await body_obj(request), who["user"]))

    # -- Gate 7: product launch
    from .launch import LaunchGate
    launch = LaunchGate(store, platform)

    async def gate7_get(request):
        await auth(request, "admin")
        return JSONResponse(await launch.gate())

    async def gate7_evidence(request):
        who = await auth(request, "admin")
        return JSONResponse(await launch.add_evidence(await body_obj(request), who["user"]))

    async def gate7_sign(request):
        who = await auth(request, "admin")
        return JSONResponse(await launch.sign(await body_obj(request), who))

    # -- Gate 9: Phase 9 done
    from .gate9 import Gate9, gate9_pdf
    gate9 = Gate9(store, platform)

    async def gate9_get(request):
        await auth(request, "admin")
        return JSONResponse(await gate9.gate(request.query_params.get("date") or None))

    async def gate9_evidence(request):
        who = await auth(request, "admin")
        await gate9.add_evidence(await body_obj(request), who["user"])
        return JSONResponse(await gate9.gate(request.query_params.get("date") or None))

    async def gate9_sign(request):
        who = await auth(request, "admin")
        return JSONResponse(await gate9.sign(await body_obj(request), who, request.query_params.get("date") or None))

    async def gate9_report(request):
        await auth(request, "admin")
        lang = request.query_params.get("lang", "en")
        if lang not in ("en", "ar"):
            raise ApiError(400, "BAD_REQUEST", "lang: en or ar")
        g = await gate9.gate(request.query_params.get("date") or None)
        g["_security_results"] = ((await gate9.record())["evidence"].get("security") or {}).get("results") or []
        pdf = await asyncio.to_thread(gate9_pdf, g, lang)
        return Response(pdf, media_type="application/pdf",
                        headers={"Content-Disposition": f'attachment; filename="gate9-{g["window"]["from"][:10]}-{lang}.pdf"'})

    # -- the platform's own health and audit retention (Gate 7; IEC 62443-3-3 SR 2.9, 2.10, 6.2)
    async def selfwatch_get(request):
        await auth(request, "admin")
        st = platform.selfwatch.status or await platform.selfwatch.check()
        return JSONResponse({**st, "settings": platform.selfwatch.settings, "rate_limit": {"per_min": float(os.environ.get("OPCARE_RATE_PER_MIN", "3000")), "burst": float(os.environ.get("OPCARE_RATE_BURST", "600"))}})

    async def selfwatch_put(request):
        who = await auth(request, "admin")
        return JSONResponse(await platform.selfwatch.save_settings(await body_obj(request), who["user"]))

    # -- training, exams and certificates (7.3)
    training = getattr(platform, "training", None) or Training(store, platform)
    partners = getattr(platform, "partners", None) or Partners(store, platform, accounts)
    platform.training, platform.partners = training, partners

    def trainee(who) -> dict:
        if who.get("kind") == "token":
            raise ApiError(403, "FORBIDDEN", "exams are taken by people, not access tokens")
        return {**who, "partner": partner_of(who)}

    async def training_index(request):
        who = trainee(await auth(request, "viewer", tenant=True))
        return JSONResponse({"courses": training.courses(), **await training.mine(who["user"])})

    async def exam_start(request):
        who = trainee(await auth(request, "viewer", tenant=True))
        return JSONResponse(await training.start(request.path_params["track"], who), status_code=201)

    async def exam_paper(request):
        who = trainee(await auth(request, "viewer", tenant=True))
        return JSONResponse(await training.paper(request.path_params["aid"], who["user"]))

    async def exam_submit(request):
        who = trainee(await auth(request, "viewer", tenant=True))
        data = await body_obj(request)
        return JSONResponse(await training.submit(request.path_params["aid"], data.get("answers"), who))

    async def certificates_all(request):
        await auth(request, "admin")
        return JSONResponse({"certificates": await training.all_certificates()})

    async def certificate_revoke(request):
        who = await auth(request, "admin")
        data = await body_obj(request)
        return JSONResponse(await training.revoke(request.path_params["cid"], data.get("reason"), who["user"]))

    def public_base(request) -> str:
        return (os.environ.get("OPCARE_PUBLIC_URL") or str(request.base_url)).rstrip("/")

    async def certificate_pdf(request):
        who = await auth(request, "viewer", tenant=True)
        c = await training.get_certificate(request.path_params["cid"])
        if not c or (c["holder"] != who.get("user") and not (scope_of(who).everything and who.get("role") == "admin")
                     and not (partner_of(who) and c.get("partner") == partner_of(who))):
            raise ApiError(404, "NOT_FOUND", "no such certificate")
        pdf = await asyncio.to_thread(training.pdf, c, f"{public_base(request)}/verify/{c['cert_id']}")
        return Response(pdf, media_type="application/pdf", headers={"Content-Disposition": f'attachment; filename="{c["cert_id"]}.pdf"'})

    async def certificate_verify(request):
        """Public: anyone may check a certificate by its number (the PDF's QR code leads here)."""
        return JSONResponse(await training.verify(request.path_params["cid"]))

    async def verify_page(request):
        import html as _h
        v = await training.verify(request.path_params["cid"])
        rows = "".join(f"<tr><th>{_h.escape(k)}</th><td>{_h.escape(str(v.get(f) or ''))}</td></tr>" for k, f in
                       (("Certificate", "cert_id"), ("Name", "name"), ("Organisation", "organisation"), ("Certification", "title"),
                        ("Issued", "issued"), ("Valid until", "valid_until")) if v.get(f))
        colour = "#0B6E4F" if v["valid"] else "#B42318"
        page = (f'<!DOCTYPE html><html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">'
                f'<meta name="robots" content="noindex"><title>Opcare certificate check</title><style>body{{font-family:Segoe UI,Arial,sans-serif;'
                f'max-width:640px;margin:32px auto;padding:0 16px;color:#1D2939}}h1{{font-size:22px;color:#123a6b}}.v{{font-size:18px;font-weight:600;'
                f'color:{colour};border-left:5px solid {colour};padding:8px 12px;background:#F2F6FA}}table{{border-collapse:collapse;width:100%;margin-top:14px}}'
                f'th,td{{text-align:start;border-bottom:1px solid #E3E8EE;padding:7px 4px}}th{{color:#5B6B7B;font-weight:500;width:40%}}'
                f'.m{{color:#5B6B7B;font-size:13px;margin-top:18px}}</style></head><body><h1>Opcare certificate check</h1>'
                f'<p class="v" id="verdict">{"Valid" if v["valid"] else "Not valid"}: {_h.escape(v["reason"])}</p><table>{rows}</table>'
                f'<p class="m">Opcare Smart Services · www.opcareservices.com</p></body></html>')
        return HTMLResponse(page, headers={"Referrer-Policy": "no-referrer", "Cache-Control": "no-store", "X-Frame-Options": "DENY"})

    # -- the partner portal (7.3)
    async def partners_list(request):
        await auth(request, "admin")
        return JSONResponse({"partners": await partners.list()})

    async def partner_put(request):
        who = await auth(request, "admin")
        return JSONResponse(await partners.save(request.path_params["pid"], await body_obj(request), who["user"]))

    async def partner_delete(request):
        who = await auth(request, "admin")
        await partners.delete(request.path_params["pid"], who["user"])
        return JSONResponse({"deleted": request.path_params["pid"]})

    async def partner_add_person(request):
        who = await auth(request, "admin")
        return JSONResponse(await partners.add_person(request.path_params["pid"], await body_obj(request), who["user"]), status_code=201)

    async def licence_requests(request):
        await auth(request, "admin")
        return JSONResponse({"requests": await partners.all_requests()})

    async def licence_request_decide(request):
        who = await auth(request, "admin")
        return JSONResponse(await partners.decide(request.path_params["rid"], await body_obj(request), who["user"]))

    async def licence_request_file(request):
        await auth(request, "admin")
        f = await partners.licence_file(None, request.path_params["rid"])
        return JSONResponse(f, headers={"Content-Disposition": f'attachment; filename="{request.path_params["rid"]}.opcare-licence"'})

    async def partner_me(request, need="viewer"):
        """A partner's person (or Opcare staff looking at one partner with ?partner=)."""
        who = await auth(request, need, tenant=True)
        pid = partner_of(who)
        if pid is None:
            if not scope_of(who).everything or who.get("kind") == "token":
                raise ApiError(403, "FORBIDDEN", "the partner portal is for Opcare's partners")
            pid = request.query_params.get("partner") or ""
            await partners.must(pid)
        return who, pid

    async def partner_home(request):
        who, pid = await partner_me(request)
        return JSONResponse(await partners.mine(pid))

    async def partner_team_add(request):
        who, pid = await partner_me(request, "admin")
        return JSONResponse(await partners.add_person(pid, await body_obj(request), who["user"]), status_code=201)

    async def partner_customer_person_add(request):
        who, pid = await partner_me(request, "admin")
        return JSONResponse(await partners.add_customer_person(pid, request.path_params["tid"], await body_obj(request), who["user"]), status_code=201)

    async def partner_customer_person_set(request):
        who, pid = await partner_me(request, "admin")
        pp = request.path_params
        return JSONResponse(await partners.set_customer_person(pid, pp["tid"], pp["username"], await body_obj(request), who["user"]))

    async def partner_licence_request(request):
        who, pid = await partner_me(request, "engineer")
        return JSONResponse(await partners.request_licence(pid, await body_obj(request), who["user"]), status_code=201)

    async def partner_licence_file(request):
        who, pid = await partner_me(request)
        f = await partners.licence_file(pid, request.path_params["rid"])
        return JSONResponse(f, headers={"Content-Disposition": f'attachment; filename="{request.path_params["rid"]}.opcare-licence"'})

    # -- the licence (7.2)
    async def get_licence(request):
        await auth(request, "admin")
        return JSONResponse(await platform.licensing.status(fresh=request.query_params.get("fresh") in ("1", "true")))

    async def put_licence(request):
        who = await auth(request, "admin")
        return JSONResponse(await platform.licensing.install(await body_obj(request), who["user"]))

    async def renew_licence(request):
        who = await auth(request, "admin")
        return JSONResponse(await platform.licensing.renew("manual", who["user"]))

    # -- tenants (Opcare's admins)
    async def list_tenants(request):
        await auth(request, "admin")
        sites = sorted({s.get("site") for s in await store.run(store.list_sources) if s.get("site")})
        roots = [{"asset_id": a["asset_id"], "name": a["name"], "kind": a["kind"]} for a in await store.run(store.list_assets) if not a.get("parent_id")]
        return JSONResponse({"tenants": [platform.tenancy.view(t) for t in platform.tenancy.tenants.values()], "sites": sites, "roots": roots})

    async def put_tenant(request):
        who = await auth(request, "admin")
        return JSONResponse(await platform.tenancy.save_tenant(request.path_params["tid"], await body_obj(request), who["user"]))

    async def delete_tenant(request):
        who = await auth(request, "admin")
        await platform.tenancy.delete_tenant(request.path_params["tid"], who["user"])
        return Response(status_code=204)

    async def list_sources(request):
        who = await auth(request, "viewer", tenant=True)
        sc = scope_of(who)
        return JSONResponse([x for x in await store.run(store.list_sources) if sc.site_visible(x.get("site"))])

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

    async def control_get(request):
        await auth(request, "engineer")
        return JSONResponse(await platform.control.get(request.path_params["sid"]))

    async def control_put(request):
        who = await auth(request, "admin")
        return JSONResponse(await platform.control.save(request.path_params["sid"], await body(request), who["user"]))

    async def control_write(request):
        """Kept from step 5.1: the same as POST /api/commands with this source (permissions, interlocks, approval)."""
        who = await auth(request, "viewer")
        d = await body(request)
        c = await platform.commands.request({**(d if isinstance(d, dict) else {}), "source_id": request.path_params["sid"]}, who["user"])
        return cmd_response(c)

    # -------------------------------------------------------------- command service (roadmap 5.2)
    def cmd_response(c):
        if c["state"] == "executed":
            return JSONResponse({"ok": True, **c, **(c.get("result") or {})})
        if c["state"] == "pending_approval":
            return JSONResponse(c, status_code=202)
        err = c.get("error") or {}
        return JSONResponse({"error": {"code": err.get("code", "FAILED"), "message": err.get("message", c["state"]), "details": [c["command_id"]]},
                             "command": c}, status_code=502 if c["state"] == "failed" else 409)

    async def cmd_list(request):
        who = await auth(request, "viewer")
        return JSONResponse({"commands": await platform.commands.list(who["user"], request.query_params.get("state") or None)})

    async def cmd_points(request):
        who = await auth(request, "viewer")
        return JSONResponse({"points": await platform.commands.points(who["user"]),
                             "grant": platform.commands.grants.get(who["user"])})

    async def cmd_request(request):
        who = await auth(request, "viewer")              # what a person may operate is their control grant, not their role
        return cmd_response(await platform.commands.request(await body(request), who["user"]))

    async def cmd_get(request):
        who = await auth(request, "viewer")
        c = platform.commands._get(request.path_params["cid"])
        return JSONResponse(platform.commands.view(c, who["user"], await store.run(store.asset_names)))

    async def cmd_decide(request):
        who = await auth(request, "viewer")
        cid, act = request.path_params["cid"], request.path_params["act"]
        d = await body(request) if (request.headers.get("content-length") or "0") != "0" else {}
        note = (d or {}).get("note") if isinstance(d, dict) else None
        if act == "approve":
            return cmd_response(await platform.commands.approve(cid, who["user"], note))
        if act == "reject":
            return JSONResponse(await platform.commands.reject(cid, who["user"], note))
        if act == "cancel":
            return JSONResponse(await platform.commands.cancel(cid, who["user"]))
        raise ApiError(404, "NOT_FOUND", "approve, reject or cancel")

    async def grants_list(request):
        await auth(request, "admin")
        return JSONResponse({"grants": sorted(platform.commands.grants.values(), key=lambda g: g["user"])})

    async def grant_put(request):
        who = await auth(request, "admin")
        return JSONResponse(await platform.commands.save_grant(request.path_params["user"], await body(request), who["user"]))

    async def grant_delete(request):
        who = await auth(request, "admin")
        await platform.commands.delete_grant(request.path_params["user"], who["user"])
        return JSONResponse({"deleted": request.path_params["user"]})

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
        data = await body_obj(request) if request.method == "POST" else {}
        name = (data or {}).get("name") or request.query_params.get("name") or "opcua-client"
        regenerate = request.method == "POST" and bool((data or {}).get("regenerate"))
        res = platform.opcua_certificate(name, regenerate, create=request.method == "POST")
        if res.get("created"):
            await store.run(store.audit, who["user"], "create_opcua_certificate", name, res["thumbprint"])
        return JSONResponse(res)

    async def tags(request):
        who = await auth(request, "viewer", tenant=True)
        qp = request.query_params
        sc = scope_of(who)
        limit = min(int(qp.get("limit", 5000)), 20000)
        if sc.everything:
            return JSONResponse(await store.run(store.list_tags, qp.get("source"), qp.get("q"), limit))
        rows = []
        for site in sorted(sc.sites):                     # the tags its sources publish
            rows += sc.tags(await store.run(store.list_tags, qp.get("source"), qp.get("q") or None, limit, site))
        return JSONResponse(rows[:limit])

    async def history(request):
        who = await auth(request, "viewer", tenant=True)
        if not scope_of(who).tag(request.path_params["tag"]):
            raise ApiError(404, "NOT_FOUND", "no such tag")
        qp = request.query_params
        to_ms = iso_to_ms(qp["to"]) if "to" in qp else now_ms()
        from_ms = iso_to_ms(qp["from"]) if "from" in qp else to_ms - int(qp.get("minutes", 60)) * 60000
        rows = await store.run(store.history, request.path_params["tag"], from_ms, to_ms,
                               min(int(qp.get("limit", 2000)), 20000))
        return JSONResponse(rows)

    # -------------------------------------------------------------- history queries, retention, calculated tags (step 1.3)
    async def history_query(request):
        who = await auth(request, "viewer", tenant=True)
        sc = scope_of(who)
        if not sc.everything:
            asked = [t for t in (request.query_params.get("tags") or "").split(",") if t]
            if not asked or any(not sc.tag(t) for t in asked):
                raise ApiError(404, "NOT_FOUND", "no such tag")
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
        who = await auth(request, "viewer", tenant=True)
        sc = scope_of(who)
        if sc.everything:
            return JSONResponse(platform.alarms.list(request.query_params))
        out = platform.alarms.list({**dict(request.query_params), "limit": 100000})
        mine = [a for a in out["alarms"] if alarm_visible(sc, a)]
        lim = min(int(request.query_params.get("limit") or 500), 100000)
        return JSONResponse({"alarms": mine[:lim], "total": len(mine), "summary": platform.alarms.summary_of(mine)})

    async def alarm_summary(request):
        who = await auth(request, "viewer", tenant=True)
        sc = scope_of(who)
        if sc.everything:
            return JSONResponse(platform.alarms.summary())
        return JSONResponse(platform.alarms.summary_of([platform.alarms.view(a) for a in platform.alarms.alarms.values() if alarm_visible(sc, a)]))

    async def ack_alarms(request):
        who = await auth(request, "operator", tenant=True)
        sc = scope_of(who)
        data = await body(request)
        data = data if isinstance(data, dict) else {}
        if data.get("all"):
            ids = [a["alarm_id"] for a in platform.alarms.list({**{k: v for k, v in data.items() if k in ("priority", "area", "asset", "rule", "tag", "state", "q")}, "limit": 10000})["alarms"]
                   if not a["acked"]]
        else:
            ids = data.get("ids")
            if not isinstance(ids, list) or not ids:
                raise ApiError(400, "BAD_REQUEST", "ids: a list of alarm ids, or all: true")
        if not sc.everything:                          # only alarms the caller may operate
            ids = [i for i in ids if (a := platform.alarms.alarms.get(str(i))) and alarm_visible(sc, a, "operator")]
        n = await platform.alarms.ack([str(i) for i in ids][:10000], who["user"], str(data.get("comment") or "")[:500] or None)
        return JSONResponse({"acknowledged": n})

    async def shelve_alarm(request):
        who = await auth(request, "operator", tenant=True)
        alarm_for(who, request.path_params["aid"], "operator")
        data = await body(request)
        data = data if isinstance(data, dict) else {}
        return JSONResponse(await platform.alarms.shelve(request.path_params["aid"], data.get("minutes"), data.get("reason"), who["user"]))

    async def unshelve_alarm(request):
        who = await auth(request, "operator", tenant=True)
        alarm_for(who, request.path_params["aid"], "operator")
        return JSONResponse(await platform.alarms.unshelve(request.path_params["aid"], who["user"]))

    async def comment_alarm(request):
        who = await auth(request, "operator", tenant=True)
        alarm_for(who, request.path_params["aid"], "operator")
        data = await body(request)
        await platform.alarms.comment(request.path_params["aid"], (data or {}).get("text") if isinstance(data, dict) else None, who["user"])
        return JSONResponse({"ok": True})

    def alarm_for(who, aid, need):
        sc = scope_of(who)
        a = platform.alarms.alarms.get(aid)
        if not sc.everything and (not a or not alarm_visible(sc, a)):
            raise ApiError(404, "NOT_FOUND", f"no alarm {aid}")
        if not sc.everything and not alarm_visible(sc, a, need):
            raise ApiError(403, "FORBIDDEN", f"your role there cannot do this (needs {need})")

    async def alarm_history(request):
        who = await auth(request, "viewer", tenant=True)
        sc = scope_of(who)
        qp = request.query_params
        to_ms = iso_to_ms(qp["to"]) if qp.get("to") else now_ms() + 1
        from_ms = iso_to_ms(qp["from"]) if qp.get("from") else to_ms - int(float(qp.get("hours") or 24) * 3600_000)
        rows = await store.run(store.alarm_events, from_ms, to_ms, qp.get("alarm"), qp.get("tag"), qp.get("asset"), qp.get("event"),
                               min(int(qp.get("limit") or 1000), 20000) if sc.everything else 20000)
        if not sc.everything:
            rows = [r for r in rows if alarm_visible(sc, r)][:min(int(qp.get("limit") or 1000), 20000)]
        return JSONResponse(rows)

    async def alarm_kpis(request):
        await auth(request, "viewer")
        return JSONResponse(await platform.alarms.kpis(max(0.1, min(float(request.query_params.get("hours") or 24), 24 * 31))))


    # -------------------------------------------------------------- reports (roadmap 2.4)
    reports = platform.reports

    def period_args(request) -> dict:
        q = request.query_params
        return {"day": q.get("day") or None, "shift": int(q["shift"]) if (q.get("shift") or "").isdigit() else None, "month": q.get("month") or None}

    async def list_reports(request):
        await auth(request, "viewer")
        runs = await store.run(lambda: store.report_runs(limit=200))
        out = []
        for r in reports.reports.values():
            last = next((x for x in runs if x["report_id"] == r["report_id"]), None)
            out.append({**r, "last_run": last})
        return JSONResponse({"reports": out, "stats": reports.stats, "timezone": store.tz_name})

    async def create_report(request):
        who = await auth(request, "engineer")
        data = await body(request)
        rid = str((data or {}).get("report_id") or "").strip().lower() if isinstance(data, dict) else ""
        r = await reports.save(rid, data, who["user"], create=True)
        await store.run(store.audit, who["user"], "report.create", rid, r["name"])
        return JSONResponse(r, status_code=201)

    async def get_report(request):
        await auth(request, "viewer")
        return JSONResponse(reports.get(request.path_params["rid"]))

    async def update_report(request):
        who = await auth(request, "engineer")
        rid = request.path_params["rid"]
        r = await reports.save(rid, await body(request), who["user"], create=False)
        await store.run(store.audit, who["user"], "report.update", rid, r["name"])
        return JSONResponse(r)

    async def delete_report(request):
        who = await auth(request, "engineer")
        await reports.delete(request.path_params["rid"])
        await store.run(store.audit, who["user"], "report.delete", request.path_params["rid"], "")
        return JSONResponse({"deleted": request.path_params["rid"]})

    async def view_report(request):
        """The report for a period, computed now (not kept): ?day=YYYY-MM-DD[&shift=n] | ?month=YYYY-MM; none: the last complete."""
        await auth(request, "viewer")
        r = reports.get(request.path_params["rid"])
        f, t, sh = reports.period_for(r, **period_args(request))
        return JSONResponse(await reports.compute(r, f, t, sh))

    def file_response(data: bytes, fmt: str, name: str) -> Response:
        mime = "application/pdf" if fmt == "pdf" else "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
        return Response(data, media_type=mime, headers={"Content-Disposition": f'attachment; filename="{name}.{fmt}"', "Cache-Control": "no-store"})

    async def report_file(request):
        await auth(request, "viewer")
        r = reports.get(request.path_params["rid"])
        f, t, sh = reports.period_for(r, **period_args(request))
        doc = await reports.compute(r, f, t, sh)
        fmt, lang = request.query_params.get("format", "pdf"), request.query_params.get("lang", "en")
        return file_response(await reports.file(doc, fmt, lang), fmt, f"{r['report_id']}-{doc['period']['from'][:10]}")

    async def send_report(request):
        """Make the report for a period and send it to its people now (also kept in the list of reports made)."""
        who = await auth(request, "engineer")
        r = reports.get(request.path_params["rid"])
        data = await body(request) if (request.headers.get("content-length") or "0") != "0" else {}
        args = {"day": data.get("day"), "shift": data.get("shift"), "month": data.get("month")} if isinstance(data, dict) else {}
        f, t, sh = reports.period_for(r, **args)
        run = await reports.run(r["report_id"], f, t, sh, "manual", deliver=True)
        await store.run(store.audit, who["user"], "report.send", r["report_id"], f"{run['run_id']} {len(run['delivery'])} message(s)")
        return JSONResponse({k: run[k] for k in ("run_id", "report_id", "delivery")} | {"period": run["doc"]["period"], "acceptance": run.get("acceptance")})

    async def list_runs(request):
        await auth(request, "viewer")
        return JSONResponse({"runs": await store.run(lambda: store.report_runs(request.query_params.get("report") or None, 200))})

    async def get_run(request):
        await auth(request, "viewer")
        run = await store.run(store.get_report_run, request.path_params["run"])
        if not run:
            raise ApiError(404, "NOT_FOUND", "no such report")
        return JSONResponse(run)

    async def run_file(request):
        await auth(request, "viewer")
        run = await store.run(store.get_report_run, request.path_params["run"])
        if not run:
            raise ApiError(404, "NOT_FOUND", "no such report")
        fmt, lang = request.query_params.get("format", "pdf"), request.query_params.get("lang", "en")
        return file_response(await reports.file(run["doc"], fmt, lang), fmt, f"{run['report_id']}-{run['doc']['period']['from'][:10]}")

    # -------------------------------------------------------------- pilot monitoring (roadmap Gate 2)
    async def pilot_report(request):
        await auth(request, "viewer")
        return JSONResponse(await platform.pilot.report())

    async def pilot_settings(request):
        who = await auth(request, "admin")
        s = await platform.pilot.save_settings(await body(request), who["user"])
        await store.run(store.audit, who["user"], "pilot.settings", "gate", json.dumps(s))
        return JSONResponse(await platform.pilot.report())

    # -------------------------------------------------------------- energy model (roadmap 3.1)
    energy = platform.energy

    def period_of(request) -> tuple[int, int]:
        q = request.query_params
        try:
            if q.get("month"):
                d = date.fromisoformat(q["month"] + "-01")
                nxt = (d + timedelta(days=32)).replace(day=1)
                return energy.local(d), min(energy.local(nxt), now_ms()) if q.get("to_now", "1") != "0" else energy.local(nxt)
            f = energy.local(date.fromisoformat(q["from"])) if len(q.get("from", "")) == 10 else iso_to_ms(q["from"])
            t = energy.local(date.fromisoformat(q["to"])) if len(q.get("to", "")) == 10 else iso_to_ms(q["to"])
        except (KeyError, ValueError):
            raise ApiError(400, "BAD_REQUEST", "give month=YYYY-MM, or from and to (dates or times)") from None
        if t <= f or t - f > 400 * 86_400_000:
            raise ApiError(400, "BAD_REQUEST", "to must be after from, at most 400 days")
        return f, t

    async def energy_overview(request):
        await auth(request, "viewer")
        return JSONResponse(energy.overview())

    async def energy_usage(request):
        who = await auth(request, "viewer", tenant=True)
        f, t = period_of(request)
        ids = [x for x in (request.query_params.get("meters") or "").split(",") if x] or None
        sc = scope_of(who)
        if not sc.everything:
            mine = [m for m, d in energy.meters.items() if d.get("asset_id") and sc.asset(d["asset_id"])]
            ids = [m for m in (ids or mine) if m in mine]
            if not ids:
                return JSONResponse({"meters": [], "from": ms_to_iso(f), "to": ms_to_iso(t)})
        return JSONResponse(await energy.usage(f, t, ids))

    async def energy_monthly(request):
        await auth(request, "viewer")
        try:
            n = int(request.query_params.get("months", "12"))
        except ValueError:
            raise ApiError(400, "BAD_REQUEST", "months: a number") from None
        ids = [x for x in (request.query_params.get("meters") or "").split(",") if x] or None
        return JSONResponse(await energy.monthly(n, ids))

    async def energy_reconcile(request):
        await auth(request, "viewer")
        return JSONResponse(await energy.reconcile())

    async def energy_cost(request):
        await auth(request, "viewer")
        from .energy import check_tariff, cost
        d = await body(request)
        if not isinstance(d, dict):
            raise ApiError(400, "BAD_REQUEST", "body must be an object")
        t = check_tariff(d.get("tariff") or {}) if d.get("tariff") else energy.tariffs.get(d.get("tariff_id") or "")
        if not t:
            raise ApiError(400, "BAD_REQUEST", "give tariff (a tariff document) or tariff_id")
        from .energy import _num
        return JSONResponse(cost(t, _num(d.get("quantity"), "quantity", 0), export=_num(d.get("export", 0), "export", 0),
                                 max_kw=_num(d.get("max_kw"), "max_kw", 0, allow_none=True), days=_num(d.get("days"), "days", 1, allow_none=True)))

    async def energy_save_meter(request):
        who = await auth(request, "engineer")
        m = await energy.save_meter(await body(request), who["user"], request.path_params["mid"])
        await store.run(store.audit, who["user"], "energy.meter", m["meter_id"], m["name"][:200])
        return JSONResponse(m)

    async def energy_delete_meter(request):
        who = await auth(request, "engineer")
        await energy.delete_meter(request.path_params["mid"])
        await store.run(store.audit, who["user"], "energy.meter.delete", request.path_params["mid"], "")
        return JSONResponse({"deleted": request.path_params["mid"]})

    async def energy_save_tariff(request):
        who = await auth(request, "engineer")
        t = await energy.save_tariff(await body(request), who["user"], request.path_params["tid"])
        await store.run(store.audit, who["user"], "energy.tariff", t["tariff_id"], t["name"][:200])
        return JSONResponse(t)

    async def energy_delete_tariff(request):
        who = await auth(request, "engineer")
        await energy.delete_tariff(request.path_params["tid"])
        await store.run(store.audit, who["user"], "energy.tariff.delete", request.path_params["tid"], "")
        return JSONResponse({"deleted": request.path_params["tid"]})

    async def energy_add_bill(request):
        who = await auth(request, "operator")
        b = await energy.add_bill(await body(request), who["user"])
        await store.run(store.audit, who["user"], "energy.bill", b["bill_id"], f"{b['quantity']} {b.get('amount')}")
        return JSONResponse(b, status_code=201)

    async def energy_delete_bill(request):
        who = await auth(request, "operator")
        await energy.delete_bill(request.path_params["bid"])
        await store.run(store.audit, who["user"], "energy.bill.delete", request.path_params["bid"], "")
        return JSONResponse({"deleted": request.path_params["bid"]})

    async def energy_settings(request):
        who = await auth(request, "engineer")
        s = await energy.save_settings(await body(request), who["user"])
        await store.run(store.audit, who["user"], "energy.settings", "energy", json.dumps(s))
        return JSONResponse(s)

    # -------------------------------------------------------------- energy performance (roadmap 3.2)
    perf = platform.performance

    def dates_of(request, need=True) -> tuple:
        q = request.query_params
        try:
            if q.get("month"):
                f = date.fromisoformat(q["month"] + "-01")
                return f, (f + timedelta(days=32)).replace(day=1)
            if not q.get("from") and not need:
                return None, None
            f, t = date.fromisoformat(q["from"]), date.fromisoformat(q["to"])
        except (KeyError, ValueError):
            raise ApiError(400, "BAD_REQUEST", "give from and to (dates YYYY-MM-DD), or month=YYYY-MM") from None
        if t <= f or (t - f).days > 1200:
            raise ApiError(400, "BAD_REQUEST", "to must be after from, at most 1,200 days")
        return f, t

    async def perf_overview(request):
        await auth(request, "viewer")
        return JSONResponse(perf.overview())

    async def perf_enpi_values(request):
        await auth(request, "viewer")
        f, t = dates_of(request)
        interval = request.query_params.get("interval", "month")
        if interval not in ("day", "month"):
            raise ApiError(400, "BAD_REQUEST", "interval: day or month")
        ids = [x for x in (request.query_params.get("ids") or "").split(",") if x] or None
        return JSONResponse(await perf.enpi_values(f, t, interval, ids))

    async def perf_save_enpi(request):
        who = await auth(request, "engineer")
        e = await perf.save_enpi(await body(request), who["user"], request.path_params["eid"])
        await store.run(store.audit, who["user"], "energy.enpi", e["enpi_id"], e["name"][:200])
        return JSONResponse(e)

    async def perf_delete_enpi(request):
        who = await auth(request, "engineer")
        await perf.delete_enpi(request.path_params["eid"])
        await store.run(store.audit, who["user"], "energy.enpi.delete", request.path_params["eid"], "")
        return JSONResponse({"deleted": request.path_params["eid"]})

    async def perf_save_baseline(request):
        who = await auth(request, "engineer")
        b = await perf.save_baseline(await body(request), who["user"], request.path_params["bid"])
        await store.run(store.audit, who["user"], "energy.baseline", b["baseline_id"], f"R2 {b['model']['r2']:.3f} CV {b['model']['cv_rmse']}")
        return JSONResponse(b)

    async def perf_delete_baseline(request):
        who = await auth(request, "engineer")
        await perf.delete_baseline(request.path_params["bid"])
        await store.run(store.audit, who["user"], "energy.baseline.delete", request.path_params["bid"], "")
        return JSONResponse({"deleted": request.path_params["bid"]})

    async def perf_savings(request):
        await auth(request, "viewer")
        f, t = dates_of(request)
        return JSONResponse(await perf.savings(request.path_params["bid"], f, t))

    async def perf_data(request):
        await auth(request, "viewer")
        f, t = dates_of(request, need=False)
        d = await perf.data(request.path_params["bid"], f, t)
        return JSONResponse({k: v for k, v in d.items() if k != "baseline"})

    async def perf_workbook(request):
        await auth(request, "viewer")
        from . import mv_workbook
        f, t = dates_of(request)
        bid = request.path_params["bid"]
        d = await perf.data(bid, f, t)
        sv = await perf.savings(bid, f, t)
        names = await store.run(store.asset_names)
        site = next((n for a, (n, p, ar) in names.items() if p is None), "")
        data = mv_workbook.build(d, sv, site)
        return Response(data, media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                        headers={"Content-Disposition": f'attachment; filename="savings-{bid}-{f}-{t}.xlsx"'})

    # -------------------------------------------------------------- carbon (roadmap 3.3)
    carbon = platform.carbon

    async def co2_overview(request):
        await auth(request, "viewer")
        return JSONResponse(carbon.overview())

    async def co2_inventory(request):
        await auth(request, "viewer")
        f, t = dates_of(request)
        interval = request.query_params.get("interval", "month")
        if interval not in ("day", "month"):
            raise ApiError(400, "BAD_REQUEST", "interval: day or month")
        return JSONResponse(await carbon.inventory(f, t, interval))

    async def co2_audit(request):
        await auth(request, "viewer")
        f, t = dates_of(request)
        return JSONResponse(await carbon.audit(request.path_params["sid"], f, t))

    async def co2_worksheet(request):
        await auth(request, "viewer")
        from . import ghg_workbook
        f, t = dates_of(request)
        inv = await carbon.inventory(f, t, "month")
        used = {(v["factor"]["factor_id"], v["factor"]["valid_from"]) for s in inv["sources"] for v in s["values"]}
        used |= {(v["market"]["factor_id"], v["market"]["valid_from"]) for s in inv["sources"] for v in s["values"] if v.get("market")}
        factors = sorted((x for x in carbon.factors.values() if (x["factor_id"], x["valid_from"]) in used), key=lambda x: (x["factor_id"], x["valid_from"]))
        names = await store.run(store.asset_names)
        site = next((n for a, (n, p, ar) in names.items() if p is None), "")
        data = ghg_workbook.build(inv, factors, carbon.sources, site)
        return Response(data, media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                        headers={"Content-Disposition": f'attachment; filename="ghg-inventory-{f}-{t}.xlsx"'})

    async def co2_save_factor(request):
        who = await auth(request, "engineer")
        f = await carbon.save_factor(await body(request), who["user"])
        await store.run(store.audit, who["user"], "carbon.factor", f"{f['factor_id']}@{f['valid_from']}", json.dumps({k: f.get(k) for k in ("co2", "ch4", "n2o", "co2e", "refrigerant", "source")})[:1500])
        return JSONResponse(f)

    async def co2_delete_factor(request):
        who = await auth(request, "engineer")
        await carbon.delete_factor(request.path_params["fid"], request.path_params["vf"])
        await store.run(store.audit, who["user"], "carbon.factor.delete", f"{request.path_params['fid']}@{request.path_params['vf']}", "")
        return JSONResponse({"deleted": f"{request.path_params['fid']}@{request.path_params['vf']}"})

    async def co2_save_source(request):
        who = await auth(request, "engineer")
        s = await carbon.save_source(await body(request), who["user"], request.path_params["sid"])
        await store.run(store.audit, who["user"], "carbon.source", s["source_id"], f"scope {s['scope']} factor {s['factor_id']}")
        return JSONResponse(s)

    async def co2_delete_source(request):
        who = await auth(request, "engineer")
        await carbon.delete_source(request.path_params["sid"])
        await store.run(store.audit, who["user"], "carbon.source.delete", request.path_params["sid"], "")
        return JSONResponse({"deleted": request.path_params["sid"]})

    async def co2_add_entry(request):
        who = await auth(request, "operator")
        e = await carbon.add_entry(await body(request), who["user"])
        await store.run(store.audit, who["user"], "carbon.entry", e["source_id"], f"{e['entry_id']} {e['date']} {e['quantity']} {e.get('document') or ''}")
        return JSONResponse(e, status_code=201)

    async def co2_delete_entry(request):
        who = await auth(request, "operator")
        e = carbon.entries.get(request.path_params["eid"])
        await carbon.delete_entry(request.path_params["eid"])
        await store.run(store.audit, who["user"], "carbon.entry.delete", e["source_id"] if e else "", request.path_params["eid"])
        return JSONResponse({"deleted": request.path_params["eid"]})

    async def co2_settings(request):
        who = await auth(request, "engineer")
        s = await carbon.save_settings(await body(request), who["user"])
        await store.run(store.audit, who["user"], "carbon.settings", "carbon", json.dumps(s)[:1500])
        return JSONResponse(s)

    # -------------------------------------------------------------- report acceptance (roadmap Gate 3)
    acceptance = platform.acceptance

    async def acc_request(request):
        who = await auth(request, "engineer")
        run = await store.run(store.get_report_run, request.path_params["run"])
        if not run:
            raise ApiError(404, "NOT_FOUND", "no such report run")
        d = await body(request)
        if not isinstance(d, dict) or not isinstance(d.get("people"), list):
            raise ApiError(400, "BAD_REQUEST", "people: a list of person ids")
        out = await acceptance.request(run, [str(x) for x in d["people"]], "manual", int(d.get("due_days") or 10))
        await store.run(store.audit, who["user"], "report.acceptance.send", run["run_id"], ",".join(x["person_id"] for x in out["links"]))
        return JSONResponse(out, status_code=201)

    async def acc_list(request):
        await auth(request, "viewer")
        return JSONResponse({"requests": acceptance.list(), "gate": acceptance.gate()})

    def acc_words(lang):
        ar = lang == "ar"
        return {"title": "اعتماد التقرير" if ar else "Report for your acceptance", "period": "الفترة" if ar else "Period",
                "accept": "اعتماد التقرير" if ar else "Accept the report", "reject": "طلب تصحيحات" if ar else "Request corrections",
                "comment": "ملاحظاتك (مطلوبة عند طلب التصحيحات)" if ar else "Your comments (needed to request corrections)",
                "files": "الملفات" if ar else "Files", "done_a": "شكرًا، تم اعتماد التقرير." if ar else "Thank you: the report is accepted.",
                "done_r": "شكرًا، أُرسلت ملاحظاتك وسيُرسل تقرير مصحح." if ar else "Thank you: your comments were sent; a corrected report will follow.",
                "already": "تم الرد على هذا الطلب" if ar else "Already answered", "invalid": "رابط غير صالح" if ar else "Link not valid",
                "invalid_t": "هذا الرابط غير صالح." if ar else "This link is not valid.", "as": "باسم" if ar else "As",
                "need": "اكتب ما يجب تصحيحه." if ar else "Say what should be corrected.", "total": "الإجمالي" if ar else "Total",
                "s1": "النطاق 1" if ar else "Scope 1", "s2": "النطاق 2 (حسب الموقع)" if ar else "Scope 2 (location-based)",
                "s3": "النطاق 3 (السكان)" if ar else "Scope 3 (residents)", "t": "طن مكافئ" if ar else "t CO2e",
                "intensity": "الكثافة" if ar else "Intensity", "pdf": "PDF", "xlsx": "Excel"}

    def acc_report_html(doc: dict, lang: str) -> str:
        import html as _h
        from .report_files import fmt as _fmt, pick as _pick
        W = acc_words(lang)
        parts = []
        for sec in doc["sections"]:
            title = _h.escape(_pick(sec, "title", lang) or sec["type"])
            rows = []
            if sec["type"] == "figures":
                rows = [(_pick(it, "label", lang), f"{_fmt(it['value'], it.get('decimals'))} {it.get('unit') or ''}".strip()) for it in sec["items"]]
            elif sec["type"] == "carbon" and sec.get("totals"):
                tt = sec["totals"]
                rows = [(W["s1"], f"{_fmt(tt['scope1'], 2)} {W['t']}"), (W["s2"], f"{_fmt(tt['scope2_location'], 2)} {W['t']}"),
                        (W["s3"], f"{_fmt(tt['scope3'], 2)} {W['t']}")]
                if tt.get("intensity") is not None and sec.get("intensity"):
                    rows.append((f"{W['intensity']}: {_pick(sec['intensity'], 'label', lang)}", _fmt(tt["intensity"], 3)))
            elif sec["type"] == "maintenance" and sec.get("pm"):
                from .report_files import WORDS as _W
                w, pm, wo, rl = _W[lang], sec["pm"], sec.get("work_orders") or {}, sec.get("reliability") or {}
                pc = lambda v: "—" if v is None else f"{_fmt(100 * v, 1)} %"                     # noqa: E731
                rows = [(w["pm_compliance"], f"{pc(pm['compliance'])} ({pm['on_time']} / {pm['due']})"),
                        (w["wo_done"], f"{wo.get('done', 0)} / {wo.get('opened', 0)} ({pc(wo.get('closed_in_platform'))})"),
                        (w["breakdowns"], f"{rl.get('breakdowns', 0)} · {w['covered']} {rl.get('covered', 0)}"),
                        (w["bd_downtime"], f"{_fmt(rl.get('downtime_min'), 0)} {w['min']}"),
                        (w["mttr"], f"{_fmt(rl.get('mttr_min'), 1)} {w['min']}" if rl.get("mttr_min") is not None else
                         (f"{_fmt(rl.get('wo_mttr_h'), 1)} {w['h']}" if rl.get("wo_mttr_h") is not None else "—")),
                        (w["mtbf"], f"{_fmt(rl.get('mtbf_h'), 1)} {w['h']}" if rl.get("mtbf_h") is not None else "—")]
            elif sec["type"] == "table":
                rows = [(_pick(x, "name", lang), " · ".join(_fmt(v) for v in x["values"])) for x in sec.get("rows", [])[:10]]
            elif sec["type"] == "alarms":
                rows = [(W["total"], str(sec.get("total", 0)))]
            if rows:
                parts.append(f"<h2>{title}</h2><table>" + "".join(f"<tr><td>{_h.escape(str(a))}</td><td class=n>{_h.escape(str(b))}</td></tr>" for a, b in rows) + "</table>")
        return "".join(parts)

    def acc_page(title: str, body_html: str, lang: str, status: int = 200) -> HTMLResponse:
        rtl = ' dir="rtl"' if lang == "ar" else ""
        doc = f"""<!DOCTYPE html><html lang="{lang}"{rtl}><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<meta name="robots" content="noindex"><title>{title}</title><style>body{{font-family:Segoe UI,Arial,sans-serif;max-width:720px;margin:24px auto;padding:0 16px;color:#1D2939}}
h1{{font-size:21px}}h2{{font-size:16px;margin:18px 0 6px}}table{{border-collapse:collapse;width:100%}}td{{border-bottom:1px solid #E3E8EE;padding:5px 4px}}td.n{{text-align:end;white-space:nowrap}}
textarea{{width:100%;min-height:90px;font:inherit;box-sizing:border-box}}.b{{display:flex;gap:10px;margin-top:10px}}button{{font-size:17px;padding:12px 18px;border:0;border-radius:8px;color:#fff;flex:1}}
.ok{{background:#0B6E4F}}.no{{background:#B42318}}.muted{{color:#5B6B7B;font-size:13px}}.box{{background:#F2F6FA;border-radius:8px;padding:10px 12px;margin:12px 0}}a{{color:#1F5FA8}}</style></head>
<body><h1>{title}</h1>{body_html}<p class="muted">Opcare DAQ</p></body></html>"""
        return HTMLResponse(doc, status_code=status, headers={"Referrer-Policy": "no-referrer", "Cache-Control": "no-store", "X-Frame-Options": "DENY"})

    async def acc_link(request):
        import html as _h
        token = request.path_params["token"]
        found = acceptance.by_token(token)
        if not found:
            W = acc_words("en")
            return acc_page(W["invalid"], f"<p>{W['invalid_t']}</p>", "en", 404)
        req, pid, p = found
        lang = p["language"] if p["language"] in ("en", "ar") else "en"
        W = acc_words(lang)
        run = await store.run(store.get_report_run, req["run_id"])
        doc = run["doc"]
        name = _h.escape((req.get("name_ar") if lang == "ar" else None) or req.get("name") or "")
        period = _h.escape((req.get("period_ar") if lang == "ar" else None) or req.get("period") or "")
        head = f"<p><b>{name}</b><br>{W['period']}: {period}</p>"
        files = (f'<p>{W["files"]}: <a href="/r/{_h.escape(token)}/file?format=pdf&lang={lang}">{W["pdf"]}</a> · '
                 f'<a href="/r/{_h.escape(token)}/file?format=xlsx&lang={lang}">{W["xlsx"]}</a></p>')
        if request.method == "POST":
            import urllib.parse as _up
            form = dict(_up.parse_qsl((await request.body()).decode("utf-8", "replace"), keep_blank_values=True))
            try:
                await acceptance.decide(token, form.get("decision", ""), form.get("comment"), request.client.host if request.client else None)
            except ApiError as exc:
                msg_ = W["need"] if exc.code == "BAD_REQUEST" and form.get("decision") == "reject" else W["already"] if exc.code == "DECIDED" else exc.message
                return acc_page(W["title"], head + f'<p class="box">{_h.escape(msg_)}</p>', lang, exc.status)
            return acc_page(W["title"], head + f'<p class="box">{W["done_a"] if form.get("decision") == "accept" else W["done_r"]}</p>' + files, lang)
        if p["status"] != "pending":
            return acc_page(W["already"], head + f'<p class="box">{_h.escape(p["status"])} · {_h.escape(p["at"] or "")}<br>{_h.escape(p["comment"] or "")}</p>' + files, lang)
        form = (f'<form method="post"><p>{W["as"]}: <b>{_h.escape(p["name"])}</b></p><label>{W["comment"]}<textarea name="comment" id="comment"></textarea></label>'
                f'<div class="b"><button class="ok" name="decision" value="accept" id="accept">{W["accept"]}</button>'
                f'<button class="no" name="decision" value="reject" id="reject">{W["reject"]}</button></div></form>')
        return acc_page(W["title"], head + files + acc_report_html(doc, lang) + form, lang)

    async def acc_file(request):
        token = request.path_params["token"]
        found = acceptance.by_token(token)
        if not found:
            raise ApiError(404, "NOT_FOUND", "this link is not valid")
        req, pid, p = found
        run = await store.run(store.get_report_run, req["run_id"])
        fmt, lang = request.query_params.get("format", "pdf"), request.query_params.get("lang", "en")
        return file_response(await reports.file(run["doc"], fmt, lang), fmt, f"{req['report_id']}-{(req.get('from') or '')[:10]}")

    # -------------------------------------------------------------- maintenance (roadmap 4.1)
    mnt = platform.maintenance

    async def mnt_overview(request):
        await auth(request, "viewer")
        return JSONResponse({"plans": sorted(mnt.plans.values(), key=lambda p: p["name"].lower()), "kinds": ["run_hours", "starts", "usage", "calendar", "condition"]})

    async def mnt_due(request):
        who = await auth(request, "viewer", tenant=True)
        q = request.query_params
        sc = scope_of(who)
        return JSONResponse({"due": [r for r in await mnt.due_list(q.get("plan") or None, q.get("asset") or None) if sc.asset(r["asset_id"])]})

    async def mnt_save_plan(request):
        who = await auth(request, "engineer")
        p = await mnt.save_plan(await body(request), who["user"], request.path_params["pid"])
        await store.run(store.audit, who["user"], "maintenance.plan", p["plan_id"], p["name"][:200])
        return JSONResponse(p)

    async def mnt_delete_plan(request):
        who = await auth(request, "engineer")
        await mnt.delete_plan(request.path_params["pid"])
        await store.run(store.audit, who["user"], "maintenance.plan.delete", request.path_params["pid"], "")
        return JSONResponse({"deleted": request.path_params["pid"]})

    async def mnt_done(request):
        """Record that a plan was done on an asset (a service done outside the platform, or the starting point)."""
        who = await auth(request, "operator")
        d = await body(request)
        if not isinstance(d, dict):
            raise ApiError(400, "BAD_REQUEST", "body must be an object")
        when = None
        if d.get("when"):
            try:
                when = iso_to_ms(str(d["when"])) if "T" in str(d["when"]) else iso_to_ms(str(d["when"]) + "T00:00:00+00:00")
            except ValueError:
                raise ApiError(400, "BAD_REQUEST", "when: a date or time") from None
            if when > now_ms():
                raise ApiError(400, "BAD_REQUEST", "when: not in the future")
        names = await store.run(store.asset_names)
        if request.path_params["aid"] not in names:
            raise ApiError(404, "NOT_FOUND", f"no asset {request.path_params['aid']}")
        s = await mnt.set_done(request.path_params["pid"], request.path_params["aid"], when, who["user"], None, d.get("note"))
        await store.run(store.audit, who["user"], "maintenance.done", f"{request.path_params['pid']}|{request.path_params['aid']}", s["last_done"])
        return JSONResponse(s)

    async def mnt_check(request):
        who = await auth(request, "engineer")
        r = await mnt.check()
        return JSONResponse(r)

    async def mnt_history(request):
        who = await auth(request, "viewer", tenant=True)
        visible_asset(who, request.path_params["aid"])
        return JSONResponse(await mnt.history(request.path_params["aid"]))

    # -------------------------------------------------------------- production: OEE, downtime, shift logbook (roadmap 4.2)
    prod = platform.production

    async def prod_overview(request):
        await auth(request, "viewer")
        return JSONResponse({**prod.overview(), "areas_all": prod.areas()})

    async def prod_oee(request):
        await auth(request, "viewer")
        f, t = dates_of(request)
        return JSONResponse(await prod.oee(request.path_params["lid"], f, t))

    async def prod_stops(request):
        await auth(request, "viewer")
        f, t = dates_of(request)
        ln = prod.lines.get(request.path_params["lid"])
        if not ln:
            raise ApiError(404, "NOT_FOUND", "no such line")
        stops = await prod.stops(ln, prod.local(f), min(prod.local(t), now_ms()))
        if request.query_params.get("all") != "1":
            stops = [x for x in stops if not x["micro"]]
        return JSONResponse({"stops": stops})

    async def prod_code(request):
        who = await auth(request, "operator")
        d = await body(request)
        if not isinstance(d, dict):
            raise ApiError(400, "BAD_REQUEST", "body must be an object")
        try:
            start = int(d.get("start_ms"))
        except (TypeError, ValueError):
            raise ApiError(400, "BAD_REQUEST", "start_ms: the stop's start") from None
        c = await prod.set_reason(request.path_params["lid"], start, str(d.get("code") or ""), d.get("note"), who["user"])
        await store.run(store.audit, who["user"], "production.stop.reason", f"{request.path_params['lid']}|{start}", c["code"])
        return JSONResponse(c)

    async def prod_stop_wo(request):
        who = await auth(request, "operator")
        d = await body(request)
        if not isinstance(d, dict):
            raise ApiError(400, "BAD_REQUEST", "body must be an object")
        try:
            start = int(d.get("start_ms"))
        except (TypeError, ValueError):
            raise ApiError(400, "BAD_REQUEST", "start_ms: the stop's start") from None
        wo = await prod.stop_work_order(request.path_params["lid"], start, d, who["user"])
        await store.run(store.audit, who["user"], "production.stop.work_order", f"{request.path_params['lid']}|{start}", f"#{wo['wo_id']}")
        return JSONResponse(wo, status_code=201)

    async def mnt_scorecard(request):
        await auth(request, "viewer")
        f, t = range_of(request)
        return JSONResponse(await platform.mkpi.card(f, t, request.query_params.get("asset") or None))

    async def mnt_gate4(request):
        await auth(request, "viewer")
        f, t = range_of(request)
        return JSONResponse(await platform.mkpi.gate(f, t, request.query_params.get("asset") or None))

    def range_of(request):
        """from/to as dates (local midnight); the default is the last 30 whole days."""
        q = request.query_params
        try:
            if q.get("from") and q.get("to"):
                f, t = date.fromisoformat(q["from"]), date.fromisoformat(q["to"])
            else:
                t = datetime.fromtimestamp(now_ms() / 1000, store.tz).date()
                f = t - timedelta(days=30)
        except ValueError:
            raise ApiError(400, "BAD_REQUEST", "from and to: dates YYYY-MM-DD") from None
        if t <= f or (t - f).days > 400:
            raise ApiError(400, "BAD_REQUEST", "to must be after from, at most 400 days")
        return prod.local(f), prod.local(t)

    async def prod_save_line(request):
        who = await auth(request, "engineer")
        ln = await prod.save_line(await body(request), who["user"], request.path_params["lid"])
        await store.run(store.audit, who["user"], "production.line", ln["line_id"], ln["name"][:200])
        return JSONResponse(ln)

    async def prod_delete_line(request):
        who = await auth(request, "engineer")
        await prod.delete_line(request.path_params["lid"])
        await store.run(store.audit, who["user"], "production.line.delete", request.path_params["lid"], "")
        return JSONResponse({"deleted": request.path_params["lid"]})

    async def prod_settings_get(request):
        await auth(request, "engineer")
        return JSONResponse({"areas": prod.settings.get("areas") or [], "reasons": prod.settings.get("reasons") or []})

    async def prod_settings(request):
        who = await auth(request, "engineer")
        s = await prod.save_settings(await body(request), who["user"])
        await store.run(store.audit, who["user"], "production.settings", "production", f"{len(s['reasons'])} reasons, {len(s['areas'])} areas")
        return JSONResponse(s)

    async def log_shift(request):
        who = await auth(request, "viewer", tenant=True)
        area_for(who, request.path_params["area"], "viewer")
        q = request.query_params
        return JSONResponse(await prod.shift_view(request.path_params["area"], q.get("date") or None, q.get("shift") or None))

    def area_for(who, area_id, need):
        sc = scope_of(who)
        if sc.everything:
            return
        a = next((x for x in prod.areas() if x["area_id"] == area_id), None)
        if not a or not a.get("asset_id") or not sc.asset(a["asset_id"]):
            raise ApiError(404, "NOT_FOUND", f"no logbook {area_id}")
        if not sc.asset(a["asset_id"], need):
            raise ApiError(403, "FORBIDDEN", f"your role there cannot do this (needs {need})")

    async def log_add(request):
        who = await auth(request, "operator", tenant=True)
        data = await body(request)
        area_for(who, str((data or {}).get("area") or "") if isinstance(data, dict) else "", "operator")
        e = await prod.add_entry(data, who["user"])
        await store.run(store.audit, who["user"], "logbook.entry", e["area"], f"{e['date']} {e['shift']}: {e['text'][:200]}")
        return JSONResponse(e, status_code=201)

    async def log_close(request):
        who = await auth(request, "operator", tenant=True)
        ent = prod.entries.get(request.path_params["eid"])
        if not scope_of(who).everything:
            if not ent:
                raise ApiError(404, "NOT_FOUND", "no such entry")
            area_for(who, ent["area"], "operator")
        d = await body_obj(request)
        e = await prod.close_issue(request.path_params["eid"], (d or {}).get("note"), who["user"])
        await store.run(store.audit, who["user"], "logbook.issue.close", e["area"], e["entry_id"])
        return JSONResponse(e)

    async def log_draft(request):
        who = await auth(request, "operator", tenant=True)
        area_for(who, request.path_params["area"], "operator")
        d = await body_obj(request)
        area = request.path_params["area"]
        if request.method == "PUT":
            if not d.get("date") or not d.get("shift"):
                raise ApiError(400, "BAD_REQUEST", "date and shift")
            out = await prod.edit_draft(area, str(d["date"]), str(d["shift"]), str(d.get("text") or ""), who["user"])
        else:
            out = await platform.assistant.draft_handover(area, d.get("date") or None, d.get("shift") or None, d.get("lang") or "en", who["user"])
        await store.run(store.audit, who["user"], "logbook.handover.draft", area, f"{out['date']} {out['shift']} ({out.get('by', 'edited')})"[:200])
        return JSONResponse(out)

    async def log_sign(request):
        who = await auth(request, "operator", tenant=True)
        area_for(who, request.path_params["area"], "operator")
        d = await body(request)
        if not isinstance(d, dict):
            raise ApiError(400, "BAD_REQUEST", "body must be an object")
        s = await prod.sign(request.path_params["area"], str(d.get("date") or ""), str(d.get("shift") or ""), who["user"])
        await store.run(store.audit, who["user"], "logbook.handover.sign", request.path_params["area"], f"{s['date']} {s['shift']}")
        return JSONResponse(s)

    # -------------------------------------------------------------- field work, technician app (roadmap 2.4)
    field = platform.field

    async def my_alarms(request):
        who = await auth(request, "viewer", tenant=True)
        sc = scope_of(who)
        out = field.my_alarms(who["user"], request.query_params.get("all") in ("1", "true"))
        if not sc.everything and isinstance(out, dict) and "alarms" in out:
            out["alarms"] = [a for a in out["alarms"] if alarm_visible(sc, a)]
        return JSONResponse(out)

    async def list_work_orders(request):
        who = await auth(request, "viewer", tenant=True)
        q = request.query_params
        sc = scope_of(who)
        return JSONResponse({"work_orders": [w for w in await field.list(q.get("state") or None, q.get("mine") or None) if wo_visible(sc, w)]})

    async def create_work_order(request):
        who = await auth(request, "operator", tenant=True)
        data = await body(request)
        sc = scope_of(who)
        if not sc.everything:
            if not isinstance(data, dict) or not data.get("asset_id"):
                raise ApiError(400, "BAD_REQUEST", "asset_id: the equipment the work order is for")
            visible_asset(who, data["asset_id"], "operator")
            if data.get("alarm_id"):
                alarm_for(who, str(data["alarm_id"]), "operator")
        w = await field.create(data, who["user"])
        await store.run(store.audit, who["user"], "workorder.create", str(w["wo_id"]), w["title"][:200])
        return JSONResponse(w, status_code=201)

    def wo_id(request) -> int:
        try:
            return int(request.path_params["wo"])
        except ValueError:
            raise ApiError(404, "NOT_FOUND", "no such work order") from None

    async def wo_for(request, who, need):
        w = await field.get(wo_id(request))
        if not wo_visible(scope_of(who), w):
            raise ApiError(404, "NOT_FOUND", "no such work order")
        if not wo_visible(scope_of(who), w, need):
            raise ApiError(403, "FORBIDDEN", f"your role there cannot do this (needs {need})")
        return w

    async def get_work_order(request):
        who = await auth(request, "viewer", tenant=True)
        return JSONResponse(await wo_for(request, who, "viewer"))

    async def update_work_order(request):
        who = await auth(request, "operator", tenant=True)
        data = await body(request)
        cur = await wo_for(request, who, "operator")
        if cur["state"] == "requested" and isinstance(data, dict) and data.get("state") and (ROLES.get(who["role"], 0) < ROLES["engineer"]
                                                                                          or not wo_visible(scope_of(who), cur, "engineer")):
            raise ApiError(403, "FORBIDDEN", "a request of the predictive model is approved or cancelled by a planner (engineer)")
        w = await field.update(wo_id(request), data, who["user"])
        await store.run(store.audit, who["user"], "workorder.update", str(w["wo_id"]), w["state"])
        return JSONResponse(w)

    async def add_photo(request):
        who = await auth(request, "operator", tenant=True)
        await wo_for(request, who, "operator")
        data = await request.body()
        w = await field.add_photo(wo_id(request), data, request.headers.get("content-type", ""), who["user"], request.query_params.get("caption", ""))
        return JSONResponse(w, status_code=201)

    async def get_photo(request):
        who = await auth(request, "viewer", tenant=True)
        p = await store.run(store.get_photo, request.path_params["pid"])
        if not p:
            raise ApiError(404, "NOT_FOUND", "no such photo")
        if not scope_of(who).everything:
            w = await field.get(int(p[0])) if str(p[0]).isdigit() else None
            if not w or not wo_visible(scope_of(who), w):
                raise ApiError(404, "NOT_FOUND", "no such photo")
        return Response(p[2], media_type=p[1], headers={"Cache-Control": "private, max-age=86400"})

    async def asset_card(request):
        who = await auth(request, "viewer", tenant=True)
        visible_asset(who, request.path_params["aid"])
        return JSONResponse(await field.asset_card(request.path_params["aid"]))

    async def asset_qr(request):
        """SVG QR code of the app's page for an asset (?base= the address phones use, default this server's)."""
        who = await auth(request, "viewer", tenant=True)
        aid = request.path_params["aid"]
        visible_asset(who, aid)
        if aid not in await store.run(store.asset_names):
            raise ApiError(404, "NOT_FOUND", f"no asset {aid}")
        base = (request.query_params.get("base") or platform.notify.public_url or str(request.base_url)).rstrip("/")
        return Response(field.qr_svg(f"{base}/app/#asset/{aid}"), media_type="image/svg+xml")

    async def qr_sheet(request):
        """A printable page of QR stickers (A4, 3 across): every asset under ?parent= (or the ones in ?assets=a,b), each with
        its English and Arabic name and id. Print, cut and stick on the equipment; phones open the asset in the app."""
        await auth(request, "viewer")
        import html as H
        names = await store.run(store.asset_names)
        q = request.query_params
        base = (q.get("base") or platform.notify.public_url or str(request.base_url)).rstrip("/")
        if q.get("assets"):
            ids = [a for a in q["assets"].split(",") if a in names]
        else:
            parent = q.get("parent")
            ids = [a for a in names if parent and (a == parent or reports._under(names, a, parent))] if parent else [a for a, (n, p, ar) in names.items() if p]
        ids = sorted(ids, key=lambda a: names[a][0])[:600]
        cells = "".join(f'<div class="st"><div class="qr">{field.qr_svg(f"{base}/app/#asset/{a}")}</div><div class="t"><b>{H.escape(names[a][0])}</b>'
                        f'<span dir="rtl">{H.escape(names[a][2] or "")}</span><code>{H.escape(a)}</code></div></div>' for a in ids)
        page = ("<!doctype html><html><head><meta charset='utf-8'><title>QR stickers</title><style>"
                "@page{size:A4;margin:10mm}body{font-family:'Segoe UI',Tahoma,Arial,sans-serif;margin:0}"
                ".g{display:grid;grid-template-columns:repeat(3,1fr);gap:4mm}.st{border:1px dashed #9AA7B4;border-radius:3mm;padding:3mm;display:flex;gap:3mm;"
                "align-items:center;break-inside:avoid}.qr svg{width:28mm;height:28mm;display:block}.t{display:flex;flex-direction:column;font-size:10pt;gap:1mm}"
                "code{font-size:7.5pt;color:#5B6B7B}p{font-size:9pt;color:#5B6B7B}@media print{p{display:none}}</style></head><body>"
                f"<p>{len(ids)} stickers · {H.escape(base)}/app/ · print at 100 %</p><div class='g'>{cells}</div></body></html>")
        return HTMLResponse(page)

    async def list_rounds(request):
        await auth(request, "viewer")
        return JSONResponse({"rounds": list(field.rounds.values())})

    async def create_round(request):
        who = await auth(request, "engineer")
        data = await body(request)
        rid = str((data or {}).get("round_id") or "").strip().lower() if isinstance(data, dict) else ""
        r = await field.save_round(rid, data, who["user"], create=True)
        await store.run(store.audit, who["user"], "round.create", rid, r["name"])
        return JSONResponse(r, status_code=201)

    async def update_round(request):
        who = await auth(request, "engineer")
        rid = request.path_params["rid"]
        if rid not in field.rounds:
            raise ApiError(404, "NOT_FOUND", f"no round '{rid}'")
        r = await field.save_round(rid, await body(request), who["user"], create=False)
        await store.run(store.audit, who["user"], "round.update", rid, r["name"])
        return JSONResponse(r)

    async def delete_round(request):
        who = await auth(request, "engineer")
        if not await store.run(store.delete_round, request.path_params["rid"]):
            raise ApiError(404, "NOT_FOUND", "no such round")
        await field.load()
        await store.run(store.audit, who["user"], "round.delete", request.path_params["rid"], "")
        return JSONResponse({"deleted": request.path_params["rid"]})

    async def get_round(request):
        await auth(request, "viewer")
        return JSONResponse(await field.round_view(request.path_params["rid"]))

    async def submit_readings(request):
        who = await auth(request, "operator")
        data = await body(request)
        if not isinstance(data, dict):
            raise ApiError(400, "BAD_REQUEST", "body: {readings: [...], confirm}")
        res = await field.submit(request.path_params["rid"], data.get("readings"), who["user"], bool(data.get("confirm")))
        if res["saved"]:
            await store.run(store.audit, who["user"], "round.readings", request.path_params["rid"], f"{res['saved']} reading(s)")
        return JSONResponse(res)

    async def push_key(request):
        await auth(request, "viewer", tenant=True)
        ch = platform.notify.channels.get("push") or {}
        return JSONResponse({"public_key": (await platform.notify.vapid())["public"], "enabled": bool(ch.get("enabled"))})

    async def push_subscribe(request):
        who = await auth(request, "viewer", tenant=True)
        data = await body(request)
        sub = (data or {}).get("subscription") if isinstance(data, dict) else None
        local = re.match(r"http://(127\.0\.0\.1|localhost)[:/]", str((sub or {}).get("endpoint", "")) if isinstance(sub, dict) else "")   # tests, a lab
        if not isinstance(sub, dict) or not (str(sub.get("endpoint", "")).startswith("https://") or local) or not isinstance(sub.get("keys"), dict) \
                or not sub["keys"].get("p256dh") or not sub["keys"].get("auth"):
            raise ApiError(400, "BAD_REQUEST", "subscription: {endpoint (https), keys: {p256dh, auth}} as the browser gives it")
        await store.run(store.save_push_subscription, sub["endpoint"], who["user"],
                        {"keys": {"p256dh": sub["keys"]["p256dh"], "auth": sub["keys"]["auth"]}, "device": str(data.get("device") or "")[:120]})
        return JSONResponse({"subscribed": True, "user": who["user"]})

    async def push_unsubscribe(request):
        await auth(request, "viewer", tenant=True)
        data = await body_obj(request)
        await store.run(store.delete_push_subscription, str((data or {}).get("endpoint") or ""))
        return JSONResponse({"subscribed": False})

    async def app_page(request):
        """The technician app: an installable web app with its own start page, manifest and service worker."""
        return FileResponse(WEB_DIR / "app" / "index.html", headers={"Cache-Control": "no-cache"})

    async def app_file(request):
        name = request.path_params["name"]
        if name not in ("sw.js", "manifest.webmanifest", "app.js", "app.css", "icon-192.png", "icon-512.png", "icon.svg"):
            raise ApiError(404, "NOT_FOUND", "no such file")
        media = {"sw.js": "text/javascript", "app.js": "text/javascript", "app.css": "text/css", "manifest.webmanifest": "application/manifest+json",
                 "icon.svg": "image/svg+xml"}.get(name)
        headers = {"Cache-Control": "no-cache"}
        if name == "sw.js":
            headers["Service-Worker-Allowed"] = "/app/"
        return FileResponse(WEB_DIR / "app" / name, media_type=media, headers=headers)

    # -------------------------------------------------------------- notifications (roadmap 2.2)
    KINDS = {"people": "person", "rotas": "rota", "policies": "policy"}
    notifier = platform.notify

    def mask(addr: str | None) -> str | None:
        if not addr or addr == "-":
            return addr
        if "@" in addr:
            name, dom = addr.split("@", 1)
            return f"{name[:2]}…@{dom}"
        return addr[:4] + "…" + addr[-3:] if len(addr) > 8 else "…"

    async def notify_summary(request):
        await auth(request, "operator")
        return JSONResponse({**notifier.summary(), "on_call": notifier.on_call_now(),
                             "open": [notifier.page_view(p) for p in notifier.pages.values()]})

    async def notify_list(request):
        coll = request.path_params["coll"]
        await auth(request, "engineer")
        if coll not in KINDS:
            raise ApiError(404, "NOT_FOUND", f"no such list '{coll}'")
        kind = KINDS[coll]
        docs = {"person": notifier.people, "rota": notifier.rotas, "policy": notifier.policies}[kind]
        out = list(docs.values())
        if kind == "rota":
            now = notifier.clock()
            from .notify import next_change, on_call
            out = [{**r, "on_call": on_call(r, now, notifier.tz), "until": ms_to_iso(n) if (n := next_change(r, now, notifier.tz)) else None} for r in out]
        return JSONResponse({coll: out})

    async def notify_create(request):
        coll = request.path_params["coll"]
        who = await auth(request, "engineer")
        if coll not in KINDS:
            raise ApiError(404, "NOT_FOUND", f"no such list '{coll}'")
        data = await body(request)
        kind = KINDS[coll]
        id_ = str((data or {}).get(f"{kind}_id") or "").strip().lower() if isinstance(data, dict) else ""
        existing = {"person": notifier.people, "rota": notifier.rotas, "policy": notifier.policies}[kind]
        if id_ in existing:
            raise ApiError(409, "EXISTS", f"{kind} '{id_}' already exists")
        doc = await notifier.save_doc(kind, id_, data, who["user"])
        await store.run(store.audit, who["user"], f"notify.{kind}.create", id_, doc.get("name", ""))
        return JSONResponse(doc, status_code=201)

    async def notify_update(request):
        coll, id_ = request.path_params["coll"], request.path_params["nid"]
        who = await auth(request, "engineer")
        if coll not in KINDS:
            raise ApiError(404, "NOT_FOUND", f"no such list '{coll}'")
        kind = KINDS[coll]
        if id_ not in {"person": notifier.people, "rota": notifier.rotas, "policy": notifier.policies}[kind]:
            raise ApiError(404, "NOT_FOUND", f"no {kind} '{id_}'")
        doc = await notifier.save_doc(kind, id_, await body(request), who["user"])
        await store.run(store.audit, who["user"], f"notify.{kind}.update", id_, doc.get("name", ""))
        return JSONResponse(doc)

    async def notify_delete(request):
        coll, id_ = request.path_params["coll"], request.path_params["nid"]
        who = await auth(request, "engineer")
        if coll not in KINDS:
            raise ApiError(404, "NOT_FOUND", f"no such list '{coll}'")
        await notifier.delete_doc(KINDS[coll], id_)
        await store.run(store.audit, who["user"], f"notify.{KINDS[coll]}.delete", id_, "")
        return JSONResponse({"deleted": id_})

    async def notify_channels(request):
        await auth(request, "engineer")
        from .notify_channels import CHANNELS, PROVIDERS
        return JSONResponse({"channels": [{"channel": c, "providers": list(PROVIDERS[c]), "configured": c in notifier.channels,
                                           **notifier.channels.get(c, {})} for c in CHANNELS],
                             "secrets": platform.secret_names(), "secrets_here": platform.secrets_dir is not None})

    async def notify_put_channel(request):
        who = await auth(request, "admin")
        cid = request.path_params["cid"]
        doc = await notifier.save_doc("channel", cid, await body(request), who["user"])
        await store.run(store.audit, who["user"], "notify.channel.update", cid, doc.get("provider", ""))
        return JSONResponse(doc)

    async def notify_delete_channel(request):
        who = await auth(request, "admin")
        cid = request.path_params["cid"]
        await notifier.delete_doc("channel", cid)
        await store.run(store.audit, who["user"], "notify.channel.delete", cid, "")
        return JSONResponse({"deleted": cid})

    async def notify_settings(request):
        if request.method == "GET":
            await auth(request, "engineer")
            return JSONResponse({"public_url": notifier.public_url, "group_window_s": notifier.group_s})
        who = await auth(request, "admin")
        doc = await notifier.save_doc("settings", "general", await body_obj(request), who["user"])
        await store.run(store.audit, who["user"], "notify.settings", "general", doc.get("public_url") or "")
        return JSONResponse(doc)

    async def notify_test(request):
        who = await auth(request, "engineer")
        data = await body(request)
        data = data if isinstance(data, dict) else {}
        res = await notifier.test(str(data.get("person") or ""), str(data.get("channel") or ""), who["user"])
        await store.run(store.audit, who["user"], "notify.test", f"{data.get('person')}/{data.get('channel')}", res["status"])
        return JSONResponse(res)

    async def notify_pages(request):
        await auth(request, "operator")
        q = request.query_params
        since = now_ms() - int(max(0.1, min(float(q.get("hours") or 24), 24 * 31)) * 3600000)
        pages = await store.run(store.pages, since, q.get("alarm"), 500)
        return JSONResponse({"pages": [notifier.page_view({**p, "next_ms": notifier.pages.get(p["page_id"], p).get("next_ms")}) for p in pages]})

    async def notify_log(request):
        who = await auth(request, "operator")
        q = request.query_params
        to = iso_to_ms(q["to"]) if q.get("to") else now_ms() + 1
        frm = iso_to_ms(q["from"]) if q.get("from") else to - int(max(0.1, min(float(q.get("hours") or 24), 24 * 31)) * 3600000)
        rows = await store.run(store.notify_log, frm, to, q.get("alarm"), q.get("person"), q.get("status"), q.get("page"),
                               max(1, min(int(q.get("limit") or 500), 5000)))
        engineer = ROLES.get(who["role"], 0) >= ROLES["engineer"]
        for r in rows:
            r["person"] = notifier.people.get(r["person_id"] or "", {}).get("name")
            if not engineer:
                r["address"] = mask(r["address"])
        return JSONResponse(rows)

    # the acknowledge link in a message: no sign-in (the link is the key); GET shows, POST acknowledges
    def ack_page(title: str, body_html: str, lang: str = "en", status: int = 200) -> HTMLResponse:
        rtl = ' dir="rtl"' if lang == "ar" else ""
        doc = f"""<!DOCTYPE html><html lang="{lang}"{rtl}><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<meta name="robots" content="noindex"><title>{title}</title><style>body{{font-family:Segoe UI,Arial,sans-serif;max-width:520px;margin:24px auto;padding:0 16px;color:#1D2939}}
h1{{font-size:20px}}li{{margin:8px 0}}.p{{display:inline-block;padding:2px 7px;border-radius:4px;color:#fff;font-size:12px;font-weight:700;text-transform:uppercase}}
.critical{{background:#B42318}}.high{{background:#C4320A}}.medium{{background:#A15C07}}.low{{background:#175CD3}}
button{{font-size:18px;padding:12px 22px;border:0;border-radius:8px;background:#0B6E4F;color:#fff;width:100%}}.muted{{color:#5B6B7B;font-size:13px}}</style></head>
<body><h1>{title}</h1>{body_html}<p class="muted">Opcare DAQ</p></body></html>"""
        return HTMLResponse(doc, status_code=status, headers={"Referrer-Policy": "no-referrer", "Cache-Control": "no-store", "X-Frame-Options": "DENY"})

    async def ack_link(request):
        import html as _h
        token = request.path_params["token"]
        info = notifier.link_info(token)
        ar = (info or {}).get("language") == "ar"
        if not info or not info["alarms"]:
            return ack_page("تم بالفعل" if ar else "Nothing to acknowledge",
                            "<p>" + ("هذا الرابط لم يعد صالحاً: تم الإقرار بالإنذار أو عاد إلى الوضع الطبيعي." if ar else
                                     "This link is no longer valid: the alarm was already acknowledged, or it returned to normal.") + "</p>", "ar" if ar else "en", 404)
        items = "".join(f'<li><span class="p {a["priority"]}">{_h.escape(a["priority"])}</span> {_h.escape(a["message"])} <span class="muted">{a["at"]}</span></li>' for a in info["alarms"])
        if request.method == "POST":
            n = await notifier.ack_link(token)
            return ack_page("تم الإقرار" if ar else "Acknowledged",
                            f"<ul>{items}</ul><p>" + (f"تم الإقرار بـ {n} إنذار باسم {_h.escape(info['person'])}. شكراً." if ar else
                                                     f"{n} alarm(s) acknowledged as {_h.escape(info['person'])}. Thank you.") + "</p>", "ar" if ar else "en")
        return ack_page("إقرار الإنذار" if ar else "Acknowledge alarm",
                        f"<p>{_h.escape(info['person'])}</p><ul>{items}</ul><form method=\"post\"><button type=\"submit\">"
                        + ("إقرار" if ar else "Acknowledge") + "</button></form>", "ar" if ar else "en")

    async def inbound_twilio(request):
        from .notify_channels import twilio_signature_ok
        import urllib.parse as _up
        form = dict(_up.parse_qsl((await request.body()).decode("utf-8", "replace"), keep_blank_values=True))
        url = (notifier.public_url + request.url.path) if notifier.public_url else str(request.url)
        tokens = [platform.read_secret(notifier.channels.get(c, {}).get("auth_token_ref")) for c in ("sms", "whatsapp")
                  if notifier.channels.get(c, {}).get("provider") == "twilio"]
        if not any(t and twilio_signature_ok(url, {k: str(v) for k, v in form.items()}, request.headers.get("x-twilio-signature", ""), t) for t in tokens):
            raise ApiError(403, "FORBIDDEN", "bad signature")
        if form.get("MessageStatus") and form.get("MessageSid"):
            await notifier.receipt(form["MessageSid"], form["MessageStatus"], form.get("ErrorMessage") or form.get("ErrorCode"))
        if form.get("Body") and form.get("From"):
            frm = str(form["From"])
            await notifier.reply(frm.removeprefix("whatsapp:"), "whatsapp" if frm.startswith("whatsapp:") else "sms", str(form["Body"]))
        return Response("<Response/>", media_type="application/xml")

    async def inbound_sms_dlr(request):
        """Delivery receipts from CEQUENS, Victory Link and SMS Misr (POST JSON or form, or GET with a query)."""
        from .notify_channels import dlr_fields
        import hmac as _hmac
        import urllib.parse as _up
        cfg = notifier.channels.get("sms", {})
        expected = platform.read_secret(cfg.get("dlr_key_ref")) if cfg.get("provider") in ("cequens", "victorylink", "smsmisr") else None
        if not expected or len(expected) < 16 or not _hmac.compare_digest(_up.unquote(request.path_params["key"]).encode(), expected.encode()):
            raise ApiError(403, "FORBIDDEN", "unknown receipt address")
        raw = await request.body() if request.method == "POST" else b""
        data: dict = dict(request.query_params)
        if raw:
            try:
                body = json.loads(raw)
            except ValueError:
                body = dict(_up.parse_qsl(raw.decode("utf-8", "replace"), keep_blank_values=True))
            items = body if isinstance(body, list) else [body]
        else:
            items = [data]
        seen = 0
        for item in items[:100]:
            if not isinstance(item, dict):
                continue
            ref, status, error = dlr_fields({**data, **item})
            if ref and status:
                seen += await notifier.receipt(ref, status, error)
        return JSONResponse({"ok": True, "matched": seen})

    async def inbound_meta(request):
        from .notify_channels import meta_signature_ok
        cfg = notifier.channels.get("whatsapp", {})
        if request.method == "GET":                         # webhook verification by Meta
            q = request.query_params
            expected = platform.read_secret(cfg.get("verify_token_ref"))
            if q.get("hub.mode") == "subscribe" and expected and q.get("hub.verify_token") == expected:
                return PlainTextResponse(q.get("hub.challenge", ""))
            raise ApiError(403, "FORBIDDEN", "verification failed")
        raw = await request.body()
        secret = platform.read_secret(cfg.get("app_secret_ref"))
        if not secret or not meta_signature_ok(raw, request.headers.get("x-hub-signature-256", ""), secret):
            raise ApiError(403, "FORBIDDEN", "bad signature")
        data = json.loads(raw or b"{}")
        for entry in data.get("entry", []):
            for ch in entry.get("changes", []):
                v = ch.get("value", {})
                for st in v.get("statuses", []):
                    await notifier.receipt(st.get("id", ""), st.get("status", ""), (st.get("errors") or [{}])[0].get("title"))
                for m in v.get("messages", []):
                    text = (m.get("text") or {}).get("body") or (m.get("button") or {}).get("text") or \
                        ((m.get("interactive") or {}).get("button_reply") or {}).get("title") or ""
                    await notifier.reply("+" + m.get("from", "").lstrip("+"), "whatsapp", text)
        return JSONResponse({"ok": True})


    # -------------------------------------------------------------- screens (roadmap 2.3)
    from .screens import clean_screen, screen_tags

    async def template_roles() -> dict[str, list[str]]:
        return {tid: [r["role"] for r in t.get("roles", [])] for tid, t in (await templates.all()).items()}

    async def screen_warnings(doc: dict) -> list[str]:
        tags = screen_tags(doc)
        known = await store.run(store.tag_values, tags) if tags else {}
        missing = [t for t in tags if t not in known]
        return [f"tag {t} does not exist (yet)" for t in missing[:50]] + ([f"… and {len(missing) - 50} more"] if len(missing) > 50 else [])

    async def list_screens(request):
        await auth(request, "viewer")
        return JSONResponse({"screens": [{k: d.get(k) for k in ("screen_id", "name", "name_ar", "folder", "folder_ar", "description", "template", "home", "size", "order",
                                                                "version", "updated", "updated_by")} | {"elements": len(d.get("elements", []))}
                                         for d in await store.run(store.list_screens)]})

    async def get_screen(request):
        await auth(request, "viewer")
        doc = await store.run(store.get_screen, request.path_params["sid"])
        if not doc:
            raise ApiError(404, "NOT_FOUND", f"no screen '{request.path_params['sid']}'")
        return JSONResponse(doc)

    async def screen_data(request):
        """Latest values of every tag a screen shows; for a template screen, of the asset given (?asset=)."""
        await auth(request, "viewer")
        doc = await store.run(store.get_screen, request.path_params["sid"])
        if not doc:
            raise ApiError(404, "NOT_FOUND", f"no screen '{request.path_params['sid']}'")
        asset = request.query_params.get("asset")
        roles = await store.run(store.asset_bindings, asset) if asset else {}
        tags = screen_tags(doc, roles)
        assets = [asset] if asset else []
        assets += [e["asset"] for e in doc.get("elements", []) if e.get("asset")]
        names = await store.run(store.asset_names)
        return JSONResponse({"roles": roles, "values": await store.run(store.tag_values, tags) if tags else {},
                             "assets": {a: {"name": names[a][0], "parent_id": names[a][1], "name_ar": names[a][2]} for a in dict.fromkeys(assets) if a in names}})

    async def values(request):
        who = await auth(request, "viewer", tenant=True)
        tags = scope_of(who).tags([t for t in (request.query_params.get("tags") or "").split(",") if t][:5000], key=None)
        return JSONResponse(await store.run(store.tag_values, tags) if tags else {})

    async def create_screen(request):
        who = await auth(request, "engineer")
        data = await body(request)
        sid = str((data or {}).get("screen_id") or "").strip().lower() if isinstance(data, dict) else ""
        if await store.run(store.get_screen, sid):
            raise ApiError(409, "EXISTS", f"screen '{sid}' already exists")
        doc, warnings = clean_screen(data, sid, await template_roles())
        version = await store.run(store.save_screen, doc, who["user"])
        await store.run(store.audit, who["user"], "screens.create", sid, doc["name"])
        return JSONResponse({**doc, "version": version, "warnings": warnings + await screen_warnings(doc)}, status_code=201)

    async def update_screen(request):
        who = await auth(request, "engineer")
        sid = request.path_params["sid"]
        old = await store.run(store.get_screen, sid)
        if not old:
            raise ApiError(404, "NOT_FOUND", f"no screen '{sid}'")
        data = await body(request)
        if isinstance(data, dict) and data.get("base_version") is not None and data["base_version"] != old.get("version"):
            raise ApiError(409, "CHANGED", f"{old.get('updated_by')} saved this screen meanwhile (version {old.get('version')}); reload it first",
                           details={"version": old.get("version"), "updated_by": old.get("updated_by")})
        doc, warnings = clean_screen(data, sid, await template_roles())
        version = await store.run(store.save_screen, doc, who["user"])
        await store.run(store.audit, who["user"], "screens.update", sid, f"version {version}")
        return JSONResponse({**doc, "version": version, "warnings": warnings + await screen_warnings(doc)})

    async def delete_screen(request):
        who = await auth(request, "engineer")
        sid = request.path_params["sid"]
        if not await store.run(store.delete_screen, sid):
            raise ApiError(404, "NOT_FOUND", f"no screen '{sid}'")
        await store.run(store.audit, who["user"], "screens.delete", sid, "")
        return JSONResponse({"deleted": sid})

    async def screen_versions(request):
        await auth(request, "engineer")
        return JSONResponse({"versions": await store.run(store.screen_versions, request.path_params["sid"])})

    async def restore_screen(request):
        who = await auth(request, "engineer")
        sid = request.path_params["sid"]
        data = await body(request)
        old = await store.run(store.screen_version, sid, int((data or {}).get("version") or 0)) if isinstance(data, dict) else None
        if not old:
            raise ApiError(404, "NOT_FOUND", "no such version")
        doc, _ = clean_screen(old, sid, await template_roles())
        version = await store.run(store.save_screen, doc, who["user"])
        await store.run(store.audit, who["user"], "screens.restore", sid, f"version {data['version']} as {version}")
        return JSONResponse({**doc, "version": version})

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
        who = await auth(request, "viewer", tenant=True)
        qp = request.query_params
        since = iso_to_ms(qp["since"]) if "since" in qp else 0
        sc = scope_of(who)
        if sc.everything:
            return JSONResponse(await store.run(store.events, min(int(qp.get("limit", 100)), 1000), since))
        site = {x["source_id"]: x.get("site") for x in await store.run(store.list_sources)}
        rows = [e for e in await store.run(store.events, 1000, since) if sc.site_visible(site.get(e.get("source_id") or e.get("src")))]
        return JSONResponse(rows[:min(int(qp.get("limit", 100)), 1000)])

    async def audit(request):
        await auth(request, "admin")
        return JSONResponse(await store.run(store.audit_log))

    async def stats(request):
        await auth(request, "viewer")
        return JSONResponse({"ingest": platform.stats, "sequences": await store.run(store.seq_stats),
                             "live_clients": len(platform.hub.clients), "dropped_clients": platform.hub.dropped_clients})

    async def live_ticket(request):
        await auth(request, "viewer", tenant=True)
        return JSONResponse({"ticket": tickets.issue(bearer(request)), "expires_s": tickets.TTL_S})

    async def still_valid(who: dict) -> bool:
        if who.get("kind") == "token":
            return any(v.get("user") == who["user"] for v in tokens.values())
        return bool(await accounts.session(who["token"]))

    async def live(request):
        who = await auth(request, "viewer", tenant=True)
        sc = scope_of(who)
        q = platform.hub.subscribe()
        source_site = {s["source_id"]: s.get("site") for s in await store.run(store.list_sources)} if not sc.everything else {}

        def for_tenant(msg):
            """The part of a live message the caller's tenant may see (None: nothing)."""
            if sc.everything:
                return msg
            kind = msg.get("type")
            if kind == "values":
                vals = [v for v in msg["values"] if sc.tag(v.get("t"))]
                return {**msg, "values": vals} if vals else None
            if kind == "alarm":
                a = msg.get("alarm") or {"tag_id": str(msg.get("alarm_id", "")).split("|", 1)[-1]}
                return msg if alarm_visible(sc, a) else None
            if kind in ("status", "event"):
                ev = msg.get("event") or {}
                src = msg.get("source_id") or ev.get("source_id") or ev.get("src")
                return msg if src and sc.site_visible(source_site.get(src)) else None
            return None

        async def stream():
            checked = time.monotonic()
            try:
                yield "retry: 3000\n\nevent: hello\ndata: {}\n\n"
                while q in platform.hub.clients:
                    if time.monotonic() - checked > LIVE_RECHECK_S:     # signed out, disabled or expired: the stream ends
                        checked = time.monotonic()
                        if not await still_valid(who):
                            yield "event: bye\ndata: {}\n\n"
                            return
                    try:
                        msg = for_tenant(await asyncio.wait_for(q.get(), SSE_KEEPALIVE_S))
                        if msg is not None:
                            yield f"data: {json.dumps(msg, separators=(',', ':'))}\n\n"
                    except asyncio.TimeoutError:
                        yield ": keep-alive\n\n"
            finally:
                platform.hub.unsubscribe(q)

        return StreamingResponse(stream(), media_type="text/event-stream",
                                 headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})

    # -------------------------------------------------------------- assets (ISA-95 hierarchy, roadmap step 1.1)
    async def list_assets(request):
        who = await auth(request, "viewer", tenant=True)
        sc = scope_of(who)
        out = await assets.tree(None if sc.everything else sorted(sc.roots))
        if not sc.everything:
            parent = {a["asset_id"]: a["parent_id"] for a in out["assets"]}
            keep = set()
            for a in out["assets"]:
                if sc.asset(a["asset_id"]):
                    x = a["asset_id"]
                    while x and x not in keep and sc.mine(x):     # the way down to it, as context
                        keep.add(x)
                        x = parent.get(x)
            out["assets"] = [a if sc.asset(a["asset_id"]) else {k: a.get(k) for k in ("asset_id", "parent_id", "kind", "name", "name_ar", "sort")} | {"context": True}
                             for a in out["assets"] if a["asset_id"] in keep]
            out["count"] = len(out["assets"])
        return JSONResponse(out)

    async def get_asset(request):
        who = await auth(request, "viewer", tenant=True)
        visible_asset(who, request.path_params["aid"])
        d = await assets.detail(request.path_params["aid"])
        sc = scope_of(who)
        if not sc.everything:
            d["children"] = [c for c in d["children"] if sc.asset(c["asset_id"])]
            d["path"] = [x for x in d["path"] if sc.mine(x["asset_id"])]
        return JSONResponse(d)

    async def create_asset(request):
        who = await auth(request, "engineer")
        res = JSONResponse(await assets.create(await body(request), who["user"]), status_code=201)
        platform.tenancy.tree.invalidate()
        return res

    async def update_asset(request):
        who = await auth(request, "engineer")
        res = JSONResponse(await assets.update(request.path_params["aid"], await body(request), who["user"]))
        platform.tenancy.tree.invalidate()
        return res

    async def set_asset_tags(request):
        who = await auth(request, "engineer")
        data = await body(request)
        res = JSONResponse(await assets.set_tags(request.path_params["aid"], data.get("tags") if isinstance(data, dict) else None, who["user"]))
        platform.tenancy.tree.invalidate()
        return res

    async def delete_asset(request):
        who = await auth(request, "admin")
        n = await assets.delete(request.path_params["aid"], who["user"], request.query_params.get("recursive") in ("1", "true"))
        platform.tenancy.tree.invalidate()
        return JSONResponse({"deleted": n})

    async def export_assets(request):
        await auth(request, "viewer")
        return JSONResponse(await assets.export())

    async def import_assets(request):
        who = await auth(request, "engineer")
        res = JSONResponse(await assets.import_(await body(request), who["user"]))
        platform.tenancy.tree.invalidate()
        return res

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
        res = JSONResponse(await assets.instantiate(request.path_params["tid"], await body(request), who["user"]), status_code=201)
        platform.tenancy.tree.invalidate()
        return res

    async def auto_bind(request):
        who = await auth(request, "viewer")
        data = await body(request)
        if isinstance(data, dict) and data.get("apply"):
            who = await auth(request, "engineer")
        res = JSONResponse(await assets.auto_bind(request.path_params["aid"], data, who["user"]))
        platform.tenancy.tree.invalidate()
        return res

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
        Route("/api/sso/options", sso_options, methods=["GET"]),
        Route("/api/sso/start/{tid}/{pid}", sso_start, methods=["GET"]),
        Route("/api/sso/oidc/callback", sso_oidc_callback, methods=["GET"]),
        Route("/api/sso/saml/acs", sso_saml_acs, methods=["POST"]),
        Route("/api/sso/saml/metadata", sso_saml_metadata, methods=["GET"]),
        Route("/api/sso/ldap", sso_ldap, methods=["POST"]),
        Route("/api/sso/redeem", sso_redeem, methods=["POST"]),
        Route("/api/logout", logout, methods=["POST"]),
        Route("/api/me/password", change_password, methods=["POST"]),
        Route("/api/users", list_users, methods=["GET"]),
        Route("/api/users", create_user, methods=["POST"]),
        Route("/api/users/{name}", update_user, methods=["PUT"]),
        Route("/api/users/{name}", delete_user, methods=["DELETE"]),
        Route("/api/users/{name}/password", reset_password, methods=["POST"]),
        Route("/api/users/{name}/sessions", end_sessions, methods=["DELETE"]),
        Route("/api/users/{name}/access", set_user_access, methods=["PUT"]),
        Route("/api/tenants", list_tenants, methods=["GET"]),
        Route("/api/licence", get_licence, methods=["GET"]),
        Route("/api/docs", docs_index, methods=["GET"]),
        Route("/api/docs/search", docs_search, methods=["GET"]),
        Route("/api/docs/{manual}/{lang}/{chapter}", docs_chapter, methods=["GET"]),
        Route("/api/docs-pdf/{manual}/{lang}", docs_pdf, methods=["GET"]),
        Route("/api/site-kit/tag-lists", taglists_get, methods=["GET"]),
        Route("/api/site-kit/tag-lists", taglists_post, methods=["POST"]),
        Route("/api/site-kit/tag-lists/{lid}.{fmt:str}", taglist_get, methods=["GET"]),
        Route("/api/site-kit/tag-lists/{lid}", taglist_get, methods=["GET"]),
        Route("/api/site-kit/tag-lists/{lid}", taglist_delete, methods=["DELETE"]),
        Route("/api/site-kit/tag-lists/{lid}/apply", taglist_apply, methods=["POST"]),
        Route("/api/site-kit/commissioning", commissioning_list, methods=["GET"]),
        Route("/api/site-kit/commissioning/{site}", commissioning_get, methods=["GET"]),
        Route("/api/site-kit/commissioning/{site}/mark", commissioning_mark, methods=["POST"]),
        Route("/api/site-kit/commissioning/{site}/go-live", commissioning_live, methods=["POST"]),
        Route("/api/site-kit/gate8/{site}", gate8_get, methods=["GET"]),
        Route("/api/site-kit/gate8/{site}/sign", gate8_sign, methods=["POST"]),
        Route("/api/updates", updates_get, methods=["GET"]),
        Route("/api/updates", updates_put, methods=["PUT"]),
        Route("/api/updates/check", updates_check, methods=["POST"]),
        Route("/api/updates/install", updates_install, methods=["POST"]),
        Route("/api/updates/feeds/{channel}", updates_feed_get, methods=["GET"]),
        Route("/api/updates/feeds/{channel}", updates_feed_put, methods=["PUT"]),
        Route("/api/support/link", support_link_get, methods=["GET"]),
        Route("/api/support/link", support_link_put, methods=["PUT"]),
        Route("/api/support/link/send", support_link_send, methods=["POST"]),
        Route("/api/support/link/bundle", support_link_bundle, methods=["GET", "POST"]),
        Route("/api/support/heartbeat", support_heartbeat, methods=["POST"]),
        Route("/api/support/bundle", support_bundle_in, methods=["POST"]),
        Route("/api/residents", residents_list, methods=["GET", "POST"]),
        Route("/api/residents/import", residents_import, methods=["POST"]),
        Route("/api/residents/welcome", residents_welcome, methods=["GET"]),
        Route("/api/residents/{rid}", resident_one, methods=["PUT", "DELETE"]),
        Route("/api/residents/{rid}/invite", resident_invite_send, methods=["POST"]),
        Route("/api/resident-notices", resident_notices, methods=["GET", "POST"]),
        Route("/api/resident-notices/{nid}", resident_notice_delete, methods=["DELETE"]),
        Route("/api/gate/passes/check", gate_pass_check, methods=["POST"]),
        Route("/api/resident/login/code", r_code, methods=["POST"]),
        Route("/api/resident/login/verify", r_verify, methods=["POST"]),
        Route("/api/resident/login/password", r_password_login, methods=["POST"]),
        Route("/api/resident/invite", r_invite_accept, methods=["POST"]),
        Route("/api/resident/logout", r_logout, methods=["POST"]),
        Route("/api/resident/password", r_password, methods=["POST"]),
        Route("/api/resident/me", r_me, methods=["GET"]),
        Route("/api/resident/meters", r_meters, methods=["GET"]),
        Route("/api/resident/alerts", r_alerts, methods=["GET"]),
        Route("/api/resident/alerts/{aid}/read", r_alert_read, methods=["POST"]),
        Route("/api/resident/requests", r_requests, methods=["GET", "POST"]),
        Route("/api/resident/notices", r_notices, methods=["GET"]),
        Route("/api/resident/passes", r_passes, methods=["GET", "POST"]),
        Route("/api/resident/passes/{code}", r_pass_one, methods=["GET", "DELETE"]),
        Route("/api/residents/payment-settings/{site}", payment_settings_get, methods=["GET"]),
        Route("/api/residents/payment-settings/{site}", payment_settings_put, methods=["PUT"]),
        Route("/api/board/expenses/{eid}", board_expense_delete, methods=["DELETE"]),
        Route("/api/board/{site}", board_month, methods=["GET"]),
        Route("/api/board/{site}/pack", board_pack, methods=["GET"]),
        Route("/api/board/{site}/settings", board_settings_get, methods=["GET"]),
        Route("/api/board/{site}/settings", board_settings_put, methods=["PUT"]),
        Route("/api/board/{site}/budget/{year}", board_budget_get, methods=["GET"]),
        Route("/api/board/{site}/budget/{year}", board_budget_put, methods=["PUT"]),
        Route("/api/board/{site}/expenses", board_expenses, methods=["GET"]),
        Route("/api/board/{site}/expenses", board_expense_add, methods=["POST"]),
        Route("/api/residents/recurring", recurring_list, methods=["GET", "POST"]),
        Route("/api/residents/recurring/{rid}", recurring_one, methods=["PUT", "DELETE"]),
        Route("/api/residents/fees-settings/{site}", fees_settings_get, methods=["GET"]),
        Route("/api/residents/fees-settings/{site}", fees_settings_put, methods=["PUT"]),
        Route("/api/residents/collections", collections, methods=["GET"]),
        Route("/api/residents/collections/xlsx", collections_xlsx, methods=["GET"]),
        Route("/api/residents/tariffs/{site}", tariff_get, methods=["GET"]),
        Route("/api/residents/tariffs/{site}", tariff_put, methods=["PUT"]),
        Route("/api/residents/bills", bill_runs, methods=["GET", "POST"]),
        Route("/api/residents/bills/{rid}", bill_run_get, methods=["GET"]),
        Route("/api/residents/bills/{rid}", bill_run_delete, methods=["DELETE"]),
        Route("/api/residents/bills/{rid}/lines", bill_run_line, methods=["PATCH"]),
        Route("/api/residents/bills/{rid}/issue", bill_run_issue, methods=["POST"]),
        Route("/api/residents/charges", charges_list, methods=["GET", "POST"]),
        Route("/api/residents/charges/{cid}", charge_change, methods=["PATCH"]),
        Route("/api/resident/charges", r_charges, methods=["GET"]),
        Route("/api/resident/charges/{cid}/pay", r_charge_pay, methods=["POST"]),
        Route("/api/resident/charges/{cid}/receipt", r_charge_receipt, methods=["GET"]),
        Route("/api/payments/paymob/callback", paymob_callback, methods=["POST"]),
        Route("/api/payments/fawry/callback", fawry_callback, methods=["POST"]),
        Route("/api/resident/push/key", r_push_key, methods=["GET"]),
        Route("/api/resident/push/subscribe", r_push_subscribe, methods=["POST"]),
        Route("/api/resident/push/native", r_push_native, methods=["POST"]),
        Route("/api/portfolio", portfolio_view, methods=["GET"]),
        Route("/api/portfolio/month", portfolio_month, methods=["GET"]),
        Route("/api/portfolio/report", portfolio_report_in, methods=["POST"]),
        Route("/api/portfolio/members", portfolio_members, methods=["GET", "POST"]),
        Route("/api/portfolio/members/{mid}", portfolio_member, methods=["PUT", "DELETE"]),
        Route("/api/portfolio/links", portfolio_links, methods=["GET", "PUT"]),
        Route("/api/portfolio/links/send", portfolio_links_send, methods=["POST"]),
        Route("/api/portfolio/links/{lid}", portfolio_link_delete, methods=["DELETE"]),
        Route("/api/portfolio/reports", portfolio_reports, methods=["GET", "PUT"]),
        Route("/api/portfolio/reports/send", portfolio_reports_send, methods=["POST"]),
        Route("/api/portfolio/rollout", portfolio_rollout, methods=["POST"]),
        Route("/api/portfolio/rollout/{site}", portfolio_rollout_template, methods=["GET"]),
        Route("/api/support/sites", support_sites, methods=["GET", "POST"]),
        Route("/api/support/desk-status", support_desk_status, methods=["GET"]),
        Route("/api/support/sites/{kid}", support_site_delete, methods=["DELETE"]),
        Route("/api/support/sites/{kid}/request-bundle", support_site_request, methods=["POST"]),
        Route("/api/support/sites/{kid}/rotate-key", support_site_rotate, methods=["POST"]),
        Route("/api/support/sites/{kid}/bundles/{bid}", support_site_bundle, methods=["GET"]),
        Route("/api/gate7", gate7_get, methods=["GET"]),
        Route("/api/gate7/evidence", gate7_evidence, methods=["POST"]),
        Route("/api/gate7/sign", gate7_sign, methods=["POST"]),
        Route("/api/platform-health", selfwatch_get, methods=["GET"]),
        Route("/api/platform-health", selfwatch_put, methods=["PUT"]),
        Route("/api/training", training_index, methods=["GET"]),
        Route("/api/training/exams/{track}/start", exam_start, methods=["POST"]),
        Route("/api/training/attempts/{aid}", exam_paper, methods=["GET"]),
        Route("/api/training/attempts/{aid}/submit", exam_submit, methods=["POST"]),
        Route("/api/training/certificates", certificates_all, methods=["GET"]),
        Route("/api/training/certificates/{cid}/revoke", certificate_revoke, methods=["POST"]),
        Route("/api/training/certificates/{cid}/pdf", certificate_pdf, methods=["GET"]),
        Route("/api/certificates/{cid}/verify", certificate_verify, methods=["GET"]),
        Route("/verify/{cid}", verify_page, methods=["GET"]),
        Route("/api/partners", partners_list, methods=["GET"]),
        Route("/api/partners/{pid}", partner_put, methods=["PUT"]),
        Route("/api/partners/{pid}", partner_delete, methods=["DELETE"]),
        Route("/api/partners/{pid}/people", partner_add_person, methods=["POST"]),
        Route("/api/licence-requests", licence_requests, methods=["GET"]),
        Route("/api/licence-requests/{rid}/decide", licence_request_decide, methods=["POST"]),
        Route("/api/licence-requests/{rid}/file", licence_request_file, methods=["GET"]),
        Route("/api/partner", partner_home, methods=["GET"]),
        Route("/api/partner/people", partner_team_add, methods=["POST"]),
        Route("/api/partner/customers/{tid}/people", partner_customer_person_add, methods=["POST"]),
        Route("/api/partner/customers/{tid}/people/{username}", partner_customer_person_set, methods=["PUT"]),
        Route("/api/partner/licence-requests", partner_licence_request, methods=["POST"]),
        Route("/api/partner/licence-requests/{rid}/file", partner_licence_file, methods=["GET"]),
        Route("/api/licence", put_licence, methods=["PUT"]),
        Route("/api/licence/renew", renew_licence, methods=["POST"]),
        Route("/api/tenants/{tid}", put_tenant, methods=["PUT"]),
        Route("/api/tenants/{tid}", delete_tenant, methods=["DELETE"]),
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
        Route("/api/sources/{sid}/control", control_get, methods=["GET"]),
        Route("/api/sources/{sid}/control", control_put, methods=["PUT"]),
        Route("/api/sources/{sid}/write", control_write, methods=["POST"]),
        Route("/api/commands", cmd_list, methods=["GET"]),
        Route("/api/commands", cmd_request, methods=["POST"]),
        Route("/api/commands/points", cmd_points, methods=["GET"]),
        Route("/api/commands/{cid}", cmd_get, methods=["GET"]),
        Route("/api/commands/{cid}/{act}", cmd_decide, methods=["POST"]),
        Route("/api/benefit", bn_month, methods=["GET"]),
        Route("/api/benefit/report.pdf", bn_pdf, methods=["GET"]),
        Route("/api/benefit/settings", bn_settings, methods=["PUT"]),
        Route("/api/gate6", bn_gate, methods=["GET"]),
        Route("/api/gate6/ab", bn_ab, methods=["POST"]),
        Route("/api/gate6/sign", bn_sign, methods=["POST"]),
        Route("/api/assistant/ask", as_ask, methods=["POST"]),
        Route("/api/assistant/conversations", as_conversations, methods=["GET"]),
        Route("/api/assistant/conversations/{cid}/turns/{tid}/feedback", as_feedback, methods=["POST"]),
        Route("/api/assistant/settings", as_settings_get, methods=["GET"]),
        Route("/api/assistant/settings", as_settings_put, methods=["PUT"]),
        Route("/api/gate9", gate9_get, methods=["GET"]),
        Route("/api/gate9/evidence", gate9_evidence, methods=["POST"]),
        Route("/api/gate9/sign", gate9_sign, methods=["POST"]),
        Route("/api/gate9/report", gate9_report, methods=["GET"]),
        Route("/api/aiops/drafts", ai_drafts, methods=["GET"]),
        Route("/api/aiops/drafts", ai_make, methods=["POST"]),
        Route("/api/aiops/drafts/{did}", ai_draft, methods=["GET"]),
        Route("/api/aiops/drafts/{did}", ai_edit, methods=["PATCH"]),
        Route("/api/aiops/drafts/{did}/approve", ai_approve, methods=["POST"]),
        Route("/api/aiops/drafts/{did}/reject", ai_reject, methods=["POST"]),
        Route("/api/aiops/settings", ai_settings_get, methods=["GET"]),
        Route("/api/aiops/settings", ai_settings_put, methods=["PUT"]),
        Route("/api/predictive", pm_list, methods=["GET"]),
        Route("/api/predictive/run", pm_run, methods=["POST"]),
        Route("/api/predictive/settings", pm_settings_get, methods=["GET"]),
        Route("/api/predictive/settings", pm_settings_put, methods=["PUT"]),
        Route("/api/predictive/backtest", pm_backtest_get, methods=["GET"]),
        Route("/api/predictive/backtest", pm_backtest_post, methods=["POST"]),
        Route("/api/predictive/assets/{aid}", pm_get, methods=["GET"]),
        Route("/api/insights", insights_list, methods=["GET"]),
        Route("/api/insights/{iid}", insight_get, methods=["GET"]),
        Route("/api/insights/{iid}/feedback", insight_feedback, methods=["POST"]),
        Route("/api/forecasts", forecasts_list, methods=["GET"]),
        Route("/api/analytics/settings", analytics_settings_get, methods=["GET"]),
        Route("/api/analytics/settings", analytics_settings_put, methods=["PUT"]),
        Route("/api/analytics/run", analytics_run, methods=["POST"]),
        Route("/api/analytics/backtest", analytics_backtest_get, methods=["GET"]),
        Route("/api/analytics/backtest", analytics_backtest_post, methods=["POST"]),
        Route("/api/sat", sat_list, methods=["GET"]),
        Route("/api/sat", sat_create, methods=["POST"]),
        Route("/api/sat/{sid}", sat_get, methods=["GET"]),
        Route("/api/sat/{sid}", sat_update, methods=["PUT"]),
        Route("/api/sat/{sid}", sat_delete, methods=["DELETE"]),
        Route("/api/sat/{sid}/pdf", sat_pdf, methods=["GET"]),
        Route("/api/sat/{sid}/gate", sat_gate, methods=["GET"]),
        Route("/api/sat/{sid}/signed", sat_signed, methods=["POST"]),
        Route("/api/sat/{sid}/punch", sat_punch_add, methods=["POST"]),
        Route("/api/sat/{sid}/punch/{pid}", sat_punch_update, methods=["PUT"]),
        Route("/api/sat/{sid}/tests/{tid}", sat_record, methods=["POST"]),
        Route("/api/sat/{sid}/{act}", sat_action, methods=["POST"]),
        Route("/api/control-grants", grants_list, methods=["GET"]),
        Route("/api/control-grants/{user}", grant_put, methods=["PUT"]),
        Route("/api/control-grants/{user}", grant_delete, methods=["DELETE"]),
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
        Route("/api/notify", notify_summary, methods=["GET"]),
        Route("/api/notify/channels", notify_channels, methods=["GET"]),
        Route("/api/notify/channels/{cid}", notify_put_channel, methods=["PUT"]),
        Route("/api/notify/channels/{cid}", notify_delete_channel, methods=["DELETE"]),
        Route("/api/notify/settings", notify_settings, methods=["GET", "PUT"]),
        Route("/api/notify/test", notify_test, methods=["POST"]),
        Route("/api/notify/pages", notify_pages, methods=["GET"]),
        Route("/api/notify/log", notify_log, methods=["GET"]),
        Route("/api/notify/inbound/twilio", inbound_twilio, methods=["POST"]),
        Route("/api/notify/inbound/meta", inbound_meta, methods=["GET", "POST"]),
        Route("/api/notify/inbound/sms-dlr/{key}", inbound_sms_dlr, methods=["GET", "POST"]),
        Route("/api/notify/{coll}", notify_list, methods=["GET"]),
        Route("/api/notify/{coll}", notify_create, methods=["POST"]),
        Route("/api/notify/{coll}/{nid}", notify_update, methods=["PUT"]),
        Route("/api/notify/{coll}/{nid}", notify_delete, methods=["DELETE"]),
        Route("/a/{token}", ack_link, methods=["GET", "POST"]),
        Route("/api/screens", list_screens, methods=["GET"]),
        Route("/api/screens", create_screen, methods=["POST"]),
        Route("/api/screens/{sid}", get_screen, methods=["GET"]),
        Route("/api/screens/{sid}", update_screen, methods=["PUT"]),
        Route("/api/screens/{sid}", delete_screen, methods=["DELETE"]),
        Route("/api/screens/{sid}/data", screen_data, methods=["GET"]),
        Route("/api/screens/{sid}/versions", screen_versions, methods=["GET"]),
        Route("/api/screens/{sid}/restore", restore_screen, methods=["POST"]),
        Route("/api/values", values, methods=["GET"]),
        Route("/api/pilot", pilot_report, methods=["GET"]),
        Route("/api/pilot", pilot_settings, methods=["PUT"]),
        Route("/api/energy", energy_overview, methods=["GET"]),
        Route("/api/energy/usage", energy_usage, methods=["GET"]),
        Route("/api/energy/monthly", energy_monthly, methods=["GET"]),
        Route("/api/energy/reconcile", energy_reconcile, methods=["GET"]),
        Route("/api/energy/cost", energy_cost, methods=["POST"]),
        Route("/api/energy/settings", energy_settings, methods=["PUT"]),
        Route("/api/energy/meters/{mid}", energy_save_meter, methods=["PUT"]),
        Route("/api/energy/meters/{mid}", energy_delete_meter, methods=["DELETE"]),
        Route("/api/energy/tariffs/{tid}", energy_save_tariff, methods=["PUT"]),
        Route("/api/energy/tariffs/{tid}", energy_delete_tariff, methods=["DELETE"]),
        Route("/api/energy/bills", energy_add_bill, methods=["POST"]),
        Route("/api/energy/bills/{bid}", energy_delete_bill, methods=["DELETE"]),
        Route("/api/energy/performance", perf_overview, methods=["GET"]),
        Route("/api/energy/enpis/values", perf_enpi_values, methods=["GET"]),
        Route("/api/energy/enpis/{eid}", perf_save_enpi, methods=["PUT"]),
        Route("/api/energy/enpis/{eid}", perf_delete_enpi, methods=["DELETE"]),
        Route("/api/energy/baselines/{bid}", perf_save_baseline, methods=["PUT"]),
        Route("/api/energy/baselines/{bid}", perf_delete_baseline, methods=["DELETE"]),
        Route("/api/energy/baselines/{bid}/savings", perf_savings, methods=["GET"]),
        Route("/api/energy/baselines/{bid}/data", perf_data, methods=["GET"]),
        Route("/api/energy/baselines/{bid}/workbook", perf_workbook, methods=["GET"]),
        Route("/api/energy/carbon", co2_overview, methods=["GET"]),
        Route("/api/energy/carbon/inventory", co2_inventory, methods=["GET"]),
        Route("/api/energy/carbon/worksheet", co2_worksheet, methods=["GET"]),
        Route("/api/energy/carbon/audit/{sid}", co2_audit, methods=["GET"]),
        Route("/api/energy/carbon/factors", co2_save_factor, methods=["PUT"]),
        Route("/api/energy/carbon/factors/{fid}/{vf}", co2_delete_factor, methods=["DELETE"]),
        Route("/api/energy/carbon/sources/{sid}", co2_save_source, methods=["PUT"]),
        Route("/api/energy/carbon/sources/{sid}", co2_delete_source, methods=["DELETE"]),
        Route("/api/energy/carbon/entries", co2_add_entry, methods=["POST"]),
        Route("/api/energy/carbon/entries/{eid}", co2_delete_entry, methods=["DELETE"]),
        Route("/api/energy/carbon/settings", co2_settings, methods=["PUT"]),
        Route("/api/report-runs/{run}/acceptance", acc_request, methods=["POST"]),
        Route("/api/acceptance", acc_list, methods=["GET"]),
        Route("/r/{token}", acc_link, methods=["GET", "POST"]),
        Route("/r/{token}/file", acc_file, methods=["GET"]),
        Route("/api/maintenance", mnt_overview, methods=["GET"]),
        Route("/api/maintenance/due", mnt_due, methods=["GET"]),
        Route("/api/maintenance/check", mnt_check, methods=["POST"]),
        Route("/api/maintenance/plans/{pid}", mnt_save_plan, methods=["PUT"]),
        Route("/api/maintenance/plans/{pid}", mnt_delete_plan, methods=["DELETE"]),
        Route("/api/maintenance/plans/{pid}/assets/{aid}/done", mnt_done, methods=["POST"]),
        Route("/api/maintenance/assets/{aid}", mnt_history, methods=["GET"]),
        Route("/api/production", prod_overview, methods=["GET"]),
        Route("/api/production/settings", prod_settings_get, methods=["GET"]),
        Route("/api/production/settings", prod_settings, methods=["PUT"]),
        Route("/api/production/lines/{lid}", prod_save_line, methods=["PUT"]),
        Route("/api/production/lines/{lid}", prod_delete_line, methods=["DELETE"]),
        Route("/api/production/lines/{lid}/oee", prod_oee, methods=["GET"]),
        Route("/api/production/lines/{lid}/stops", prod_stops, methods=["GET"]),
        Route("/api/production/lines/{lid}/stops/reason", prod_code, methods=["PUT"]),
        Route("/api/production/lines/{lid}/stops/work-order", prod_stop_wo, methods=["POST"]),
        Route("/api/maintenance/scorecard", mnt_scorecard, methods=["GET"]),
        Route("/api/maintenance/gate4", mnt_gate4, methods=["GET"]),
        Route("/api/logbook/{area}", log_shift, methods=["GET"]),
        Route("/api/logbook/{area}/sign", log_sign, methods=["POST"]),
        Route("/api/logbook/{area}/draft", log_draft, methods=["POST", "PUT"]),
        Route("/api/logbook-entries", log_add, methods=["POST"]),
        Route("/api/logbook-entries/{eid}/close", log_close, methods=["POST"]),
        Route("/api/my/alarms", my_alarms, methods=["GET"]),
        Route("/api/work-orders", list_work_orders, methods=["GET"]),
        Route("/api/work-orders", create_work_order, methods=["POST"]),
        Route("/api/work-orders/{wo}", get_work_order, methods=["GET"]),
        Route("/api/work-orders/{wo}", update_work_order, methods=["PATCH"]),
        Route("/api/work-orders/{wo}/photos", add_photo, methods=["POST"]),
        Route("/api/photos/{pid}", get_photo, methods=["GET"]),
        Route("/api/assets/{aid}/card", asset_card, methods=["GET"]),
        Route("/api/assets/{aid}/qr.svg", asset_qr, methods=["GET"]),
        Route("/api/qr-stickers", qr_sheet, methods=["GET"]),
        Route("/api/rounds", list_rounds, methods=["GET"]),
        Route("/api/rounds", create_round, methods=["POST"]),
        Route("/api/rounds/{rid}", get_round, methods=["GET"]),
        Route("/api/rounds/{rid}", update_round, methods=["PUT"]),
        Route("/api/rounds/{rid}", delete_round, methods=["DELETE"]),
        Route("/api/rounds/{rid}/readings", submit_readings, methods=["POST"]),
        Route("/api/push/key", push_key, methods=["GET"]),
        Route("/api/push/subscribe", push_subscribe, methods=["POST"]),
        Route("/api/push/unsubscribe", push_unsubscribe, methods=["POST"]),
        Route("/resident", resident_page),
        Route("/resident/", resident_page),
        Route("/resident/{name}", resident_file),
        Route("/app", app_page),
        Route("/app/", app_page),
        Route("/app/{name}", app_file),
        Route("/api/reports", list_reports, methods=["GET"]),
        Route("/api/reports", create_report, methods=["POST"]),
        Route("/api/reports/{rid}", get_report, methods=["GET"]),
        Route("/api/reports/{rid}", update_report, methods=["PUT"]),
        Route("/api/reports/{rid}", delete_report, methods=["DELETE"]),
        Route("/api/reports/{rid}/view", view_report, methods=["GET"]),
        Route("/api/reports/{rid}/file", report_file, methods=["GET"]),
        Route("/api/reports/{rid}/send", send_report, methods=["POST"]),
        Route("/api/report-runs", list_runs, methods=["GET"]),
        Route("/api/report-runs/{run}", get_run, methods=["GET"]),
        Route("/api/report-runs/{run}/file", run_file, methods=["GET"]),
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
        Route("/api/industry-packs", packs_list, methods=["GET"]),
        Route("/api/industry-packs/{pack}/{kind}/preview", pack_preview, methods=["POST"]),
        Route("/api/industry-packs/{pack}/{kind}/apply", pack_apply, methods=["POST"]),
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
        Route("/api/live/ticket", live_ticket, methods=["POST"]),
        Route("/api/live", live),
        Route("/", index),
        Mount("/static", StaticFiles(directory=WEB_DIR), name="static"),
    ]
    app = Starlette(routes=routes, exception_handlers={ApiError: api_error, AccountError: account_error, ValueError: bad_value},
                    middleware=[Middleware(SecurityMiddleware)])
    app.state.sso = sso                                  # tests point it at fake identity providers
    return app
