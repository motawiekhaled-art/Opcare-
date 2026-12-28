"""Build the hosted web demo: one self-contained HTML page with the real GUI (platform/web) and an in-browser
stand-in for the platform server and simulated devices (tools/demo/web/mock-backend.js).

    python tools/demo/build_web_demo.py OUT.html

The page needs no server: open it from disk or publish it. Data lives in the page and resets on reload.
"""
from __future__ import annotations

import base64
import json
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
WEB = ROOT / "platform" / "web"
sys.path.insert(0, str(ROOT / "platform"))
from daq_platform.catalog import CATALOG, TEMPLATES  # noqa: E402
from daq_platform import templates as asset_templates  # noqa: E402
from daq_platform.energy import PRESETS as ENERGY_PRESETS, UTILITIES as ENERGY_UTILITIES  # noqa: E402

sys.path.insert(0, str(ROOT / "tools" / "simulators"))
from vehicle_bus import DBC_TEXT  # noqa: E402
from iolink_master import iodd as iolink_iodd  # noqa: E402
sys.path.insert(0, str(ROOT / "connectors" / "snmp" / "snmp_connector"))
import ntcip  # noqa: E402  (the NTCIP object table only: ntcip.py has no package imports)


def _ntcip_table() -> dict:
    out = {}
    for oid, o in ntcip.OBJECTS.items():
        miss = {"lo": o.missing.start, "hi": o.missing.stop - 1} if isinstance(o.missing, range) else list(o.missing)
        out[oid[len(ntcip.DEVICES) + 1:]] = [o.name, o.profile, o.unit, o.scale, miss, {str(k): v for k, v in o.enum.items()} if o.enum else None]
    return out

BANNER = ('<div class="demo-banner" role="note" data-help="demo"><span class="help-title"><strong><span class="b-en">Interactive demo</span><span class="b-ar" lang="ar">عرض تفاعلي</span></strong>'
          '<span class="b-en"> &middot; simulated devices; changes reset when you reload.</span>'
          '<span class="b-ar" lang="ar"> &middot; أجهزة محاكاة، وتعود التغييرات كما كانت عند إعادة التحميل.</span></span>'
          '<span class="help-text"><span class="b-en">Use the menu on the side (on the right in Arabic) to move around: '
          '<b>Operate</b> for screens, live values and alarms; <b>Maintain</b> for work orders and failure risk; '
          '<b>Energy and production</b>; <b>Analyse</b> for insights and the assistant; <b>Reporting</b>. To connect a device, '
          'open <a href="#new-source">+ New source</a> and pick an industry and a protocol, for example Energy &amp; Utilities '
          '&rarr; Modbus TCP (pump station) &rarr; &ldquo;Use these settings&rdquo;. Each page has its own '
          '<b>Instructions</b> button beside its title.</span>'
          '<span class="b-ar" lang="ar">استخدم القائمة الجانبية للتنقل: <b>التشغيل</b> للشاشات والقيم الحية والإنذارات، '
          'و<b>الصيانة والاستلام</b> لأوامر العمل ومخاطر الأعطال، و<b>الطاقة والإنتاج</b>، و<b>التحليل</b> للرؤى والمساعد، '
          'و<b>التقارير</b>. ولربط جهاز افتح <a href="#new-source">+ مصدر جديد</a> واختر القطاع والبروتوكول. ولكل صفحة زر '
          '<b>التعليمات</b> بجانب عنوانها.</span></span></div>')
# Menu entries whose pages need the real platform server: the in-browser stand-in (mock-backend.js) has no data for
# them yet, so the demo leaves them out of the side menu rather than open a page that shows "No route".
DEMO_NOT_SERVED = ["#commissioning", "#gate8", "#drafts", "#board", "#packs", "#tagmap", "#portfolio", "#training",
                   "#partners", "#residents", "#updates", "#support"]
