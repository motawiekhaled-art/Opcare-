"""Report files (roadmap 2.4): PDF and Excel, in Arabic or English, from a computed report (reports.py).

PDF: ReportLab (BSD) and IBM Plex Sans Arabic (SIL Open Font Licence,
fonts/OFL-IBM-Plex.txt), which has Latin and Arabic letters, so mixed lines like «فيلا C-012: 5,230 kWh» need no
font switching. Arabic is written into the PDF as it is drawn: each word in its joined letter forms (shape()), letters
reversed, words and runs of a line in display order (visual(), the Unicode bidi algorithm simplified for report text).
So the PDF looks the same in every reader and with every ReportLab version. Excel: XlsxWriter (BSD), numbers kept
as numbers so finance can add them up; the sheet runs right to left in Arabic.

The libraries are imported when a file is made: without them the web page and the JSON still work, and the API
answers 501 with what to install.
"""
from __future__ import annotations

import io
import pathlib
import re
from datetime import datetime

FONTS = pathlib.Path(__file__).with_name("fonts")
LOGO = FONTS / "opcare-logo.png"                                # Opcare Smart Services' logo, on every PDF
LOGO_ASPECT = 880 / 301


def logo_flowable(width_mm: float = 38, rtl: bool = False):
    """The Opcare logo for the top of a ReportLab story (start side: left, or right in Arabic); a spacer if missing."""
    from reportlab.lib.units import mm
    from reportlab.platypus import Image, Spacer
    if not LOGO.exists():
        return Spacer(1, 1)
    img = Image(str(LOGO), width=width_mm * mm, height=width_mm * mm / LOGO_ASPECT)
    img.hAlign = "RIGHT" if rtl else "LEFT"
    return img
PRIO_COLORS = {"critical": "#C0392B", "high": "#E67E22", "medium": "#D4AC0D", "low": "#2E86C1"}
WORDS = {
    "en": {"period": "Period", "generated": "Generated", "total": "Total", "alarms": "Alarms",
           "critical": "Critical", "high": "High", "medium": "Medium", "low": "Low", "all": "All", "top": "Most frequent",
           "times": "Times", "ack": "Average time to acknowledge", "standing": "Still active at the end", "min": "min",
           "nothing": "Nothing in this period.", "opened": "Opened", "closed": "Closed", "open_end": "Open at the end",
           "job": "Job", "asset": "Asset", "state": "State", "by": "By", "reading": "Reading", "value": "Value", "when": "When",
           "no_data": "no data", "site": "Site", "pilot": "Uptime and use", "uptime": "Uptime", "platform_up": "Platform running",
           "downtime": "Down or without data", "people": "People who used it", "days_used": "Days used", "outages": "Outages",
           "kind_down": "platform not running", "kind_no_data": "no data arriving", "kind_sources": "sources disconnected", "target": "target",
           "scope1": "Scope 1 (fuel, vehicles, refrigerants)", "scope2l": "Scope 2, location-based (electricity)", "scope2m": "Scope 2, market-based",
           "scope12": "Scopes 1 + 2", "scope3": "Scope 3 (residents' homes, reported apart)", "t_co2e": "t CO2e", "source": "Source",
           "activity": "Activity", "intensity": "Intensity", "avoided": "Memo (not subtracted)", "gwp": "GWP", "incomplete": "Some data is missing for the period.", "memo_kyoto": "memo, not a Kyoto gas",
           "pm_compliance": "Planned maintenance done on time", "pm_due": "Due in the period", "on_time": "On time", "late": "Late", "overdue": "Overdue",
           "wo_opened": "Work orders opened", "wo_done": "Closed in the platform", "breakdowns": "Breakdowns", "covered": "With a work order",
           "mttr": "MTTR (mean time to repair)", "mtbf": "MTBF (mean time between failures)", "bd_downtime": "Downtime from breakdowns", "h": "h",
           "line": "Line", "wo_mttr": "Mean time to close a corrective work order", "due": "Due", "status": "Status"},
    "ar": {"period": "الفترة", "generated": "أُعدّ في", "total": "الإجمالي", "alarms": "الإنذارات",
           "critical": "حرج", "high": "عالي", "medium": "متوسط", "low": "منخفض", "all": "الكل", "top": "الأكثر تكرارًا",
           "times": "مرات", "ack": "متوسط زمن الإقرار", "standing": "ما زالت نشطة في النهاية", "min": "دقيقة",
           "nothing": "لا شيء في هذه الفترة.", "opened": "فُتحت", "closed": "أُغلقت", "open_end": "مفتوحة في النهاية",
           "job": "أمر العمل", "asset": "الأصل", "state": "الحالة", "by": "بواسطة", "reading": "القراءة", "value": "القيمة", "when": "الوقت",
           "no_data": "لا توجد بيانات", "site": "الموقع", "pilot": "الإتاحة والاستخدام", "uptime": "نسبة الإتاحة", "platform_up": "المنصة تعمل",
           "downtime": "متوقفة أو بدون بيانات", "people": "من استخدمها", "days_used": "أيام الاستخدام", "outages": "الانقطاعات",
           "kind_down": "المنصة لا تعمل", "kind_no_data": "لا تصل بيانات", "kind_sources": "مصادر غير متصلة", "target": "المستهدف",
           "scope1": "النطاق 1 (وقود ومركبات ووسائط تبريد)", "scope2l": "النطاق 2، حسب الموقع (الكهرباء)", "scope2m": "النطاق 2، حسب السوق",
           "scope12": "النطاقان 1 و2", "scope3": "النطاق 3 (منازل السكان، منفصل)", "t_co2e": "طن مكافئ ثاني أكسيد الكربون", "source": "المصدر",
           "activity": "النشاط", "intensity": "الكثافة", "avoided": "للعلم (لا يُخصم)", "gwp": "إمكانية الاحترار", "incomplete": "بعض البيانات ناقصة لهذه الفترة.", "memo_kyoto": "للعلم، ليس من غازات كيوتو",
           "pm_compliance": "الصيانة المخططة المنفذة في موعدها", "pm_due": "مستحقة في الفترة", "on_time": "في موعدها", "late": "متأخرة", "overdue": "متجاوزة الموعد",
           "wo_opened": "أوامر عمل فُتحت", "wo_done": "أُغلقت على المنصة", "breakdowns": "الأعطال", "covered": "لها أمر عمل",
           "mttr": "متوسط زمن الإصلاح (MTTR)", "mtbf": "متوسط الزمن بين الأعطال (MTBF)", "bd_downtime": "زمن التوقف بسبب الأعطال", "h": "ساعة",
           "line": "الخط", "wo_mttr": "متوسط زمن إغلاق أمر عمل تصحيحي", "due": "الاستحقاق", "status": "الحالة"},
}
STATUS_AR = {"on_time": "في موعدها", "late": "متأخرة", "overdue": "متجاوزة الموعد", "missed": "ملغاة"}
STATE_AR = {"requested": "مطلوب (بانتظار المخطط)", "open": "مفتوح", "in_progress": "قيد التنفيذ", "done": "منتهٍ", "cancelled": "ملغى"}

