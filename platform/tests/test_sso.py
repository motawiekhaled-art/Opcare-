"""Roadmap step 7.1: single sign-on for a tenant's people with OpenID Connect, SAML 2.0 and LDAP / Active Directory,
against fake identity providers: the person's groups become roles on assets, the account is made at the first sign-in,
the roles follow the groups at every sign-in, and forged, replayed or misdirected sign-ins are refused.
(CI's sso-interop job runs the same flows against a real Keycloak and OpenLDAP: tools/interop/sso_interop.py.)
Run from the repository root:  python -m pytest platform/tests/test_sso.py -q
"""
import asyncio
import base64
import datetime
import hashlib
import pathlib
import sys
import time
import urllib.parse
import urllib.request
import uuid
import zlib

import pytest

ROOT = pathlib.Path(__file__).resolve().parents[2]
for p in ("platform", "connectors/sdk-python", "security/pentest"):
    sys.path.insert(0, str(ROOT / p))

jwt = pytest.importorskip("jwt")
signxml = pytest.importorskip("signxml")
ldap3 = pytest.importorskip("ldap3")

from cryptography import x509  # noqa: E402
from cryptography.hazmat.primitives import hashes, serialization  # noqa: E402
from cryptography.hazmat.primitives.asymmetric import rsa  # noqa: E402
from cryptography.x509.oid import NameOID  # noqa: E402
from lxml import etree  # noqa: E402

from daq_platform.sso import roles_for  # noqa: E402
from test_tenancy import Stack, setup  # noqa: E402

ISS = "https://idp.zq-dev.example"
MAPPING = [{"group": "pump-operators", "asset": "zqa-ps", "role": "operator"}, {"group": "site-viewers", "asset": "*", "role": "viewer"},
           {"group": "zq-admins", "asset": "*", "role": "admin"}]


def rsa_key():
    return rsa.generate_private_key(public_exponent=65537, key_size=2048)


def cert_for(key, cn="idp.zq-dev.example"):
    now = datetime.datetime.now(datetime.timezone.utc)
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, cn)])
    c = (x509.CertificateBuilder().subject_name(name).issuer_name(name).public_key(key.public_key()).serial_number(x509.random_serial_number())
         .not_valid_before(now - datetime.timedelta(days=1)).not_valid_after(now + datetime.timedelta(days=30)).sign(key, hashes.SHA256()))
    return c.public_bytes(serialization.Encoding.PEM).decode()


def get_noredirect(url, token=None):
    class No(urllib.request.HTTPRedirectHandler):
        def redirect_request(self, *a, **k):
            return None
    req = urllib.request.Request(url, headers={"Authorization": f"Bearer {token}"} if token else {})
    try:
        with urllib.request.build_opener(No).open(req, timeout=10) as r:
            return r.status, r.headers.get("Location"), r.read()
    except urllib.error.HTTPError as e:
        return e.code, e.headers.get("Location"), e.read()


def post_form(url, form):
    class No(urllib.request.HTTPRedirectHandler):
        def redirect_request(self, *a, **k):
            return None
    req = urllib.request.Request(url, data=urllib.parse.urlencode(form).encode(), headers={"Content-Type": "application/x-www-form-urlencoded"})
    try:
        with urllib.request.build_opener(No).open(req, timeout=10) as r:
            return r.status, r.headers.get("Location")
    except urllib.error.HTTPError as e:
        return e.code, e.headers.get("Location")


async def landed(s, location):
    """The fragment the platform redirected to: a session for sso=code, or the error."""
    assert location.startswith("/#"), location
    frag = urllib.parse.parse_qs(location[2:])
    if "sso-error" in frag:
        return None, frag["sso-error"][0]
    st, sess = await s.call("POST", "/api/sso/redeem", None, {"code": frag["sso"][0]})
    assert st == 200, sess
    st, again = await s.call("POST", "/api/sso/redeem", None, {"code": frag["sso"][0]})
    assert st == 400                                            # the code is good once
    return sess, None


def test_groups_map_to_roles():
    prov = {"mapping": MAPPING}
    assert roles_for(prov, ["CN=Pump-Operators,OU=Groups,DC=zq"]) == [{"asset": "zqa-ps", "role": "operator"}]
    assert roles_for(prov, ["pump-operators", "zq-admins", "site-viewers"]) == [{"asset": "*", "role": "admin"}, {"asset": "zqa-ps", "role": "operator"}]
    assert roles_for(prov, ["finance"]) == []


