"""The OEE check of step 4.2: the platform's OEE against the tally sheet, shift by shift and over the period."""
from __future__ import annotations

KEYS = ("availability", "performance", "quality", "oee")


async def compare(p) -> tuple[list[dict], dict]:
    o = await p.platform.production.oee("line-1", p.first, p.last)
    tally = p.line.tally()
    plat = {(s["date"], s["name"]): s for s in o["shifts"]}
    rows = []
    for t in tally["shifts"]:
        s = plat.get((t["date"], t["shift"]))
        rows.append({"date": t["date"], "shift": t["shift"], "tally": t, "platform": s,
                     "diff": {k: abs((s or {}).get(k, 0) - t[k]) for k in KEYS} | {"total": (s or {}).get("total", 0) - t["total"], "good": (s or {}).get("good", 0) - t["good"]}})
    total = {"tally": tally["total"], "platform": o["total"], "diff": {k: abs(o["total"][k] - tally["total"][k]) for k in KEYS},
             "extra_platform_shifts": sorted(set(plat) - {(t["date"], t["shift"]) for t in tally["shifts"]}), "losses": o["losses"]}
    return rows, total


def print_sheet(rows, total, coded) -> None:
    pc = lambda v: f"{100 * v:6.2f}"                     # noqa: E731
    print(f"Stops coded from the tally sheet: {coded}\n")
    print(f"{'Date':<11} {'Shift':<8} {'Bottles':>8} {'Good':>8}   {'OEE tally':>9} {'OEE platform':>12} {'diff (pp)':>9}")
    for r in rows:
        t, s = r["tally"], r["platform"] or {}
        print(f"{r['date']:<11} {r['shift']:<8} {t['total']:>8} {t['good']:>8}   {pc(t['oee']):>9} {pc(s.get('oee') or 0):>12} {100 * r['diff']['oee']:>9.4f}")
    t, s = total["tally"], total["platform"]
    print(f"\n{'Two weeks':<20} {t['total']:>8} {t['good']:>8}   {pc(t['oee']):>9} {pc(s['oee']):>12} {100 * total['diff']['oee']:>9.4f}")
    print("  " + "   ".join(f"{k}: tally {pc(t[k])} / platform {pc(s[k])}" for k in KEYS[:3]))
    print("\nLosses (platform):")
    for L in total["losses"][:8]:
        print(f"  {L['reason']:<28} {L['count']:>4} stops {L['seconds'] / 60:>8.1f} min{'  (planned)' if L['planned'] else ''}")