AR = re.compile(r"[؀-ۿݐ-ݿࢠ-ࣿﭐ-﷿ﹰ-﻿]")
LTR = re.compile(r"[A-Za-z0-9]")
AR_SPLIT = re.compile(AR.pattern + r"+|[^" + AR.pattern[1:-1] + r"]+")

# Arabic letters in their joined forms (Unicode presentation forms): (isolated, final, initial, medial); None where a
# letter does not join the next one. The PDF draws these glyphs as they are, so the letters join in every PDF reader
# and with every ReportLab version (ReportLab's own HarfBuzz shaping depends on its version: a reader saw separate
# letters written left to right).
FORMS = {
    "ء": ("ﺀ", None, None, None), "آ": ("ﺁ", "ﺂ", None, None), "أ": ("ﺃ", "ﺄ", None, None),
    "ؤ": ("ﺅ", "ﺆ", None, None), "إ": ("ﺇ", "ﺈ", None, None), "ئ": ("ﺉ", "ﺊ", "ﺋ", "ﺌ"),
    "ا": ("ﺍ", "ﺎ", None, None), "ب": ("ﺏ", "ﺐ", "ﺑ", "ﺒ"), "ة": ("ﺓ", "ﺔ", None, None),
    "ت": ("ﺕ", "ﺖ", "ﺗ", "ﺘ"), "ث": ("ﺙ", "ﺚ", "ﺛ", "ﺜ"), "ج": ("ﺝ", "ﺞ", "ﺟ", "ﺠ"),
    "ح": ("ﺡ", "ﺢ", "ﺣ", "ﺤ"), "خ": ("ﺥ", "ﺦ", "ﺧ", "ﺨ"), "د": ("ﺩ", "ﺪ", None, None),
    "ذ": ("ﺫ", "ﺬ", None, None), "ر": ("ﺭ", "ﺮ", None, None), "ز": ("ﺯ", "ﺰ", None, None),
    "س": ("ﺱ", "ﺲ", "ﺳ", "ﺴ"), "ش": ("ﺵ", "ﺶ", "ﺷ", "ﺸ"), "ص": ("ﺹ", "ﺺ", "ﺻ", "ﺼ"),
    "ض": ("ﺽ", "ﺾ", "ﺿ", "ﻀ"), "ط": ("ﻁ", "ﻂ", "ﻃ", "ﻄ"), "ظ": ("ﻅ", "ﻆ", "ﻇ", "ﻈ"),
    "ع": ("ﻉ", "ﻊ", "ﻋ", "ﻌ"), "غ": ("ﻍ", "ﻎ", "ﻏ", "ﻐ"), "ف": ("ﻑ", "ﻒ", "ﻓ", "ﻔ"),
    "ق": ("ﻕ", "ﻖ", "ﻗ", "ﻘ"), "ك": ("ﻙ", "ﻚ", "ﻛ", "ﻜ"), "ل": ("ﻝ", "ﻞ", "ﻟ", "ﻠ"),
    "م": ("ﻡ", "ﻢ", "ﻣ", "ﻤ"), "ن": ("ﻥ", "ﻦ", "ﻧ", "ﻨ"), "ه": ("ﻩ", "ﻪ", "ﻫ", "ﻬ"),
    "و": ("ﻭ", "ﻮ", None, None), "ى": ("ﻯ", "ﻰ", None, None), "ي": ("ﻱ", "ﻲ", "ﻳ", "ﻴ"),
    "ـ": ("ـ", "ـ", "ـ", "ـ"),
}
LAM_ALEF = {"آ": ("ﻵ", "ﻶ"), "أ": ("ﻷ", "ﻸ"), "إ": ("ﻹ", "ﻺ"), "ا": ("ﻻ", "ﻼ")}   # isolated, final
MARKS = re.compile("[ً-ٰٟ]")            # short vowels and tanween: left out of report text
MIRROR = str.maketrans("()[]{}<>«»", ")(][}{><»«")


