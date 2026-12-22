"""Single sign-on against real identity providers (roadmap step 7.1, CI job sso-interop).

    python tools/interop/sso_interop.py --keycloak http://localhost:8080 --ldap ldap://localhost:389

Keycloak (Apache 2.0, a test service only): the script makes a realm with a group, a user in it, an OpenID Connect
client (PKCE, a groups claim) and a SAML client (signed assertions, a groups attribute), through Keycloak's admin API.
OpenLDAP (a test service only): it adds people and groups (groupOfNames) with the directory's admin account.
Then a platform runs in-process, a customer is set up with the three providers, and a scripted browser signs in through
each one exactly as a person would (Keycloak's own sign-in form). Each sign-in must land with the roles the groups give,
and a wrong password must not. Exit code 0 when every flow passed.
"""
from __future__ import annotations

import argparse
import asyncio
import html
import http.cookiejar
import json
import pathlib
import re
import sys
import tempfile
import urllib.parse
import urllib.request

ROOT = pathlib.Path(__file__).resolve().parents[2]
for p in ("platform", "connectors/sdk-python"):
    sys.path.insert(0, str(ROOT / p))

PW = "Interop-2026!"
USER_PW = "Sara-pw-2026"


def call(method, url, token=None, body=None, form=None, timeout=30):
    data = json.dumps(body).encode() if body is not None else urllib.parse.urlencode(form).encode() if form is not None else None
    headers = {"Content-Type": "application/json" if body is not None else "application/x-www-form-urlencoded"}
    if token:
        headers["Authorization"] = f"Bearer {token}"
    req = urllib.request.Request(url, method=method, data=data, headers=headers)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            raw = r.read()
            return r.status, (json.loads(raw) if raw and r.headers.get_content_type() == "application/json" else raw), r.headers
    except urllib.error.HTTPError as e:
        raw = e.read()
        return e.code, raw, e.headers


class Browser:
    """Cookies, and redirects followed until the platform's landing page (/#sso=... or /#sso-error=...)."""

    def __init__(self, platform_base):
        self.base = platform_base
        self.jar = http.cookiejar.CookieJar()
        outer = self

        class Redirects(urllib.request.HTTPRedirectHandler):
            def redirect_request(self, req, fp, code, msg, headers, newurl):
                if newurl.startswith(outer.base + "/#") or urllib.parse.urlsplit(newurl).path == "/" and "#sso" in newurl:
                    outer.landed = newurl
                    return None
                return super().redirect_request(req, fp, code, msg, headers, newurl)
        jar = self.jar

        class Cookies(urllib.request.HTTPCookieProcessor):
            """Keycloak marks its cookies Secure; the CI network is plain http on localhost, where a browser sends them anyway."""
            def http_response(self, request, response):
                response = super().http_response(request, response)
                for c in jar:
                    c.secure = False
                return response
            https_response = http_response
        self.opener = urllib.request.build_opener(Cookies(self.jar), Redirects)
        self.landed = None

    def open(self, url, form=None):
        data = urllib.parse.urlencode(form).encode() if form is not None else None
        try:
            with self.opener.open(urllib.request.Request(url, data=data), timeout=30) as r:
                return r.geturl(), r.read().decode("utf-8", "replace")
        except urllib.error.HTTPError as e:
            if self.landed:
                return self.landed, ""
            raise RuntimeError(f"{url} -> {e.code}: {e.read()[:300]!r}") from None

    def keycloak_login(self, start_url, user, password):
        """Start the platform's sign-in, fill Keycloak's form; returns the platform's landing fragment."""
        self.landed = None
        url, page = self.open(start_url)
        m = re.search(r'<form[^>]+id="kc-form-login"[^>]+action="([^"]+)"', page)
        if not m:
            raise RuntimeError(f"no Keycloak sign-in form at {url}")
        url, page = self.open(html.unescape(m.group(1)), {"username": user, "password": password, "credentialId": ""})
        if not self.landed:                                      # SAML: Keycloak's page posts the response on with a form
            f = re.search(r'<form[^>]+action="([^"]+)"', page)
            fields = dict(re.findall(r'<input[^>]+name="([^"]+)"[^>]+value="([^"]*)"', page))
            if f and "SAMLResponse" in fields:
                self.open(html.unescape(f.group(1)), {k: html.unescape(v) for k, v in fields.items()})
        if not self.landed:
            err = re.search(r'id="input-error[^"]*"[^>]*>\s*([^<]+)', page)
            return None, (err.group(1).strip() if err else "stayed at the identity provider")
        frag = urllib.parse.parse_qs(urllib.parse.urlsplit(self.landed).fragment)
        if "sso-error" in frag:
            return None, frag["sso-error"][0]
        st, sess, _ = call("POST", self.base + "/api/sso/redeem", body={"code": frag["sso"][0]})
        return (sess if st == 200 else None), (None if st == 200 else str(sess))


