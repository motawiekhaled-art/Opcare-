"""Single sign-on for a tenant's people (roadmap step 7.1): OpenID Connect, SAML 2.0 and LDAP / Active Directory.

Each tenant lists its identity providers (tenant.sso). A provider maps the person's groups to roles on the tenant's
assets: mapping = [{"group": "...", "asset": "<asset id>" | "*", "role": viewer|operator|engineer|admin}]. Someone in
none of the mapped groups is refused. The first sign-in creates the account (just in time); every sign-in brings the
roles up to date with the groups, so removing someone from a group in the directory removes the role at the next sign-in.
Accounts made this way have no password on the platform (their password lives with the identity provider).

    OIDC  authorization code with PKCE (S256), state and nonce; the ID token's signature is checked against the
          provider's published keys (JWKS), with its issuer, audience, expiry and nonce. Libraries: PyJWT (MIT) and
          cryptography (Apache/BSD).
    SAML  SP-initiated, HTTP-Redirect AuthnRequest, HTTP-POST response. The signature (response or assertion) is
          checked against the IdP certificate configured for the provider (signxml, Apache), and only the signed
          part is read afterwards (no signature wrapping); then the destination, audience, validity window and
          InResponseTo of a request this platform sent, each request id used once.
    LDAP  the platform binds with a service account, finds the person with the provider's filter, binds as them with
          the password they typed, and reads their groups (memberOf, or with group_base a search for the groups that
          list them). ldaps:// or StartTLS (ldap3, LGPL, as a library).

The browser flows end with a one-use code in the address fragment (never sent to a server): the page swaps it for a
session at POST /api/sso/redeem within 60 seconds.
"""
from __future__ import annotations

import base64
import hashlib
import json
import re
import secrets
import time
import urllib.parse
import urllib.request
import zlib
from datetime import datetime, timezone

from .services import ApiError
from .tenancy import ROLES
from .security import web_url

KINDS = ("oidc", "saml", "ldap")
PROVIDER_ID = re.compile(r"[a-z0-9][a-z0-9-]{0,31}")
FLOW_TTL_S = 600
CODE_TTL_S = 60
CLOCK_SKEW_S = 120
NO_PASSWORD = "sso$external"                 # verify_password() refuses it: these accounts sign in only through SSO
SAML_NS = {"saml": "urn:oasis:names:tc:SAML:2.0:assertion", "samlp": "urn:oasis:names:tc:SAML:2.0:protocol"}


def _secret_keys(kind):
    return {"oidc": ("client_secret",), "ldap": ("bind_password",)}.get(kind, ())


