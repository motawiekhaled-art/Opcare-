"""The packing line's pilot in one process: the platform (API, screens, database) with the line PLC's history of the
last days written in, the line defined for OEE, and the tally sheets kept beside it (roadmap step 4.2).

    async with Pilot(days=14) as p:     # p.base, p.platform, p.store, p.line (the simulator, with its tally)
        ...
"""
from __future__ import annotations

import asyncio
import os
import pathlib
import socket
import sys
import tempfile
from datetime import datetime, timedelta

HERE = pathlib.Path(__file__).resolve().parent
ROOT = HERE.parents[1]
for p in (HERE, ROOT / "platform", ROOT / "edge", ROOT / "connectors" / "sdk-python"):
    if str(p) not in sys.path:
        sys.path.insert(0, str(p))

from packing_line import PackingLine  # noqa: E402

from daq_platform.accounts import Accounts  # noqa: E402
from daq_platform.api import create_app  # noqa: E402
from daq_platform.bus import InMemoryBus  # noqa: E402
from daq_platform.services import Platform  # noqa: E402
from daq_platform.store import Store  # noqa: E402
from opcare_connector_sdk.runtime import SchemaValidator  # noqa: E402
from opcare_connector_sdk.testing import find_schemas  # noqa: E402

TZ = "Africa/Cairo"


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


class Pilot:
    def __init__(self, days: int = 14, db: str = "sqlite://:memory:", port: int | None = None, tokens: dict | None = None, seed: int = 42,
                 admin_password: str = "Opcare@2026"):
        """days: the line's history, the last whole days up to yesterday (today is left out, so every shift is over)."""
        self.days, self.db, self.port, self.tokens, self.seed, self.admin_password = days, db, port or free_port(), tokens or {}, seed, admin_password

    async def __aenter__(self):
        return await self.start()

    async def __aexit__(self, *exc):
        await self.stop()

    async def start(self) -> "Pilot":
        import uvicorn
        os.environ.setdefault("OPCARE_TIMEZONE", TZ)
        self.store = Store(self.db)
        self.line = PackingLine(tz=self.store.tz_name, seed=self.seed)
        today = datetime.now(self.store.tz).date()
        self.first, self.last = today - timedelta(days=self.days), today
        self.line.simulate(self.first, self.days)
        await self.store.run(self.store.save_source, self.line.source(), "pilot-setup")
        for i in range(0, len(self.line.readings), 20000):
            await self.store.run(self.store.write_values, self.line.readings[i:i + 20000])
        await self.store.run(self.store.flush_rollups)
        self.secrets = pathlib.Path(tempfile.mkdtemp(prefix="pl-secrets-"))
        self.platform = Platform(self.store, InMemoryBus(), SchemaValidator(find_schemas()), available_types={"modbus"}, secrets_dir=self.secrets)
        await self.platform.start()
        await self.platform.production.save_line(self.line.line_doc(), "pilot-setup")
        await self.platform.production.save_settings({"areas": [{"area_id": "warehouse", "name": "Warehouse and dispatch", "name_ar": "المخزن والشحن",
                                                                  "shifts": [{"name": "Day", "name_ar": "النهارية", "from": "08:00", "to": "20:00", "days": [6, 0, 1, 2, 3]}]}]}, "pilot-setup")
        self.accounts = Accounts(self.store)
        await self.accounts.ensure_admin("admin", self.admin_password, "Plant manager")
        app = create_app(self.platform, self.tokens, accounts=self.accounts, login_hint={"username": "admin", "password": self.admin_password})
        self.server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=self.port, log_level="error"))
        self._srv = asyncio.create_task(self.server.serve())
        while not self.server.started:
            await asyncio.sleep(0.05)
        self.base = f"http://127.0.0.1:{self.port}"
        return self

    async def code_from_sheet(self, user: str = "supervisor") -> int:
        """The supervisor codes each stop on the tally sheet on the platform (what an operator does at the line)."""
        n = 0
        for s in self.line.sheet():
            await self.platform.production.set_reason("line-1", s["start_ms"], s["code"], None, user)
            n += 1
        return n

    async def stop(self) -> None:
        self.server.should_exit = True
        await self._srv
        await self.platform.stop()
