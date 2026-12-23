"""The manuals, inside the product (roadmap step 7.3): operator, administrator and integrator, plus the step-by-step user
guide by role (after Gate 7), served at /docs (works offline), searchable, and as one PDF per manual and language.

Sources: docs/manuals/<manual>/<lang>/NN-<slug>.md, a small Markdown subset written for this:
    # Chapter title          ## Section         ### Subsection
    paragraphs, **bold**, `code`, [links](url) (a link to "operator/03-alarms#acknowledge" opens that chapter)
    - bullet lists, 1. numbered lists, | tables | (the second line | --- | separates the header)
    ```code blocks```        > Note: text   (a highlighted note; "> Warning:" a warning)
    ![caption](images/en/x.jpg)  a screenshot on a line of its own, from docs/manuals/<manual>/images/ (inlined in the
                             page, so it works offline and without a second request; drawn into the PDF)
    {{connectors}} {{api}}   tables made from the product itself (the connector catalogue; the API's routes and roles),
                             so they cannot go out of date
The help button of every page (web/app.js HELP) opens the chapter for that page.
"""
from __future__ import annotations

import base64
import html
import io
import json
import pathlib
import re

ROOT = pathlib.Path(__file__).resolve().parents[2]
SOURCES = next((p for p in (ROOT / "docs" / "manuals", pathlib.Path(__file__).with_name("manuals")) if p.is_dir()), ROOT / "docs" / "manuals")
MANUALS = {"operator": {"en": "Operator manual", "ar": "دليل المشغّل"},
           "admin": {"en": "Administrator manual", "ar": "دليل المسؤول"},
           "integrator": {"en": "Integrator and partner manual", "ar": "دليل المُكامِل والشريك"},
           "roles": {"en": "User guide by role", "ar": "دليل المستخدم حسب الدور"}}
CUSTOMER_MANUALS = ("operator", "admin", "roles")
IMAGE = re.compile(r"!\[([^\]]*)\]\((images/(?:en|ar)/[a-z0-9-]+\.(?:jpg|png))\)")
CONTROL_TYPES = {"modbus", "opcua", "iec104", "dnp3"}   # spec 12a: the only connectors with a separate control (write) image         # a customer's people do not need the integrator manual


# ---------------------------------------------------------------- the Markdown subset
def parse(text: str) -> list[dict]:
    blocks, lines, i = [], text.replace("\r", "").split("\n"), 0
    while i < len(lines):
        ln = lines[i]
        s = ln.strip()
        if not s:
            i += 1
            continue
        if s.startswith("```"):
            j = i + 1
            while j < len(lines) and not lines[j].strip().startswith("```"):
                j += 1
            blocks.append({"t": "code", "text": "\n".join(lines[i + 1:j])})
            i = j + 1
            continue
        m = re.match(r"(#{1,4})\s+(.*)", s)
        if m:
            blocks.append({"t": "h", "level": len(m.group(1)), "text": m.group(2).strip(), "id": slug(m.group(2))})
            i += 1
            continue
        m = IMAGE.fullmatch(s)
        if m:
            blocks.append({"t": "img", "alt": m.group(1).strip(), "src": m.group(2)})
            i += 1
            continue
        if re.fullmatch(r"\{\{\s*[a-z_]+\s*\}\}", s):
            blocks.append({"t": "gen", "name": s.strip("{} ")})
            i += 1
            continue
        if s.startswith(">"):
            body = []
            while i < len(lines) and lines[i].strip().startswith(">"):
                body.append(lines[i].strip()[1:].strip())
                i += 1
            txt = " ".join(body)
            kind = "warning" if re.match(r"(warning|تحذير)\s*:", txt, re.I) else "note"
            blocks.append({"t": "note", "kind": kind, "text": re.sub(r"^(note|warning|ملاحظة|تحذير)\s*:\s*", "", txt, flags=re.I)})
            continue
        if s.startswith("|"):
            rows = []
            while i < len(lines) and lines[i].strip().startswith("|"):
                cells = [c.strip() for c in lines[i].strip().strip("|").split("|")]
                if not all(re.fullmatch(r":?-{2,}:?", c) for c in cells):
                    rows.append(cells)
                i += 1
            blocks.append({"t": "table", "head": rows[0] if rows else [], "rows": rows[1:]})
            continue
        m = re.match(r"(-|\*|\d+\.)\s+(.*)", s)
        if m:
            ordered = m.group(1)[0].isdigit()
            items = []
            while i < len(lines):
                mm = re.match(r"\s*(-|\*|\d+\.)\s+(.*)", lines[i])
                if mm and (mm.group(1)[0].isdigit()) == ordered:
                    items.append(mm.group(2).strip())
                elif lines[i].startswith("  ") and lines[i].strip() and items:
                    items[-1] += " " + lines[i].strip()
                else:
                    break
                i += 1
            blocks.append({"t": "list", "ordered": ordered, "items": items})
            continue
        para = []
        while i < len(lines) and lines[i].strip() and not re.match(r"(#{1,4}\s|```|>|\||(-|\*|\d+\.)\s)", lines[i].strip()):
            para.append(lines[i].strip())
            i += 1
        blocks.append({"t": "p", "text": " ".join(para)})
    return blocks