def _joins_next(c: str) -> bool:
    return c in FORMS and FORMS[c][2] is not None


def shape(word: str) -> str:
    """An Arabic word in joined letter forms, still in reading order."""
    w = MARKS.sub("", word)
    out: list[str] = []
    i, prev_joins = 0, False
    while i < len(w):
        c = w[i]
        if c not in FORMS:
            out.append(c)
            i, prev_joins = i + 1, False
            continue
        if c == "ل" and i + 1 < len(w) and w[i + 1] in LAM_ALEF:      # lam-alef is one ligature, which joins only before it
            out.append(LAM_ALEF[w[i + 1]][1 if prev_joins else 0])
            i, prev_joins = i + 2, False
            continue
        nxt = w[i + 1] if i + 1 < len(w) else ""
        next_joins = _joins_next(c) and nxt in FORMS and (FORMS[nxt][1] is not None or nxt == "ل")    # hamza joins nothing
        iso, fin, ini, med = FORMS[c]
        out.append(med if prev_joins and next_joins else fin if prev_joins else ini if next_joins else iso)
        i, prev_joins = i + 1, next_joins
    return "".join(out)


def rtl_word(word: str) -> str:
    """An Arabic word as drawn from left to right: joined forms, letters reversed, brackets mirrored."""
    return shape(word)[::-1].translate(MIRROR)


def pick(obj: dict, key: str, lang: str) -> str:
    return str((lang == "ar" and obj.get(f"{key}_ar")) or obj.get(key) or "")


def fmt(v, decimals: int | None = None) -> str:
    if v is None:
        return "—"
    if isinstance(v, bool):
        return "1" if v else "0"
    if isinstance(v, (int, float)):
        d = 0 if decimals is None and float(v).is_integer() else (2 if decimals is None else decimals)
        return f"{v:,.{d}f}"
    return str(v)


def visual(text: str, rtl: bool) -> str:
    """Words and runs of a line in display order, left to right (Arabic words joined and reversed by rtl_word()).
    Arabic runs read right to left, runs of Latin letters and digits keep their order; spaces and punctuation between
    two Latin runs belong to them, elsewhere they follow the paragraph."""
    if not AR.search(text):
        return text
    toks = [part for t in re.findall(r"[،؛؟]|[^\s،؛؟]+|\s+", text)
            # a Latin word joined to an Arabic letter ("وOPC", "لـ Modbus") is two runs, so the Latin keeps its order
            for part in (AR_SPLIT.findall(t) if AR.search(t) and LTR.search(t) else [t])]
    kinds = ["R" if AR.search(t) else "L" if LTR.search(t) else "N" for t in toks]
    for i, k in enumerate(kinds):
        if k == "N":
            prev = next((kinds[j] for j in range(i - 1, -1, -1) if kinds[j] != "N"), None)
            nxt = next((kinds[j] for j in range(i + 1, len(kinds)) if kinds[j] != "N"), None)
            kinds[i] = "L" if prev == "L" and nxt == "L" else ("R" if rtl else "L")
    runs: list[list] = []
    for k, t in zip(kinds, toks):
        if runs and runs[-1][0] == k:
            runs[-1][1].append(t)
        else:
            runs.append([k, [t]])
    order = reversed(runs) if rtl else runs
    return "".join("".join(t) if k == "L" else "".join(rtl_word(w) for w in reversed(t)) for k, t in order)


# ---------------------------------------------------------------------------------------------------------- PDF
def rtl_markup(text: str, font: str, size: float, width: float) -> str:
    """Arabic text for a ReportLab Paragraph of the given width (points): wrapped in reading order first, then each line
    laid out right to left; visual() works a line at a time, so letting ReportLab wrap the laid-out text would put the
    lines in the wrong order."""
    from reportlab.pdfbase.pdfmetrics import stringWidth
    lines, cur = [], ""
    for w in str(text).split():
        t = f"{cur} {w}".strip()
        if cur and stringWidth(visual(t, True), font, size) > width - 2:
            lines.append(cur)
            cur = w
        else:
            cur = t
    lines.append(cur)
    return "<br/>".join(visual(x, True).replace("&", "&amp;").replace("<", "&lt;") for x in lines)