class FakeOIDC:
    """Discovery, token endpoint and keys of an OpenID provider, answered in-process."""

    def __init__(self):
        self.key, self.kid = rsa_key(), "k1"
        self.codes = {}
        self.groups = ["pump-operators"]
        self.tamper = None

    def http_json(self, url, data=None, timeout=15):
        if url == ISS + "/.well-known/openid-configuration":
            return {"issuer": ISS, "authorization_endpoint": ISS + "/authorize", "token_endpoint": ISS + "/token", "jwks_uri": ISS + "/jwks"}
        if url == ISS + "/jwks":
            jwk = jwt.algorithms.RSAAlgorithm.to_jwk(self.key.public_key(), as_dict=True)
            return {"keys": [{**jwk, "kid": self.kid, "use": "sig", "alg": "RS256"}]}
        if url == ISS + "/token":
            c = self.codes.pop(data["code"], None)
            assert c, "unknown code"
            verifier_hash = base64.urlsafe_b64encode(hashlib.sha256(data["code_verifier"].encode()).digest()).rstrip(b"=").decode()
            assert verifier_hash == c["challenge"], "PKCE"
            assert data["client_secret"] == "s3cret" and data["redirect_uri"] == c["redirect_uri"]
            now = int(time.time())
            claims = {"iss": ISS, "aud": "opcare", "sub": "u-1001", "iat": now, "exp": now + 300, "nonce": c["nonce"], "preferred_username": "sara.a",
                      "name": "Sara Adel", "email": "sara@zq-dev.example", "groups": self.groups}
            key = self.key
            if self.tamper == "nonce":
                claims["nonce"] = "other"
            if self.tamper == "aud":
                claims["aud"] = "someone-else"
            if self.tamper == "key":
                key = rsa_key()
            if self.tamper == "expired":
                claims["exp"] = now - 3600
            return {"id_token": jwt.encode(claims, key, algorithm="RS256", headers={"kid": self.kid}), "access_token": "x"}
        raise AssertionError(url)

    def authorize(self, url):
        q = dict(urllib.parse.parse_qsl(urllib.parse.urlsplit(url).query))
        assert q["code_challenge_method"] == "S256" and q["client_id"] == "opcare" and "openid" in q["scope"]
        code = uuid.uuid4().hex
        self.codes[code] = {"challenge": q["code_challenge"], "nonce": q["nonce"], "redirect_uri": q["redirect_uri"]}
        return q["redirect_uri"] + "?" + urllib.parse.urlencode({"code": code, "state": q["state"]})


def test_openid_connect():
    async def run():
        async with Stack() as s:
            tok = await setup(s)
            idp = FakeOIDC()
            s.server.config.app.state.sso.http_json = idp.http_json
            st, r = await s.call("PUT", "/api/tenants/acme", tok["staff"], {"name": "Zq Developments", "sites": ["zqa"], "roots": ["zqa"], "sso": [
                {"id": "okta", "kind": "oidc", "name": "Zq staff sign-in", "issuer": ISS, "client_id": "opcare", "client_secret": "s3cret", "mapping": MAPPING}]})
            assert st == 200 and r["sso"][0]["has_secret"] and "client_secret" not in r["sso"][0]
            st, opts = await s.call("GET", "/api/sso/options?tenant=acme", None)
            assert [p["id"] for p in opts["providers"]] == ["okta"]
            st, opts = await s.call("GET", "/api/sso/options?tenant=bolt", None)
            assert opts["providers"] == []

            async def sign_in(tamper=None, replay=False):
                idp.tamper = tamper
                st, loc, _ = await asyncio.to_thread(get_noredirect, s.base + "/api/sso/start/acme/okta")
                assert st == 302 and loc.startswith(ISS + "/authorize?")
                back = idp.authorize(loc)
                path = back[len(s.base):] if back.startswith(s.base) else urllib.parse.urlsplit(back)._replace(scheme="", netloc="").geturl()
                st, loc2, _ = await asyncio.to_thread(get_noredirect, s.base + path)
                assert st == 303
                if replay:
                    st, loc3, _ = await asyncio.to_thread(get_noredirect, s.base + path)
                    _, err = await landed(s, loc3)
                    assert "expired" in err or "used" in err
                return await landed(s, loc2)
            sess, err = await sign_in(replay=True)
            assert err is None
            st, me = await s.call("GET", "/api/me", sess["token"])
            assert me["tenant"]["tenant_id"] == "acme" and me["roles"] == [{"asset": "zqa-ps", "role": "operator"}] and me["role"] == "operator"
            user = me["user"]
            assert user.startswith("acme.")
            st, al = await s.call("GET", "/api/alarms", sess["token"])
            assert {a["tag_id"] for a in al["alarms"]} == {"zqa.p1.fault"}
            # the roles follow the groups at the next sign-in, on the same account
            idp.groups = ["site-viewers"]
            sess2, _ = await sign_in()
            st, me = await s.call("GET", "/api/me", sess2["token"])
            assert me["user"] == user and me["roles"] == [{"asset": "*", "role": "viewer"}]
            st, r = await s.call("POST", "/api/login", None, {"username": user, "password": ""})
            assert st in (400, 401)                                       # no password on the platform
            for bad in ("nonce", "aud", "key", "expired"):
                sess, err = await sign_in(bad)
                assert sess is None and err, bad
            idp.groups = ["finance"]
            sess, err = await sign_in()
            assert sess is None and "none of your groups" in err
            st, r = await s.call("GET", "/api/users", tok["acme-admin"])
            assert sum(u["username"] == user and u["source"].startswith("oidc:") for u in r["users"]) == 1
    asyncio.run(run())


