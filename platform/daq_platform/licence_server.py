"""Opcare's licence server (roadmap step 7.2): online renewal for installations that can reach it.

    OPCARE_LICENCE_DIR=/srv/licences python -m daq_platform.licence_server --port 8090

The folder holds the licence files Opcare issued (*.opcare-licence, made with tools/licensing/opcare_licence.py).
An installation POSTs /api/licence/renew with its licence id, the signature of the licence it has, its installation
id and its usage. The server answers with the newest file issued under that licence id — only to someone who shows a
signature of a licence issued under it (so licence ids cannot be guessed into licences), and only for the bound
installation when the licence names one. Every report is appended to usage.jsonl next to the licences, which is how
Opcare sees what each site uses. The server holds no private key: licences are signed offline.
"""
from __future__ import annotations

import argparse
import json
import os
import pathlib
import time

from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import JSONResponse
from starlette.routing import Route

from .licensing import verify
from .services import ApiError


def create_app(folder: str | os.PathLike) -> Starlette:
    root = pathlib.Path(folder)

    def issued() -> dict[str, list[dict]]:
        by_id: dict[str, list[dict]] = {}
        for f in sorted(root.glob("*.opcare-licence")):
            try:
                doc = json.loads(f.read_text())
                lic, _ = verify(doc)
            except (ApiError, ValueError, OSError):
                continue
            by_id.setdefault(lic["licence_id"], []).append(doc)
        return by_id

    async def renew(request: Request):
        try:
            body = await request.json()
        except ValueError:
            return JSONResponse({"error": {"code": "BAD_REQUEST", "message": "JSON body"}}, status_code=400)
        files = issued().get(str(body.get("licence_id") or ""), [])
        if not any(f["signature"] == body.get("signature") for f in files):
            return JSONResponse({"error": {"code": "UNKNOWN_LICENCE", "message": "no licence issued with that id and signature"}}, status_code=404)
        newest = max(files, key=lambda f: (f["licence"]["issued"], f["licence"]["valid_until"]))
        bound = newest["licence"].get("installation_id")
        if bound and bound != body.get("installation_id"):
            return JSONResponse({"error": {"code": "OTHER_INSTALLATION", "message": "the licence is bound to another installation"}}, status_code=403)
        with open(root / "usage.jsonl", "a") as fh:
            fh.write(json.dumps({"ts": int(time.time() * 1000), "licence_id": body["licence_id"], "installation_id": body.get("installation_id"),
                                 "usage": body.get("usage"), "client": request.client.host if request.client else None}) + "\n")
        return JSONResponse({"licence": newest})

    async def health(request: Request):
        return JSONResponse({"ok": True, "licences": sum(len(v) for v in issued().values())})

    return Starlette(routes=[Route("/api/licence/renew", renew, methods=["POST"]), Route("/api/health", health, methods=["GET"])])


def main() -> None:
    import uvicorn
    ap = argparse.ArgumentParser()
    ap.add_argument("--folder", default=os.environ.get("OPCARE_LICENCE_DIR", "/srv/licences"))
    ap.add_argument("--host", default="0.0.0.0")
    ap.add_argument("--port", type=int, default=8090)
    a = ap.parse_args()
    uvicorn.run(create_app(a.folder), host=a.host, port=a.port, log_level="warning", server_header=False)


if __name__ == "__main__":
    main()
