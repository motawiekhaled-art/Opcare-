"""Reports and the technician app's server side (roadmap step 2.4).

The step's test: report totals reconcile with history. A day of readings is written with known values; the daily
report's figures must equal what /api/history returns for the same day and what the raw readings give when added up
by hand, and a table's total must equal the sum of its rows. Also: definitions and roles, shift/day/month periods and
the schedule, PDF and Excel in Arabic and English, delivery by e-mail (attachments) and WhatsApp, work orders from an
alarm with photos, meter rounds into history, "my alarms", and Web Push (RFC 8291 test vector, VAPID, delivery).

Run from the repository root:  python -m pytest platform/tests/test_reports.py -q
"""
import asyncio
import io
import json
import os
import struct
from datetime import datetime, timedelta

import pytest

from test_alarms import ROOT, TOKENS, Stack, iso  # noqa: F401  (puts platform/ on sys.path)
from fake_providers import Providers  # noqa: E402
from daq_platform import webpush  # noqa: E402
from daq_platform.assets import AssetService  # noqa: E402
from daq_platform.reports import ReportService, clean_report  # noqa: E402
from daq_platform.services import ApiError  # noqa: E402

EXTRA_TAGS = [("ps.p1.power", "float", "kW"), ("ps.p2.power", "float", "kW"), ("ps.p1.energy", "float", "kWh"), ("ps.p2.energy", "float", "kWh"),
              ("ps.meter.kwh", "float", "kWh")]
DAILY = {"report_id": "daily", "name": "Daily station report", "name_ar": "التقرير اليومي للمحطة", "period": "day", "send_at": "07:00",
         "sections": [
             {"type": "figures", "title": "Energy and water", "title_ar": "الطاقة والمياه", "items": [
                 {"label": "Station energy", "label_ar": "طاقة المحطة", "tag": "ps.meter.kwh", "agg": "delta", "unit": "kWh", "decimals": 0},
                 {"label": "Tank level, average", "label_ar": "متوسط منسوب الخزان", "tag": "ps.tank.level", "agg": "avg", "unit": "%", "decimals": 1},
                 {"label": "Tank level, lowest", "label_ar": "أدنى منسوب", "tag": "ps.tank.level", "agg": "min", "unit": "%", "decimals": 1},
                 {"label": "Tank level, highest", "tag": "ps.tank.level", "agg": "max", "unit": "%"},
                 {"label": "P-1 energy from power", "tag": "ps.p1.power", "agg": "energy", "unit": "kWh"},
                 {"label": "P-1 running hours", "label_ar": "ساعات تشغيل P-1", "tag": "ps.p1.running", "agg": "hours", "unit": "h", "decimals": 1},
                 {"label": "P-1 starts", "label_ar": "مرات تشغيل P-1", "tag": "ps.p1.running", "agg": "starts"}]},
             {"type": "table", "title": "Pumps", "title_ar": "المضخات", "template": "centrifugal-pump", "sort": 1, "columns": [
                 {"label": "Energy", "label_ar": "الطاقة", "role": "energy", "agg": "delta", "unit": "kWh", "decimals": 1},
                 {"label": "Running hours", "label_ar": "ساعات التشغيل", "role": "running", "agg": "hours", "unit": "h", "decimals": 1},
                 {"label": "Starts", "label_ar": "مرات التشغيل", "role": "running", "agg": "starts"},
                 {"label": "Average power", "label_ar": "متوسط القدرة", "role": "power", "agg": "avg", "unit": "kW"}]},
             {"type": "alarms", "title": "Alarms", "title_ar": "الإنذارات"},
             {"type": "workorders", "title": "Work orders", "title_ar": "أوامر العمل"},
             {"type": "readings", "title": "Meter rounds", "title_ar": "قراءات العدادات"}],
         "delivery": {"people": ["fm", "tech"], "channels": ["email", "whatsapp"], "formats": ["pdf", "xlsx"]}}


def running_at(minute: int) -> bool:          # P-1 runs 06:00-12:00 and 18:00-20:00; P-2 runs 12:00-18:00
    return 360 <= minute < 720 or 1080 <= minute < 1200


