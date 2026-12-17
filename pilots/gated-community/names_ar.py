"""Arabic names for the pilot compound's assets (roadmap 2.4).

Staff in the simulated session met «Villa C-012» and «Booster pump P-2» inside Arabic alarm messages. Every asset of
the twin gets an Arabic name here, by rule from its English name; codes (C-012, P-2, T-1, 11 kV figures) stay as they
are, the way Egyptian site staff write them. arabic_name() raises KeyError for a name no rule covers, so a new asset
type cannot slip through without one (test_gc7 checks the whole model).
"""
from __future__ import annotations

import re

# (pattern on the English name, Arabic with \\1, \\2 … for the groups)
RULES: list[tuple[str, str]] = [
    (r"Opcare Gardens \(pilot twin\)", "حدائق أوبكير (توأم تجريبي)"),
    (r"Neighbourhood ([A-F])", r"الحي \1"),
    (r"Villa ([A-F]-\d{3})", r"فيلا \1"),
    (r"Pump station PS-1", "محطة الضخ PS-1"),
    (r"Booster set", "مجموعة الرفع"),
    (r"Ground tanks", "الخزانات الأرضية"),
    (r"Booster pump (P-\d)", r"مضخة رفع \1"),
    (r"Ground tank (T-\d) \(2,500 m³\)", r"الخزان الأرضي \1 (2,500 م³)"),
    (r"Pump station main meter", "العداد الرئيسي لمحطة الضخ"),
    (r"Station header and analysers", "خط الطرد والمحللات"),
    (r"Water and sewage network", "شبكة المياه والصرف"),
    (r"Utility inlet bulk meter", "عداد مدخل المرفق"),
    (r"Sewage lift station SL-1", "محطة رفع الصرف SL-1"),
    (r"Sewage pump (P-\d)", r"مضخة الصرف \1"),
    (r"Wet well", "البئر الرطب"),
    (r"11 kV intake", "مدخل 11 ك.ف"),
    (r"Intake feeder", "مغذي المدخل"),
    (r"Substation (SS-\d)", r"المحطة الفرعية \1"),
    (r"Transformer (T\d) \(1,500 kVA\)", r"المحول \1 (1,500 ك.ف.أ)"),
    (r"(T\d) LV main meter", r"عداد الجهد المنخفض الرئيسي \1"),
    (r"LV feeder to neighbourhood ([A-F])", r"مغذي الجهد المنخفض للحي \1"),
    (r"Clubhouse", "النادي"),
    (r"Chiller plant", "محطة التبريد"),
    (r"Air handling", "مناولة الهواء"),
    (r"Chiller (CH-\d)", r"المبرد \1"),
    (r"(AHU-\d)", r"وحدة مناولة الهواء \1"),
    (r"Swimming pool plant", "معدات حمام السباحة"),
    (r"Lift (L-\d)", r"المصعد \1"),
    (r"Fire alarm panel", "لوحة إنذار الحريق"),
    (r"Roof PV (\d+) kWp", r"الطاقة الشمسية على السطح \1 ك.و.ذ"),
    (r"Clubhouse main meter", "العداد الرئيسي للنادي"),
    (r"Roof weather station", "محطة الأرصاد على السطح"),
    (r"Clubhouse water meter", "عداد مياه النادي"),
    (r"Lighting zone (\d+)", r"منطقة الإنارة \1"),
    (r"Mosque", "المسجد"),
    (r"School", "المدرسة"),
    (r"Mosque main meter", "العداد الرئيسي للمسجد"),
    (r"School main meter", "العداد الرئيسي للمدرسة"),
    (r"Mosque water meter", "عداد مياه المسجد"),
    (r"School water meter", "عداد مياه المدرسة"),
    (r"Mosque HVAC", "تكييف المسجد"),
    (r"School HVAC", "تكييف المدرسة"),
    (r"Gates and security", "البوابات والأمن"),
    (r"Main gate \(gate 1\)", "البوابة الرئيسية (1)"),
    (r"Service gate \(gate 2\)", "بوابة الخدمة (2)"),
    (r"Perimeter fence", "السور"),
    (r"Intrusion panel", "لوحة الإنذار ضد التسلل"),
    (r"Fence zone (\d+)", r"قطاع السور \1"),
    (r"CCTV", "كاميرات المراقبة"),
    (r"Gate 1 ANPR camera", "كاميرا قراءة اللوحات بالبوابة 1"),
    (r"Gate 2 camera", "كاميرا البوابة 2"),
    (r"Clubhouse entrance camera", "كاميرا مدخل النادي"),
    (r"North fence thermal camera", "الكاميرا الحرارية للسور الشمالي"),
    (r"Street lighting", "إنارة الشوارع"),
    (r"Lighting main meter", "العداد الرئيسي للإنارة"),
    (r"Feeder pillar (FP-\d+)", r"كشك التغذية \1"),
    (r"Irrigation", "الري"),
    (r"Irrigation main meter", "العداد الرئيسي للري"),
    (r"Irrigation zone (\d+)", r"منطقة الري \1"),
    (r"Soil-moisture sensor (\d+)", r"حساس رطوبة التربة \1"),
    (r"Waste collection", "جمع النفايات"),
    (r"Waste bin (\d+)", r"حاوية النفايات \1"),
    (r"EV charging", "شحن السيارات الكهربائية"),
    (r"EV chargers meter", "عداد شواحن السيارات"),
    (r"(AC|DC) charger (\d+) \(([\d.]+) kW\)", r"شاحن \1 رقم \2 (\3 ك.و)"),
]
_COMPILED = [(re.compile(f"^{p}$"), r) for p, r in RULES]


def arabic_name(name: str) -> str:
    for rx, ar in _COMPILED:
        if rx.match(name):
            return rx.sub(ar, name)
    raise KeyError(f"no Arabic name for asset '{name}' — add a rule to names_ar.RULES")


# people, rotas and policies of the pilot's notification set-up
PEOPLE_AR = {
    "g-omar": "عمر حسن", "g-ali": "علي محمود", "g-yasser": "ياسر سعيد", "g-hany": "هاني عادل", "g-sameh": "سامح فاروق", "g-wael": "وائل إبراهيم",
    "sec-sup": "مصطفى كمال", "t-mahmoud": "محمود عزت", "t-ahmed": "أحمد صبري", "t-karim": "كريم لطفي", "fm": "نادية سمير", "gm": "هشام توفيق",
}
ROTAS_AR = {"gate-guards": "أفراد البوابات", "maintenance": "الفني المناوب"}
POLICIES_AR = {"life-safety": "السلامة والأمن", "utilities-urgent": "المياه والكهرباء والصرف: عاجل",
               "resident-service": "خدمة السكان", "housekeeping": "النظافة والخدمات"}
FOLDERS_AR = {"Compound": "الكمبوند", "Water": "المياه", "Power": "الكهرباء", "Security": "الأمن", "Buildings": "المباني", "Neighbourhoods": "الأحياء"}