def saml_response(req_id, acs, audience, key, cert, name_id="sara@zq-dev.example", groups=("pump-operators",), issuer="https://saml.zq-dev.example",
                  sign=True, minutes=5):
    now = datetime.datetime.now(datetime.timezone.utc)
    f = lambda d: d.strftime("%Y-%m-%dT%H:%M:%SZ")            # noqa: E731
    aid = "_a" + uuid.uuid4().hex
    attrs = "".join(f"<saml:AttributeValue>{g}</saml:AttributeValue>" for g in groups)
    assertion = (f'<saml:Assertion xmlns:saml="urn:oasis:names:tc:SAML:2.0:assertion" ID="{aid}" Version="2.0" IssueInstant="{f(now)}">'
                 f'<saml:Issuer>{issuer}</saml:Issuer>'
                 f'<saml:Subject><saml:NameID>{name_id}</saml:NameID><saml:SubjectConfirmation Method="urn:oasis:names:tc:SAML:2.0:cm:bearer">'
                 f'<saml:SubjectConfirmationData InResponseTo="{req_id}" Recipient="{acs}" NotOnOrAfter="{f(now + datetime.timedelta(minutes=minutes))}"/>'
                 f'</saml:SubjectConfirmation></saml:Subject>'
                 f'<saml:Conditions NotBefore="{f(now - datetime.timedelta(minutes=1))}" NotOnOrAfter="{f(now + datetime.timedelta(minutes=minutes))}">'
                 f'<saml:AudienceRestriction><saml:Audience>{audience}</saml:Audience></saml:AudienceRestriction></saml:Conditions>'
                 f'<saml:AttributeStatement><saml:Attribute Name="groups">{attrs}</saml:Attribute>'
                 f'<saml:Attribute Name="name"><saml:AttributeValue>Sara Adel</saml:AttributeValue></saml:Attribute></saml:AttributeStatement></saml:Assertion>')
    a = etree.fromstring(assertion)
    if sign:
        a = signxml.XMLSigner(c14n_algorithm="http://www.w3.org/2001/10/xml-exc-c14n#").sign(a, key=key, cert=cert)
    resp = etree.fromstring(f'<samlp:Response xmlns:samlp="urn:oasis:names:tc:SAML:2.0:protocol" xmlns:saml="urn:oasis:names:tc:SAML:2.0:assertion" '
                            f'ID="_r{uuid.uuid4().hex}" Version="2.0" IssueInstant="{f(now)}" Destination="{acs}" InResponseTo="{req_id}">'
                            f'<saml:Issuer>{issuer}</saml:Issuer><samlp:Status><samlp:StatusCode Value="urn:oasis:names:tc:SAML:2.0:status:Success"/></samlp:Status>'
                            f'</samlp:Response>')
    resp.append(a)
    return resp