async def setup(s) -> dict:
    """Assets (two pumps, Arabic names) and a full local day of readings every 10 minutes, plus readings before it."""
    for t, dt, unit in EXTRA_TAGS:
        await s.store.run(s.store._x, "INSERT INTO tags (tag_id, source_id, site_id, data_type, unit) VALUES (?, 'plc', 'ps', ?, ?) ON CONFLICT (tag_id) DO NOTHING", (t, dt, unit))
    svc = AssetService(s.store)
    await svc.import_({"assets": [{"asset_id": "ps", "kind": "site", "name": "Pump station", "name_ar": "محطة الضخ"},
                                  {"asset_id": "booster", "kind": "area", "name": "Booster hall", "name_ar": "صالة الرفع", "parent_id": "ps"}]}, "t")
    await svc.instantiate("centrifugal-pump", {"parent_id": "booster", "items": [{"name": "Pump P-1", "name_ar": "مضخة P-1", "asset_id": "p1", "prefix": "ps.p1."},
                                                                                  {"name": "Pump P-2", "name_ar": "مضخة P-2", "asset_id": "p2", "prefix": "ps.p2."}]}, "t")
    tz = s.store.tz
    day = (datetime.now(tz) - timedelta(days=1)).date()
    start = int(datetime(day.year, day.month, day.day, tzinfo=tz).timestamp() * 1000)
    values, raw = [], {}
    meter, e1, e2 = 10_000.0, 500.0, 800.0
    for i in range(-6, 24 * 6 + 3):                 # an hour before the day, the day, and a little after
        ts = start + i * 600_000
        minute = (i * 10) % 1440
        r1, r2 = running_at(minute) and i >= 0, (720 <= minute < 1080) and i >= 0
        meter += 5.0 + (i % 3)
        e1 += 6.5 if r1 else 0.0
        e2 += 6.5 if r2 else 0.0
        level = 70 + 20 * __import__("math").sin(i / 9)
        row = {"ps.meter.kwh": meter, "ps.tank.level": round(level, 3), "ps.p1.power": 39.0 if r1 else 0.0, "ps.p2.power": 41.0 if r2 else 0.0,
               "ps.p1.running": r1, "ps.p2.running": r2, "ps.p1.energy": e1, "ps.p2.energy": e2}
        for t, v in row.items():
            values.append({"t": t, "v": v, "q": 192, "ts": iso(ts), "rx": iso(ts)})
            raw.setdefault(t, []).append((ts, float(v)))
    await s.store.run(s.store.write_values, values)
    await s.store.run(s.store.flush_rollups)
    return {"day": day.isoformat(), "start": start, "end": start + 86400_000, "raw": raw}


def by_hand(raw, tag, f, t):
    inside = [v for ts, v in raw[tag] if f <= ts < t]
    before = [v for ts, v in raw[tag] if ts < f]
    return {"avg": sum(inside) / len(inside), "min": min(inside), "max": max(inside), "last": inside[-1],
            "delta": inside[-1] - (before[-1] if before else inside[0]), "n": len(inside), "inside": inside}


def test_definitions_are_checked_and_need_an_engineer():
    with pytest.raises(ApiError) as e:
        clean_report({"period": "week", "sections": []}, "Bad Id")
    assert {"report_id: lower-case letters, digits and dashes", "sections: 1 to 30 sections"} <= set(e.value.details) and any("period" in d for d in e.value.details)
    with pytest.raises(ApiError) as e:
        clean_report({"period": "shift", "shifts": [{"from": "06:30", "to": "14:30"}], "sections": [{"type": "figures", "items": [{"tag": "x", "agg": "median"}]}]}, "s")
    assert any("on the hour" in d for d in e.value.details) and any("agg" in d for d in e.value.details)
    r = clean_report(DAILY, "daily")
    assert r["sections"][1]["sort"] == 1 and r["delivery"]["formats"] == ["pdf", "xlsx"]

    async def run():
        async with Stack() as s:
            assert (await s.call("POST", "/api/reports", token="t-op", body=DAILY))[0] == 403
            st, r = await s.call("POST", "/api/reports", body=DAILY)
            assert st == 201 and r["name_ar"] == "التقرير اليومي للمحطة"
            assert (await s.call("POST", "/api/reports", body=DAILY))[0] == 409
            st, lst = await s.call("GET", "/api/reports", token="t-view")
            assert st == 200 and [x["report_id"] for x in lst["reports"]] == ["daily"] and lst["reports"][0]["last_run"] is None
            st, r = await s.call("PUT", "/api/reports/daily", body={**DAILY, "send_at": "06:30"})
            assert st == 200 and r["send_at"] == "06:30"
            assert (await s.call("DELETE", "/api/reports/daily", token="t-op"))[0] == 403
            assert (await s.call("DELETE", "/api/reports/daily"))[0] == 200
            assert (await s.call("GET", "/api/reports/daily"))[0] == 404
    asyncio.run(run())