def check_providers(items, current: list[dict]) -> list[dict]:
    """Validate a tenant's providers. A secret left empty keeps the stored one (the UI never receives secrets)."""
    if not isinstance(items, list):
        raise ApiError(400, "BAD_REQUEST", "sso: a list of providers")
    old = {p["id"]: p for p in current}
    out, seen = [], set()
    for p in items:
        if not isinstance(p, dict) or p.get("kind") not in KINDS or not PROVIDER_ID.fullmatch(str(p.get("id") or "")):
            raise ApiError(400, "BAD_REQUEST", "each provider: {id: short lowercase name, kind: oidc|saml|ldap, ...}")
        if p["id"] in seen:
            raise ApiError(400, "BAD_REQUEST", f"provider {p['id']} twice")
        seen.add(p["id"])
        need = {"oidc": ("issuer", "client_id"), "saml": ("idp_sso_url", "idp_cert", "idp_entity_id"),
                "ldap": ("url", "user_base", "user_filter")}[p["kind"]]
        miss = [k for k in need if not str(p.get(k) or "").strip()]
        if miss:
            raise ApiError(400, "BAD_REQUEST", f"provider {p['id']}: {', '.join(miss)}")
        if p["kind"] == "oidc" and not str(p["issuer"]).startswith("https://") and not re.match(r"http://(127\.0\.0\.1|localhost)[:/]", p["issuer"]):
            raise ApiError(400, "BAD_REQUEST", f"provider {p['id']}: the issuer must be https://")
        if p["kind"] == "ldap" and not (str(p["url"]).startswith("ldaps://") or p.get("start_tls") or p.get("allow_plain")):
            raise ApiError(400, "BAD_REQUEST", f"provider {p['id']}: ldaps:// or start_tls (passwords cross the network)")
        if p["kind"] == "ldap" and "{username}" not in p["user_filter"]:
            raise ApiError(400, "BAD_REQUEST", f"provider {p['id']}: user_filter must contain {{username}}")
        if p["kind"] == "saml":
            try:
                from cryptography import x509
                x509.load_pem_x509_certificate(pem(p["idp_cert"]).encode())
            except Exception:
                raise ApiError(400, "BAD_REQUEST", f"provider {p['id']}: idp_cert is not a PEM certificate") from None
        mapping = p.get("mapping") or []
        if not isinstance(mapping, list) or not mapping or any(not isinstance(m, dict) or not m.get("group") or not m.get("asset") or m.get("role") not in ROLES
                                                                 for m in mapping):
            raise ApiError(400, "BAD_REQUEST", f"provider {p['id']}: mapping [{{group, asset, role}}], at least one")
        doc = {k: v for k, v in p.items() if k not in ("has_secret",)}
        doc["enabled"] = bool(p.get("enabled", True))
        for k in _secret_keys(p["kind"]):
            if not doc.get(k) and old.get(p["id"], {}).get(k):
                doc[k] = old[p["id"]][k]
        out.append(doc)
    return out


def pem(text: str) -> str:
    t = str(text or "").strip()
    if "BEGIN CERTIFICATE" in t:
        return t
    body = re.sub(r"\s+", "", t)
    return "-----BEGIN CERTIFICATE-----\n" + "\n".join(body[i:i + 64] for i in range(0, len(body), 64)) + "\n-----END CERTIFICATE-----\n"


def roles_for(provider: dict, groups) -> list[dict]:
    """The role assignments the person's groups give (a group matches by name, or by the CN of a DN)."""
    names = set()
    for g in groups or []:
        g = str(g)
        names.add(g.lower())
        m = re.match(r"\s*cn=([^,]+)", g, re.I)
        if m:
            names.add(m.group(1).strip().lower())
    best: dict[str, str] = {}
    for m in provider.get("mapping") or []:
        if str(m["group"]).lower() in names and ROLES[m["role"]] > ROLES.get(best.get(m["asset"]), 0):
            best[m["asset"]] = m["role"]
    return [{"asset": a, "role": r} for a, r in sorted(best.items())]


def _b64url(b: bytes) -> str:
    return base64.urlsafe_b64encode(b).rstrip(b"=").decode()


def _http_json(url: str, data: dict | None = None, timeout: float = 15) -> dict:
    req = urllib.request.Request(web_url(url), data=urllib.parse.urlencode(data).encode() if data is not None else None,
                                 headers={"Accept": "application/json", **({"Content-Type": "application/x-www-form-urlencoded"} if data is not None else {})})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return json.loads(r.read())
    except urllib.error.HTTPError as e:
        raise ApiError(502, "SSO_PROVIDER", f"the identity provider answered {e.code}: {e.read()[:200].decode(errors='replace')}") from None
    except (urllib.error.URLError, OSError, ValueError) as e:
        raise ApiError(502, "SSO_PROVIDER", f"the identity provider could not be reached: {e}") from None


