"""Plain names for logical-node classes and data objects shown by browse: the common classes of IEC 61850-7-4 and the
wind power plant classes of IEC 61400-25-2 (WTUR, WROT, WTRM, WGEN, WCNV, WTRF, WNAC, WYAW, WTOW, WMET, WALM, WSLG,
WREP, WAPC, WRPC), whose data objects use the extra common data classes of IEC 61400-25-2: STV (state value, actSt
and oldSt), ALM (alarm), CMD, CTE (counter, actCtVal), TMS (timer, actTmVal), SPV and SCR. Browse shows these names
next to the references; the references themselves are what points use.
"""
from __future__ import annotations

import re

LN_CLASSES = {
    "LLN0": ("Logical node zero", "IEC 61850-7-4"), "LPHD": ("Physical device information", "IEC 61850-7-4"),
    "MMXU": ("Measurement (three-phase)", "IEC 61850-7-4"), "MMTR": ("Metering", "IEC 61850-7-4"), "MSQI": ("Sequence and imbalance", "IEC 61850-7-4"),
    "XCBR": ("Circuit breaker", "IEC 61850-7-4"), "XSWI": ("Switch / disconnector", "IEC 61850-7-4"), "CSWI": ("Switch controller", "IEC 61850-7-4"),
    "PTOC": ("Time overcurrent protection", "IEC 61850-7-4"), "PDIS": ("Distance protection", "IEC 61850-7-4"), "PDIF": ("Differential protection", "IEC 61850-7-4"),
    "PTRC": ("Protection trip conditioning", "IEC 61850-7-4"), "GGIO": ("Generic process I/O", "IEC 61850-7-4"), "YPTR": ("Power transformer", "IEC 61850-7-4"),
    "ZBAT": ("Battery", "IEC 61850-7-4"), "STMP": ("Temperature supervision", "IEC 61850-7-4"),
    "WTUR": ("Wind turbine general information", "IEC 61400-25-2"), "WROT": ("Wind turbine rotor", "IEC 61400-25-2"),
    "WTRM": ("Wind turbine transmission (drive train)", "IEC 61400-25-2"), "WGEN": ("Wind turbine generator", "IEC 61400-25-2"),
    "WCNV": ("Wind turbine converter", "IEC 61400-25-2"), "WTRF": ("Wind turbine transformer", "IEC 61400-25-2"),
    "WNAC": ("Wind turbine nacelle", "IEC 61400-25-2"), "WYAW": ("Wind turbine yawing", "IEC 61400-25-2"),
    "WTOW": ("Wind turbine tower", "IEC 61400-25-2"), "WMET": ("Wind power plant meteorological information", "IEC 61400-25-2"),
    "WALM": ("Wind turbine alarm information", "IEC 61400-25-2"), "WSLG": ("Wind turbine state log", "IEC 61400-25-2"),
    "WREP": ("Wind turbine report information", "IEC 61400-25-2"), "WAPC": ("Wind power plant active power control", "IEC 61400-25-2"),
    "WRPC": ("Wind power plant reactive power control", "IEC 61400-25-2"),
}

DATA_OBJECTS = {
    "TotWh": "Total active energy production (counter)", "TotVArh": "Total reactive energy (counter)", "OpTmh": "Operating time (hours counter)",
    "StrCnt": "Number of starts (counter)", "TurSt": "Turbine operating state", "W": "Active power", "VAr": "Reactive power", "DmdW": "Demanded active power",
    "RotSt": "Rotor state", "RotSpd": "Rotor speed", "PtAngValBl1": "Pitch angle, blade 1", "PtAngValBl2": "Pitch angle, blade 2", "PtAngValBl3": "Pitch angle, blade 3",
    "TrmTmpShfBrg1": "Main shaft bearing temperature", "GbxOilTmp": "Gearbox oil temperature", "GbxOilLev": "Gearbox oil level",
    "GnSt": "Generator state", "GnSpd": "Generator speed", "GnTmpSta": "Generator stator temperature", "GnTmpRtr": "Generator rotor temperature",
    "CnvSt": "Converter state", "CnvTmp": "Converter temperature", "Hz": "Frequency",
    "WdSpd": "Wind speed at the nacelle", "WdDir": "Wind direction relative to the nacelle", "Dir": "Nacelle direction", "ExTmp": "Outside temperature",
    "IntlTmp": "Nacelle internal temperature", "YwSt": "Yaw state", "YwAng": "Yaw angle", "CabTwstCnt": "Cable twist (counter)",
    "MetAlt1Hor": "Horizontal wind speed (met mast, altitude 1)", "HorWdDir": "Horizontal wind direction", "EnvTmp": "Ambient temperature",
    "EnvPres": "Ambient pressure", "EnvHum": "Ambient humidity", "AlmSt": "Alarm state", "AlmCnt": "Number of alarms (counter)",
    "TotW": "Total active power", "TotVAr": "Total reactive power", "PhV": "Phase voltages", "A": "Phase currents", "Pos": "Position", "OpCnt": "Operation counter",
    "Op": "Operate", "Str": "Start", "Beh": "Behaviour", "Health": "Health", "NamPlt": "Name plate", "PhyHealth": "Physical health",
}

CDC_ATTRIBUTES = {"actSt": "state (STV)", "oldSt": "previous state (STV)", "actCtVal": "counter value (CTE)", "oldCtVal": "previous counter value (CTE)",
                  "actTmVal": "timer value (TMS)", "oldTmVal": "previous timer value (TMS)"}

LN_RE = re.compile(r"^(.*?)([A-Z]{4})([0-9]*)$")


def ln_class(ln: str) -> str | None:
    if ln.endswith("LLN0"):
        return "LLN0"
    m = LN_RE.match(ln)
    return m.group(2) if m else None


def ln_info(ln: str) -> dict:
    c = ln_class(ln)
    if c and c in LN_CLASSES:
        return {"class": c, "description": LN_CLASSES[c][0], "standard": LN_CLASSES[c][1]}
    return {"class": c} if c else {}


def do_description(do: str) -> str | None:
    return DATA_OBJECTS.get(do)