def test_daily_report_reconciles_with_history_and_by_hand():
    """The roadmap test: every figure equals /api/history for the same day and the raw readings added up by hand;
    the pumps table's total is the sum of its rows."""
    async def run():
        async with Stack() as s:
            d = await setup(s)
            await s.call("POST", "/api/reports", body=DAILY)
            st, rep = await s.call("GET", f"/api/reports/daily/view?day={d['day']}", token="t-view")
            assert st == 200, rep
            assert rep["period"]["from_ms"] == d["start"] and rep["period"]["to_ms"] == d["end"]
            fig = {it["label"]: it["value"] for it in rep["sections"][0]["items"]}
            raw, f, t = d["raw"], d["start"], d["end"]
            # by hand from the readings written
            m, lvl = by_hand(raw, "ps.meter.kwh", f, t), by_hand(raw, "ps.tank.level", f, t)
            assert fig["Station energy"] == pytest.approx(m["delta"], abs=1e-9)
            assert fig["Tank level, average"] == pytest.approx(lvl["avg"], abs=1e-9)
            assert fig["Tank level, lowest"] == lvl["min"] and fig["Tank level, highest"] == lvl["max"]
            run1 = by_hand(raw, "ps.p1.running", f, t)
            assert fig["P-1 running hours"] == pytest.approx(sum(run1["inside"]) / run1["n"] * 24, abs=1e-9) == pytest.approx(8.0)
            assert fig["P-1 starts"] == 2
            assert fig["P-1 energy from power"] == pytest.approx(by_hand(raw, "ps.p1.power", f, t)["avg"] * 24, abs=1e-9) == pytest.approx(39 * 8)
            # the same as the History page's answer for that day
            qs = f"from={iso(f)}&to={iso(t)}&interval=1d&agg=avg,min,max,last"
            st, h = await s.call("GET", f"/api/history?tags=ps.tank.level,ps.meter.kwh&{qs}", token="t-view")
            series = {x["tag_id"]: x["points"] for x in h["series"]}
            assert len(series["ps.tank.level"]) == 1
            assert fig["Tank level, average"] == pytest.approx(series["ps.tank.level"][0]["avg"], abs=1e-9)
            assert fig["Tank level, lowest"] == series["ps.tank.level"][0]["min"]
            st, h2 = await s.call("GET", f"/api/history?tags=ps.meter.kwh&from={iso(f - 86400_000)}&to={iso(t)}&interval=1d&agg=last,delta", token="t-view")
            assert fig["Station energy"] == pytest.approx(h2["series"][0]["points"][-1]["delta"], abs=1e-9)
            # the table: one row per pump, sorted by energy, total = sum of the rows
            tab = rep["sections"][1]
            assert [r["asset_id"] for r in tab["rows"]] == ["p1", "p2"] and tab["rows"][0]["name_ar"] == "مضخة P-1"       # most energy first
            p1 = next(r for r in tab["rows"] if r["asset_id"] == "p1")["values"]
            assert p1[0] == pytest.approx(by_hand(raw, "ps.p1.energy", f, t)["delta"]) == pytest.approx(36 * 6.5 + 12 * 6.5)
            assert p1[1] == pytest.approx(8.0) and p1[2] == 2 and p1[3] == pytest.approx(39 * 48 / 144)
            for k, col in enumerate(tab["columns"]):
                if col["agg"] in ("delta", "hours", "starts"):
                    assert tab["total"][k] == pytest.approx(sum(r["values"][k] for r in tab["rows"]))
                else:
                    assert tab["total"][k] is None                     # an average is not added up
            assert tab["total"][1] == pytest.approx(14.0) and tab["total"][2] == 3
            # a shift report reads the same hours
            shift = {**DAILY, "report_id": "shifts", "period": "shift", "shifts": [{"name": "Morning", "name_ar": "الصباحية", "from": "06:00", "to": "14:00"},
                                                                                  {"name": "Evening", "from": "14:00", "to": "22:00"}, {"name": "Night", "from": "22:00", "to": "06:00"}],
                     "sections": DAILY["sections"][:2]}
            await s.call("POST", "/api/reports", body=shift)
            st, sr = await s.call("GET", f"/api/reports/shifts/view?day={d['day']}&shift=0", token="t-view")
            assert sr["period"]["from_ms"] == f + 6 * 3600_000 and "الصباحية" in sr["period"]["label_ar"]
            sf = {it["label"]: it["value"] for it in sr["sections"][0]["items"]}
            assert sf["P-1 running hours"] == pytest.approx(6.0) and sf["P-1 starts"] == 1
            assert sf["Station energy"] == pytest.approx(by_hand(raw, "ps.meter.kwh", f + 6 * 3600_000, f + 14 * 3600_000)["delta"])
            st, night = await s.call("GET", f"/api/reports/shifts/view?day={d['day']}&shift=2", token="t-view")
            assert night["period"]["to_ms"] - night["period"]["from_ms"] == 8 * 3600_000 and night["period"]["from_ms"] == f + 22 * 3600_000
    asyncio.run(run())


