"""Print named XSD type definitions (CI diagnostics: to fix a schema validation failure without the schema files at hand).

    python tools/ci/xsd_types.py <folder with .xsd files> TypeName [TypeName ...]
"""
import pathlib
import sys
import xml.etree.ElementTree as ET

XS = "{http://www.w3.org/2001/XMLSchema}"
folder, names = pathlib.Path(sys.argv[1]), set(sys.argv[2:])
for f in sorted(folder.rglob("*.xsd")):
    root = ET.parse(f).getroot()
    for t in list(root.iter(XS + "complexType")) + list(root.iter(XS + "simpleType")):
        if t.get("name") in names:
            for d in t.iter(XS + "annotation"):
                d.clear()
            print(f"===== {f.name} {t.get('name')}")
            print(ET.tostring(t, encoding="unicode"))
