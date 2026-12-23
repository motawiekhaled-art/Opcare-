"""GC.23 – the user guide by role, inside the product.

The full twin runs. The compound's owners' association is a customer with an administrator and a viewer, and a partner
looks after it. Each of them, and Opcare's staff, opens the manuals: everyone gets the user guide by role, in English
and Arabic, with its screenshots inlined in the page; the customer's people still do not get the integrator manual; the
partner's help button lands on the guide's partner chapter. Both PDFs of the guide build with their screenshots.
The labels the guide tells field technicians to press are the ones the phone app shows, in both languages.

Run from the repository root:  python -m pytest pilots -q
"""
import asyncio
import pathlib
import re
import sys
import urllib.request

HERE = pathlib.Path(__file__).resolve().parents[1]
ROOT = HERE.parents[1]
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(ROOT / "platform" / "tests"))
sys.path.insert(0, str(ROOT / "platform"))

PW = "Gc23-guide-2026"
CHAPTERS = ["01-roles-at-a-glance", "02-getting-started", "03-viewer", "04-operator", "05-engineer", "06-administrator",
            "07-field-technician", "08-customer-users", "09-partner-users", "10-help-and-contact"]


def test_every_screenshot_of_the_guide_exists_and_is_used():
    guide = ROOT / "docs" / "manuals" / "roles"
    for lang in ("en", "ar"):
        used = set()
        for f in sorted((guide / lang).glob("*.md")):
            used |= set(re.findall(r"\]\((images/[a-z]{2}/[a-z0-9-]+\.jpg)\)", f.read_text(encoding="utf-8")))
        files = {f"images/{lang}/{p.name}" for p in (guide / "images" / lang).glob("*.jpg")}
        assert used == files and len(files) == 42, (lang, used ^ files)
        assert all((guide / u).stat().st_size < 250_000 for u in used)          # kept small: the page carries them inline


def test_the_field_app_says_what_the_guide_says():
    app = (ROOT / "platform" / "web" / "app" / "app.js").read_text(encoding="utf-8")
    pairs = dict(re.findall(r'T\("([^"]+)", "([^"]+)"\)', app))
    en = (ROOT / "docs" / "manuals" / "roles" / "en" / "07-field-technician.md").read_text(encoding="utf-8")
    ar = (ROOT / "docs" / "manuals" / "roles" / "ar" / "07-field-technician.md").read_text(encoding="utf-8")
    for label in ("My alarms", "Work orders", "Readings", "Turn on alerts", "Acknowledge", "Put aside…", "Take it", "Add a photo",
                  "What was done", "Done", "Cancel job", "New work order", "What is to be done", "Or find it by name or number",
                  "Find", "Save readings", "Correct them", "They are right, save", "Mine", "All"):
        assert f'"{label}"' in app, label                          # the phone shows it …
        assert f"**{label}**" in en, label                         # … the English guide names it …
        assert f"**{pairs[label]}**" in ar, (label, pairs[label])  # … and the Arabic guide names the Arabic the phone shows


def test_the_guide_for_staff_customers_and_partners():
    from pilot import Pilot
    from test_config_screens import http

    def pdf(base, path, tok):
        req = urllib.request.Request(base + path, headers={"Authorization": f"Bearer {tok}"})
        with urllib.request.urlopen(req, timeout=120) as r:
            return r.headers.get("Content-Type"), r.read()

    async def run():
        async with Pilot(cameras=False, chargers=False, screens=False, login_hint=False) as p:
            call = lambda m, path, tok=None, body=None: asyncio.to_thread(http, m, p.base + path, tok, body)   # noqa: E731
            st, r = await call("POST", "/api/login", None, {"username": "admin", "password": p.admin_password})
            staff = r["token"]
            st, r = await call("PUT", "/api/tenants/gardens", staff, {"name": "Owners' association", "sites": ["gc"], "roots": ["gc"]})
            assert st == 200, r
            for u, roles in (("owners.admin", [{"asset": "*", "role": "admin"}]), ("owners.viewer", [{"asset": "gc", "role": "viewer"}])):
                st, r = await call("POST", "/api/users", staff, {"username": u, "name": u, "password": PW, "tenant": "gardens", "roles": roles,
                                                                 "role": "viewer", "must_change_password": False})
                assert st == 201, r
            st, r = await call("PUT", "/api/partners/nile", staff, {"name": "Nile Integrators", "tier": "certified", "tenants": ["gardens"]})
            assert st == 200, r
            st, r = await call("POST", "/api/partners/nile/people", staff, {"username": "nile.admin", "name": "Nile admin", "password": PW,
                                                                            "partner_role": "admin", "must_change_password": False})
            assert st == 201, r
            tok = {"staff": staff}
            for u in ("owners.admin", "owners.viewer", "nile.admin"):
                st, r = await call("POST", "/api/login", None, {"username": u, "password": PW})
                assert st == 200, r
                tok[u] = r["token"]

            want = {"staff": ["operator", "admin", "integrator", "roles"], "nile.admin": ["operator", "admin", "integrator", "roles"],
                    "owners.admin": ["operator", "admin", "roles"], "owners.viewer": ["operator", "admin", "roles"]}
            for who, manuals in want.items():
                st, r = await call("GET", "/api/docs", tok[who])
                assert st == 200 and [m["manual"] for m in r["manuals"]] == manuals, (who, r)
                guide = next(m for m in r["manuals"] if m["manual"] == "roles")
                for lang in ("en", "ar"):
                    assert [c["id"] for c in guide["languages"][lang]] == CHAPTERS, (who, lang)
            # every chapter, both languages, opens for the customer's viewer, with its screenshots in the page
            pictures = 0
            for lang in ("en", "ar"):
                for cid in CHAPTERS:
                    st, ch = await call("GET", f"/api/docs/roles/{lang}/{cid}", tok["owners.viewer"])
                    assert st == 200 and ch["title"], (lang, cid, st)
                    pictures += ch["html"].count('<img src="data:image/jpeg;base64,')
            assert pictures == 84
            st, ch = await call("GET", "/api/docs/roles/ar/09-partner-users", tok["nile.admin"])
            assert st == 200 and ch["title"] == "مستخدمو الشركاء" and "اطلب ترخيصًا من Opcare" in ch["html"]
            st, r = await call("GET", "/api/docs/integrator/en/05-api", tok["owners.admin"])
            assert st == 404
            st, r = await call("GET", "/api/docs/search?q=QR&lang=en", tok["owners.viewer"])
            assert st == 200 and any(h["manual"] == "roles" and h["chapter"] == "07-field-technician" for h in r["hits"])
            # the PDFs, with their screenshots
            for lang in ("en", "ar"):
                ct, body = await asyncio.to_thread(pdf, p.base, f"/api/docs-pdf/roles/{lang}", tok["owners.viewer"])
                assert ct == "application/pdf" and body.startswith(b"%PDF") and body.count(b"/Subtype /Image") >= 42, lang
    asyncio.run(run())


def test_the_partner_help_button_opens_the_guide():
    js = (ROOT / "platform" / "web" / "docs.js").read_text(encoding="utf-8")
    assert 'partners: "roles/09-partner-users"' in js
