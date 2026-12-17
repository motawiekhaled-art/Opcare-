"""The energy engineer's workbook for a baseline (roadmap step 3.2): the baseline period's and the reporting period's
data, and the regression, adjusted baseline and savings as live spreadsheet formulas (LINEST, TINV …), so the savings
can be checked in Excel or LibreOffice independently of the platform's own calculation, and signed off."""
from __future__ import annotations

import io

import xlsxwriter
from xlsxwriter.utility import xl_rowcol_to_cell as cell, xl_col_to_name as col


def build(data: dict, savings: dict | None, site: str = "") -> bytes:
    b = data["baseline"]
    names = data["variables"]
    p = len(names)
    base_rows = [r for r in data["baseline_rows"] if r["energy"] is not None and all(x is not None for x in r["x"])]
    rep_rows = [r for r in data["reporting_rows"] if r["energy"] is not None and all(x is not None for x in r["x"])]
    out = io.BytesIO()
    wb = xlsxwriter.Workbook(out, {"in_memory": True})
    bold = wb.add_format({"bold": True})
    head = wb.add_format({"bold": True, "bg_color": "#1F3A5F", "font_color": "#FFFFFF", "text_wrap": True, "valign": "top"})
    num = wb.add_format({"num_format": "#,##0.000"})
    pct = wb.add_format({"num_format": "0.00"})
    note = wb.add_format({"italic": True, "font_color": "#555555", "text_wrap": True, "valign": "top"})
    unit = "kWh" if any(s["kind"] == "meter" for s in b["energy"]) else ""

    # ---------------------------------------------------------------- read me
    rd = wb.add_worksheet("Read me")
    rd.set_column(0, 0, 28)
    rd.set_column(1, 1, 90)
    lines = [("Baseline", f"{b['name']} ({b['baseline_id']})"), ("Site", site), ("Interval", b["interval"]),
             ("Baseline period", f"{b['from']} to {b['to']} (to excluded)"),
             ("Reporting period", f"{savings['from']} to {savings['to']} (to excluded)" if savings else "—"),
             ("Energy", " + ".join(_src(s) for s in b["energy"])),
             ("Variables", "; ".join(f"{v['name']} = {_src(v['source'])}" for v in b["variables"]) or "none (a mean)"),
             ("Method", "Ordinary least squares, energy = intercept + Σ coefficient × variable (ISO 50006, IPMVP option C). "
                        "The sheet Baseline fits the model with LINEST over the baseline intervals; the sheet Reporting applies it to "
                        "the reporting intervals (the adjusted baseline) and subtracts the metered energy: savings. "
                        "Fractional savings uncertainty at 90 % per ASHRAE Guideline 14 (no autocorrelation correction)."),
             ("Validity (ASHRAE 14)", f"CV(RMSE) ≤ {b['model']['limit_cv']:.0f} %; each variable's |t| ≥ 2; R² below 0.75 is a warning."),
             ("Platform's result", f"savings {savings['savings']} {unit}, {savings['savings_pct']} % of the adjusted baseline" if savings else "—"),
             ("", ""), ("Checked by (energy engineer)", ""), ("Signature and date", ""), ("Result agrees with the platform (yes / no)", ""), ("Remarks", "")]
    for i, (k, v) in enumerate(lines):
        rd.write(i, 0, k, bold)
        rd.write(i, 1, v, note if k in ("Method",) else None)

    # ---------------------------------------------------------------- baseline
    ws = wb.add_worksheet("Baseline")
    hdr = ["From", "To", f"Energy {unit}".strip()] + names
    for j, h in enumerate(hdr):
        ws.write(0, j, h, head)
    for i, r in enumerate(base_rows, start=1):
        ws.write(i, 0, r["from"])
        ws.write(i, 1, r["to"])
        ws.write_number(i, 2, r["energy"], num)
        for j, x in enumerate(r["x"]):
            ws.write_number(i, 3 + j, x, num)
    n = len(base_rows)
    y = f"$C$2:$C${n + 1}"
    xr = f"${col(3)}$2:${col(2 + p)}${n + 1}" if p else None
    linest = f"LINEST({y},{xr},TRUE,TRUE)" if p else None
    c0 = 4 + p
    ws.set_column(0, 1, 11)
    ws.set_column(2, 2 + p, 14)
    ws.set_column(c0, c0, 22)
    ws.set_column(c0 + 1, c0 + 1, 16)
    ws.write(0, c0, "Model", head)
    ws.write(0, c0 + 1, "Value", head)
    model = {}
    rows = [("Intercept", f"=INDEX({linest},1,{p + 1})" if p else f"=AVERAGE({y})")]
    for j, v in enumerate(names, start=1):
        rows.append((f"Coefficient: {v}", f"=INDEX({linest},1,{p + 1 - j})"))
    rows += [("n (intervals)", f"=COUNT({y})"),
             ("R²", f"=INDEX({linest},3,1)" if p else "=0"),
             ("Degrees of freedom", f"=INDEX({linest},4,2)" if p else f"=COUNT({y})-1"),
             ("SSE (sum of squared residuals)", f"=INDEX({linest},5,2)" if p else f"=DEVSQ({y})"),
             ("RMSE", None), ("Mean energy", f"=AVERAGE({y})"), ("CV(RMSE) %", None)]
    for k, (label, f) in enumerate(rows, start=1):
        ws.write(k, c0, label, bold)
        model[label] = cell(k, c0 + 1, row_abs=True, col_abs=True)
    for k, (label, f) in enumerate(rows, start=1):
        if label == "RMSE":
            f = f"=SQRT({model['SSE (sum of squared residuals)']}/{model['Degrees of freedom']})"
        if label == "CV(RMSE) %":
            f = f"={model['RMSE']}/{model['Mean energy']}*100"
        ws.write_formula(k, c0 + 1, f, pct if label in ("R²", "CV(RMSE) %") else num)
    for j, v in enumerate(names):
        ws.write(len(rows) + 2 + j, c0, f"t-statistic: {v}", bold)
        ws.write_formula(len(rows) + 2 + j, c0 + 1, f"=INDEX({linest},1,{p - j})/INDEX({linest},2,{p - j})", pct)
    ws.write(len(rows) + 3 + p, c0, "Platform's model", bold)
    ws.write(len(rows) + 4 + p, c0, "Intercept (platform)")
    ws.write_number(len(rows) + 4 + p, c0 + 1, b["model"]["beta"][0], num)
    for j, v in enumerate(names, start=1):
        ws.write(len(rows) + 4 + p + j, c0, f"{v} (platform)")
        ws.write_number(len(rows) + 4 + p + j, c0 + 1, b["model"]["beta"][j], num)
    ws.write(len(rows) + 5 + 2 * p, c0, "R² (platform)")
    ws.write_number(len(rows) + 5 + 2 * p, c0 + 1, b["model"]["r2"], pct)
    ws.write(len(rows) + 6 + 2 * p, c0, "CV(RMSE) % (platform)")
    ws.write_number(len(rows) + 6 + 2 * p, c0 + 1, b["model"]["cv_rmse"] or 0, pct)
    ws.freeze_panes(1, 0)

    # ---------------------------------------------------------------- reporting
    rp = wb.add_worksheet("Reporting")
    hdr = ["From", "To", f"Metered {unit}".strip()] + names + ["Adjusted baseline", "Savings", "Cumulative savings"]
    for j, h in enumerate(hdr):
        rp.write(0, j, h, head)
    pc, sc, cc = 3 + p, 4 + p, 5 + p
    for i, r in enumerate(rep_rows, start=1):
        rp.write(i, 0, r["from"])
        rp.write(i, 1, r["to"])
        rp.write_number(i, 2, r["energy"], num)
        for j, x in enumerate(r["x"]):
            rp.write_number(i, 3 + j, x, num)
        terms = "".join(f"+Baseline!{model['Coefficient: ' + v]}*{cell(i, 3 + j)}" for j, v in enumerate(names))
        rp.write_formula(i, pc, f"=Baseline!{model['Intercept']}{terms}", num)
        rp.write_formula(i, sc, f"={cell(i, pc)}-{cell(i, 2)}", num)
        rp.write_formula(i, cc, f"={cell(i, sc)}" if i == 1 else f"={cell(i - 1, cc)}+{cell(i, sc)}", num)
    m = len(rep_rows)
    t0 = m + 2
    rp.set_column(0, 1, 11)
    rp.set_column(2, cc, 15)
    tot = {}
    rp.write(t0, 0, "Total", bold)
    for c in (2, pc, sc):
        rp.write_formula(t0, c, f"=SUM({cell(1, c)}:{cell(max(m, 1), c)})" if m else "=0", num)
        tot[c] = cell(t0, c, row_abs=True, col_abs=True)
    summary = [("Savings, % of the adjusted baseline", f"={tot[sc]}/{tot[pc]}*100", pct),
               ("Reporting intervals (m)", f"=COUNT({cell(1, 2)}:{cell(max(m, 1), 2)})", None),
               ("t (90 %, baseline degrees of freedom)", f"=TINV(0.1,Baseline!{model['Degrees of freedom']})", num),
               ("Fractional savings uncertainty (90 %)", None, pct),
               ("Savings uncertainty ±", None, num),
               ("Platform: savings", savings["savings"] if savings else None, num),
               ("Platform: uncertainty ±", (savings.get("uncertainty") or {}).get("absolute") if savings else None, num)]
    cells = {}
    for k, (label, f, fmt) in enumerate(summary):
        rp.write(t0 + 2 + k, 0, label, bold)
        cells[label] = cell(t0 + 2 + k, 3, row_abs=True, col_abs=True)
    for k, (label, f, fmt) in enumerate(summary):
        r = t0 + 2 + k
        if label == "Fractional savings uncertainty (90 %)":
            f = (f"={cells['t (90 %, baseline degrees of freedom)']}*1.26*Baseline!{model['CV(RMSE) %']}/100"
                 f"*SQRT(Baseline!{model['n (intervals)']}/{cells['Reporting intervals (m)']}*(1+2/Baseline!{model['n (intervals)']}))"
                 f"/ABS({tot[sc]}/{tot[pc]})")
        if label == "Savings uncertainty ±":
            f = f"=ABS({tot[sc]})*{cells['Fractional savings uncertainty (90 %)']}"
        if isinstance(f, str):
            rp.write_formula(r, 3, f, fmt)
        elif f is not None:
            rp.write_number(r, 3, f, fmt)
    rp.freeze_panes(1, 0)
    wb.close()
    return out.getvalue()


def _src(s: dict) -> str:
    k = s["kind"]
    if k == "meter":
        return f"meter {s['meter']}"
    if k in ("counter", "integral"):
        return f"{k} of {s['tag']}" + (f" × {s['factor']}" if s.get("factor", 1) != 1 else "")
    if k in ("cdd", "hdd"):
        return f"{k.upper()} of {s['tag']} (base {s['base']} °C)"
    if k in ("hours", "avg"):
        return f"{k} of {s['tag']}"
    if k == "constant":
        return str(s["value"])
    if k == "asset_count":
        return f"count of {s['template']}" + (f" with {s['attr']} = {s.get('equals')}" if s.get("attr") else "")
    return k