def pdf(report: dict, lang: str = "en") -> bytes:
    try:
        from reportlab.lib.pagesizes import A4
        from reportlab.pdfbase import pdfmetrics
        from reportlab.pdfbase.ttfonts import TTFont
        from reportlab.pdfgen import canvas
    except ImportError as exc:                                       # pragma: no cover
        raise RuntimeError(f"PDF reports need reportlab (pip install reportlab): {exc}") from None
    if "Plex" not in pdfmetrics.getRegisteredFontNames():
        pdfmetrics.registerFont(TTFont("Plex", str(FONTS / "IBMPlexSansArabic-Regular.ttf"), shapable=False))
        pdfmetrics.registerFont(TTFont("Plex-Bold", str(FONTS / "IBMPlexSansArabic-Bold.ttf"), shapable=False))
        # shapable=False: visual() gives the glyphs joined and in drawing order already; ReportLab 5 would shape again
    W = WORDS[lang]
    rtl = lang == "ar"
    PW, PH = A4
    M = 40
    buf = io.BytesIO()
    c = canvas.Canvas(buf, pagesize=A4, pageCompression=1)
    c.setTitle(pick(report, "name", lang))
    c.setAuthor("Opcare DAQ")
    y = PH - M

    def width(text, font, size):
        return pdfmetrics.stringWidth(text, font, size)

    def text(x, yy, s, size=10, bold=False, align="start", color="#1B2631"):
        """x is where the text starts (align start: the right end of the text in Arabic) or ends (end); left, right and
        center are absolute."""
        font = "Plex-Bold" if bold else "Plex"
        c.setFont(font, size)
        c.setFillColor(color)
        s = visual(str(s), rtl)
        side = {"start": "right" if rtl else "left", "end": "left" if rtl else "right"}.get(align, align)
        if side == "center":
            c.drawCentredString(x, yy, s)
        elif side == "left":
            c.drawString(x, yy, s)
        else:
            c.drawRightString(x, yy, s)

    def fit(s, size, w, bold=False):
        """Shorten a cell's text to its width."""
        s, font = str(s), "Plex-Bold" if bold else "Plex"
        if width(s, font, size) <= w:
            return s
        while s and width(s + "…", font, size) > w:
            s = s[:-1]
        return s + "…"

    def X(x):                                                   # a position from the start edge
        return PW - x if rtl else x

    def header():
        nonlocal y
        lw, lh = 102, 102 / LOGO_ASPECT                         # the Opcare logo at the end of the header
        if LOGO.exists():
            c.drawImage(str(LOGO), (M if rtl else PW - M - lw), PH - 26 - lh, lw, lh, mask="auto")
        else:
            text(X(PW - M), PH - 34, "Opcare", 11, True, "end", "#0B1F4D")
        text(X(M), PH - 34, pick(report, "name", lang), 17, True, "start", "#0B1F4D")
        text(X(M), PH - 54, f"{pick(report, 'site', lang)} · {W['period']}: {pick(report['period'], 'label', lang)}", 10, False, "start", "#5B6B7B")
        c.setStrokeColor("#0A6FC2")
        c.setLineWidth(1.2)
        c.line(M, PH - 66, PW - M, PH - 66)
        y = PH - 70 - 26

    def footer():
        c.setFont("Plex", 8)
        text(X(M), 22, f"{W['generated']}: {pick(report, 'generated_label', lang)}", 8, False, "start", "#5B6B7B")

    def need(h):
        if y - h < 50:
            footer()
            c.showPage()
            header()

    def title(s):
        nonlocal y
        need(40)
        text(X(M), y, s, 13, True)
        c.setStrokeColor("#D5DBE1")
        c.line(M, y - 6, PW - M, y - 6)
        y -= 24

    def table(cols, rows, total=None, widths=None):
        """cols: [(header, align)]; rows: lists of strings. Column 0 at the start edge."""
        nonlocal y
        n = len(cols)
        avail = PW - 2 * M
        first = 0.4 if n <= 3 else 0.28
        widths = widths or ([avail * first] + [avail * (1 - first) / (n - 1)] * (n - 1) if n > 1 else [avail])
        def line(vals, bold=False, fill=None):
            nonlocal y
            need(18)
            if fill:
                c.setFillColor(fill)
                c.rect(M, y - 5, avail, 16, stroke=0, fill=1)
            x = M
            for i, v in enumerate(vals):
                w = widths[i]
                s = fit(v, 8.5, w - 8, bold)
                left = PW - x - w if rtl else x                    # columns run from the start edge
                # text from the start edge of its cell; numbers at the far edge, so that columns of figures line up
                if cols[i][1] == "num":
                    text(left + 4, y, s, 8.5, bold, "left") if rtl else text(left + w - 4, y, s, 8.5, bold, "right")
                else:
                    text(left + w - 4, y, s, 8.5, bold, "right") if rtl else text(left + 4, y, s, 8.5, bold, "left")
                x += w
            y -= 16
        line([h for h, _ in cols], True, "#EEF2F7")
        for r in rows:
            line(r)
        if total:
            line(total, True, "#F6F8FA")
        y -= 8

    header()
    for sec in report["sections"]:
        t = sec["type"]
        title(pick(sec, "title", lang) or W.get(t, t))
        if t == "figures":
            items = sec["items"]
            per = 3
            tile_w = (PW - 2 * M - (per - 1) * 10) / per
            for i in range(0, len(items), per):
                need(58)
                for j, it in enumerate(items[i:i + per]):
                    x0 = M + j * (tile_w + 10)
                    left = PW - x0 - tile_w if rtl else x0
                    c.setStrokeColor("#D5DBE1")
                    c.setFillColor("#FFFFFF")
                    c.roundRect(left, y - 40, tile_w, 50, 4, stroke=1, fill=1)
                    start = left + tile_w - 8 if rtl else left + 8
                    text(start, y - 2, fit(pick(it, "label", lang), 8, tile_w - 16), 8, False, "start", "#5B6B7B")
                    val = f"{fmt(it['value'], it.get('decimals'))} {it.get('unit') or ''}".strip() if it["value"] is not None else W["no_data"]
                    text(start, y - 28, val, 16 if it["value"] is not None else 11, it["value"] is not None, "start", "#1B2631" if it["value"] is not None else "#8A96A3")
                y -= 60
        elif t == "table":
            cols = [(W["asset"], "text")] + [(f"{pick(col, 'label', lang)}{' (' + col['unit'] + ')' if col.get('unit') else ''}", "num") for col in sec["columns"]]
            rows = [[pick(r, "name", lang)] + [fmt(v, col.get("decimals")) for v, col in zip(r["values"], sec["columns"])] for r in sec["rows"]]
            total = [W["total"]] + [fmt(v, col.get("decimals")) if v is not None else "" for v, col in zip(sec["total"], sec["columns"])] if sec.get("total") else None
            if rows:
                table(cols, rows, total)
            else:
                need(20)
                text(X(M), y, W["nothing"], 9)
                y -= 20
        elif t == "alarms":
            bp = sec["by_priority"]
            table([(W[p], "num") for p in ("critical", "high", "medium", "low")] + [(W["all"], "num")],
                  [[fmt(bp.get(p, 0)) for p in ("critical", "high", "medium", "low")] + [fmt(sec["total"])]],
                  widths=[(PW - 2 * M) / 5] * 5)
            need(34)
            ack = f"{fmt(sec['mean_ack_min'], 1)} {W['min']}" if sec.get("mean_ack_min") is not None else "—"
            text(X(M), y, f"{W['ack']}: {ack} · {W['standing']}: {fmt(sec.get('standing', 0))}", 9)
            y -= 20
            if sec["top"]:
                text(X(M), y, W["top"], 10, True)
                y -= 16
                table([(W["alarms"], "text"), (W["times"], "num")], [[pick(a, "message", lang), fmt(a["count"])] for a in sec["top"]],
                      widths=[(PW - 2 * M) * 0.8, (PW - 2 * M) * 0.2])
        elif t == "workorders":
            table([(W["opened"], "num"), (W["closed"], "num"), (W["open_end"], "num")],
                  [[fmt(sec["opened"]), fmt(sec["closed"]), fmt(sec["open_at_end"])]], widths=[(PW - 2 * M) / 3] * 3)
            if sec["items"]:
                table([(W["job"], "text"), (W["asset"], "text"), (W["state"], "text"), (W["by"], "text")],
                      [[f"#{w['wo_id']} {w['title']}", pick(w, "asset_name", lang), STATE_AR.get(w["state"], w["state"]) if rtl else w["state"].replace("_", " "),
                        w.get("assignee") or ""] for w in sec["items"]],
                      widths=[(PW - 2 * M) * 0.42, (PW - 2 * M) * 0.26, (PW - 2 * M) * 0.14, (PW - 2 * M) * 0.18])
        elif t == "maintenance":
            pm, wo, rl = sec.get("pm"), sec.get("work_orders") or {}, sec.get("reliability") or {}
            if not pm:
                need(20)
                text(X(M), y, W["nothing"], 9)
                y -= 20
            else:
                pc = lambda v: "—" if v is None else f"{fmt(100 * v, 1)} %"                     # noqa: E731
                rows_ = [[W["pm_compliance"], f"{pc(pm['compliance'])} ({fmt(pm['on_time'])} / {fmt(pm['due'])})"],
                         [W["late"] + " · " + W["overdue"], f"{fmt(pm['late'])} · {fmt(pm['overdue'])}"],
                         [W["wo_opened"], fmt(wo.get("opened"))], [W["wo_done"], f"{fmt(wo.get('done'))} ({pc(wo.get('closed_in_platform'))})"],
                         [W["breakdowns"], f"{fmt(rl.get('breakdowns'))} · {W['covered']} {fmt(rl.get('covered'))}"],
                         [W["bd_downtime"], f"{fmt(rl.get('downtime_min'), 0)} {W['min']}"],
                         [W["mttr"], f"{fmt(rl.get('mttr_min'), 1)} {W['min']}" if rl.get("mttr_min") is not None else "—"],
                         [W["mtbf"], f"{fmt(rl.get('mtbf_h'), 1)} {W['h']}" if rl.get("mtbf_h") is not None else "—"],
                         [W["wo_mttr"], f"{fmt(rl.get('wo_mttr_h'), 1)} {W['h']}" if rl.get("wo_mttr_h") is not None else "—"]]
                table([(W["value"], "text"), ("", "text")], rows_, widths=[(PW - 2 * M) * 0.6, (PW - 2 * M) * 0.4])
                if rl.get("lines"):
                    table([(W["line"], "text"), (W["breakdowns"], "num"), (W["mttr"], "num"), (W["mtbf"], "num")],
                          [[pick(x, "name", lang), fmt(x["breakdowns"]), fmt(x["mttr_min"], 1), fmt(x["mtbf_h"], 1)] for x in rl["lines"]],
                          widths=[(PW - 2 * M) * 0.4, (PW - 2 * M) * 0.2, (PW - 2 * M) * 0.2, (PW - 2 * M) * 0.2])
                if sec.get("pm_late"):
                    table([(W["job"], "text"), (W["asset"], "text"), (W["due"], "text"), (W["status"], "text")],
                          [[f"#{r['wo_id']} {(r.get('title_ar') if rtl else None) or r['title']}", pick(r, "asset_name", lang), r["due"][:10],
                            STATUS_AR.get(r["status"]) if rtl else r["status"].replace("_", " ")] for r in sec["pm_late"]],
                          widths=[(PW - 2 * M) * 0.44, (PW - 2 * M) * 0.26, (PW - 2 * M) * 0.14, (PW - 2 * M) * 0.16])
        elif t == "carbon":
            tt = sec.get("totals")
            if not tt:
                need(20)
                text(X(M), y, W["nothing"], 9)
                y -= 20
            else:
                rows_ = [[W["scope1"], fmt(tt["scope1"], 2)], [W["scope2l"], fmt(tt["scope2_location"], 2)], [W["scope2m"], fmt(tt["scope2_market"], 2)],
                         [W["scope12"], fmt(tt["scope12"], 2)], [W["scope3"], fmt(tt["scope3"], 2)]]
                if sec.get("intensity") and tt.get("intensity") is not None:
                    rows_.append([f"{W['intensity']}: {pick(sec['intensity'], 'label', lang)}", fmt(tt["intensity"], 3)])
                table([(W["source"], "text"), (W["t_co2e"], "num")], rows_, widths=[(PW - 2 * M) * 0.7, (PW - 2 * M) * 0.3])
                if sec["sources"]:
                    table([(W["source"], "text"), (W["activity"], "num"), (W["t_co2e"], "num")],
                          [[pick(x, "name", lang) + ("" if x.get("kyoto", True) else f" ({W['memo_kyoto']})"), f"{fmt(x['activity'], 0)} {x['unit'] or ''}".strip(), fmt(x["co2e_t"], 2)]
                           for x in sec["sources"][:10]],
                          widths=[(PW - 2 * M) * 0.55, (PW - 2 * M) * 0.25, (PW - 2 * M) * 0.2])
                for m in sec.get("memo") or []:
                    need(16)
                    text(X(M), y, f"{W['avoided']}: {pick(m, 'label', lang)} {fmt(m['co2e_t'], 2)} {W['t_co2e']}", 9)
                    y -= 16
                need(16)
                text(X(M), y, f"{W['gwp']}: IPCC {sec['gwp']}" + ("" if sec.get("complete", True) else f" · {W['incomplete']}"), 8)
                y -= 16
        elif t == "pilot":
            pct = lambda v: f"{v:.2f} %" if v is not None else "—"            # noqa: E731
            table([(W["uptime"], "num"), (W["platform_up"], "num"), (W["downtime"], "num"), (W["days_used"], "num")],
                  [[f"{pct(sec['uptime'])} ({W['target']} {sec['target']:g} %)", pct(sec["platform_up"]), f"{sec['downtime_minutes']} {W['min']}",
                    str(sec["days_used"])]], widths=[(PW - 2 * M) * 0.34, (PW - 2 * M) * 0.22, (PW - 2 * M) * 0.24, (PW - 2 * M) * 0.2])
            need(20)
            text(X(M), y, f"{W['people']}: {', '.join(sec['people']) or '—'}", 9)
            y -= 18
            if sec["outages"]:
                table([(W["outages"], "text"), (W["min"], "num")],
                      [[f"{o.get('local') or o['start'][:16]} · {W['kind_' + o['kind']]}", str(o["minutes"])] for o in sec["outages"]],
                      widths=[(PW - 2 * M) * 0.8, (PW - 2 * M) * 0.2])
        elif t == "readings":
            if sec["items"]:
                table([(W["asset"], "text"), (W["reading"], "text"), (W["value"], "num"), (W["when"], "text"), (W["by"], "text")],
                      [[pick(r, "asset_name", lang), pick(r, "label", lang), f"{fmt(r['value'])} {r.get('unit') or ''}".strip(), r["time_label"], r.get("by") or ""]
                       for r in sec["items"]],
                      widths=[(PW - 2 * M) * 0.28, (PW - 2 * M) * 0.22, (PW - 2 * M) * 0.18, (PW - 2 * M) * 0.16, (PW - 2 * M) * 0.16])
            else:
                need(20)
                text(X(M), y, W["nothing"], 9)
                y -= 20
    footer()
    c.save()
    return buf.getvalue()