def slug(text: str) -> str:
    s = re.sub(r"[^\w\u0600-\u06FF]+", "-", text.lower()).strip("-")
    return s or "section"


def inline(text: str) -> str:
    """**bold**, `code`, [text](link) to HTML (the rest escaped)."""
    out, pos = [], 0
    for m in re.finditer(r"\*\*(.+?)\*\*|`([^`]+)`|\[([^\]]+)\]\(([^)\s]+)\)", text):
        out.append(html.escape(text[pos:m.start()]))
        if m.group(1) is not None:
            out.append(f"<b>{inline(m.group(1))}</b>")
        elif m.group(2) is not None:
            out.append(f"<code>{html.escape(m.group(2))}</code>")
        else:
            href = m.group(4)
            if not re.match(r"(https?:|mailto:|/|#)", href):            # another chapter: operator/03-alarms#section
                href = "#" + href
            out.append(f'<a href="{html.escape(href, quote=True)}">{inline(m.group(3))}</a>')
        pos = m.end()
    out.append(html.escape(text[pos:]))
    return "".join(out)


def plain(text: str) -> str:
    return re.sub(r"\*\*(.+?)\*\*|`([^`]+)`|\[([^\]]+)\]\([^)]+\)", lambda m: m.group(1) or m.group(2) or m.group(3), text)


# ---------------------------------------------------------------- tables made from the product
def generated(name: str, lang: str) -> dict:
    if name == "connectors":
        rows = []
        import os
        schemas = next((p for p in (ROOT / "docs" / "connector-spec" / "schemas", pathlib.Path(os.environ.get("OPCARE_SCHEMA_DIR", "/opcare/schemas")))
                        if (p / "protocols").is_dir()), None)
        for f in sorted((schemas / "protocols").glob("*.config.schema.json")) if schemas else []:
            d = json.loads(f.read_text(encoding="utf-8"))
            typ = f.name.split(".")[0]
            control = typ in CONTROL_TYPES
            rows.append([f"`{typ}`", d.get("title", "").replace(" configuration", ""), "read and write (control image)" if control else "read only"])
        head = ["Type", "What it connects to", "Access"] if lang != "ar" else ["النوع", "ما يتصل به", "الوصول"]
        return {"t": "table", "head": head, "rows": rows}
    if name == "api":
        from .routedoc import api_routes
        routes = api_routes()
        rows = [[f"`{r['method']}`", f"`{r['path']}`", r["role"] or "none (public)", "yes" if r.get("tenant") else "staff only"]
                for r in sorted(routes, key=lambda r: (r["path"], r["method"]))]
        return {"t": "table", "head": ["Method", "Path", "Role needed", "Customers' people"], "rows": rows}
    return {"t": "p", "text": f"({name})"}


