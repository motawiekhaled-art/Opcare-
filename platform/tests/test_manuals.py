"""Roadmap step 7.3: the manuals inside the product (operator EN + AR, administrator, integrator and partner), the "?" help
of every page, search, and the PDF of each manual.
Run from the repository root:  python -m pytest platform/tests/test_manuals.py -q
"""
import asyncio
import json
import pathlib
import re
import sys
import urllib.request

ROOT = pathlib.Path(__file__).resolve().parents[2]
for p in ("platform", "connectors/sdk-python"):
    sys.path.insert(0, str(ROOT / p))

from daq_platform.manuals import CUSTOMER_MANUALS, MANUALS, Library, parse  # noqa: E402
from daq_platform.routedoc import api_routes  # noqa: E402

WEB = ROOT / "platform" / "web"
LIB = Library(ROOT / "docs" / "manuals")


def ui_text() -> str:
    files = list(WEB.glob("*.js")) + list(WEB.glob("*.html")) + [p for p in (WEB / "app").iterdir() if p.is_file()]
    return "".join(p.read_text(encoding="utf-8", errors="ignore") for p in files)


def test_every_manual_has_its_chapters():
    want = {("operator", "en"): 11, ("operator", "ar"): 11, ("admin", "en"): 14, ("admin", "ar"): 14, ("integrator", "en"): 9, ("roles", "en"): 10, ("roles", "ar"): 10}
    for (m, lang), n in want.items():
        ch = LIB.chapters(m, lang)
        assert len(ch) == n, (m, lang, [c["id"] for c in ch])
        for c in ch:
            assert c["title"] and c["title"] != c["id"], (m, lang, c)          # every chapter starts with "# Title"
            assert c["sections"], (m, lang, c["id"])
    # the Arabic operator manual has the same chapters, so the language switch and the help land on the same page
    for m in ("operator", "roles", "admin"):
        assert [c["id"] for c in LIB.chapters(m, "ar")] == [c["id"] for c in LIB.chapters(m, "en")], m
    assert set(CUSTOMER_MANUALS) == {"operator", "admin", "roles"} and set(MANUALS) == {"operator", "admin", "integrator", "roles"}


def test_help_buttons_and_links_point_at_real_chapters():
    js = (WEB / "docs.js").read_text(encoding="utf-8")
    targets = re.findall(r'"((?:operator|admin|integrator|roles)/[0-9a-z-]+)"', js)
    assert len(targets) >= 15
    links = []
    for f in (ROOT / "docs" / "manuals").glob("*/*/*.md"):
        links += re.findall(r"\]\(((?:operator|admin|integrator|roles)/[0-9a-z-]+)\)", f.read_text(encoding="utf-8"))
    assert links
    for t in targets + links:
        m, cid = t.split("/")
        assert LIB.chapter(m, "en", cid), t


def test_generated_tables_come_from_the_product():
    schemas = sorted((ROOT / "docs" / "connector-spec" / "schemas" / "protocols").glob("*.config.schema.json"))
    html = LIB.chapter("integrator", "en", "03-protocol-catalogue")["html"]
    for f in schemas:
        assert f"<code>{f.name.split('.')[0]}</code>" in html, f.name
    for typ in ("modbus", "opcua", "iec104", "dnp3"):
        assert re.search(rf"<code>{typ}</code></td><td>[^<]*</td><td>read and write \(control image\)", html), typ
    assert re.search(r"<code>bacnet</code></td><td>[^<]*</td><td>read only", html)
    api = LIB.chapter("integrator", "en", "05-api")["html"]
    routes = api_routes()
    assert len(routes) > 200
    for r in routes:
        assert f"<code>{r['path']}</code>" in api, r["path"]
    assert "{{" not in api and "{{" not in html


def test_the_manuals_name_what_the_screens_show():
    """The buttons and pages the manuals tell people to press exist in the product, in English and in Arabic."""
    ui = ui_text()
    ar = (WEB / "i18n-ar.js").read_text(encoding="utf-8") + (WEB / "app" / "app.js").read_text(encoding="utf-8")
    en_labels = ["Acknowledge all shown", "Shelve…", "Draft the handover", "Save the handover text", "I have read the notes and take over",
                 "Test connection", "Add source", "Add these tags", "Create source", "Add user", "Add customer", "Add child", "Copy to customise",
                 "Install a licence file", "Check for a renewal now", "History retention", "Audit log", "Calculations", "On-call rotas",
                 "Escalation policies", "On call now", "Escalations in progress", "Sign in with your organization", "Organization code",
                 "My alarms", "Put aside", "Scan a sticker", "Save readings", "Confirm", "Dismiss", "Acceptance", "Control grants", "Issue for signature"]
    for label in en_labels:
        assert label in ui, label
    ar_labels = ["إقرار كل المعروض", "صُغ مسودة التسليم", "احفظ نص التسليم", "قرأت الملاحظات وأستلم الوردية", "إنذاراتي", "مسح الملصق",
                 "حفظ القراءات", "مخاطر الأعطال", "تسجيل الدخول عبر جهتك", "افتح أمر عمل"]
    text = "".join(f.read_text(encoding="utf-8") for f in (ROOT / "docs" / "manuals" / "operator" / "ar").glob("*.md"))
    for label in ar_labels:
        assert label in ar, label            # the screen says it …
        assert label in text, label          # … and the Arabic manual says the same
    # facts the manuals state, checked against the code that enforces them
    alarms = (ROOT / "platform" / "daq_platform" / "alarms.py").read_text(encoding="utf-8")
    assert "FLOOD_PER_10MIN = 10" in alarms and "MAX_SHELVE_MIN = 7 * 24 * 60" in alarms
    for c in ("high", "high_high", "low", "low_low", "equals", "not_equals", "bad_quality"):
        assert f'"{c}"' in alarms or f"'{c}'" in alarms or c in alarms
    maint = (ROOT / "platform" / "daq_platform" / "maintenance.py").read_text(encoding="utf-8")
    for k in ("run_hours", "starts", "usage", "calendar", "condition"):
        assert f'"{k}"' in maint, k
    pred = (ROOT / "platform" / "daq_platform" / "predictive.py").read_text(encoding="utf-8")
    assert "High risk ≥ 50 %, medium ≥ 20 %" in pred


