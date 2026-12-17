"""The GHG Protocol worksheet for a period (roadmap step 3.3): the activity data, the emission factors (each version
with its source) and the global warming potentials, with every emission worked out by live spreadsheet formulas —
activity × factor per gas × GWP, summed by scope and month — so a reviewer can recalculate the inventory in Excel or
LibreOffice independently of the platform, and sign it off."""
from __future__ import annotations

import io

import xlsxwriter
from xlsxwriter.utility import xl_rowcol_to_cell as cell

from .carbon import BLENDS, GWP, NOT_KYOTO


def build(inv: dict, factors: list[dict], sources: dict, site: str = "") -> bytes:
    gwp = inv["gwp"]
    out = io.BytesIO()
    wb = xlsxwriter.Workbook(out, {"in_memory": True})
    bold = wb.add_format({"bold": True})
    head = wb.add_format({"bold": True, "bg_color": "#1F3A5F", "font_color": "#FFFFFF", "text_wrap": True, "valign": "top"})
    num = wb.add_format({"num_format": "#,##0.000"})
    fine = wb.add_format({"num_format": "0.000000000"})
    note = wb.add_format({"italic": True, "font_color": "#555555", "text_wrap": True, "valign": "top"})

    # ---------------------------------------------------------------- read me
    rd = wb.add_worksheet("Read me")
    rd.set_column(0, 0, 30)
    rd.set_column(1, 1, 100)
    lines = [("Inventory", f"Greenhouse-gas inventory, {site}"), ("Period", f"{inv['from']} to {inv['to']} (to excluded), by {inv['interval']}"),
             ("Standard", "GHG Protocol Corporate Accounting and Reporting Standard; Scope 2 Guidance (location-based and market-based)"),
             ("Boundary", "Operational control: the compound operator's own sources in Scopes 1 and 2; the residents' homes reported "
                          "apart as Scope 3"),
             ("Global warming potentials", f"IPCC {gwp}, 100-year (sheet GWP)"),
             ("Method", "tCO2e = activity × (kg CO2 + kg CH4 × GWP(CH4) + kg N2O × GWP(N2O)) per unit ÷ 1000; refrigerants: kg × the blend's GWP; "
                        "factors published as CO2e only are used as they are. Each month uses the factor version in force on its first day. "
                        "HCFC-22 (R-22) is not a Kyoto gas: a memo line outside the scopes."),
             ("Platform's totals (t CO2e)", f"Scope 1 {inv['totals']['scope1']:.3f}; Scope 2 location-based {inv['totals']['scope2_location']:.3f}; "
                                            f"market-based {inv['totals']['scope2_market']:.3f}; Scope 3 {inv['totals']['scope3']:.3f}"),
             ("", ""), ("Reviewed by", ""), ("Organisation", ""), ("Signature and date", ""), ("Agrees with the platform (yes / no)", ""), ("Remarks", "")]
    for i, (k, v) in enumerate(lines):
        rd.write(i, 0, k, bold)
        rd.write(i, 1, v, note if k in ("Method", "Boundary") else None)

    # ---------------------------------------------------------------- GWP
    gw = wb.add_worksheet("GWP")
    gw.write_row(0, 0, ["Gas", f"GWP-100 ({gwp})"], head)
    gref = {}
    for i, (g, v) in enumerate(GWP[gwp].items(), start=1):
        gw.write(i, 0, g)
        gw.write_number(i, 1, v)
        gref[g] = "GWP!" + cell(i, 1, row_abs=True, col_abs=True)
    r0 = len(GWP[gwp]) + 2
    gw.write_row(r0, 0, ["Refrigerant", "GWP of the blend (formula)", "Composition"], head)
    bref = {}
    for i, (b, comp) in enumerate(BLENDS.items(), start=r0 + 1):
        gw.write(i, 0, b)
        gw.write_formula(i, 1, "=" + "+".join(f"{share}*{gref[c]}" for c, share in comp.items()), num)
        gw.write(i, 2, ", ".join(f"{int(s * 100)} % {c}" for c, s in comp.items()))
        bref[b] = "GWP!" + cell(i, 1, row_abs=True, col_abs=True)
    gw.set_column(0, 0, 14)
    gw.set_column(1, 1, 22)
    gw.set_column(2, 2, 40)

    # ---------------------------------------------------------------- factors
    fs = wb.add_worksheet("Factors")
    hdr = ["Factor", "Valid from", "Unit", "kg CO2 / unit", "kg CH4 / unit", "kg N2O / unit", "kg CO2e / unit (published)", "Refrigerant",
           "kg CO2e / unit (formula)", "Source", "Derivation"]
    fs.write_row(0, 0, hdr, head)
    fref = {}
    for i, f in enumerate(factors, start=1):
        fs.write(i, 0, f["factor_id"])
        fs.write(i, 1, f["valid_from"])
        fs.write(i, 2, f["unit"])
        for j, g in ((3, "co2"), (4, "ch4"), (5, "n2o"), (6, "co2e")):
            if f.get(g) is not None:
                fs.write_number(i, j, f[g], fine)
        if f.get("refrigerant"):
            fs.write(i, 7, f["refrigerant"])
            fs.write_formula(i, 8, f"={bref[f['refrigerant']]}", fine)
        elif f.get("co2e") is not None:
            fs.write_formula(i, 8, f"={cell(i, 6)}", fine)
        else:
            fs.write_formula(i, 8, f"={cell(i, 3)}+{cell(i, 4)}*{gref['CH4']}+{cell(i, 5)}*{gref['N2O']}", fine)
        fs.write(i, 9, f.get("source") or "")
        fs.write(i, 10, f.get("derivation") or "")
        fref[(f["factor_id"], f["valid_from"])] = i
    fs.set_column(0, 0, 26)
    fs.set_column(1, 8, 14)
    fs.set_column(9, 10, 60)

    # ---------------------------------------------------------------- calculation
    cs = wb.add_worksheet("Calculation")
    hdr = ["Source", "Name", "Scope", "Category", "Quality", "From", "To", "Activity", "Unit", "Factor (version)", "kg CO2", "kg CH4", "kg N2O",
           "kg CO2e / unit", "t CO2e", "Market-based factor", "t CO2e market-based", "Kyoto"]
    cs.write_row(0, 0, hdr, head)
    r = 1
    for s in inv["sources"]:
        for v in s["values"]:
            if v["activity"] is None:
                continue
            fr = fref[(v["factor"]["factor_id"], v["factor"]["valid_from"])]
            cs.write_row(r, 0, [s["source_id"], s["name"], s["scope"], s["category"], s["quality"], v["from"], v["to"]])
            cs.write_number(r, 7, v["activity"], num)
            cs.write(r, 8, s["unit"])
            cs.write(r, 9, f"{v['factor']['factor_id']} @ {v['factor']['valid_from']}")
            for j, col in ((10, 3), (11, 4), (12, 5)):
                cs.write_formula(r, j, f'=IF(Factors!{cell(fr, col)}="","",{cell(r, 7)}*Factors!{cell(fr, col)})', fine)
            cs.write_formula(r, 13, f"=Factors!{cell(fr, 8)}", fine)
            cs.write_formula(r, 14, f"={cell(r, 7)}*{cell(r, 13)}/1000", fine)
            if s["scope"] == 2:
                m = v["market"]
                mr = fref[(m["factor_id"], m["valid_from"])]
                cs.write(r, 15, f"{m['factor_id']} @ {m['valid_from']}" + (" (location fallback)" if m.get("fallback") else ""))
                cs.write_formula(r, 16, f"={cell(r, 7)}*Factors!{cell(mr, 8)}/1000", fine)
            fac = next((f for f in factors if f["factor_id"] == v["factor"]["factor_id"] and f["valid_from"] == v["factor"]["valid_from"]), {})
            cs.write(r, 17, "no (memo)" if fac.get("refrigerant") in NOT_KYOTO else "yes")
            r += 1
    last = max(r - 1, 1)
    cs.set_column(0, 1, 22)
    cs.set_column(2, 17, 13)
    cs.freeze_panes(1, 0)

    # ---------------------------------------------------------------- summary
    sm = wb.add_worksheet("Summary")
    rng = lambda c: f"Calculation!${chr(65 + c)}$2:${chr(65 + c)}${last + 1}"      # noqa: E731
    sm.write_row(0, 0, ["Month from", "Scope 1", "Scope 2 location-based", "Scope 2 market-based", "Scope 1 + 2", "Scope 3 (residents)", "Memo: not Kyoto"], head)
    for i, x in enumerate(inv["intervals"], start=1):
        sm.write(i, 0, x["from"])
        crit = f'{rng(5)},"{x["from"]}"'
        sm.write_formula(i, 1, f'=SUMIFS({rng(14)},{rng(2)},1,{rng(17)},"yes",{crit})', num)
        sm.write_formula(i, 2, f'=SUMIFS({rng(14)},{rng(2)},2,{crit})', num)
        sm.write_formula(i, 3, f'=SUMIFS({rng(16)},{rng(2)},2,{crit})', num)
        sm.write_formula(i, 4, f"={cell(i, 1)}+{cell(i, 2)}", num)
        sm.write_formula(i, 5, f'=SUMIFS({rng(14)},{rng(2)},3,{rng(17)},"yes",{crit})', num)
        sm.write_formula(i, 6, f'=SUMIFS({rng(14)},{rng(17)},"no (memo)",{crit})', num)
    n = len(inv["intervals"])
    sm.write(n + 1, 0, "Total", bold)
    for j in range(1, 7):
        sm.write_formula(n + 1, j, f"=SUM({cell(1, j)}:{cell(max(n, 1), j)})", num)
    sm.write(n + 3, 0, "Platform's totals", bold)
    for j, k in enumerate(("scope1", "scope2_location", "scope2_market", "scope12", "scope3", "memo_not_kyoto"), start=1):
        sm.write_number(n + 3, j, inv["totals"][k], num)
    sm.set_column(0, 0, 14)
    sm.set_column(1, 6, 18)
    wb.close()
    return out.getvalue()