# ---------------------------------------------------------------- the library
class Library:
    def __init__(self, root: pathlib.Path = SOURCES):
        self.root = root
        self._cache: dict = {}

    def chapters(self, manual: str, lang: str) -> list[dict]:
        d = self.root / manual / lang
        out = []
        for f in sorted(d.glob("*.md")) if d.is_dir() else []:
            blocks = self._blocks(f)
            title = next((b["text"] for b in blocks if b["t"] == "h" and b["level"] == 1), f.stem)
            out.append({"id": f.stem, "title": title,
                        "sections": [{"id": b["id"], "title": b["text"]} for b in blocks if b["t"] == "h" and b["level"] == 2]})
        return out

    def _blocks(self, f: pathlib.Path) -> list[dict]:
        key = (str(f), f.stat().st_mtime)
        if key not in self._cache:
            self._cache[key] = parse(f.read_text(encoding="utf-8"))
        return self._cache[key]

    def image_path(self, manual: str, src: str) -> pathlib.Path | None:
        """A screenshot of a manual; the pattern keeps the path inside docs/manuals/<manual>/images/."""
        if manual not in MANUALS or not IMAGE.fullmatch(f"![]({src})"):
            return None
        f = self.root / manual / src
        return f if f.is_file() else None

    def image_uri(self, manual: str, src: str) -> str | None:
        f = self.image_path(manual, src)
        if not f:
            return None
        key = ("img", str(f), f.stat().st_mtime)
        if key not in self._cache:
            mime = "image/png" if f.suffix == ".png" else "image/jpeg"
            self._cache[key] = f"data:{mime};base64," + base64.b64encode(f.read_bytes()).decode()
        return self._cache[key]

    def index(self, allowed=MANUALS) -> list[dict]:
        return [{"manual": m, "titles": MANUALS[m], "languages": {lang: self.chapters(m, lang) for lang in ("en", "ar") if (self.root / m / lang).is_dir()}}
                for m in MANUALS if m in allowed]

    def chapter(self, manual: str, lang: str, cid: str) -> dict | None:
        if manual not in MANUALS or lang not in ("en", "ar") or not re.fullmatch(r"[\w-]+", cid or ""):
            return None
        f = self.root / manual / lang / f"{cid}.md"
        if not f.is_file():
            return None
        blocks = [generated(b["name"], lang) if b["t"] == "gen" else b for b in self._blocks(f)]
        return {"manual": manual, "lang": lang, "id": cid, "html": to_html(blocks, lambda src: self.image_uri(manual, src)),
                "title": next((b["text"] for b in blocks if b["t"] == "h" and b["level"] == 1), cid)}

    def search(self, q: str, lang: str, allowed=MANUALS, limit: int = 30) -> list[dict]:
        words = [w for w in re.split(r"\s+", q.lower().strip()) if len(w) > 1][:6]
        if not words:
            return []
        hits = []
        for m in MANUALS:
            if m not in allowed:
                continue
            for ch in self.chapters(m, lang):
                section, ctitle = None, ch["title"]
                for b in self._blocks(self.root / m / lang / f"{ch['id']}.md"):
                    if b["t"] == "h" and b["level"] >= 2:
                        section = b
                    text = plain(b.get("text") or " ".join(b.get("items") or []) or " ".join(" ".join(r) for r in b.get("rows", [])))
                    low = text.lower()
                    if all(w in low for w in words):
                        k = low.find(words[0])
                        hits.append({"manual": m, "chapter": ch["id"], "chapter_title": ctitle, "section": section["id"] if section else None,
                                     "section_title": section["text"] if section else None,
                                     "excerpt": ("…" if k > 60 else "") + text[max(0, k - 60):k + 140] + ("…" if k + 140 < len(text) else ""),
                                     "score": (3 if b["t"] == "h" else 1) * sum(low.count(w) for w in words)})
        hits.sort(key=lambda h: -h["score"])
        seen, out = set(), []
        for h in hits:
            key = (h["manual"], h["chapter"], h["section"])
            if key not in seen:
                seen.add(key)
                out.append(h)
        return out[:limit]

    # ------------------------------------------------------------ PDF
    def pdf(self, manual: str, lang: str, version: str = "1.0") -> bytes:
        from reportlab.lib import colors
        from reportlab.lib.enums import TA_LEFT, TA_RIGHT
        from reportlab.lib.pagesizes import A4
        from reportlab.lib.styles import ParagraphStyle
        from reportlab.lib.units import mm
        from reportlab.pdfbase import pdfmetrics
        from reportlab.pdfbase.ttfonts import TTFont
        from reportlab.platypus import Image, PageBreak, Paragraph, Preformatted, SimpleDocTemplate, Spacer, Table, TableStyle

        from .report_files import FONTS, visual
        try:
            pdfmetrics.getFont("Plex")
        except KeyError:
            pdfmetrics.registerFont(TTFont("Plex", str(FONTS / "IBMPlexSansArabic-Regular.ttf"), shapable=False))
            pdfmetrics.registerFont(TTFont("Plex-Bold", str(FONTS / "IBMPlexSansArabic-Bold.ttf"), shapable=False))
        rtl = lang == "ar"
        width = A4[0] - 40 * mm
        align = TA_RIGHT if rtl else TA_LEFT
        st = {n: ParagraphStyle(n, fontName=f, fontSize=s, leading=s * 1.45, alignment=align, spaceBefore=b, spaceAfter=a, textColor=c)
              for n, f, s, b, a, c in (("body", "Plex", 10, 0, 5, colors.black), ("h1", "Plex-Bold", 20, 0, 10, colors.HexColor("#123a6b")),
                                       ("h2", "Plex-Bold", 14, 10, 5, colors.HexColor("#123a6b")), ("h3", "Plex-Bold", 11.5, 8, 4, colors.black),
                                       ("note", "Plex", 9.5, 4, 6, colors.HexColor("#3d4b5c")), ("cell", "Plex", 8.5, 0, 0, colors.black),
                                       ("cellh", "Plex-Bold", 8.5, 0, 0, colors.black), ("title", "Plex-Bold", 28, 60, 14, colors.HexColor("#123a6b")))}

        def para(text, style="body", width_=width):
            """Arabic: wrap the logical text first, then each line in display order (report_files.visual)."""
            t = plain(text)
            if not rtl:
                esc = html.escape(t)
                esc = re.sub(r"`([^`]+)`", r'<font name="Courier">\1</font>', esc)
                return Paragraph(esc, st[style])
            from reportlab.lib.utils import simpleSplit
            s = st[style]
            lines = simpleSplit(t, s.fontName, s.fontSize, width_ - 4)
            return Paragraph("<br/>".join(html.escape(visual(line, True)) for line in lines), s)

        story = [Spacer(1, 40 * mm), para(MANUALS[manual][lang], "title"), para(f"Opcare Data Acquisition Platform {version}", "h3"),
                 para("Opcare Smart Services · www.opcareservices.com", "body"), PageBreak()]
        toc = [para("المحتويات" if rtl else "Contents", "h1")]
        for n, ch in enumerate(self.chapters(manual, lang), 1):
            toc.append(para(f"{n}. {ch['title']}", "body"))
        story += toc + [PageBreak()]
        for ch in self.chapters(manual, lang):
            for b in self._blocks(self.root / manual / lang / f"{ch['id']}.md"):
                if b["t"] == "gen":
                    b = generated(b["name"], lang)
                if b["t"] == "h":
                    story.append(para(b["text"], f"h{min(3, b['level'])}"))
                elif b["t"] == "p":
                    story.append(para(b["text"]))
                elif b["t"] == "note":
                    story.append(Table([[para(b["text"], "note", width - 10 * mm)]], colWidths=[width],
                                       style=TableStyle([("BACKGROUND", (0, 0), (-1, -1), colors.HexColor("#fff4e5" if b["kind"] == "warning" else "#eef4fb")),
                                                         ("BOX", (0, 0), (-1, -1), 0.5, colors.HexColor("#c9d6e6")), ("LEFTPADDING", (0, 0), (-1, -1), 8),
                                                         ("RIGHTPADDING", (0, 0), (-1, -1), 8)])))
                    story.append(Spacer(1, 4))
                elif b["t"] == "list":
                    for k, it in enumerate(b["items"], 1):
                        mark = f"{k}." if b["ordered"] else "•"
                        story.append(para(f"{mark} {it}", "body"))  # logical order: visual() puts the mark on the right in Arabic
                elif b["t"] == "img":
                    f = self.image_path(manual, b["src"])
                    if f:
                        from reportlab.lib.utils import ImageReader
                        iw, ih = ImageReader(str(f)).getSize()
                        scale = min(width / iw, 120 * mm / ih)               # a phone screenshot stays a phone's height
                        story.append(Image(str(f), width=iw * scale, height=ih * scale, hAlign="RIGHT" if rtl else "LEFT"))
                        story.append(para(b["alt"], "note"))
                elif b["t"] == "code":
                    story.append(Preformatted(b["text"], ParagraphStyle("code", fontName="Courier", fontSize=8, leading=10, backColor=colors.HexColor("#f4f6f8"))))
                    story.append(Spacer(1, 5))
                elif b["t"] == "table" and b["head"]:
                    n = len(b["head"])
                    cw = width / n
                    data = [[para(c, "cellh", cw) for c in b["head"]]] + [[para(c, "cell", cw) for c in (r + [""] * n)[:n]] for r in b["rows"]]
                    if rtl:
                        data = [list(reversed(r)) for r in data]
                    story.append(Table(data, colWidths=[cw] * n, repeatRows=1,
                                       style=TableStyle([("GRID", (0, 0), (-1, -1), 0.4, colors.HexColor("#c9d6e6")),
                                                         ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#eef4fb")), ("VALIGN", (0, 0), (-1, -1), "TOP")])))
                    story.append(Spacer(1, 6))
            story.append(PageBreak())

        def footer(canvas, doc):
            canvas.saveState()
            canvas.setFont("Plex", 8)
            canvas.setFillColor(colors.HexColor("#667085"))
            canvas.drawString(20 * mm, 10 * mm, f"Opcare DAQ {version} — {MANUALS[manual]['en']}")
            canvas.drawRightString(A4[0] - 20 * mm, 10 * mm, str(doc.page))
            canvas.restoreState()
        buf = io.BytesIO()
        SimpleDocTemplate(buf, pagesize=A4, leftMargin=20 * mm, rightMargin=20 * mm, topMargin=18 * mm, bottomMargin=18 * mm,
                          title=MANUALS[manual]["en"], author="Opcare Smart Services").build(story, onFirstPage=footer, onLaterPages=footer)
        return buf.getvalue()


def to_html(blocks: list[dict], image=None) -> str:
    """image(src) -> a data: URI for a screenshot, or None (then only its caption is shown)."""
    out = []
    for b in blocks:
        t = b["t"]
        if t == "h":
            out.append(f'<h{b["level"]} id="{b["id"]}">{inline(b["text"])}</h{b["level"]}>')
        elif t == "p":
            out.append(f"<p>{inline(b['text'])}</p>")
        elif t == "note":
            out.append(f'<aside class="doc-{b["kind"]}">{inline(b["text"])}</aside>')
        elif t == "img":
            uri = image(b["src"]) if image else None
            pic = f'<img src="{uri}" alt="{html.escape(b["alt"])}" loading="lazy">' if uri else ""
            out.append(f'<figure class="doc-figure">{pic}<figcaption>{html.escape(b["alt"])}</figcaption></figure>')
        elif t == "code":
            out.append(f"<pre><code>{html.escape(b['text'])}</code></pre>")
        elif t == "list":
            tag = "ol" if b["ordered"] else "ul"
            out.append(f"<{tag}>" + "".join(f"<li>{inline(x)}</li>" for x in b["items"]) + f"</{tag}>")
        elif t == "table":
            head = "".join(f"<th>{inline(c)}</th>" for c in b["head"])
            rows = "".join("<tr>" + "".join(f"<td>{inline(c)}</td>" for c in r) + "</tr>" for r in b["rows"])
            out.append(f'<div class="doc-table"><table><thead><tr>{head}</tr></thead><tbody>{rows}</tbody></table></div>')
    return "\n".join(out)