def test_saml():
    async def run():
        async with Stack() as s:
            tok = await setup(s)
            key = rsa_key()
            cert = cert_for(key)
            key_pem = key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption())
            st, r = await s.call("PUT", "/api/tenants/acme", tok["staff"], {"name": "Zq Developments", "sites": ["zqa"], "roots": ["zqa"], "sso": [
                {"id": "adfs", "kind": "saml", "name": "Zq ADFS", "idp_sso_url": "https://saml.zq-dev.example/sso", "idp_entity_id": "https://saml.zq-dev.example",
                 "idp_cert": cert, "mapping": MAPPING}]})
            assert st == 200, r
            st, _, md = await asyncio.to_thread(get_noredirect, s.base + "/api/sso/saml/metadata")
            assert st == 200 and b"/api/sso/saml/acs" in md

            async def start():
                st, loc, _ = await asyncio.to_thread(get_noredirect, s.base + "/api/sso/start/acme/adfs")
                assert st == 302 and loc.startswith("https://saml.zq-dev.example/sso?")
                q = dict(urllib.parse.parse_qsl(urllib.parse.urlsplit(loc).query))
                req = etree.fromstring(zlib.decompress(base64.b64decode(q["SAMLRequest"]), -15))
                return req.get("ID"), req.get("AssertionConsumerServiceURL"), req.find("{urn:oasis:names:tc:SAML:2.0:assertion}Issuer").text, q["RelayState"]

            async def post(resp, relay):
                st, loc = await asyncio.to_thread(post_form, s.base + "/api/sso/saml/acs",
                                                  {"SAMLResponse": base64.b64encode(etree.tostring(resp)).decode(), "RelayState": relay})
                assert st == 303
                return await landed(s, loc)
            rid, acs, aud, relay = await start()
            good = saml_response(rid, acs, aud, key_pem, cert)
            sess, err = await post(good, relay)
            assert err is None, err
            st, me = await s.call("GET", "/api/me", sess["token"])
            assert me["tenant"]["tenant_id"] == "acme" and me["roles"] == [{"asset": "zqa-ps", "role": "operator"}]
            sess, err = await post(good, relay)                         # the same response again
            assert sess is None and "no sign-in" in err

            def tampered(resp):                                          # change who it is after signing
                resp.find(".//{urn:oasis:names:tc:SAML:2.0:assertion}NameID").text = "boss@zq-dev.example"
                return resp

            def wrapped(resp):                                           # signature wrapping: an unsigned assertion before the signed one
                evil = etree.fromstring(etree.tostring(resp.find("{urn:oasis:names:tc:SAML:2.0:assertion}Assertion")))
                evil.set("ID", "_evil")
                evil.find(".//{urn:oasis:names:tc:SAML:2.0:assertion}NameID").text = "boss@zq-dev.example"
                for sig in evil.findall("{http://www.w3.org/2000/09/xmldsig#}Signature"):
                    evil.remove(sig)
                resp.insert(2, evil)
                return resp
            other_key = rsa_key()
            other_pem = other_key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption())
            cases = {"tampered": lambda r, a, u: tampered(saml_response(r, a, u, key_pem, cert)),
                     "unsigned": lambda r, a, u: saml_response(r, a, u, key_pem, cert, sign=False),
                     "other key": lambda r, a, u: saml_response(r, a, u, other_pem, cert_for(other_key)),
                     "audience": lambda r, a, u: saml_response(r, a, "https://elsewhere.example", key_pem, cert),
                     "issuer": lambda r, a, u: saml_response(r, a, u, key_pem, cert, issuer="https://evil.example"),
                     "expired": lambda r, a, u: saml_response(r, a, u, key_pem, cert, minutes=-10),
                     "no role": lambda r, a, u: saml_response(r, a, u, key_pem, cert, groups=("finance",))}
            for name, make in cases.items():
                rid, acs, aud, relay = await start()
                sess, err = await post(make(rid, acs, aud), relay)
                print("SAML", name, "->", err)
                assert sess is None and err, name
            rid, acs, aud, relay = await start()
            sess, err = await post(wrapped(saml_response(rid, acs, aud, key_pem, cert)), relay)
            print("SAML wrapped ->", err or "accepted as the signed person")
            if sess:                                                     # if accepted, it must be as the signed person
                st, me = await s.call("GET", "/api/me", sess["token"])
                st2, users = await s.call("GET", "/api/users", tok["acme-admin"])
                ext = [u for u in users["users"] if u["username"] == me["user"]]
                assert ext and "boss" not in me["user"] and "boss" not in me["name"]
            rid, acs, aud, relay = await start()
            sess, err = await post(saml_response(rid, acs, aud, key_pem, cert), "wrong-relay")
            assert sess is None
    asyncio.run(run())