MENU_TRIM = ("(function () {\n"
             "  var off = " + json.dumps(DEMO_NOT_SERVED) + ";\n"
             "  off.forEach(function (h) { var a = document.querySelector('#sidenav a[href=\"' + h + '\"]');"
             " var li = a && a.closest('li'); if (li) li.classList.add('demo-off'); });\n"
             "  document.querySelectorAll('#sidenav .sn-group').forEach(function (g) {"
             " if (!g.querySelector('.sn-items > li:not(.demo-off)')) g.classList.add('demo-off'); });\n"
             "})();")
BANNER_CSS = """
.demo-banner{background:#FFF7E0;color:#5A4300;border-bottom:1px solid #F0D58A;padding:6px 24px;font-size:13px;line-height:1.4;margin-inline-start:var(--nav-w)}
.demo-banner .ins-btn{min-height:26px;padding:1px 10px}
.demo-banner .ins-panel{background:#fff;border-color:#F0D58A;color:#5A4300;margin-top:6px}
@media (max-width:900px){.demo-banner{margin-inline-start:0}}
.demo-banner a{color:#0B57B8}
#sidenav .demo-off{display:none!important}
#doc-pdf{display:none!important}
.demo-banner .b-ar,[dir="rtl"] .demo-banner .b-en{display:none}
[dir="rtl"] .demo-banner .b-ar{display:inline}
body{background:#F4F6FA}
@media (max-width:640px){.demo-banner{padding:8px 16px}}
"""


def docs_bundle(images: Path | None = None) -> dict:
    """The manuals for the "?" button: every chapter's HTML, the index and what the search looks through, made by the
    platform's own code (daq_platform.manuals). Screenshots are inlined as data: URIs, or, with `images`, written to
    images/manual-img/<manual>/... beside the page and linked by relative path, so a hosted demo loads each only when
    its chapter is opened."""
    from daq_platform.manuals import MANUALS, Library, generated, plain, to_html
    lib = Library()
    index = lib.index(MANUALS)

    def picture(manual: str):
        if images is None:
            return lambda src: lib.image_uri(manual, src)

        def to_file(src: str) -> str | None:
            f = lib.image_path(manual, src)
            if not f:
                return None
            rel = Path("manual-img") / manual / src
            (images / rel).parent.mkdir(parents=True, exist_ok=True)
            (images / rel).write_bytes(f.read_bytes())
            return rel.as_posix()
        return to_file

    chapters, search = {}, []
    for m in index:
        for lang, chs in m["languages"].items():
            for ch in chs:
                raw = lib._blocks(lib.root / m["manual"] / lang / f"{ch['id']}.md")
                blocks = [generated(b["name"], lang) if b["t"] == "gen" else b for b in raw]
                chapters[f"{m['manual']}/{lang}/{ch['id']}"] = {
                    "manual": m["manual"], "lang": lang, "id": ch["id"], "html": to_html(blocks, picture(m["manual"])),
                    "title": next((b["text"] for b in blocks if b["t"] == "h" and b["level"] == 1), ch["id"])}
                section = None
                for b in raw:                                  # what Library.search reads, block by block
                    if b["t"] == "h" and b["level"] >= 2:
                        section = b
                    text = plain(b.get("text") or " ".join(b.get("items") or []) or " ".join(" ".join(r) for r in b.get("rows", [])))
                    if text.strip():
                        search.append([m["manual"], lang, ch["id"], ch["title"], section["id"] if section else None,
                                       section["text"] if section else None, text, 1 if b["t"] == "h" else 0])
    return {"manuals": index, "chapters": chapters, "search": search}


