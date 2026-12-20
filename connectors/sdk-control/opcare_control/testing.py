"""Test harness for control connectors: the read-only Harness with the ControlRuntime and both schema folders."""
from __future__ import annotations

import io
import time
import uuid
from datetime import datetime, timezone

from opcare_connector_sdk import JsonLog, SchemaValidator
from opcare_connector_sdk.testing import Harness, find_schemas

from . import ControlRuntime


class ControlHarness(Harness):
    def __init__(self, connector, **kw):
        super().__init__(connector, **kw)
        self.validate = SchemaValidator(find_schemas().parent)          # schemas/ and schemas-control/
        self.log = io.StringIO()
        self.rt = ControlRuntime(connector, env=self.env, client=self.mq, validator=self.validate,
                                 log=JsonLog(self.source_id, "debug", self.log))

    def control(self, points: list[dict], enabled: bool = True, revision: int = 1, **kw) -> None:
        self.mq.deliver(f"{self.base}/control/{self.source_id}",
                        {"spec": "1.0", "revision": revision, "source_id": self.source_id, "enabled": enabled, "points": points, **kw})

    async def write(self, tag_id: str, value, reason: str = "Test from the conformance kit", expires_s: float = 60,
                    command_id: str | None = None, timeout_ms: int = 8000) -> dict:
        exp = datetime.fromtimestamp(time.time() + expires_s, timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z")
        return await self.admin("write", {"command_id": command_id or str(uuid.uuid4()), "tag_id": tag_id, "value": value,
                                          "reason": reason, "expires": exp}, timeout_ms)

    def events(self, prefix: str = "control.") -> list[dict]:
        return [m for m in self.mq.msgs("event") if m["type"].startswith(prefix)]
