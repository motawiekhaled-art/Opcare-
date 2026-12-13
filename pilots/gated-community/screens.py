"""The Gated Community's operator screens (roadmap 2.3, pilot step GC.6), built from the real asset bindings.

overview      home screen: power, solar, water and security at a glance, the six neighbourhoods and the subsystems,
              each showing its most important alarm (ISA-101 level 1), and the alarm list
water         pump station PS-1: inlet, ground tanks, booster set, header, analysers; sewage lift station SL-1
power         11 kV intake, the two substations, feeders to the neighbourhoods, solar
security      the perimeter with its 8 fence zones, the two gates, the intrusion panel
clubhouse     chillers, air handling, pool, lifts, fire panel, roof solar
zone-a … f    the 50 villas of each neighbourhood: power and leaks
pump-detail   a screen for every centrifugal pump (template screen): open it for P-1, P-2 or P-3

Every label has an Arabic version. Screens are 1920 x 1080 and scale to the display.
"""
from __future__ import annotations

from names_ar import FOLDERS_AR

W, H = 1920, 1080
ZONES = "abcdef"


class Screen:
    def __init__(self, sid, name, name_ar, folder=None, folder_ar=None, home=False, template=None):
        self.doc = {"screen_id": sid, "name": name, "name_ar": name_ar, "folder": folder, "folder_ar": folder_ar or FOLDERS_AR.get(folder), "size": {"w": W, "h": H}, "home": home,
                    "template": template, "elements": []}
        self.n = 0

    def add(self, type_, x, y, w, h, label=None, label_ar=None, bind=None, asset=None, link=None, points=None, **props):
        self.n += 1
        e = {"id": f"{type_}-{self.n}", "type": type_, "x": x, "y": y, "w": w, "h": h}
        if label:
            e["label"] = label
        if label_ar:
            e["label_ar"] = label_ar
        b = {k: v for k, v in (bind or {}).items() if v}
        if b:
            e["bind"] = {k: (v if isinstance(v, dict) else {"tag": v}) for k, v in b.items()}
        if asset:
            e["asset"] = asset
        if link:
            e["link"] = link
        if points:
            e["points"] = points
            xs, ys = [p[0] for p in points], [p[1] for p in points]
            e.update(x=min(xs), y=min(ys), w=max(1, max(xs) - min(xs)), h=max(1, max(ys) - min(ys)))
        if props:
            e["props"] = props
        self.doc["elements"].append(e)
        return e

    def header(self, title, title_ar, back=True):
        if back:
            self.add("button", 30, 24, 170, 46, "‹ Overview", "› نظرة عامة", link={"screen": "overview"})
        self.add("text", 220 if back else 30, 26, 1100, 44, title, title_ar, size=28, bold=True)
        self.add("clock", 1660, 24, 230, 46)


