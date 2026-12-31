"""Start the business-complex sample (Delta Properties: three complexes) and keep it running for a demo or screenshots.

    python pilots/business-park/run.py [--port 8090] [--days 14]

Open the address it prints and sign in as admin (password Opcare@2026), or as eng.mona, op.karim, tech.ali or mgr.hany
(password Opcare-demo-2026).
"""
import argparse
import asyncio
import pathlib
import sys

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))
import park  # noqa: E402,F401  (sets the import paths)
from park_pilot import Pilot  # noqa: E402


async def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--port", type=int, default=8090)
    ap.add_argument("--days", type=int, default=62)
    a = ap.parse_args()
    async with Pilot(days=a.days, port=a.port) as p:
        print(f"Delta Properties sample: {p.base}  (admin / {p.admin_password})", flush=True)
        while True:
            await asyncio.sleep(3600)


if __name__ == "__main__":
    asyncio.run(main())