def test_ldap_and_active_directory():
    from ldap3 import MOCK_SYNC, Connection, Server
    directory = Server("zq-ad")
    seed = Connection(directory, client_strategy=MOCK_SYNC)
    seed.strategy.add_entry("cn=opcare-svc,dc=zq,dc=local", {"userPassword": "svc-pw", "objectClass": "person"})
    seed.strategy.add_entry("uid=omar,ou=people,dc=zq,dc=local", {"uid": "omar", "cn": "Omar Fathy", "mail": "omar@zq.local", "userPassword": "Omar-pw-2026",
                                                                  "objectClass": "person", "memberOf": ["CN=Pump-Operators,OU=Groups,DC=zq,DC=local"]})
    seed.strategy.add_entry("uid=nour,ou=people,dc=zq,dc=local", {"uid": "nour", "cn": "Nour", "userPassword": "Nour-pw-2026", "objectClass": "person",
                                                                  "memberOf": ["CN=Finance,OU=Groups,DC=zq,DC=local"]})
    seed.strategy.add_entry("uid=hala,ou=people,dc=zq,dc=local", {"uid": "hala", "cn": "Hala", "userPassword": "Hala-pw-2026", "objectClass": "person"})
    seed.strategy.add_entry("cn=site-viewers,ou=groups,dc=zq,dc=local", {"cn": "site-viewers", "objectClass": "groupOfNames",
                                                                         "member": ["uid=hala,ou=people,dc=zq,dc=local"]})

    async def run():
        async with Stack() as s:
            tok = await setup(s)
            s.server.config.app.state.sso.ldap_connect = lambda prov, user, pw: Connection(directory, user=user, password=pw, client_strategy=MOCK_SYNC)
            st, r = await s.call("PUT", "/api/tenants/acme", tok["staff"], {"name": "Zq Developments", "sites": ["zqa"], "roots": ["zqa"], "sso": [
                {"id": "ad", "kind": "ldap", "name": "Zq AD", "url": "ldap://dc1.zq.local", "user_base": "ou=people,dc=zq,dc=local", "user_filter": "(uid={username})",
                 "mapping": MAPPING, "bind_dn": "cn=opcare-svc,dc=zq,dc=local", "bind_password": "svc-pw"}]})
            assert st == 400 and "ldaps" in r["error"]["message"]          # a plain connection is refused
            prov = {"id": "ad", "kind": "ldap", "name": "Zq AD", "url": "ldaps://dc1.zq.local", "user_base": "ou=people,dc=zq,dc=local",
                    "user_filter": "(uid={username})", "mapping": MAPPING, "bind_dn": "cn=opcare-svc,dc=zq,dc=local", "bind_password": "svc-pw"}
            st, r = await s.call("PUT", "/api/tenants/acme", tok["staff"], {"name": "Zq Developments", "sites": ["zqa"], "roots": ["zqa"], "sso": [prov]})
            assert st == 200 and r["sso"][0]["has_secret"] and "bind_password" not in r["sso"][0]
            st, r = await s.call("PUT", "/api/tenants/acme", tok["staff"], {"name": "Zq Developments", "sites": ["zqa"], "roots": ["zqa"],
                                                                            "sso": [{**prov, "bind_password": ""}]})
            assert st == 200                                              # an empty secret keeps the stored one
            ldap = lambda u, p: s.call("POST", "/api/sso/ldap", None, {"tenant": "acme", "provider": "ad", "username": u, "password": p})   # noqa: E731
            st, sess = await ldap("omar", "Omar-pw-2026")
            assert st == 200, sess
            st, me = await s.call("GET", "/api/me", sess["token"])
            assert me["user"] == "acme.omar" and me["roles"] == [{"asset": "zqa-ps", "role": "operator"}] and me["name"] == "Omar Fathy"
            for u, p in (("omar", "wrong"), ("omar", ""), ("nobody", "x"), ("*", "Omar-pw-2026"), ("omar)(uid=*", "x")):
                st, r = await ldap(u, p)
                assert st == 401, (u, r)
            st, r = await ldap("nour", "Nour-pw-2026")
            assert st == 403 and r["error"]["code"] == "SSO_NO_ROLE"
            st, r = await s.call("POST", "/api/sso/ldap", None, {"tenant": "bolt", "provider": "ad", "username": "omar", "password": "Omar-pw-2026"})
            assert st == 404                                              # another tenant's door does not open with this directory
            st, sess = await ldap("hala", "Hala-pw-2026")                # no memberOf: without a group search, no role
            assert st == 403
            st, r = await s.call("PUT", "/api/tenants/acme", tok["staff"], {"name": "Zq Developments", "sites": ["zqa"], "roots": ["zqa"],
                                                                            "sso": [{**prov, "bind_password": "", "group_base": "ou=groups,dc=zq,dc=local"}]})
            assert st == 200
            st, sess = await ldap("hala", "Hala-pw-2026")                # directories without memberOf: the groups that list the person
            assert st == 200, sess
            st, me = await s.call("GET", "/api/me", sess["token"])
            assert me["roles"] == [{"asset": "*", "role": "viewer"}]
    asyncio.run(run())