def test_pdf_and_excel_in_both_languages():
    async def run():
        async with Stack() as s:
            d = await setup(s)
            await s.call("POST", "/api/reports", body=DAILY)
            for lang in ("ar", "en"):
                pdf = await asyncio.to_thread(raw_get, s.base + f"/api/reports/daily/file?format=pdf&lang={lang}&day={d['day']}")
                assert pdf[:5] == b"%PDF-" and len(pdf) > 4000 and b"IBMPlexSansArabic" in pdf
                x = await asyncio.to_thread(raw_get, s.base + f"/api/reports/daily/file?format=xlsx&lang={lang}&day={d['day']}")
                assert x[:2] == b"PK"
                try:
                    import openpyxl
                except ImportError:
                    continue
                wb = openpyxl.load_workbook(io.BytesIO(x))
                ws = wb.active
                cells = [c.value for row in ws.iter_rows() for c in row if c.value is not None]
                assert bool(ws.sheet_view.rightToLeft) is (lang == "ar")
                assert ("التقرير اليومي للمحطة" if lang == "ar" else "Daily station report") in cells
                assert ("مضخة P-1" if lang == "ar" else "Pump P-1") in cells
                assert any(isinstance(c, str) and c.startswith("=SUM(") for c in cells)          # totals stay live in Excel
            # the PDF text, if pdftotext is installed: the Arabic comes out in reading order
            import shutil
            import subprocess
            if shutil.which("pdftotext") and __import__("sys").platform.startswith("linux"):     # (the Windows runner's one reads stdin differently)
                pdf = await asyncio.to_thread(raw_get, s.base + f"/api/reports/daily/file?format=pdf&lang=en&day={d['day']}")
                text = subprocess.run(["pdftotext", "-", "-"], input=pdf, capture_output=True).stdout.decode()
                assert "Daily station report" in text and "Pump P-1" in text and "Running hours" in text
    asyncio.run(run())


def test_arabic_in_the_pdf_is_joined_and_reads_right_to_left():
    """Found by Khaled on the first PDF: separate letters written left to right (that ReportLab did not shape). The
    platform now writes the joined letter forms and the drawing order itself, whatever ReportLab version is installed."""
    from daq_platform.report_files import shape, visual
    assert shape("الطاقة") == "ﺍﻟﻄﺎﻗﺔ"                                          # alef, lam initial, taa medial, alef final, qaf initial, taa marbuta final
    assert shape("للمرافق") == "ﻟﻠﻤﺮﺍﻓﻖ" and shape("لا") == "ﻻ" and shape("سلام") == "ﺳﻼﻡ" and shape("شيء") == "ﺷﻲﺀ" and shape("مسؤول") == "ﻣﺴﺆﻭﻝ"
    assert shape("عالٍ") == "ﻋﺎﻝ"                                                       # tanween left out
    # a line: Arabic words from right to left, each drawn reversed; a code and a number keep their order
    assert visual("فيلا C-012", True) == "C-012 " + "ﻼﻴﻓ"           # lam-alef as one ligature
    assert visual("التقرير اليومي", True) == "ﻲﻣﻮﻴﻟﺍ ﺮﻳﺮﻘﺘﻟﺍ"
    assert visual("الطاقة 864 kWh", True) == "864 kWh " + "ﺔﻗﺎﻄﻟﺍ"
    assert visual("(توأم)", True) == "(ﻡﺃﻮﺗ)"                                          # brackets mirrored
    assert visual("Pump P-1", False) == "Pump P-1"


def raw_get(url: str, token: str = "t-view") -> bytes:
    import urllib.request
    req = urllib.request.Request(url, headers={"Authorization": f"Bearer {token}"})
    with urllib.request.urlopen(req, timeout=60) as r:
        return r.read()


def test_reports_go_by_email_with_files_and_by_whatsapp_in_each_persons_language():
    prov = Providers()
    try:
        async def run():
            async with Stack() as s:
                d = await setup(s)
                for path, body in (("/api/notify/channels/email", {"provider": "smtp", "host": "127.0.0.1", "port": prov.smtp_port, "security": "none",
                                                                     "sender": "reports@compound.example"}),
                                   ("/api/notify/channels/whatsapp", {"provider": "meta", "phone_number_id": "1055", "access_token_ref": "wa-token",
                                                                       "template": "opcare_alarm", "report_template": "opcare_report", "api_base": prov.base})):
                    st, r = await s.call("PUT", path, token="t-admin", body=body)
                    assert st == 200, r
                s.platform.read_secret = lambda name: "secret"
                s.platform.notify.secret = lambda name: "secret"
                for p in ({"person_id": "fm", "name": "Nadia Samir", "email": "fm@compound.example", "language": "en"},
                          {"person_id": "tech", "name": "Ahmed Sabry", "name_ar": "أحمد صبري", "whatsapp": "+201000000022", "email": "tech@compound.example", "language": "ar"}):
                    st, r = await s.call("POST", "/api/notify/people", body=p)
                    assert st == 201, r
                await s.call("POST", "/api/reports", body=DAILY)
                st, sent = await s.call("POST", "/api/reports/daily/send", body={"day": d["day"]})
                assert st == 200 and sorted((x["person_id"], x["channel"], x["status"]) for x in sent["delivery"]) == \
                    [("fm", "email", "queued"), ("fm", "whatsapp", "skipped"), ("tech", "email", "queued"), ("tech", "whatsapp", "queued")]
                mails = await asyncio.to_thread(prov.wait, "email", 2)
                en = next(m for m in mails if m["to"] == "fm@compound.example")
                ar = next(m for m in mails if m["to"] == "tech@compound.example")
                assert en["subject"].startswith("Daily station report · ") and ar["subject"].startswith("التقرير اليومي للمحطة · ")
                assert [a[0].rsplit(".", 1)[1] for a in en["attachments"]] == ["pdf", "xlsx"] and en["attachments"][0][2][:5] == b"%PDF-"
                assert "Station energy" in en["body"] and "طاقة المحطة" in ar["body"]
                wa = (await asyncio.to_thread(prov.wait, "meta", 1))[0]
                assert wa["json"]["template"]["name"] == "opcare_report" and wa["params"][0] == "التقرير اليومي للمحطة"
                # kept: the report made, shown again from the list, the same figures
                st, runs = await s.call("GET", "/api/report-runs?report=daily", token="t-view")
                assert len(runs["runs"]) == 1 and runs["runs"][0]["trigger"] == "manual"
                st, run = await s.call("GET", f"/api/report-runs/{sent['run_id']}", token="t-view")
                assert run["doc"]["sections"][0]["items"][0]["value"] == pytest.approx(by_hand(d["raw"], "ps.meter.kwh", d["start"], d["end"])["delta"])
                for _ in range(50):                                     # the log line becomes "sent" after the provider answered
                    st, log = await s.call("GET", "/api/notify/log?limit=20", token="t-op")
                    if sum(1 for x in log if x["kind"] == "report" and x["status"] == "sent") == 3:
                        break
                    await asyncio.sleep(0.1)
                assert sum(1 for x in log if x["kind"] == "report" and x["status"] == "sent") == 3, log
        asyncio.run(run())
    finally:
        prov.close()