def test_markdown_subset():
    b = parse("# T\n\nText with **bold**, `code` and [a link](operator/03-alarms).\n\n> Warning: careful\n\n"
              "1. one\n2. two\n\n| a | b |\n|---|---|\n| 1 | 2 |\n\n```bash\nls\n```\n\n{{connectors}}\n\n![The page](images/en/gs-layout.jpg)\n\n"
              "![no](../../secrets.png)\n")
    assert [x["t"] for x in b] == ["h", "p", "note", "list", "table", "code", "gen", "img", "p"]          # a path outside images/ is text
    assert b[7] == {"t": "img", "alt": "The page", "src": "images/en/gs-layout.jpg"}
    assert b[2]["kind"] == "warning" and b[3]["ordered"] and b[4]["rows"] == [["1", "2"]] and b[6]["name"] == "connectors"


def test_search_in_both_languages():
    hits = LIB.search("shelve", "en")
    assert hits[0]["manual"] == "operator" and hits[0]["chapter"] == "03-alarms" and hits[0]["section"] == "shelve"
    hits = LIB.search("تأجيل", "ar")
    assert hits[0]["chapter"] == "03-alarms"
    assert not LIB.search("shelve", "en", allowed=("integrator",))
    assert LIB.search("", "en") == []


def test_pdfs_of_every_manual():
    for m, lang in (("operator", "en"), ("operator", "ar"), ("admin", "en"), ("admin", "ar"), ("integrator", "en"), ("roles", "en"), ("roles", "ar")):
        pdf = LIB.pdf(m, lang)
        assert pdf.startswith(b"%PDF") and len(pdf) > 30_000, (m, lang)
    try:
        import pdfplumber
    except ImportError:
        return
    import io
    page = pdfplumber.open(io.BytesIO(LIB.pdf("operator", "ar"))).pages[2]
    bullets = [c["x0"] for c in page.chars if c["text"] == "•"]
    assert bullets and min(bullets) > page.width / 2          # Arabic lists: the bullet on the right
    # a Latin name joined to an Arabic letter ("وBACnet") keeps its letters in order, in tables too
    text = pdfplumber.open(io.BytesIO(LIB.pdf("admin", "ar"))).pages[2].extract_text()
    assert "BACnet" in text and "MQTT" in text and "tenCAB" not in text, text[:400]


# ------------------------------------------------------------------ the API, as staff and as a customer's people
def test_docs_api_staff_and_customers():
    from test_tenancy import Stack, setup

    def raw(base, path, token):
        req = urllib.request.Request(base + path, headers={"Authorization": f"Bearer {token}"})
        with urllib.request.urlopen(req, timeout=60) as r:
            return r.status, r.headers.get("Content-Type"), r.read()

    async def run():
        async with Stack() as s:
            tok = await setup(s)
            st, r = await s.call("GET", "/api/docs", tok["staff"])
            assert st == 200 and [m["manual"] for m in r["manuals"]] == ["operator", "admin", "integrator", "roles"]
            st, r = await s.call("GET", "/api/docs", tok["acme-op"])
            assert st == 200 and [m["manual"] for m in r["manuals"]] == ["operator", "admin", "roles"]
            st, r = await s.call("GET", "/api/docs/roles/ar/07-field-technician", tok["acme-op"])         # screenshots come inlined
            assert st == 200 and r["html"].count('<img src="data:image/jpeg;base64,') == 5 and "<figcaption>" in r["html"]
            st, r = await s.call("GET", "/api/docs/operator/ar/03-alarms", tok["acme-op"])
            assert st == 200 and r["title"] == "الإنذارات" and "<table>" in r["html"]
            st, r = await s.call("GET", "/api/docs/integrator/en/05-api", tok["acme-op"])
            assert st == 404
            st, r = await s.call("GET", "/api/docs/integrator/en/05-api", tok["staff"])
            assert st == 200 and "/api/docs-pdf/{manual}/{lang}" in r["html"]
            for bad in ("/api/docs/operator/en/..secrets", "/api/docs/operator/fr/03-alarms", "/api/docs/nope/en/03-alarms"):
                st, r = await s.call("GET", bad, tok["staff"])
                assert st == 404, bad
            st, r = await s.call("GET", "/api/docs/search?q=licence&lang=en", tok["acme-admin"])
            assert st == 200 and r["hits"] and all(h["manual"] in ("operator", "admin", "roles") for h in r["hits"])
            st, r = await s.call("GET", "/api/docs/search?q=guard&lang=en", tok["staff"])
            assert any(h["manual"] == "integrator" for h in r["hits"])
            st, r = await s.call("GET", "/api/docs", None)
            assert st == 401
            st, ct, body = await asyncio.to_thread(raw, s.base, "/api/docs-pdf/operator/ar", tok["acme-op"])
            assert st == 200 and ct == "application/pdf" and body.startswith(b"%PDF")
            try:
                await asyncio.to_thread(raw, s.base, "/api/docs-pdf/integrator/en", tok["acme-op"])
                assert False, "a customer got the integrator manual"
            except urllib.error.HTTPError as e:
                assert e.code == 404
            st, r = await s.call("GET", "/api/me", tok["acme-op"])
            assert st == 200 and json.dumps(r)
    asyncio.run(run())
