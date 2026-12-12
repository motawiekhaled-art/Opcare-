"""Build sunspec_connector/models.json — the SunSpec information models in the compact form the connector uses — from
the SunSpec Alliance's model definitions (https://github.com/sunspec/models, JSON, Apache-2.0; the same files ship in
pysunspec2 under sunspec2/models/json).

    python connectors/sunspec/tools/gen_models.py <directory with model_*.json>

Kept per point: name, type, size (registers), scale-factor point, units, label, access, mandatory flag and symbols;
per group: name, label, count (a number, a count point's name, or 0 = repeats to the end of the model) and groups.
Vendor models (63000-65534) are left out.
"""
import json
import pathlib
import sys

OUT = pathlib.Path(__file__).resolve().parents[1] / "sunspec_connector" / "models.json"


def group(g: dict) -> dict:
    out = {"n": g["name"], "l": g.get("label", ""), "p": []}
    if "count" in g:
        out["c"] = g["count"]
    for p in g.get("points", []):
        q = [p["name"], p["type"], p.get("size", 1), p.get("sf"), p.get("units"), p.get("label", ""), p.get("access", "R"), p.get("mandatory") == "M"]
        if p.get("symbols"):
            q.append({str(s["value"]): s["name"] for s in p["symbols"]})
        out["p"].append(q)
    if g.get("groups"):
        out["g"] = [group(x) for x in g["groups"]]
    return out


def main(src: str) -> None:
    models = {}
    for f in sorted(pathlib.Path(src).glob("model_*.json"), key=lambda x: int(x.stem.split("_")[1])):
        mid = int(f.stem.split("_")[1])
        if mid >= 63000:
            continue
        m = json.loads(f.read_text())
        models[str(mid)] = {"label": m["group"].get("label", ""), "g": group(m["group"])}
    OUT.write_text(json.dumps({"source": "SunSpec Alliance information models (github.com/sunspec/models, Apache-2.0), converted by tools/gen_models.py",
                               "models": models}, separators=(",", ":"), ensure_ascii=False) + "\n")
    print(f"{len(models)} models, {OUT.stat().st_size // 1024} KB -> {OUT}")


if __name__ == "__main__":
    main(sys.argv[1])