def test_schedule_sends_each_period_once_at_its_time():
    class FakeStore:
        tz = __import__("zoneinfo").ZoneInfo("Africa/Cairo")
        tz_name = "Africa/Cairo"
    svc = ReportService(FakeStore())
    day = clean_report(DAILY, "daily")
    cairo = FakeStore.tz
    at = lambda *a: int(datetime(*a, tzinfo=cairo).timestamp() * 1000)          # noqa: E731
    assert svc.due(day, at(2026, 12, 13, 6, 59), None) is None
    f, t, _ = svc.due(day, at(2026, 12, 13, 7, 0), None)
    assert (f, t) == (at(2026, 12, 12), at(2026, 12, 13))
    assert svc.due(day, at(2026, 12, 13, 9, 0), t) is None                     # sent already
    assert svc.due(day, at(2026, 12, 13, 8, 1), None) is None                  # defined after 08:00: yesterday's is not sent late
    assert svc.due(day, at(2026, 12, 14, 7, 1), t)[1] == at(2026, 12, 14)
    month = clean_report({**DAILY, "period": "month", "send_at": "08:00"}, "monthly")
    assert svc.due(month, at(2026, 12, 1, 7, 59), None) is None
    assert svc.due(month, at(2026, 12, 1, 8, 0), None)[:2] == (at(2026, 11, 1), at(2026, 12, 1))
    shifts = clean_report({**DAILY, "period": "shift", "shifts": [{"name": "Day", "from": "08:00", "to": "20:00"}, {"name": "Night", "from": "20:00", "to": "08:00"}]}, "s")
    assert svc.due(shifts, at(2026, 12, 13, 8, 14), None) is None
    f, t, sh = svc.due(shifts, at(2026, 12, 13, 8, 15), None)
    assert (f, t, sh) == (at(2026, 12, 12, 20), at(2026, 12, 13, 8), 1)
    f, t, sh = svc.due(shifts, at(2026, 12, 13, 20, 20), at(2026, 12, 13, 8))
    assert (f, t, sh) == (at(2026, 12, 13, 8), at(2026, 12, 13, 20), 0)
    assert svc.label(shifts, f, t, 0)[1].startswith("الوردية Day · الأحد 13 ديسمبر 2026")
    off = clean_report({**DAILY, "delivery": {}}, "x")
    assert svc.due(off, at(2026, 12, 13, 9), None) is None                   # nobody to send to: made on request only