def setup_keycloak(kc, base):
    st, tok, _ = call("POST", f"{kc}/realms/master/protocol/openid-connect/token",
                      form={"grant_type": "password", "client_id": "admin-cli", "username": "admin", "password": "admin"})
    assert st == 200, tok
    t = tok["access_token"]
    adm = f"{kc}/admin/realms"
    call("DELETE", f"{adm}/zq", t)
    st, r, _ = call("POST", adm, t, {"realm": "zq", "enabled": True, "sslRequired": "none"})
    assert st == 201, r
    for g in ("pump-operators", "site-viewers"):
        st, r, _ = call("POST", f"{adm}/zq/groups", t, {"name": g})
        assert st == 201, r
    st, r, _ = call("POST", f"{adm}/zq/users", t, {"username": "sara", "enabled": True, "email": "sara@zq.example", "emailVerified": True,
                                                   "firstName": "Sara", "lastName": "Adel", "groups": ["/pump-operators"],
                                                   "credentials": [{"type": "password", "value": USER_PW, "temporary": False}]})
    assert st == 201, r
    st, r, _ = call("POST", f"{adm}/zq/clients", t, {
        "clientId": "opcare", "protocol": "openid-connect", "publicClient": False, "secret": "s3cret", "standardFlowEnabled": True,
        "directAccessGrantsEnabled": False, "redirectUris": [base + "/api/sso/oidc/callback"], "attributes": {"pkce.code.challenge.method": "S256"},
        "protocolMappers": [{"name": "groups", "protocol": "openid-connect", "protocolMapper": "oidc-group-membership-mapper",
                             "config": {"claim.name": "groups", "full.path": "false", "id.token.claim": "true", "access.token.claim": "true",
                                        "userinfo.token.claim": "true"}}]})
    assert st == 201, r
    sp = base + "/api/sso/saml/metadata"
    st, r, _ = call("POST", f"{adm}/zq/clients", t, {
        "clientId": sp, "protocol": "saml", "enabled": True, "redirectUris": [base + "/api/sso/saml/acs"], "frontchannelLogout": False,
        "attributes": {"saml.assertion.signature": "true", "saml.server.signature": "true", "saml.client.signature": "false",
                       "saml.authnstatement": "true", "saml_name_id_format": "username", "saml_force_name_id_format": "true",
                       "saml_assertion_consumer_url_post": base + "/api/sso/saml/acs", "saml.signature.algorithm": "RSA_SHA256"},
        "protocolMappers": [{"name": "groups", "protocol": "saml", "protocolMapper": "saml-group-membership-mapper",
                             "config": {"attribute.name": "groups", "full.path": "false", "single": "false", "attribute.nameformat": "Basic"}}]})
    assert st == 201, r
    st, md, _ = call("GET", f"{kc}/realms/zq/protocol/saml/descriptor")
    cert = re.search(rb"<(?:ds:)?X509Certificate>([^<]+)<", md).group(1).decode()
    return {"issuer": f"{kc}/realms/zq", "saml_sso": f"{kc}/realms/zq/protocol/saml", "saml_cert": cert}


def setup_ldap(url, admin_dn, admin_pw, base_dn):
    import ldap3
    u = urllib.parse.urlsplit(url)
    c = ldap3.Connection(ldap3.Server(u.hostname, port=u.port or 389), user=admin_dn, password=admin_pw, auto_bind=True)
    for ou in ("people", "groups"):
        c.add(f"ou={ou},{base_dn}", ["organizationalUnit"], {"ou": ou})
    c.add(f"uid=omar,ou=people,{base_dn}", ["inetOrgPerson"], {"uid": "omar", "cn": "Omar Fathy", "sn": "Fathy", "mail": "omar@zq.local", "userPassword": USER_PW})
    c.add(f"uid=nour,ou=people,{base_dn}", ["inetOrgPerson"], {"uid": "nour", "cn": "Nour", "sn": "N", "userPassword": USER_PW})
    c.add(f"cn=pump-operators,ou=groups,{base_dn}", ["groupOfNames"], {"cn": "pump-operators", "member": [f"uid=omar,ou=people,{base_dn}"]})
    c.add(f"cn=finance,ou=groups,{base_dn}", ["groupOfNames"], {"cn": "finance", "member": [f"uid=nour,ou=people,{base_dn}"]})
    c.unbind()