# --------------------------------------------------------------------------------------------------------- Excel
def xlsx(report: dict, lang: str = "en") -> bytes:
    try:
        import xlsxwriter
    except ImportError as exc:                                       # pragma: no cover
        raise RuntimeError(f"Excel reports need xlsxwriter (pip install xlsxwriter): {exc}") from None
    W = WORDS[lang]
    buf = io.BytesIO()
    wb = xlsxwriter.Workbook(buf, {"in_memory": True})
    wb.set_properties({"title": pick(report, "name", lang), "author": "Opcare DAQ"})
    ws = wb.add_worksheet((pick(report, "name", lang) or "Report")[:31].translate(str.maketrans("[]:*?/\\", "       ")))
    if lang == "ar":
        ws.right_to_left()
    font = "IBM Plex Sans Arabic" if lang == "ar" else "Calibri"
    f_title = wb.add_format({"bold": True, "font_size": 15, "font_name": font, "font_color": "#0B3D91"})
    f_sub = wb.add_format({"font_color": "#5B6B7B", "font_name": font})
    f_h = wb.add_format({"bold": True, "bg_color": "#EEF2F7", "border": 1, "border_color": "#D5DBE1", "font_name": font})
    f_sec = wb.add_format({"bold": True, "font_size": 12, "font_name": font})
    f_txt = wb.add_format({"font_name": font, "border": 1, "border_color": "#EEF2F7"})
    f_tot = wb.add_format({"bold": True, "font_name": font, "bg_color": "#F6F8FA", "border": 1, "border_color": "#D5DBE1"})
    nums: dict[tuple, object] = {}

    def nf(decimals, bold=False):
        d = 2 if decimals is None else decimals
        key = (d, bold)
        if key not in nums:
            nums[key] = wb.add_format({"num_format": "#,##0" + ("." + "0" * d if d else ""), "font_name": font, "border": 1,
                                       "border_color": "#EEF2F7", "bold": bold, **({"bg_color": "#F6F8FA"} if bold else {})})
        return nums[key]

    ws.set_column(0, 0, 38)
    ws.set_column(1, 8, 16)
    ws.write(0, 0, pick(report, "name", lang), f_title)
    ws.write(1, 0, f"{pick(report, 'site', lang)} · {W['period']}: {pick(report['period'], 'label', lang)}", f_sub)
    ws.write(2, 0, f"{W['generated']}: {pick(report, 'generated_label', lang)}", f_sub)
    r = 4
    for sec in report["sections"]:
        t = sec["type"]
        ws.write(r, 0, pick(sec, "title", lang) or W.get(t, t), f_sec)
        r += 1
        if t == "figures":
            for it in sec["items"]:
                ws.write(r, 0, pick(it, "label", lang), f_txt)
                if isinstance(it["value"], (int, float)):
                    ws.write_number(r, 1, it["value"], nf(it.get("decimals")))
                else:
                    ws.write(r, 1, W["no_data"], f_txt)
                ws.write(r, 2, it.get("unit") or "", f_txt)
                r += 1
        elif t == "table":
            ws.write(r, 0, W["asset"], f_h)
            for j, col in enumerate(sec["columns"]):
                ws.write(r, j + 1, f"{pick(col, 'label', lang)}{' (' + col['unit'] + ')' if col.get('unit') else ''}", f_h)
            r += 1
            first = r
            for row in sec["rows"]:
                ws.write(r, 0, pick(row, "name", lang), f_txt)
                for j, (v, col) in enumerate(zip(row["values"], sec["columns"])):
                    if isinstance(v, (int, float)):
                        ws.write_number(r, j + 1, v, nf(col.get("decimals")))
                r += 1
            if sec.get("total") and sec["rows"]:
                ws.write(r, 0, W["total"], f_tot)
                for j, (v, col) in enumerate(zip(sec["total"], sec["columns"])):
                    if v is not None:                                   # a live formula, so an edited row updates the total
                        cell = xlsxwriter.utility.xl_rowcol_to_cell
                        ws.write_formula(r, j + 1, f"=SUM({cell(first, j + 1)}:{cell(r - 1, j + 1)})", nf(col.get("decimals"), True), v)
                r += 1
        elif t == "alarms":
            for j, p in enumerate(("critical", "high", "medium", "low", "all")):
                ws.write(r, j, W[p], f_h)
                ws.write_number(r + 1, j, sec["total"] if p == "all" else sec["by_priority"].get(p, 0), nf(0))
            r += 2
            ws.write(r, 0, W["ack"], f_txt)
            if sec.get("mean_ack_min") is not None:
                ws.write_number(r, 1, sec["mean_ack_min"], nf(1))
            ws.write(r, 2, W["min"], f_txt)
            r += 1
            ws.write(r, 0, W["standing"], f_txt)
            ws.write_number(r, 1, sec.get("standing", 0), nf(0))
            r += 2
            if sec["top"]:
                ws.write(r, 0, W["top"], f_h)
                ws.write(r, 1, W["times"], f_h)
                r += 1
                for a in sec["top"]:
                    ws.write(r, 0, pick(a, "message", lang), f_txt)
                    ws.write_number(r, 1, a["count"], nf(0))
                    r += 1
        elif t == "workorders":
            for j, (k, v) in enumerate(((W["opened"], sec["opened"]), (W["closed"], sec["closed"]), (W["open_end"], sec["open_at_end"]))):
                ws.write(r, j, k, f_h)
                ws.write_number(r + 1, j, v, nf(0))
            r += 3
            for w in sec["items"]:
                ws.write_row(r, 0, [f"#{w['wo_id']} {w['title']}", pick(w, "asset_name", lang),
                                    STATE_AR.get(w["state"], w["state"]) if lang == "ar" else w["state"], w.get("assignee") or ""], f_txt)
                r += 1
        elif t == "maintenance":
            pm, wo, rl = sec.get("pm") or {}, sec.get("work_orders") or {}, sec.get("reliability") or {}
            for k, v, d in ((W["pm_compliance"], pm.get("compliance"), 4), (W["pm_due"], pm.get("due"), 0), (W["on_time"], pm.get("on_time"), 0),
                            (W["late"], pm.get("late"), 0), (W["overdue"], pm.get("overdue"), 0), (W["wo_opened"], wo.get("opened"), 0),
                            (W["wo_done"], wo.get("done"), 0), (W["breakdowns"], rl.get("breakdowns"), 0), (W["covered"], rl.get("covered"), 0),
                            (f"{W['bd_downtime']} ({W['min']})", rl.get("downtime_min"), 1), (f"{W['mttr']} ({W['min']})", rl.get("mttr_min"), 1),
                            (f"{W['mtbf']} ({W['h']})", rl.get("mtbf_h"), 1), (f"{W['wo_mttr']} ({W['h']})", rl.get("wo_mttr_h"), 2)):
                ws.write(r, 0, k, f_txt)
                if v is not None:
                    ws.write_number(r, 1, v, nf(d))
                r += 1
            r += 1
        elif t == "carbon":
            tt = sec.get("totals") or {}
            for k, key in ((W["scope1"], "scope1"), (W["scope2l"], "scope2_location"), (W["scope2m"], "scope2_market"), (W["scope12"], "scope12"),
                           (W["scope3"], "scope3"), (W["intensity"], "intensity")):
                ws.write(r, 0, k, f_txt)
                if tt.get(key) is not None:
                    ws.write_number(r, 1, tt[key], nf(3))
                r += 1
            r += 1
            for j, k in enumerate((W["source"], W["activity"], "", W["t_co2e"])):
                ws.write(r, j, k, f_h)
            r += 1
            for x in sec.get("sources") or []:
                ws.write(r, 0, pick(x, "name", lang), f_txt)
                if x["activity"] is not None:
                    ws.write_number(r, 1, x["activity"], nf(None))
                ws.write(r, 2, x["unit"] or "", f_txt)
                ws.write_number(r, 3, x["co2e_t"], nf(3))
                r += 1
        elif t == "pilot":
            for j, (k, v) in enumerate(((W["uptime"], sec["uptime"]), (W["platform_up"], sec["platform_up"]), (W["downtime"], sec["downtime_minutes"]),
                                        (W["days_used"], sec["days_used"]))):
                ws.write(r, j, k, f_h)
                if v is not None:
                    ws.write_number(r + 1, j, v, nf(2 if j < 2 else 0))
            r += 3
            for o in sec["outages"]:
                ws.write_row(r, 0, [o.get("local") or o["start"], W["kind_" + o["kind"]]], f_txt)
                ws.write_number(r, 2, o["minutes"], nf(0))
                r += 1
        elif t == "readings":
            for j, k in enumerate((W["asset"], W["reading"], W["value"], W["when"], W["by"])):
                ws.write(r, j, k, f_h)
            r += 1
            for x in sec["items"]:
                ws.write(r, 0, pick(x, "asset_name", lang), f_txt)
                ws.write(r, 1, pick(x, "label", lang), f_txt)
                ws.write_number(r, 2, x["value"], nf(None))
                ws.write(r, 3, x["time_label"], f_txt)
                ws.write(r, 4, x.get("by") or "", f_txt)
                r += 1
        r += 1
    wb.close()
    return buf.getvalue()