def screens(bind: dict[str, dict[str, str]]) -> list[dict]:
    """bind: {asset_id: {role: tag}} as the platform has it."""
    T = lambda a, r: bind.get(a, {}).get(r)            # noqa: E731
    out = []

    # ------------------------------------------------------------------ overview (home)
    s = Screen("overview", "Compound overview", "نظرة عامة على الكمبوند", "Compound", home=True)
    s.header("Opcare Gardens — overview", "حدائق أوبكير — نظرة عامة", back=False)
    kpis = [("Power from the grid", "القدرة من الشبكة", T("mv-intake", "active_power"), "kW"),
            ("Solar share", "نسبة الطاقة الشمسية", "gc.power.solar-share", "%"),
            ("Water pumped", "المياه المضخوخة", T("ps1-station", "outflow"), "m³/h"),
            ("Water loss", "فاقد المياه", "gc.water.loss-pct", "%"),
            ("Villas leaking", "فيلات بها تسريب", "gc.community.leaking-villas", ""),
            ("Visitors inside", "زوار بالداخل", T("gate-1", "visitors_inside"), "")]
    for i, (l, la, tag, unit) in enumerate(kpis):
        s.add("kpi", 30 + i * 312, 96, 296, 110, l, la, bind={"value": tag}, unit=unit, decimals=0 if unit in ("kW", "", "m³/h") else 1)
    s.add("frame", 30, 230, 1090, 520, "Neighbourhoods", "الأحياء")
    for i, z in enumerate(ZONES):
        x, y = 50 + (i % 3) * 355, 270 + (i // 3) * 235
        s.add("button", x, y, 335, 60, f"Neighbourhood {z.upper()}", f"الحي {z.upper()}", link={"screen": f"zone-{z}"}, area=f"Neighbourhood {z.upper()}")
        s.add("text", x + 6, y + 72, 150, 34, "Power", "الكهرباء", size=14)
        s.add("value", x + 160, y + 70, 170, 38, bind={"value": f"gc.zone-{z}.total.elec-kw"}, unit="kW", decimals=0)
        s.add("text", x + 6, y + 116, 150, 34, "Water", "المياه", size=14)
        s.add("value", x + 160, y + 114, 170, 38, bind={"value": f"gc.zone-{z}.total.water-m3h"}, unit="m³/h", decimals=1)
        s.add("text", x + 6, y + 160, 150, 34, "Leaks", "التسريبات", size=14)
        s.add("value", x + 160, y + 158, 170, 38, bind={"value": f"gc.zone-{z}.total.leaks"}, decimals=0)
    s.add("frame", 1140, 230, 750, 300, "Systems", "الأنظمة")
    systems = [("Water and pumping", "المياه والضخ", "water", "Pump station PS-1|Water and sewage network"),
               ("Power", "الكهرباء", "power", "11 kV intake|Substation SS-1|Substation SS-2|Street lighting|EV charging"),
               ("Security and gates", "الأمن والبوابات", "security", "Gates and security"),
               ("Clubhouse", "النادي", "clubhouse", "Clubhouse")]
    for i, (l, la, sid, area) in enumerate(systems):
        s.add("button", 1160 + (i % 2) * 365, 270 + (i // 2) * 120, 345, 90, l, la, link={"screen": sid}, area=area)
    s.add("alarms", 1140, 550, 750, 320, "Alarms", "الإنذارات", rows=10)
    s.add("trend", 30, 770, 1090, 280, "Power from the grid and solar, 24 h", "القدرة من الشبكة والطاقة الشمسية، 24 ساعة",
          bind={"value": T("mv-intake", "active_power"), "value2": "gc.power.solar-kw"}, minutes=1440)
    s.add("button", 1140, 890, 360, 60, "Who is on call", "من المناوب", link={"page": "alarms-notify"})
    s.add("button", 1530, 890, 360, 60, "All alarms", "كل الإنذارات", link={"page": "alarms"})
    out.append(s.doc)

    # ------------------------------------------------------------------ water
    s = Screen("water", "Water: pump station PS-1", "المياه: محطة الضخ PS-1", "Water")
    s.header("Water: pump station PS-1 and sewage lift station SL-1", "المياه: محطة الضخ PS-1 ومحطة رفع الصرف SL-1")
    s.add("frame", 30, 90, 1380, 640, "Pump station PS-1", "محطة الضخ PS-1", area="Pump station PS-1")
    s.add("meter", 70, 200, 70, 46, "Utility inlet", "مدخل المرفق", bind={"value": T("water-inlet", "flow")}, asset="water-inlet", letters="FT")
    s.add("pipe", 0, 0, 0, 0, points=[[140, 223], [230, 223]])
    for i, t in enumerate(("ps1-tank-1", "ps1-tank-2")):
        x = 230 + i * 170
        s.add("tank", x, 150, 120, 200, f"Ground tank T-{i + 1}", f"الخزان الأرضي T-{i + 1}", bind={"level": T(t, "level")}, asset=t, min=0, max=100)
        s.add("pipe", 0, 0, 0, 0, points=[[x + 60, 350], [x + 60, 420]])
    s.add("pipe", 0, 0, 0, 0, points=[[200, 223], [200, 130], [460, 130], [460, 150]])
    s.add("pipe", 0, 0, 0, 0, points=[[290, 420], [1040, 420]])                               # suction header
    s.add("text", 560, 392, 300, 26, "Suction header", "خط السحب", size=13)
    for i in range(3):
        p, x = f"ps1-p{i + 1}", 560 + i * 170
        s.add("pipe", 0, 0, 0, 0, points=[[x + 35, 420], [x + 35, 480]])
        s.add("pump", x, 480, 70, 70, f"P-{i + 1}", f"P-{i + 1}", bind={"running": T(p, "running"), "fault": T(p, "fault"), "speed": T(p, "speed")}, asset=p, label_pos="above")
        s.add("pipe", 0, 0, 0, 0, points=[[x + 70, 515], [x + 110, 515], [x + 110, 610]])
        s.add("check-valve", x + 93, 556, 34, 24)
        s.add("value", x - 10, 570, 100, 34, f"P-{i + 1} flow", f"تدفق P-{i + 1}", bind={"value": T(p, "flow")}, unit="m³/h", decimals=0)
        s.add("value", x - 10, 610, 100, 34, f"P-{i + 1} discharge pressure", f"ضغط طرد P-{i + 1}", bind={"value": T(p, "discharge_pressure")}, unit="bar", decimals=1)
    s.add("pipe", 0, 0, 0, 0, points=[[650, 660], [1150, 660], [1150, 300], [1300, 300]])        # discharge header
    s.add("pipe", 0, 0, 0, 0, points=[[670, 610], [670, 660]])
    s.add("pipe", 0, 0, 0, 0, points=[[840, 610], [840, 660]])
    s.add("pipe", 0, 0, 0, 0, points=[[1010, 610], [1010, 660]])
    s.add("text", 880, 668, 260, 26, "Discharge header", "خط الطرد", size=13)
    s.add("sensor", 1120, 520, 60, 60, "Header pressure", "ضغط الخط", bind={"value": T("ps1-station", "header_pressure")}, asset="ps1-station", letters="PT")
    s.add("meter", 1170, 250, 70, 46, "To the network", "إلى الشبكة", bind={"value": T("ps1-station", "outflow")}, asset="ps1-station", letters="FT")
    s.add("arrow", 0, 0, 0, 0, points=[[1300, 300], [1380, 300]])
    s.add("sensor", 1250, 400, 56, 56, "Free chlorine", "الكلور الحر", bind={"value": T("ps1-station", "free_chlorine")}, asset="ps1-station", letters="AT", decimals=2)
    s.add("sensor", 1250, 500, 56, 56, "Turbidity", "العكارة", bind={"value": T("ps1-station", "turbidity")}, asset="ps1-station", letters="AT", decimals=2)
    s.add("kpi", 1440, 100, 220, 100, "Station power", "قدرة المحطة", bind={"value": T("ps1-station", "power")}, unit="kW", decimals=0)
    s.add("kpi", 1675, 100, 220, 100, "Energy per m³", "الطاقة لكل م³", bind={"value": "gc.ps1.specific-energy"}, unit="kWh/m³", decimals=2)
    s.add("kpi", 1440, 215, 220, 100, "Water in the tanks", "المياه في الخزانات", bind={"value": "gc.ps1.tank-volume"}, unit="m³", decimals=0)
    s.add("kpi", 1675, 215, 220, 100, "Water loss", "فاقد المياه", bind={"value": "gc.water.loss-pct"}, unit="%", decimals=1)
    s.add("bar", 1440, 340, 450, 56, "Header pressure", "ضغط الخط", bind={"value": T("ps1-station", "header_pressure")}, min=0, max=10, lo=3, hi=7, lolo=2, unit="bar")
    s.add("bar", 1440, 420, 450, 56, "Free chlorine", "الكلور الحر", bind={"value": T("ps1-station", "free_chlorine")}, min=0, max=2, lo=0.2, hi=1.0, unit="mg/l", decimals=2)
    s.add("trend", 1440, 500, 450, 230, "Tank levels T-1 / T-2, 24 h", "منسوب الخزانين T-1 / T-2، 24 ساعة",
          bind={"value": T("ps1-tank-1", "level"), "value2": T("ps1-tank-2", "level")}, minutes=1440, min=0, max=100)
    s.add("button", 30, 745, 230, 50, "Pump P-1 details", "تفاصيل المضخة P-1", link={"screen": "pump-detail", "asset": "ps1-p1"})
    s.add("button", 270, 745, 230, 50, "Pump P-2 details", "تفاصيل المضخة P-2", link={"screen": "pump-detail", "asset": "ps1-p2"})
    s.add("button", 510, 745, 230, 50, "Pump P-3 details", "تفاصيل المضخة P-3", link={"screen": "pump-detail", "asset": "ps1-p3"})
    # sewage lift station
    s.add("frame", 30, 810, 900, 250, "Sewage lift station SL-1", "محطة رفع الصرف SL-1", area="Water and sewage network")
    s.add("basin", 70, 860, 170, 160, "Wet well", "البئر الرطب", bind={"level": T("sl1-well", "level"), "high": T("sl1-well", "high_level")}, asset="sl1-well", min=0, max=4, decimals=2)
    for i in range(2):
        p, x = f"sl1-p{i + 1}", 320 + i * 190
        s.add("pump", x, 900, 64, 64, f"Sewage pump P-{i + 1}", f"مضخة الصرف P-{i + 1}", bind={"running": T(p, "running")}, asset=p)
        s.add("value", x - 10, 1000, 110, 34, f"Sewage pump P-{i + 1} current", f"تيار مضخة الصرف P-{i + 1}", bind={"value": T(p, "motor_current")}, unit="A", decimals=0)
    s.add("pipe", 0, 0, 0, 0, points=[[240, 990], [300, 990], [300, 932], [320, 932]])
    s.add("pipe", 0, 0, 0, 0, points=[[384, 932], [510, 932]])
    s.add("pipe", 0, 0, 0, 0, points=[[574, 932], [700, 932], [700, 880], [900, 880]])
    s.add("arrow", 0, 0, 0, 0, points=[[840, 880], [910, 880]])
    s.add("alarms", 950, 810, 940, 250, "Water alarms", "إنذارات المياه", rows=7, area="Pump station PS-1")
    out.append(s.doc)

    # ------------------------------------------------------------------ power
    s = Screen("power", "Power: 11 kV and substations", "الكهرباء: 11 ك.ف والمحطات الفرعية", "Power")
    s.header("Power: 11 kV intake, substations SS-1 and SS-2", "الكهرباء: مدخل 11 ك.ف والمحطتان الفرعيتان SS-1 وSS-2")
    s.add("frame", 30, 90, 1380, 960, "Single line", "المخطط الأحادي", area="11 kV intake|Substation SS-1|Substation SS-2")
    s.add("text", 640, 105, 300, 30, "Utility 11 kV", "مرفق 11 ك.ف", size=15, bold=True, align="middle")
    s.add("busbar", 0, 0, 0, 0, points=[[790, 140], [790, 200]])
    s.add("breaker", 770, 200, 40, 40, "Intake breaker", "قاطع المدخل", bind={"closed": T("mv-intake", "breaker")}, asset="mv-intake")
    s.add("busbar", 0, 0, 0, 0, points=[[790, 240], [790, 300]])
    s.add("value", 830, 200, 150, 38, "11 kV intake power", "قدرة مدخل 11 ك.ف", bind={"value": T("mv-intake", "active_power")}, unit="kW", decimals=0)
    s.add("value", 990, 200, 150, 38, "11 kV voltage", "جهد 11 ك.ف", bind={"value": T("mv-intake", "voltage")}, unit="kV", decimals=2)
    s.add("value", 1150, 200, 130, 38, "Frequency", "التردد", bind={"value": T("mv-intake", "frequency")}, unit="Hz", decimals=2)
    s.add("busbar", 0, 0, 0, 0, points=[[300, 300], [1280, 300]], width=7)
    s.add("text", 1100, 270, 200, 26, "11 kV busbar", "قضيب 11 ك.ف", size=13)
    for i, (ss, t, fs) in enumerate((("ss1", "ss1-t1", "abc"), ("ss2", "ss2-t2", "def"))):
        x0 = 220 + i * 620
        s.add("busbar", 0, 0, 0, 0, points=[[x0 + 250, 300], [x0 + 250, 360]])
        s.add("transformer", x0 + 220, 360, 60, 100, f"T{i + 1} 1,500 kVA", f"المحول T{i + 1} 1500 ك.ف.أ", bind={"load": T(t, "load"), "temperature": T(t, "winding_temperature")}, asset=t)
        s.add("busbar", 0, 0, 0, 0, points=[[x0 + 250, 460], [x0 + 250, 520]])
        s.add("breaker", x0 + 230, 520, 40, 40, f"LV main {ss.upper()}", f"القاطع الرئيسي {ss.upper()}", bind={"closed": T(t, "breaker")}, asset=t)
        s.add("busbar", 0, 0, 0, 0, points=[[x0 + 250, 560], [x0 + 250, 620]])
        s.add("busbar", 0, 0, 0, 0, points=[[x0 + 40, 620], [x0 + 470, 620]], width=6)
        s.add("text", x0 + 40, 588, 200, 26, f"Substation {ss.upper()} 0.4 kV", f"المحطة الفرعية {ss.upper()} 0.4 ك.ف", size=13)
        s.add("value", x0 + 300, 520, 150, 38, f"Substation {ss.upper()} load", f"حمل المحطة الفرعية {ss.upper()}", bind={"value": T(f"{t}-meter", "active_power")}, unit="kW", decimals=0)
        for j, z in enumerate(fs):
            fx = x0 + 80 + j * 165
            s.add("busbar", 0, 0, 0, 0, points=[[fx, 620], [fx, 700]])
            s.add("arrow", 0, 0, 0, 0, points=[[fx, 700], [fx, 760]])
            s.add("button", fx - 75, 770, 150, 50, f"Neighbourhood {z.upper()}", f"الحي {z.upper()}", link={"screen": f"zone-{z}"}, area=f"Neighbourhood {z.upper()}")
            s.add("value", fx - 75, 830, 150, 38, f"Feeder to neighbourhood {z.upper()}", f"مغذي الحي {z.upper()}", bind={"value": T(f"{ss}-feeder-{z}", "active_power")}, unit="kW", decimals=0)
    loads = [("Pump station", "محطة الضخ", "ps1-meter"), ("Clubhouse", "النادي", "club-meter"), ("Street lighting", "إنارة الشوارع", "lighting-meter"),
             ("EV charging", "شحن السيارات", "ev-meter"), ("Mosque", "المسجد", "mosque-meter"), ("School", "المدرسة", "school-meter")]
    for i, (l, la, m) in enumerate(loads):
        s.add("text", 60 + i * 225, 905, 200, 30, l, la, size=13, bold=True)
        s.add("value", 60 + i * 225, 940, 190, 38, l, la, bind={"value": T(m, "active_power")}, unit="kW", decimals=0, asset=m)
    s.add("solar", 1450, 110, 150, 100, "Clubhouse roof PV", "الطاقة الشمسية لسطح النادي", bind={"power": T("club-pv", "ac_power")}, asset="club-pv")
    s.add("solar", 1700, 110, 150, 100, "School roof PV", "الطاقة الشمسية لسطح المدرسة", bind={"power": T("school-pv", "ac_power")}, asset="school-pv")
    s.add("kpi", 1440, 260, 220, 100, "Solar now", "الطاقة الشمسية الآن", bind={"value": "gc.power.solar-kw"}, unit="kW", decimals=0)
    s.add("kpi", 1675, 260, 220, 100, "Solar share", "نسبة الطاقة الشمسية", bind={"value": "gc.power.solar-share"}, unit="%", decimals=1)
    s.add("kpi", 1440, 375, 220, 100, "Network loss", "فاقد الشبكة", bind={"value": "gc.power.network-loss-kw"}, unit="kW", decimals=0)
    s.add("kpi", 1675, 375, 220, 100, "Villas' share", "نسبة الفيلات", bind={"value": "gc.power.villas-share"}, unit="%", decimals=0)
    for i, t in enumerate(("ss1-t1", "ss2-t2")):
        s.add("bar", 1440, 500 + i * 80, 450, 56, f"T{i + 1} winding temperature", f"حرارة ملفات المحول T{i + 1}", bind={"value": T(t, "winding_temperature")},
              min=20, max=140, hi=110, hihi=130, unit="°C", decimals=0)
    s.add("alarms", 1440, 670, 450, 380, "Power alarms", "إنذارات الكهرباء", rows=12, area="11 kV intake")
    out.append(s.doc)

    # ------------------------------------------------------------------ security
    s = Screen("security", "Security and gates", "الأمن والبوابات", "Security")
    s.header("Security: perimeter, gates and cameras", "الأمن: السور والبوابات والكاميرات")
    s.add("frame", 30, 90, 1180, 960, "Perimeter", "السور", area="Gates and security")
    x0, y0, x1, y1 = 120, 170, 1120, 960
    side = [[x0, y0], [(x0 + x1) // 2, y0], [x1, y0], [x1, (y0 + y1) // 2], [x1, y1], [(x0 + x1) // 2, y1], [x0, y1], [x0, (y0 + y1) // 2], [x0, y0]]
    for i in range(8):
        a, b = side[i], side[i + 1]
        z = f"perimeter-zone-{i + 1}"
        s.add("fence", 0, 0, 0, 0, f"Zone {i + 1}", f"القطاع {i + 1}", points=[a, b], bind={"alarm": T(z, "alarm"), "tamper": T(z, "tamper")}, asset=z, width=8)
        mx, my = (a[0] + b[0]) / 2, (a[1] + b[1]) / 2
        s.add("text", mx - 60 + (30 if a[0] == b[0] and a[0] == x0 else -40 if a[0] == b[0] else 0), my + (-34 if a[1] == b[1] and a[1] == y0 else 14 if a[1] == b[1] else -14), 120, 26,
              f"Zone {i + 1}", f"القطاع {i + 1}", size=14, bold=True, align="middle")
    for i, (g, x, y) in enumerate((("gate-1", 560, 930), ("gate-2", 1080, 520))):
        s.add("gate", x - 55, y - 25, 110, 50, f"Gate {i + 1}", f"البوابة {i + 1}", bind={"open": T(g, "barrier")}, asset=g, label_pos="above" if i == 0 else "below")
    s.add("building", 520, 420, 220, 160, "Clubhouse", "النادي", link={"screen": "clubhouse"})
    for i, z in enumerate(ZONES):
        s.add("button", 200 + (i % 3) * 300, 240 + (i // 3) * 450, 220, 50, f"Neighbourhood {z.upper()}", f"الحي {z.upper()}", link={"screen": f"zone-{z}"},
              area=f"Neighbourhood {z.upper()}")
    for i, (g, l, la) in enumerate((("gate-1", "Main gate (gate 1)", "البوابة الرئيسية (1)"), ("gate-2", "Service gate (gate 2)", "بوابة الخدمة (2)"))):
        y = 100 + i * 260
        s.add("frame", 1230, y, 660, 245, l, la, asset=g)
        s.add("state", 1250, y + 40, 200, 40, bind={"value": T(g, "barrier")}, states=[{"value": "closed", "text": "Closed", "text_ar": "مغلقة"},
              {"value": "open", "text": "Open", "text_ar": "مفتوحة"}, {"value": "forced", "text": "FORCED OPEN", "text_ar": "فتح بالقوة", "strong": True}])
        s.add("text", 1470, y + 40, 200, 36, "Entries today", "دخول اليوم", size=14)
        s.add("value", 1670, y + 40, 200, 38, bind={"value": T(g, "entries_today")}, decimals=0)
        s.add("text", 1470, y + 90, 200, 36, "Visitors inside", "زوار بالداخل", size=14)
        s.add("value", 1670, y + 90, 200, 38, bind={"value": T(g, "visitors_inside")}, decimals=0)
        s.add("text", 1250, y + 140, 200, 36, "Last plate", "آخر لوحة", size=14)
        s.add("value", 1450, y + 140, 420, 38, bind={"value": T(g, "last_plate")})
        s.add("state", 1250, y + 190, 200, 36, bind={"value": T(g, "online")}, states=[{"value": "true", "text": "Online", "text_ar": "متصلة"},
              {"value": "false", "text": "OFFLINE", "text_ar": "غير متصلة", "strong": True}])
    s.add("frame", 1230, 625, 660, 110, "Intrusion panel", "لوحة الإنذار ضد التسلل", asset="perimeter-panel")
    s.add("state", 1250, 670, 200, 40, bind={"value": T("perimeter-panel", "armed")}, states=[{"value": "true", "text": "Armed", "text_ar": "مُفعّلة"},
          {"value": "false", "text": "DISARMED", "text_ar": "غير مُفعّلة", "strong": True}])
    s.add("state", 1460, 670, 200, 40, bind={"value": T("perimeter-panel", "mains_ok")}, states=[{"value": "true", "text": "Mains OK", "text_ar": "الكهرباء سليمة"},
          {"value": "false", "text": "ON BATTERY", "text_ar": "على البطارية", "strong": True}])
    s.add("value", 1670, 670, 200, 40, "Battery", "البطارية", bind={"value": T("perimeter-panel", "battery_voltage")}, unit="V", decimals=1)
    s.add("alarms", 1230, 750, 660, 300, "Security alarms", "إنذارات الأمن", rows=9, area="Gates and security")
    out.append(s.doc)

    # ------------------------------------------------------------------ clubhouse
    s = Screen("clubhouse", "Clubhouse", "النادي", "Buildings")
    s.header("Clubhouse: cooling, air, pool, lifts, fire, solar", "النادي: التبريد والهواء وحمام السباحة والمصاعد والحريق والطاقة الشمسية")
    s.add("frame", 30, 90, 900, 330, "Chiller plant", "محطة التبريد", area="Clubhouse")
    for i in range(2):
        c, x = f"club-ch{i + 1}", 60 + i * 440
        s.add("chiller", x, 150, 150, 80, f"Chiller CH-{i + 1}", f"المبرد CH-{i + 1}", bind={"running": T(c, "running"), "fault": T(c, "alarm")}, asset=c)
        for j, (l, la, r, u) in enumerate((("Supply", "الإمداد", "chw_supply_temperature", "°C"), ("Return", "الراجع", "chw_return_temperature", "°C"),
                                          ("Load", "الحمل", "load", "%"), ("Power", "القدرة", "power", "kW"))):
            s.add("text", x + 170, 140 + j * 50, 100, 34, l, la, size=14)
            s.add("value", x + 270, 138 + j * 50, 140, 38, bind={"value": T(c, r)}, unit=u, decimals=1 if u == "°C" else 0)
    s.add("frame", 950, 90, 940, 330, "Air handling", "مناولة الهواء", area="Clubhouse")
    for i in range(4):
        a, x = f"club-ahu-{i + 1}", 975 + i * 230
        s.add("ahu", x, 140, 130, 60, f"AHU-{i + 1}", f"AHU-{i + 1}", bind={"running": T(a, "fan_running")}, asset=a)
        s.add("value", x, 230, 200, 38, f"AHU-{i + 1} supply air", f"هواء الإمداد AHU-{i + 1}", bind={"value": T(a, "supply_air_temperature")}, unit="°C", decimals=1)
        s.add("bar", x, 290, 200, 56, "CO₂", "CO₂", bind={"value": T(a, "co2")}, min=400, max=2000, hi=1000, hihi=1500, unit="ppm", decimals=0)
    s.add("frame", 30, 440, 900, 330, "Swimming pool", "حمام السباحة", asset="club-pool")
    s.add("pump", 70, 500, 70, 70, "Pool pump", "مضخة الحمام", bind={"running": T("club-pool", "pump_running")}, asset="club-pool")
    s.add("bar", 200, 490, 330, 56, "Free chlorine", "الكلور الحر", bind={"value": T("club-pool", "free_chlorine")}, min=0, max=5, lo=1, hi=3, lolo=0.5, unit="mg/l", decimals=2)
    s.add("bar", 560, 490, 330, 56, "pH", "الرقم الهيدروجيني", bind={"value": T("club-pool", "ph")}, min=6.5, max=8.5, lo=7.2, hi=7.8, decimals=2)
    s.add("bar", 200, 580, 330, 56, "Water temperature", "حرارة المياه", bind={"value": T("club-pool", "water_temperature")}, min=20, max=36, lo=26, hi=30, unit="°C", decimals=1)
    s.add("trend", 200, 650, 690, 110, "Free chlorine, 24 h", "الكلور الحر، 24 ساعة", bind={"value": T("club-pool", "free_chlorine")}, minutes=1440)
    s.add("frame", 950, 440, 940, 330, "Lifts, fire and solar", "المصاعد والحريق والطاقة الشمسية", area="Clubhouse")
    for i in range(2):
        l = f"club-lift-{i + 1}"
        s.add("lift", 990 + i * 150, 500, 70, 100, f"Lift L-{i + 1}", f"المصعد L-{i + 1}", bind={"running": T(l, "in_service"), "fault": T(l, "fault"), "floor": T(l, "floor")}, asset=l)
    s.add("fire-panel", 1320, 500, 90, 90, "Fire alarm panel", "لوحة إنذار الحريق", bind={"fire": T("club-fire", "fire_alarm"), "fault": T("club-fire", "fault")}, asset="club-fire")
    s.add("solar", 1480, 500, 160, 100, "Roof PV", "الطاقة الشمسية", bind={"power": T("club-pv", "ac_power")}, asset="club-pv")
    for i in range(4):
        z = f"club-light-{i + 1}"
        s.add("light", 1680 + (i % 2) * 90, 480 + (i // 2) * 120, 50, 80, f"Lights {i + 1}", f"الإنارة {i + 1}", bind={"on": T(z, "lights_on")}, asset=z)
    s.add("alarms", 30, 790, 1860, 260, "Clubhouse alarms", "إنذارات النادي", rows=7, area="Clubhouse")
    out.append(s.doc)

    # ------------------------------------------------------------------ neighbourhoods
    for z in ZONES:
        s = Screen(f"zone-{z}", f"Neighbourhood {z.upper()}", f"الحي {z.upper()}", "Neighbourhoods")
        s.header(f"Neighbourhood {z.upper()}: 50 villas", f"الحي {z.upper()}: 50 فيلا")
        s.add("kpi", 30, 90, 300, 100, "Power", "الكهرباء", bind={"value": f"gc.zone-{z}.total.elec-kw"}, unit="kW", decimals=0)
        s.add("kpi", 345, 90, 300, 100, "Water", "المياه", bind={"value": f"gc.zone-{z}.total.water-m3h"}, unit="m³/h", decimals=1)
        s.add("kpi", 660, 90, 300, 100, "Leaking villas", "فيلات بها تسريب", bind={"value": f"gc.zone-{z}.total.leaks"}, decimals=0)
        s.add("frame", 30, 210, 1300, 840, "Villas", "الفيلات", area=f"Neighbourhood {z.upper()}")
        villas = sorted(a for a in bind if a.startswith(f"villa-{z}"))
        for i, v in enumerate(villas):
            x, y = 60 + (i % 10) * 126, 260 + (i // 10) * 156
            num = v.split("-")[1][1:]
            s.add("villa", x, y, 70, 64, f"{z.upper()}-{num}", f"{z.upper()}-{num}", bind={"power": T(v, "supply_on"), "leak": T(v, "water_leak")}, asset=v)
        s.add("text", 1360, 210, 520, 30, "Dashed outline: no electricity; drop: water running (leak?)", "خط متقطع: لا كهرباء؛ قطرة: مياه مستمرة (تسريب؟)", size=13)
        s.add("alarms", 1360, 250, 530, 800, f"Alarms of neighbourhood {z.upper()}", f"إنذارات الحي {z.upper()}", rows=28, area=f"Neighbourhood {z.upper()}")
        out.append(s.doc)

    # ------------------------------------------------------------------ one screen for every centrifugal pump
    s = Screen("pump-detail", "Pump details", "تفاصيل المضخة", "Water", template="centrifugal-pump")
    s.header("Pump details", "تفاصيل المضخة")
    s.add("button", 1440, 24, 200, 46, "‹ Pump station", "› محطة الضخ", link={"screen": "water"})
    R = lambda r: {"role": r}                         # noqa: E731
    s.add("pump", 120, 160, 160, 160, "Pump", "المضخة", bind={"running": R("running"), "fault": R("fault"), "speed": R("speed")})
    s.add("pipe", 0, 0, 0, 0, points=[[30, 240], [120, 240]])
    s.add("pipe", 0, 0, 0, 0, points=[[280, 240], [420, 240]])
    s.add("state", 120, 360, 160, 40, bind={"value": R("running")}, states=[{"value": "true", "text": "Running", "text_ar": "تعمل", "strong": True},
          {"value": "false", "text": "Stopped", "text_ar": "متوقفة"}])
    rows = [("Flow", "التدفق", "flow", 0, 400, None, None, "m³/h"), ("Discharge pressure", "ضغط الطرد", "discharge_pressure", 0, 10, None, 8, "bar"),
            ("Suction pressure", "ضغط السحب", "suction_pressure", 0, 4, 0.5, None, "bar"), ("Speed", "السرعة", "speed", 0, 100, None, None, "%"),
            ("Motor current", "تيار المحرك", "motor_current", 0, 200, None, 160, "A"), ("Power", "القدرة", "power", 0, 120, None, None, "kW"),
            ("Bearing temperature", "حرارة الكرسي", "bearing_temperature", 20, 110, None, 80, "°C"), ("Vibration", "الاهتزاز", "vibration", 0, 12, None, 7.1, "mm/s")]
    for i, (l, la, r, mn, mx, lo, hi, u) in enumerate(rows):
        x, y = 480 + (i % 2) * 480, 110 + (i // 2) * 95
        s.add("bar", x, y, 450, 60, l, la, bind={"value": R(r)}, min=mn, max=mx, lo=lo, hi=hi, unit=u)
    s.add("kpi", 30, 470, 300, 100, "Run hours", "ساعات التشغيل", bind={"value": R("run_hours")}, unit="h", decimals=0)
    s.add("kpi", 30, 590, 300, 100, "Energy", "الطاقة", bind={"value": R("energy")}, unit="kWh", decimals=0)
    s.add("trend", 400, 500, 1490, 260, "Flow and discharge pressure, 24 h", "التدفق وضغط الطرد، 24 ساعة", bind={"value": R("flow"), "value2": R("discharge_pressure")}, minutes=1440)
    s.add("alarms", 30, 790, 1860, 260, "Alarms of this pump", "إنذارات هذه المضخة", rows=7)
    out.append(s.doc)
    return out