async def main(a) -> int:
    import uvicorn
    from daq_platform.accounts import Accounts
    from daq_platform.api import create_app
    from daq_platform.assets import AssetService
    from daq_platform.bus import InMemoryBus
    from daq_platform.services import Platform
    from daq_platform.store import Store
    from opcare_connector_sdk import SchemaValidator
    from opcare_connector_sdk.testing import find_schemas

    tmp = pathlib.Path(tempfile.mkdtemp())
    store = Store("sqlite://:memory:")
    platform = Platform(store, InMemoryBus(), SchemaValidator(find_schemas()), available_types=set(), secrets_dir=tmp)
    await platform.start()
    accounts = Accounts(store)
    await accounts.ensure_admin("admin", PW)
    await AssetService(store).import_({"assets": [{"asset_id": "zqa", "kind": "site", "name": "Zq Compound"},
                                                  {"asset_id": "zqa-ps", "kind": "area", "name": "Pump station", "parent_id": "zqa"}]}, "interop")
    base = f"http://localhost:{a.port}"
    server = uvicorn.Server(uvicorn.Config(create_app(platform, {}, accounts=accounts), host="127.0.0.1", port=a.port, log_level="warning"))
    task = asyncio.create_task(server.serve())
    while not server.started:
        await asyncio.sleep(0.05)
    results = []

    def run_flows():
        mapping = [{"group": "pump-operators", "asset": "zqa-ps", "role": "operator"}, {"group": "site-viewers", "asset": "*", "role": "viewer"}]
        providers = []
        kc = setup_keycloak(a.keycloak, base) if a.keycloak else None
        if kc:
            providers += [{"id": "kc-oidc", "kind": "oidc", "name": "Keycloak (OIDC)", "issuer": kc["issuer"], "client_id": "opcare", "client_secret": "s3cret",
                           "mapping": mapping},
                          {"id": "kc-saml", "kind": "saml", "name": "Keycloak (SAML)", "idp_sso_url": kc["saml_sso"], "idp_entity_id": kc["issuer"],
                           "idp_cert": kc["saml_cert"], "mapping": mapping}]
        if a.ldap:
            setup_ldap(a.ldap, a.ldap_admin, a.ldap_password, a.ldap_base)
            providers.append({"id": "ldap", "kind": "ldap", "name": "OpenLDAP", "url": a.ldap, "allow_plain": True,      # the CI network only
                              "bind_dn": a.ldap_admin, "bind_password": a.ldap_password, "user_base": f"ou=people,{a.ldap_base}",
                              "user_filter": "(uid={username})", "group_base": f"ou=groups,{a.ldap_base}", "mapping": mapping})
        st, r, _ = call("POST", base + "/api/login", body={"username": "admin", "password": PW})
        staff = r["token"]
        st, r, _ = call("PUT", base + "/api/tenants/acme", staff, {"name": "Zq Developments", "sites": ["zqa"], "roots": ["zqa"], "sso": providers})
        assert st == 200, r

        def me(sess):
            st, m, _ = call("GET", base + "/api/me", sess["token"])
            return m
        for pid in ("kc-oidc", "kc-saml") if kc else ():
            b = Browser(base)
            sess, err = b.keycloak_login(f"{base}/api/sso/start/acme/{pid}", "sara", USER_PW)
            m = me(sess) if sess else {}
            ok = bool(sess) and m.get("roles") == [{"asset": "zqa-ps", "role": "operator"}] and m["tenant"]["tenant_id"] == "acme"
            results.append((f"{pid}: Sara signs in through Keycloak, operator on the pump station", ok, err or f"{m.get('user')} {m.get('roles')}"))
            sess, err = Browser(base).keycloak_login(f"{base}/api/sso/start/acme/{pid}", "sara", "wrong")
            results.append((f"{pid}: a wrong password does not sign in", sess is None, err or "signed in!"))
        if a.ldap:
            st, sess, _ = call("POST", base + "/api/sso/ldap", body={"tenant": "acme", "provider": "ldap", "username": "omar", "password": USER_PW})
            m = me(sess) if st == 200 else {}
            results.append(("ldap: Omar signs in with his directory password, operator (group search)", st == 200 and m.get("roles") == [{"asset": "zqa-ps", "role": "operator"}],
                            f"{st} {m.get('user')} {m.get('roles')}" if st == 200 else str(sess)))
            st, r, _ = call("POST", base + "/api/sso/ldap", body={"tenant": "acme", "provider": "ldap", "username": "omar", "password": "wrong"})
            results.append(("ldap: a wrong password does not sign in", st == 401, str(st)))
            st, r, _ = call("POST", base + "/api/sso/ldap", body={"tenant": "acme", "provider": "ldap", "username": "nour", "password": USER_PW})
            results.append(("ldap: someone in no mapped group is refused", st == 403, str(st)))
    try:
        await asyncio.to_thread(run_flows)
    finally:
        server.should_exit = True
        await asyncio.gather(task, return_exceptions=True)
        await platform.stop()
    for name, ok, detail in results:
        print(f"{'PASS' if ok else 'FAIL'}  {name}  ({detail})")
    return 0 if results and all(ok for _, ok, _ in results) else 1


if __name__ == "__main__":
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--keycloak", help="Keycloak's address, e.g. http://localhost:8080 (admin / admin)")
    ap.add_argument("--ldap", help="the directory, e.g. ldap://localhost:389")
    ap.add_argument("--ldap-admin", default="cn=admin,dc=zq,dc=local")
    ap.add_argument("--ldap-password", default="adminpw")
    ap.add_argument("--ldap-base", default="dc=zq,dc=local")
    ap.add_argument("--port", type=int, default=18091)
    sys.exit(asyncio.run(main(ap.parse_args())))