def whatsapp_text(report: dict, lang: str, link: str | None) -> str:
    """A few lines for WhatsApp: the report, its period, the first figures and the alarm count, and the link."""
    W = WORDS[lang]
    lines = [f"{pick(report, 'name', lang)} · {pick(report['period'], 'label', lang)}"]
    for sec in report["sections"]:
        if sec["type"] == "figures":
            for it in sec["items"][:6]:
                lines.append(f"{pick(it, 'label', lang)}: {fmt(it['value'], it.get('decimals'))} {it.get('unit') or ''}".strip())
        elif sec["type"] == "carbon" and sec.get("totals"):
            tt = sec["totals"]
            lines.append(f"CO2e: {W['scope12']} {fmt(tt['scope12'], 1)} t · {W['scope3']} {fmt(tt['scope3'], 1)} t")
        elif sec["type"] == "maintenance" and sec.get("pm") and sec["pm"].get("compliance") is not None:
            rl = sec.get("reliability") or {}
            lines.append(f"{W['pm_compliance']}: {100 * sec['pm']['compliance']:.1f} % · {W['breakdowns']}: {rl.get('breakdowns', 0)}"
                         + (f" · MTTR {rl['mttr_min']:.0f} {W['min']}" if rl.get("mttr_min") is not None else ""))
        elif sec["type"] == "pilot" and sec.get("uptime") is not None:
            lines.append(f"{W['uptime']}: {sec['uptime']:.2f} % · {W['days_used']}: {sec['days_used']}")
        elif sec["type"] == "alarms":
            lines.append(f"{W['alarms']}: {sec['total']} ({W['critical']} {sec['by_priority'].get('critical', 0)}, {W['high']} {sec['by_priority'].get('high', 0)})")
    if link:
        lines.append(link)
    return "\n".join(lines)


def stamp(ms: int, tz, lang: str) -> str:
    return datetime.fromtimestamp(ms / 1000, tz).strftime("%Y-%m-%d %H:%M")
