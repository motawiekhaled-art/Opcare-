"""The API's routes, the role each handler asks for, and whether it serves customers' people, read from api.py itself
(the pentest uses it to probe every route, the integrator manual to list them; roadmap 5.3 / 7.1 / 7.3)."""
from __future__ import annotations

import pathlib
import re

API_SOURCE = pathlib.Path(__file__).with_name("api.py")


def api_routes(source: pathlib.Path = API_SOURCE) -> list[dict]:
    """Every route of the platform with its methods and the role its handler asks for (None: no fixed role)."""
    s = source.read_text(encoding="utf-8")
    blocks = {m.group(1): m.group(2) for m in re.finditer(
        r"\n    async def (\w+)\(request[^)]*\):\n(.*?)(?=\n    (?:async )?def |\n    # ---|\n    routes = )", s, re.S)}

    def role(handler: str, depth: int = 0) -> str | None:
        b = blocks.get(handler, "")
        m = re.search(r'auth\(request, "(\w+)"(?:, tenant=True)?\)', b)
        if m:
            return m.group(1)
        d = re.search(r"await (\w+)\(request", b)
        return role(d.group(1), depth + 1) if d and depth < 2 and d.group(1) in blocks else None
    def tenant_aware(handler: str, depth: int = 0) -> bool:
        """The handler serves customer accounts (roadmap 7.1): it filters by tenant."""
        b = blocks.get(handler, "")
        if "tenant=True" in b:
            return True
        d = re.search(r"await (\w+)\(request", b)
        return tenant_aware(d.group(1), depth + 1) if d and depth < 2 and d.group(1) in blocks else False
    out = []
    for path, handler, methods in re.findall(r'Route\("([^"]+)",\s*(\w+)(?:,\s*methods=\[([^\]]*)\])?', s):
        ms = re.findall(r'"(\w+)"', methods) or ["GET"]
        for m in ms:
            out.append({"path": path, "method": m, "handler": handler, "role": role(handler), "tenant": tenant_aware(handler)})
    return out