def test_work_orders_from_an_alarm_photos_and_my_alarms():
    async def run():
        async with Stack() as s:
            await setup(s)
            rule = {"rule_id": "pump-trip", "name": "Pump tripped", "name_ar": "توقف المضخة", "target": {"template": "centrifugal-pump", "role": "fault"},
                    "condition": {"type": "equals", "value": True}, "priority": "high"}
            assert (await s.call("POST", "/api/alarm-rules", body=rule))[0] == 201
            await s.platform.alarms.rebuild()
            for p in ({"person_id": "tech", "name": "Ahmed Sabry", "phone": "+201000000022", "username": "op.sara", "language": "ar"},
                      {"person_id": "other", "name": "Somebody", "phone": "+201000000099"}):
                await s.call("POST", "/api/notify/people", body=p)
            await s.call("POST", "/api/notify/rotas", body={"rota_id": "maint", "name": "Maintenance", "mode": "rotation", "members": ["tech"],
                                                            "start": "2026-12-06", "handover": "08:00", "length_days": 7})
            await s.call("POST", "/api/notify/policies", body={"policy_id": "utilities", "name": "Utilities", "match": {"rules": ["pump-trip"]},
                                                                "steps": [{"after_min": 0, "targets": [{"rota": "maint"}], "channels": ["sms"]}]})
            await s.send([("ps.p1.fault", True, 192), ("ps.tank.level", 50.0, 192)])
            st, mine = await s.call("GET", "/api/my/alarms", token="t-op")
            assert st == 200 and mine["mine"] and [a["alarm_id"] for a in mine["alarms"]] == ["pump-trip|ps.p1.fault"]
            assert mine["alarms"][0]["message_ar"] == "مضخة P-1: توقف المضخة" and mine["alarms"][0]["work_order"] is None
            st, nobody = await s.call("GET", "/api/my/alarms", token="t-view")
            assert nobody["alarms"] == [] and not nobody["mine"]
            aid = "pump-trip|ps.p1.fault"
            assert (await s.call("POST", "/api/work-orders", token="t-view", body={"alarm_id": aid}))[0] == 403
            st, wo = await s.call("POST", "/api/work-orders", token="t-op", body={"alarm_id": aid, "lang": "ar"})
            assert st == 201 and wo["title"] == "مضخة P-1: توقف المضخة" and wo["asset_id"] == "p1" and wo["asset_name_ar"] == "مضخة P-1" and wo["priority"] == "high"
            assert (await s.call("POST", "/api/work-orders", token="t-op", body={"alarm_id": aid}))[0] == 409
            st, mine = await s.call("GET", "/api/my/alarms", token="t-op")
            assert mine["alarms"][0]["work_order"] == wo["wo_id"]
            # work it: started, a note, a photo, closing needs what was done
            st, w = await s.call("PATCH", f"/api/work-orders/{wo['wo_id']}", token="t-op", body={"state": "in_progress", "note": "على الطريق"})
            assert w["state"] == "in_progress" and [x["kind"] for x in w["log"]] == ["created", "note", "state"]
            jpeg = b"\xff\xd8\xff\xe0" + b"\x00" * 2000
            st, w = await asyncio.to_thread(post_bytes, s.base + f"/api/work-orders/{wo['wo_id']}/photos?caption=before", jpeg, "image/jpeg")
            assert st == 201 and len(w["photos"]) == 1
            st, _ = await asyncio.to_thread(post_bytes, s.base + f"/api/work-orders/{wo['wo_id']}/photos", b"not an image", "image/jpeg")
            assert st == 415
            assert await asyncio.to_thread(raw_get, s.base + f"/api/photos/{w['photos'][0]}") == jpeg
            st, r = await s.call("PATCH", f"/api/work-orders/{wo['wo_id']}", token="t-op", body={"state": "done"})
            assert st == 400 and "result" in r["error"]["message"]
            st, w = await s.call("PATCH", f"/api/work-orders/{wo['wo_id']}", token="t-op", body={"state": "done", "result": "Contactor replaced; pump back in service"})
            assert st == 200 and w["state"] == "done" and w["closed"]
            st, j = await s.call("GET", f"/api/alarm-history?alarm={aid.replace('|', '%7C')}", token="t-view")
            comments = [e["comment"] for e in j if e["event"] == "comment"]
            assert any(c.startswith(f"work order #{wo['wo_id']} opened") for c in comments) and any("done by op.sara: Contactor replaced" in c for c in comments)
            st, lst = await s.call("GET", "/api/work-orders?state=done", token="t-view")
            assert [x["wo_id"] for x in lst["work_orders"]] == [wo["wo_id"]]
            # the asset card behind a QR sticker
            st, card = await s.call("GET", "/api/assets/p1/card", token="t-view")
            assert card["name_ar"] == "مضخة P-1" and {v["role"] for v in card["values"]} >= {"fault", "running", "power"} and card["path"][-1]["name_ar"] == "صالة الرفع"
            assert card["alarms"][0]["alarm_id"] == aid
            svg = await asyncio.to_thread(raw_get, s.base + "/api/assets/p1/qr.svg?base=https://ops.compound.example")
            assert svg.startswith(b"<svg") and b"<path" in svg
    asyncio.run(run())


def post_bytes(url: str, data: bytes, mime: str, token: str = "t-op"):
    import urllib.error
    import urllib.request
    req = urllib.request.Request(url, data=data, method="POST", headers={"Authorization": f"Bearer {token}", "Content-Type": mime})
    try:
        with urllib.request.urlopen(req, timeout=30) as r:
            return r.status, json.loads(r.read())
    except urllib.error.HTTPError as e:
        return e.code, json.loads(e.read() or b"{}")