def build(images: Path | None = None) -> str:
    html = (WEB / "index.html").read_text(encoding="utf-8")
    logo = "data:image/png;base64," + base64.b64encode((WEB / "opcare-logo.png").read_bytes()).decode()
    body = re.search(r"<body[^>]*>(.*)</body>", html, re.S).group(1)
    body = re.sub(r'<script[^>]*src="[^"]*"[^>]*></script>\s*', "", body)
    body = body.replace("/static/opcare-logo.png", logo)
    body = body.replace('<aside class="sidenav"', BANNER + '\n<aside class="sidenav"', 1)

    def script(text: str) -> str:
        return "<script>\n" + text.replace("</script", "<\\/script") + "\n</script>\n"

    catalog = ("window.__DEMO_CATALOG__ = " + json.dumps(CATALOG, ensure_ascii=False) + ";\n"
               "window.__DEMO_TEMPLATES__ = " + json.dumps(TEMPLATES, ensure_ascii=False) + ";\n"
               "window.__DEMO_DBC__ = " + json.dumps(DBC_TEXT) + ";\n"
               "window.__DEMO_IODDS__ = " + json.dumps({p: iolink_iodd(p) for p in (1, 2, 3)}) + ";\n"
               "window.__NTCIP__ = " + json.dumps(_ntcip_table()) + ";\n"
               "window.__DEMO_ASSET_TEMPLATES__ = " + json.dumps({
                   "packs": list(asset_templates.load_packs().values()), "synonyms": asset_templates.SYNONYMS,
                   "noise": sorted(asset_templates.NOISE), "units": asset_templates.UNIT_ALIASES,
                   "address_skip": sorted(asset_templates.ADDRESS_SKIP), "type_ok": {k: sorted(v) for k, v in asset_templates.TYPE_OK.items()}},
                   ensure_ascii=False) + ";\n"
               "window.__DEMO_PREDICTIVE__ = " + (ROOT / "tools" / "demo" / "demo_predictive.json").read_text(encoding="utf-8").strip() + ";\n"
               "window.__DEMO_INSIGHTS__ = " + (ROOT / "tools" / "demo" / "demo_insights.json").read_text(encoding="utf-8").strip() + ";\n"
               "window.__DEMO_ASSETS__ = " + (ROOT / "tools" / "demo" / "demo_assets.json").read_text(encoding="utf-8").strip() + ";")
    return ('<meta charset="utf-8">\n'
            "<title>Opcare DAQ Live Demo</title>\n"
            '<meta name="viewport" content="width=device-width, initial-scale=1">\n'
            f'<link rel="icon" href="{logo}">\n'
            "<style>\n" + (WEB / "style.css").read_text(encoding="utf-8") + (WEB / "hmi.css").read_text(encoding="utf-8") + BANNER_CSS + "</style>\n"
            + script((WEB / "i18n.js").read_text(encoding="utf-8")) + script((WEB / "i18n-ar.js").read_text(encoding="utf-8"))
            + body.strip() + "\n"
            + script(catalog)
            + script("window.OPCARE_ENERGY = " + json.dumps({"presets": ENERGY_PRESETS, "utilities": ENERGY_UTILITIES}, ensure_ascii=False) + ";")
            + '<script type="application/json" id="demo-docs">'
            + json.dumps(docs_bundle(images), ensure_ascii=False).replace("</", "<\\/") + "</script>\n"
            + script((ROOT / "tools" / "demo" / "web" / "mock-backend.js").read_text(encoding="utf-8"))
            + script(MENU_TRIM)
            + "".join(script((WEB / name).read_text(encoding="utf-8")) for name in gui_scripts(html)))


def gui_scripts(html: str) -> list[str]:
    """The GUI's own scripts, in the order index.html loads them, without the two language files (they go in the
    head, before the page body). Taking the list from index.html keeps the demo in step with the product: a new
    screen or the side menu reaches the demo without editing this file."""
    names = re.findall(r'<script[^>]*src="/static/([^"]+\.js)"', html)
    return [n for n in names if n not in ("i18n.js", "i18n-ar.js")]


if __name__ == "__main__":
    # python tools/demo/build_web_demo.py [out.html] [--images]   (--images: the manuals' screenshots as files beside it)
    args = [a for a in sys.argv[1:] if not a.startswith("--")]
    out = Path(args[0] if args else "opcare-web-demo.html")
    out.write_text(build(out.parent if "--images" in sys.argv else None), encoding="utf-8")
    print(f"wrote {out} ({out.stat().st_size // 1024} KB)")