class SSO:
    def __init__(self, platform, accounts):
        self.p, self.accounts = platform, accounts
        self.flows: dict[str, dict] = {}            # state / SAML request id -> the sign-in under way
        self.codes: dict[str, dict] = {}            # one-use code -> the session it stands for
        self.discovery: dict[str, tuple[float, dict]] = {}
        self.jwks: dict[str, tuple[float, dict]] = {}
        self.http_json = _http_json                 # tests replace these
        self.ldap_connect = None

    # -- helpers
    def provider(self, tenant: str, pid: str) -> tuple[dict, dict]:
        t = self.p.tenancy.tenants.get(tenant)
        prov = next((p for p in (t or {}).get("sso") or [] if p["id"] == pid), None)
        if not t or not t.get("active", True) or not prov or not prov.get("enabled", True):
            raise ApiError(404, "NOT_FOUND", "no such sign-in")
        return t, prov

    def _gc(self):
        now = time.monotonic()
        for d, ttl in ((self.flows, FLOW_TTL_S), (self.codes, CODE_TTL_S)):
            for k in [k for k, v in d.items() if now - v["at"] > ttl]:
                d.pop(k, None)

    def public_options(self) -> list[dict]:
        """What the sign-in page offers (names only)."""
        return [{"tenant": t["tenant_id"], "tenant_name": t["name"], "tenant_name_ar": t.get("name_ar"), "id": p["id"], "kind": p["kind"],
                 "name": p.get("name") or p["id"]}
                for t in self.p.tenancy.tenants.values() if t.get("active", True) for p in t.get("sso") or [] if p.get("enabled", True)]

    async def finish(self, tenant: dict, prov: dict, external_id: str, username_hint: str, name: str, email: str | None, groups, client: str) -> dict:
        """Find or make the account, bring its roles up to date, open a session."""
        st = self.p.store
        roles = roles_for(prov, groups)
        source = f"{prov['kind']}:{tenant['tenant_id']}:{prov['id']}"
        where = f"{source} {client}".strip()
        if not roles:
            await st.run(st.audit, username_hint or "?", "sso.refused", tenant["tenant_id"], f"{where}: none of the mapped groups ({len(list(groups or []))} groups)")
            raise ApiError(403, "SSO_NO_ROLE", "you signed in, but none of your groups gives you a role on this platform: ask your administrator")
        await self.p.tenancy.tree.ready()
        roles = self.p.tenancy.check_assignments(tenant, roles)
        acc = next((a for a in self.p.tenancy.access.values() if a.get("source") == source and a.get("external_id") == external_id), None)
        if acc:
            username = acc["username"]
            user = await st.run(st.get_user, username)
            if not user or not user["active"]:
                raise ApiError(403, "SSO_DISABLED", "your account on this platform is disabled")
        else:
            username = self._new_username(tenant["tenant_id"], username_hint or external_id)
            while await st.run(st.get_user, username):
                username = self._new_username(tenant["tenant_id"], f"{username_hint}-{secrets.token_hex(2)}")
            await st.run(st.create_user, username, (name or username)[:100], (email or None) and email[:200], "viewer", NO_PASSWORD, False)
            await st.run(st.audit, source, "sso.provisioned", username, f"{name or ''} <{email or ''}>")
        doc = {"username": username, "tenant": tenant["tenant_id"], "assignments": roles, "source": source, "external_id": external_id}
        await st.run(st.save_access, doc)
        self.p.tenancy.access[username] = doc
        user = await st.run(st.get_user, username)
        top = self.p.tenancy.top_role(roles)
        if user["role"] != top or (name and user["name"] != name[:100]):
            await st.run(st.update_user, username, (name or user["name"])[:100], (email or user["email"]), top, True)
        session = await self.accounts.open_session(username, where)
        await st.run(st.audit, username, "sso.login", tenant["tenant_id"], f"{where}: " + ", ".join(f"{r['role']} on {r['asset']}" for r in roles))
        return session

    @staticmethod
    def _new_username(tenant_id: str, hint: str) -> str:
        local = re.sub(r"[^a-z0-9._-]", "-", str(hint).split("@")[0].lower()).strip("-._") or "user"
        return f"{tenant_id[:12]}.{local}"[:32].rstrip("-._")

    def issue_code(self, session: dict) -> str:
        self._gc()
        code = secrets.token_urlsafe(24)
        self.codes[code] = {"at": time.monotonic(), "session": session}
        return code

    def redeem(self, code: str) -> dict:
        self._gc()
        got = self.codes.pop(str(code or ""), None)
        if not got:
            raise ApiError(400, "BAD_CODE", "this sign-in link has expired or was used: sign in again")
        return got["session"]

    # ---------------------------------------------------------------- OpenID Connect
    def _discover(self, prov: dict) -> dict:
        iss = prov["issuer"].rstrip("/")
        hit = self.discovery.get(iss)
        if hit and time.monotonic() - hit[0] < 3600:
            return hit[1]
        d = self.http_json(iss + "/.well-known/openid-configuration")
        if d.get("issuer", "").rstrip("/") != iss:
            raise ApiError(502, "SSO_PROVIDER", "the provider's discovery document names another issuer")
        self.discovery[iss] = (time.monotonic(), d)
        return d

    def oidc_start(self, tenant: str, pid: str, redirect_uri: str) -> str:
        t, prov = self.provider(tenant, pid)
        if prov["kind"] != "oidc":
            raise ApiError(404, "NOT_FOUND", "no such sign-in")
        d = self._discover(prov)
        self._gc()
        state, nonce, verifier = secrets.token_urlsafe(24), secrets.token_urlsafe(24), secrets.token_urlsafe(48)
        self.flows[state] = {"at": time.monotonic(), "kind": "oidc", "tenant": tenant, "pid": pid, "nonce": nonce, "verifier": verifier, "redirect_uri": redirect_uri}
        q = {"response_type": "code", "client_id": prov["client_id"], "redirect_uri": redirect_uri, "scope": prov.get("scopes") or "openid profile email",
             "state": state, "nonce": nonce, "code_challenge": _b64url(hashlib.sha256(verifier.encode()).digest()), "code_challenge_method": "S256"}
        return d["authorization_endpoint"] + ("&" if "?" in d["authorization_endpoint"] else "?") + urllib.parse.urlencode(q)

    def _key_for(self, prov: dict, d: dict, kid: str | None):
        import jwt
        url = d["jwks_uri"]
        for attempt in (0, 1):                      # a key not seen yet: fetch the set again once (key rotation)
            hit = self.jwks.get(url)
            if not hit or attempt or time.monotonic() - hit[0] > 3600:
                self.jwks[url] = hit = (time.monotonic(), self.http_json(url))
            for k in hit[1].get("keys", []):
                if kid is None or k.get("kid") == kid:
                    return jwt.PyJWK(k).key
        raise ApiError(401, "SSO_INVALID", "the ID token is signed with a key the provider does not publish")

    async def oidc_callback(self, state: str, code: str, error: str | None, client: str) -> dict:
        import jwt
        self._gc()
        flow = self.flows.pop(str(state or ""), None)
        if not flow or flow["kind"] != "oidc":
            raise ApiError(400, "SSO_STATE", "this sign-in has expired or was already used: start again")
        if error:
            raise ApiError(401, "SSO_DENIED", f"the identity provider refused the sign-in: {error}"[:300])
        t, prov = self.provider(flow["tenant"], flow["pid"])
        d = self._discover(prov)
        form = {"grant_type": "authorization_code", "code": code, "redirect_uri": flow["redirect_uri"], "client_id": prov["client_id"],
                "code_verifier": flow["verifier"]}
        if prov.get("client_secret"):
            form["client_secret"] = prov["client_secret"]
        tok = self.http_json(d["token_endpoint"], form)
        idt = tok.get("id_token")
        if not idt:
            raise ApiError(401, "SSO_INVALID", "the provider gave no ID token")
        try:
            head = jwt.get_unverified_header(idt)
            if head.get("alg") not in ("RS256", "RS384", "RS512", "PS256", "ES256", "ES384", "EdDSA"):
                raise ApiError(401, "SSO_INVALID", f"ID token algorithm {head.get('alg')} is not accepted")
            claims = jwt.decode(idt, self._key_for(prov, d, head.get("kid")), algorithms=[head["alg"]], audience=prov["client_id"],
                                issuer=d["issuer"], leeway=CLOCK_SKEW_S, options={"require": ["exp", "iat", "sub", "aud", "iss"]})
        except jwt.PyJWTError as e:
            raise ApiError(401, "SSO_INVALID", f"the ID token is not valid: {e}") from None
        if claims.get("nonce") != flow["nonce"]:
            raise ApiError(401, "SSO_INVALID", "the ID token's nonce does not match this sign-in")
        groups = claims.get(prov.get("groups_claim") or "groups") or []
        if isinstance(groups, str):
            groups = [groups]
        hint = claims.get(prov.get("username_claim") or "preferred_username") or claims.get("email") or claims["sub"]
        return await self.finish(t, prov, claims["sub"], str(hint), str(claims.get("name") or hint), claims.get("email"), groups, client)

    # ---------------------------------------------------------------- SAML 2.0
    def sp_entity_id(self, prov: dict, base: str) -> str:
        return prov.get("sp_entity_id") or f"{base}/api/sso/saml/metadata"

    def saml_start(self, tenant: str, pid: str, base: str) -> str:
        t, prov = self.provider(tenant, pid)
        if prov["kind"] != "saml":
            raise ApiError(404, "NOT_FOUND", "no such sign-in")
        self._gc()
        rid = "_" + secrets.token_hex(20)
        acs = f"{base}/api/sso/saml/acs"
        now = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        xml = (f'<samlp:AuthnRequest xmlns:samlp="urn:oasis:names:tc:SAML:2.0:protocol" xmlns:saml="urn:oasis:names:tc:SAML:2.0:assertion" '
               f'ID="{rid}" Version="2.0" IssueInstant="{now}" Destination="{_xml_attr(prov["idp_sso_url"])}" AssertionConsumerServiceURL="{_xml_attr(acs)}" '
               f'ProtocolBinding="urn:oasis:names:tc:SAML:2.0:bindings:HTTP-POST"><saml:Issuer>{_xml_attr(self.sp_entity_id(prov, base))}</saml:Issuer>'
               f'<samlp:NameIDPolicy AllowCreate="true"/></samlp:AuthnRequest>')
        relay = secrets.token_urlsafe(16)
        self.flows[rid] = {"at": time.monotonic(), "kind": "saml", "tenant": tenant, "pid": pid, "acs": acs, "relay": relay, "audience": self.sp_entity_id(prov, base)}
        deflated = zlib.compress(xml.encode())[2:-4]
        q = urllib.parse.urlencode({"SAMLRequest": base64.b64encode(deflated).decode(), "RelayState": relay})
        return prov["idp_sso_url"] + ("&" if "?" in prov["idp_sso_url"] else "?") + q

    async def saml_acs(self, saml_response: str, relay: str, client: str) -> dict:
        from lxml import etree
        from signxml import XMLVerifier
        from signxml.exceptions import InvalidInput, InvalidSignature
        self._gc()
        try:
            raw = base64.b64decode(saml_response or "", validate=False)
            parser = etree.XMLParser(resolve_entities=False, no_network=True, huge_tree=False)
            doc = etree.fromstring(raw, parser)
        except (ValueError, etree.XMLSyntaxError):
            raise ApiError(400, "SSO_INVALID", "the SAML response is not readable") from None
        in_resp = doc.get("InResponseTo") or ""
        flow = self.flows.get(in_resp)
        if not flow or flow["kind"] != "saml" or not secrets.compare_digest(flow["relay"], str(relay or "")):
            raise ApiError(400, "SSO_STATE", "this SAML response answers no sign-in this platform started (or it was used already)")
        self.flows.pop(in_resp, None)               # used once, whatever happens next
        t, prov = self.provider(flow["tenant"], flow["pid"])
        status = doc.find("samlp:Status/samlp:StatusCode", SAML_NS)
        if status is None or not status.get("Value", "").endswith(":Success"):
            raise ApiError(401, "SSO_DENIED", "the identity provider did not sign you in")
        if doc.get("Destination") and doc.get("Destination") != flow["acs"]:
            raise ApiError(401, "SSO_INVALID", "the SAML response was meant for another address")
        cert = pem(prov["idp_cert"])
        signed = None
        try:                                         # the whole response signed, or else the assertion in it
            signed = XMLVerifier().verify(raw, x509_cert=cert, parser=parser, expect_references=1).signed_xml
        except (InvalidSignature, InvalidInput):
            a = doc.find("saml:Assertion", SAML_NS)
            if a is None:
                raise ApiError(401, "SSO_INVALID", "the SAML response has no assertion") from None
            try:
                signed = XMLVerifier().verify(etree.tostring(a), x509_cert=cert, parser=parser, expect_references=1).signed_xml
            except (InvalidSignature, InvalidInput) as e:
                raise ApiError(401, "SSO_INVALID", f"the SAML signature is not valid: {e}") from None
        assertion = signed if etree.QName(signed).localname == "Assertion" else signed.find("saml:Assertion", SAML_NS)
        if assertion is None:
            raise ApiError(401, "SSO_INVALID", "the signed part holds no assertion")
        issuer = (assertion.findtext("saml:Issuer", namespaces=SAML_NS) or "").strip()
        if issuer != prov["idp_entity_id"]:
            raise ApiError(401, "SSO_INVALID", "the assertion comes from another identity provider")
        now = time.time()
        cond = assertion.find("saml:Conditions", SAML_NS)
        if cond is None:
            raise ApiError(401, "SSO_INVALID", "the assertion has no conditions")
        if (nb := cond.get("NotBefore")) and _ts(nb) > now + CLOCK_SKEW_S or (na := cond.get("NotOnOrAfter")) and _ts(na) <= now - CLOCK_SKEW_S or not cond.get("NotOnOrAfter"):
            raise ApiError(401, "SSO_INVALID", "the assertion is outside its validity window")
        auds = [a.text.strip() for a in cond.findall("saml:AudienceRestriction/saml:Audience", SAML_NS) if a.text]
        if flow["audience"] not in auds:
            raise ApiError(401, "SSO_INVALID", "the assertion is meant for another service")
        sc = assertion.find("saml:Subject/saml:SubjectConfirmation/saml:SubjectConfirmationData", SAML_NS)
        if sc is None or sc.get("InResponseTo") != in_resp or (sc.get("Recipient") and sc.get("Recipient") != flow["acs"]) \
                or (sc.get("NotOnOrAfter") and _ts(sc.get("NotOnOrAfter")) <= now - CLOCK_SKEW_S):
            raise ApiError(401, "SSO_INVALID", "the assertion's subject confirmation does not fit this sign-in")
        name_id = (assertion.findtext("saml:Subject/saml:NameID", namespaces=SAML_NS) or "").strip()
        if not name_id:
            raise ApiError(401, "SSO_INVALID", "the assertion names nobody")
        attrs: dict[str, list[str]] = {}
        for at in assertion.findall("saml:AttributeStatement/saml:Attribute", SAML_NS):
            attrs.setdefault(at.get("Name"), []).extend((v.text or "").strip() for v in at.findall("saml:AttributeValue", SAML_NS))
        groups = attrs.get(prov.get("groups_attribute") or "groups") or attrs.get("memberOf") or []
        first = lambda k: (attrs.get(prov.get(k + "_attribute") or k) or [None])[0]   # noqa: E731
        email = first("email")
        return await self.finish(t, prov, name_id, name_id, first("name") or name_id, email, groups, client)

    def saml_metadata(self, base: str) -> str:
        return (f'<?xml version="1.0"?><md:EntityDescriptor xmlns:md="urn:oasis:names:tc:SAML:2.0:metadata" entityID="{_xml_attr(base)}/api/sso/saml/metadata">'
                f'<md:SPSSODescriptor AuthnRequestsSigned="false" WantAssertionsSigned="true" protocolSupportEnumeration="urn:oasis:names:tc:SAML:2.0:protocol">'
                f'<md:AssertionConsumerService Binding="urn:oasis:names:tc:SAML:2.0:bindings:HTTP-POST" Location="{_xml_attr(base)}/api/sso/saml/acs" index="0"/>'
                f'</md:SPSSODescriptor></md:EntityDescriptor>')

    # ---------------------------------------------------------------- LDAP / Active Directory
    def _ldap(self, prov: dict, user: str | None = None, password: str | None = None):
        if self.ldap_connect:
            return self.ldap_connect(prov, user, password)
        import ldap3
        u = urllib.parse.urlsplit(prov["url"])
        server = ldap3.Server(u.hostname, port=u.port, use_ssl=u.scheme == "ldaps", get_info=ldap3.NONE, connect_timeout=10)
        conn = ldap3.Connection(server, user=user, password=password, auto_bind=False, receive_timeout=15, raise_exceptions=False)
        conn.open()
        if prov.get("start_tls") and u.scheme != "ldaps":
            conn.start_tls()
        return conn

    async def ldap_login(self, tenant: str, pid: str, username: str, password: str, client: str) -> dict:
        import asyncio
        t, prov = self.provider(tenant, pid)
        if prov["kind"] != "ldap":
            raise ApiError(404, "NOT_FOUND", "no such sign-in")
        username, password = str(username or "").strip(), str(password or "")
        if not username or not password or len(username) > 128:      # an empty password would be an anonymous bind
            raise ApiError(401, "LOGIN_FAILED", "user name or password is not correct")
        ext, name, email, groups = await asyncio.to_thread(self._ldap_check, prov, username, password)
        return await self.finish(t, prov, ext, username, name, email, groups, client)

    def _ldap_check(self, prov, username, password):
        from ldap3.utils.conv import escape_filter_chars
        svc = self._ldap(prov, prov.get("bind_dn"), prov.get("bind_password"))
        try:
            if not svc.bind():
                raise ApiError(502, "SSO_PROVIDER", "the platform could not sign in to the directory (service account)")
            gattr = prov.get("groups_attribute") or "memberOf"
            attrs = [a for a in (gattr, prov.get("name_attribute") or "cn", prov.get("email_attribute") or "mail", prov.get("id_attribute") or "entryUUID")]
            svc.search(prov["user_base"], prov["user_filter"].replace("{username}", escape_filter_chars(username)), attributes=attrs, size_limit=2)
            found = list(svc.entries)
            group_names = []
            if len(found) == 1 and prov.get("group_base"):     # directories without memberOf: the groups that list the person
                flt = (prov.get("group_filter") or "(|(member={dn})(uniqueMember={dn})(memberUid={username}))")
                flt = flt.replace("{dn}", escape_filter_chars(found[0].entry_dn)).replace("{username}", escape_filter_chars(username))
                svc.search(prov["group_base"], flt, attributes=["cn"], size_limit=500)
                group_names = [str(g["cn"].value) for g in svc.entries if "cn" in g]
        finally:
            svc.unbind()
        if len(found) != 1:
            raise ApiError(401, "LOGIN_FAILED", "user name or password is not correct")
        e = found[0]
        dn = e.entry_dn
        me = self._ldap(prov, dn, password)
        try:
            if not me.bind():
                raise ApiError(401, "LOGIN_FAILED", "user name or password is not correct")
        finally:
            me.unbind()

        def val(a):
            try:
                v = e[a].values
            except (KeyError, IndexError, AttributeError):
                return []
            return [str(x) for x in v]
        groups = val(gattr) + group_names
        name = (val(prov.get("name_attribute") or "cn") or [username])[0]
        email = (val(prov.get("email_attribute") or "mail") or [None])[0]
        ext = (val(prov.get("id_attribute") or "entryUUID") or [dn])[0]
        return ext, name, email, groups


def _ts(iso: str) -> float:
    return datetime.fromisoformat(iso.replace("Z", "+00:00")).timestamp()


def _xml_attr(s: str) -> str:
    return str(s).replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;").replace('"', "&quot;")