def test_meter_rounds_go_into_history_once_and_check_the_numbers():
    async def run():
        async with Stack() as s:
            await setup(s)
            rnd = {"round_id": "monthly-meters", "name": "Monthly meters", "name_ar": "عدادات الشهر", "site": "ps", "points": [
                {"tag_id": "ps.manual.mosque-water", "label": "Mosque water meter", "label_ar": "عداد مياه المسجد", "unit": "m3", "kind": "counter"},
                {"tag_id": "ps.manual.tank-gauge", "label": "Tank sight glass", "unit": "%", "min": 0, "max": 100}]}
            assert (await s.call("POST", "/api/rounds", token="t-op", body=rnd))[0] == 403
            st, r = await s.call("POST", "/api/rounds", body=rnd)
            assert st == 201 and len(r["points"]) == 2
            st, r = await s.call("POST", "/api/rounds/monthly-meters/readings", token="t-op", body={"readings": [
                {"tag_id": "ps.manual.mosque-water", "value": "١٢٣٤٫٥", "client_id": "a1"}, {"tag_id": "ps.manual.tank-gauge", "value": 64, "client_id": "a2"}]})
            assert r == {"saved": 2, "duplicates": 0, "warnings": [], "confirm_needed": False}
            st, v = await s.call("GET", "/api/values?tags=ps.manual.mosque-water", token="t-view")
            assert v["ps.manual.mosque-water"]["v"] == 1234.5
            # the phone sends its queue again: kept once
            st, r = await s.call("POST", "/api/rounds/monthly-meters/readings", token="t-op", body={"readings": [{"tag_id": "ps.manual.mosque-water", "value": "1234.5", "client_id": "a1"}]})
            assert r["saved"] == 0 and r["duplicates"] == 1
            # a counter going backwards and a value out of range are questioned first
            st, r = await s.call("POST", "/api/rounds/monthly-meters/readings", token="t-op", body={"readings": [
                {"tag_id": "ps.manual.mosque-water", "value": 1200, "client_id": "b1"}, {"tag_id": "ps.manual.tank-gauge", "value": 140, "client_id": "b2"}]})
            assert r["confirm_needed"] and r["saved"] == 0 and {w["code"] for w in r["warnings"]} == {"BACKWARDS", "RANGE"}
            st, r = await s.call("POST", "/api/rounds/monthly-meters/readings", token="t-op", body={"confirm": True, "readings": [
                {"tag_id": "ps.manual.mosque-water", "value": 1300, "client_id": "c1", "note": "checked twice"}]})
            assert r["saved"] == 1
            st, r = await s.call("POST", "/api/rounds/monthly-meters/readings", token="t-op", body={"readings": [{"tag_id": "ps.nope", "value": 1}]})
            assert st == 400
            st, rv = await s.call("GET", "/api/rounds/monthly-meters", token="t-op")
            assert rv["points"][0]["last"]["v"] == 1300
            # in the day's report
            await s.call("POST", "/api/reports", body={**DAILY, "report_id": "today", "sections": [DAILY["sections"][4]]})
            today = datetime.now(s.store.tz).date().isoformat()
            st, rep = await s.call("GET", f"/api/reports/today/view?day={today}", token="t-view")
            items = rep["sections"][0]["items"]
            assert [(x["label_ar"], x["value"], x["by"]) for x in items if x["label"] == "Mosque water meter"] == [("عداد مياه المسجد", 1234.5, "op.sara"), ("عداد مياه المسجد", 1300.0, "op.sara")]
    asyncio.run(run())


def test_web_push_encryption_follows_rfc_8291_and_alarms_reach_the_app():
    # RFC 8291 appendix A
    from cryptography.hazmat.primitives.asymmetric import ec
    as_key = ec.derive_private_key(int.from_bytes(webpush.unb64u("yfWPiYE-n46HLnH0KqZOF1fJJU3MYrct3AELtAQ-oRw"), "big"), ec.SECP256R1())
    body = webpush.encrypt(b"When I grow up, I want to be a watermelon", "BCVxsr7N_eNgVRqvHtD0zTZsEc6-VV-JvLexhqUzORcxaOzi6-AYWXvTBHm4bjyPjs7Vd8pZGH6SRpkNtoIAiw4",
                           "BTBZMqHH6r4Tts7J_aSIgg", salt=webpush.unb64u("DGv6ra1nlYgDCS1FRnbzlw"), server_key=as_key)
    assert webpush.b64u(body) == ("DGv6ra1nlYgDCS1FRnbzlwAAEABBBP4z9KsN6nGRTbVYI_c7VJSPQTBtkgcy27mlmlMoZIIgDll6e3vCYLocInmYWAmS6TlzAC8wEqKK6PBru3jl7A_yl95bQpu6c"
                                  "VPTpK4Mqgkf1CXztLVBSt2Ks3oZwbuwXPXLWyouBWLVWGNWQexSgSxsj_Qulcy4a-fN")
    prov = Providers()
    try:
        async def run():
            async with Stack() as s:
                await setup(s)
                phone = ec.generate_private_key(ec.SECP256R1())
                auth = webpush.b64u(os.urandom(16))
                sub = {"endpoint": prov.base + "/push/phone-1", "keys": {"p256dh": webpush.b64u(webpush._point(phone.public_key())), "auth": auth}}
                gone = {"endpoint": prov.base + "/push/old/gone", "keys": sub["keys"]}
                st, k = await s.call("GET", "/api/push/key", token="t-op")
                assert st == 200 and len(webpush.unb64u(k["public_key"])) == 65 and not k["enabled"]
                assert (await s.call("POST", "/api/push/subscribe", token="t-op", body={"subscription": {"endpoint": "http://evil.example/x", "keys": sub["keys"]}}))[0] == 400
                for x in (sub, gone):
                    assert (await s.call("POST", "/api/push/subscribe", token="t-op", body={"subscription": x, "device": "Android"}))[0] == 200
                assert (await s.call("PUT", "/api/notify/channels/push", token="t-admin", body={"provider": "webpush", "subject": "mailto:it@compound.example"}))[0] == 200
                await s.call("POST", "/api/notify/people", body={"person_id": "tech", "name": "Ahmed Sabry", "name_ar": "أحمد صبري", "username": "op.sara",
                                                                 "phone": "+201000000022", "language": "ar"})
                await s.call("POST", "/api/notify/policies", body={"policy_id": "p", "name": "Pumps", "match": {"rules": ["pump-trip"]},
                                                                    "steps": [{"after_min": 0, "targets": [{"person": "tech"}], "channels": ["push"]}]})
                await s.call("POST", "/api/alarm-rules", body={"rule_id": "pump-trip", "name": "Pump tripped", "name_ar": "توقف المضخة",
                                                               "target": {"template": "centrifugal-pump", "role": "fault"}, "condition": {"type": "equals", "value": True}, "priority": "high"})
                await s.platform.alarms.rebuild()
                await s.send([("ps.p2.fault", True, 192)])
                got = (await asyncio.to_thread(prov.wait, "push", 1))[0]
                assert got["headers"]["Content-Encoding"] == "aes128gcm" and got["headers"]["Urgency"] == "high"
                msg = json.loads(webpush.decrypt(got["raw"], phone, auth))
                assert "مضخة P-2: توقف المضخة" in msg["body"] and msg["url"] == "/app/#alarms" and msg["priority"] == "high"
                # the VAPID token: signed by the server key, for this push service, not expired
                t = got["headers"]["Authorization"].split("t=")[1].split(",")[0]
                head, claims, sig = t.split(".")
                c = json.loads(webpush.unb64u(claims))
                assert c["aud"] == prov.base and c["sub"] == "mailto:it@compound.example" and c["exp"] > __import__("time").time()
                from cryptography.hazmat.primitives import hashes
                from cryptography.hazmat.primitives.asymmetric.utils import encode_dss_signature
                pub = ec.EllipticCurvePublicKey.from_encoded_point(ec.SECP256R1(), webpush.unb64u(k["public_key"]))
                raw_sig = webpush.unb64u(sig)
                pub.verify(encode_dss_signature(int.from_bytes(raw_sig[:32], "big"), int.from_bytes(raw_sig[32:], "big")), f"{head}.{claims}".encode(),
                           ec.ECDSA(hashes.SHA256()))
                # the expired subscription answered 410: forgotten
                for _ in range(50):
                    if len(await s.store.run(s.store.push_subscriptions, "op.sara")) == 1:
                        break
                    await asyncio.sleep(0.1)
                assert [x["endpoint"] for x in await s.store.run(s.store.push_subscriptions, "op.sara")] == [sub["endpoint"]]
        asyncio.run(run())
    finally:
        prov.close()


def test_asset_names_in_arabic_reach_alarms_and_the_api():
    async def run():
        async with Stack() as s:
            await setup(s)
            st, a = await s.call("GET", "/api/assets/p1", token="t-view")
            assert a["name_ar"] == "مضخة P-1" and a["path"][-1]["name_ar"] == "صالة الرفع"
            st, a = await s.call("PUT", "/api/assets/p1", body={"name": "Pump P-1", "name_ar": "مضخة رفع P-1", "kind": "equipment", "parent_id": "booster", "template": "centrifugal-pump"})
            assert st == 200 and a["name_ar"] == "مضخة رفع P-1"
            st, exp = await s.call("GET", "/api/assets-export", token="t-view")
            assert next(x for x in exp["assets"] if x["asset_id"] == "p1")["name_ar"] == "مضخة رفع P-1"
            await s.call("POST", "/api/alarm-rules", body={"rule_id": "trip", "name": "Pump tripped", "name_ar": "توقف المضخة", "message": "{asset} tripped",
                                                           "message_ar": "{asset} توقفت", "target": {"template": "centrifugal-pump", "role": "fault"},
                                                           "condition": {"type": "equals", "value": True}, "priority": "high"})
            await s.platform.alarms.rebuild()
            await s.send([("ps.p1.fault", True, 192)])
            al, _ = await s.alarms()
            a = al["trip|ps.p1.fault"]
            assert a["message"] == "Pump P-1 tripped" and a["message_ar"] == "مضخة رفع P-1 توقفت" and a["area_ar"] == "صالة الرفع" and a["asset_name_ar"] == "مضخة رفع P-1"
    asyncio.run(run())
