"""Edge agent (Architecture OSS-DAQ-ARC-001 section 6.1).

Watches the retained configuration topics of its site(s) and keeps one connector running per
configured source; stops it when the configuration is deleted. It also answers `test_connection`
for configurations that are not saved yet (the configuration screen's "Test connection" button),
on the admin topic of component `edge-agent`.

Control (spec 12a): with `controls` ({type: control connector factory}), a source whose retained control document
(opcare/v1/{site}/control/{source}) is present and enabled runs the control connector; otherwise the read-only one. A
change of the document's `enabled` restarts the source with the other one. The production agent starts the image
`opcare/connector-{type}-control` instead of `opcare/connector-{type}` in the same case.

Placement (spec 6 rule 9): a source whose configuration names an `edge_id` runs on that edge node only; the
others run on the site's main edge node. An agent that is not the main one (the OPC Classic bridge on a Windows
host, a second gateway) answers only on its own admin component `agent-{edge_id}` and starts only its sources.

This version runs connectors in-process (development, tests, demo, single-box sites). The production
agent applies the same rules but starts one container per source (`opcare/connector-{type}`) with the
environment of spec section 3; only `_start`/`_stop` differ.
"""
from __future__ import annotations

import asyncio
import json
import logging
import pathlib
import tempfile
import uuid
from typing import Callable

from opcare_connector_sdk import ConnectorError, Env, JsonLog, Runtime, SchemaValidator, now_iso

log = logging.getLogger("daq.agent")
AGENT_ID = "edge-agent"


class LocalAgent:
    def __init__(self, bus, connectors: dict[str, Callable[[], object]], validator: SchemaValidator,
                 site: str = "+", edge_id: str = "edge-local", log_level: str = "warn",
                 secrets_dir: str | pathlib.Path | None = None, main: bool = True, controls: dict | None = None):
        """bus: InMemoryBus-like (publish/subscribe/client). connectors: {type: factory}.
        secrets_dir: OPCARE_SECRETS_DIR given to every connector (device passwords); default a private temp dir.
        main: the site's main edge node (runs every source without an edge_id).
        controls: {type: control connector factory} (spec 12a); a type without one always runs read-only."""
        self.bus, self.factories, self.validate = bus, connectors, validator
        self.site, self.edge_id, self.log_level, self.main = site, edge_id, log_level, main
        self.secrets = pathlib.Path(secrets_dir) if secrets_dir else pathlib.Path(tempfile.mkdtemp(prefix="opcare-agent-"))
        self.secrets.mkdir(parents=True, exist_ok=True)
        (self.secrets / "mqtt_password").write_text("local")
        self.running: dict[tuple[str, str], tuple[Runtime, asyncio.Task]] = {}
        self.controls = controls or {}
        self.control_on: dict[tuple[str, str], bool] = {}   # the source's control document present and enabled
        self.variant: dict[tuple[str, str], tuple[str, bool]] = {}  # running source -> (type, control image)
        self._control_validator = None
        self._loop: asyncio.AbstractEventLoop | None = None
        self._queue: asyncio.Queue | None = None
        self._subs: list[int] = []
        self._task: asyncio.Task | None = None

    # ------------------------------------------------------------ lifecycle
    async def start(self) -> None:
        self._loop, self._queue = asyncio.get_running_loop(), asyncio.Queue()
        push = lambda t, p: self._loop.call_soon_threadsafe(self._queue.put_nowait, (t, p))  # noqa: E731
        self._task = asyncio.create_task(self._consume())
        self._subs.append(self.bus.subscribe(f"opcare/v1/{self.site}/config/+", push))
        if self.controls:
            self._subs.append(self.bus.subscribe(f"opcare/v1/{self.site}/control/+", push))
        for component in self.components:
            self._subs.append(self.bus.subscribe(f"opcare/v1/{self.site}/admin/{component}/req", push))

    @property
    def components(self) -> list[str]:
        """The admin components this agent answers: its own, and `edge-agent` on the main node."""
        return ([AGENT_ID] if self.main else []) + [agent_component(self.edge_id)]

    def mine(self, cfg: dict) -> bool:
        edge = cfg.get("edge_id")
        return edge == self.edge_id or (edge is None and self.main)

    async def stop(self) -> None:
        for sid in self._subs:
            self.bus.unsubscribe(sid)
        for key in list(self.running):
            await self._stop(key)
        if self._task:
            self._task.cancel()
            await asyncio.gather(self._task, return_exceptions=True)

    async def _consume(self) -> None:
        while True:
            topic, payload = await self._queue.get()
            parts = topic.split("/")
            try:
                if parts[3] == "config":
                    await self._on_config(parts[2], parts[4], payload)
                elif parts[3] == "control":
                    await self._on_control(parts[2], parts[4], payload)
                elif parts[3] == "admin":
                    asyncio.create_task(self._on_admin(parts[2], payload, parts[4]))
            except Exception:
                log.exception("agent failed handling %s", topic)

    # ------------------------------------------------------------ connectors
    async def _on_config(self, site: str, source_id: str, payload: bytes) -> None:
        key = (site, source_id)
        if not payload:                                   # deleted (spec 5.2)
            await self._stop(key)
            return
        try:
            doc = json.loads(payload)
            ctype = doc.get("type")
        except ValueError:
            return
        if not self.mine(doc):
            if key in self.running:                       # moved to another edge node: stop here, keep its status
                await self._stop(key, clear_status=False)
            return
        if key in self.running:                           # the running connector applies new revisions itself
            return
        if ctype not in self.factories:
            log.warning("no connector available for type %s (source %s)", ctype, source_id)
            return
        self._start(key, ctype)

    async def _on_control(self, site: str, source_id: str, payload: bytes) -> None:
        key = (site, source_id)
        try:
            on = bool(payload) and bool(json.loads(payload).get("enabled"))
        except (ValueError, AttributeError):
            on = False
        self.control_on[key] = on
        if key in self.variant:
            ctype, is_control = self.variant[key]
            if is_control != (on and ctype in self.controls):
                await self._stop(key, clear_status=False)
                self._start(key, ctype)
                log.info("source %s/%s now runs the %s connector", site, source_id, "control" if on else "read-only")

    def _parts(self, key: tuple[str, str], ctype: str):
        """(runtime class, connector factory, validator): the control ones while the source's control document is
        enabled and a control connector exists for its type (spec 12a), the read-only ones otherwise."""
        if self.control_on.get(key) and ctype in self.controls:
            from opcare_connector_sdk.testing import find_schemas
            from opcare_control import ControlRuntime
            if self._control_validator is None:
                self._control_validator = SchemaValidator(find_schemas().parent)       # schemas/ and schemas-control/
            return ControlRuntime, self.controls[ctype], self._control_validator
        return Runtime, self.factories[ctype], self.validate

    def _start(self, key: tuple[str, str], ctype: str) -> None:
        site, source_id = key
        rt_cls, factory, validator = self._parts(key, ctype)
        env = Env({"OPCARE_SITE": site, "OPCARE_EDGE_ID": self.edge_id, "OPCARE_SOURCE_ID": source_id,
                   "OPCARE_MQTT_URL": "mqtt://local", "OPCARE_MQTT_USERNAME": f"src-{source_id}",
                   "OPCARE_MQTT_PASSWORD_FILE": str(self.secrets / "mqtt_password"),
                   "OPCARE_SECRETS_DIR": str(self.secrets), "OPCARE_LOG_LEVEL": self.log_level})
        rt = rt_cls(factory(), env=env, client=self.bus.client(), validator=validator, log=JsonLog(source_id, self.log_level))
        self.running[key] = (rt, asyncio.create_task(rt.main()))
        self.variant[key] = (ctype, rt_cls is not Runtime)
        log.info("started %s%s connector for %s/%s", ctype, " control" if rt_cls is not Runtime else "", site, source_id)

    async def _stop(self, key: tuple[str, str], clear_status: bool = True) -> None:
        entry = self.running.pop(key, None)
        self.variant.pop(key, None)
        if entry:
            rt, task = entry
            rt.request_stop()
            await asyncio.gather(task, return_exceptions=True)
            # remove the retained status so a deleted source does not linger as "stopped"
            if clear_status:
                self.bus.publish(f"opcare/v1/{key[0]}/status/{key[1]}", b"", retain=True)
            log.info("stopped connector for %s/%s", *key)

    # ------------------------------------------------------------ test before save
    async def _on_admin(self, site: str, payload: bytes, component: str = AGENT_ID) -> None:
        try:
            req = json.loads(payload)
            rid, op = req["request_id"], req["op"]
        except (ValueError, KeyError, TypeError):
            return
        res = {"spec": "1.0", "request_id": rid, "src": component, "ts": now_iso(), "done": True}
        try:
            if op == "ping":
                result = {"types": sorted(self.factories), "running": len(self.running), "edge_id": self.edge_id, "main": self.main}
            elif op in ("test_connection", "browse"):
                args = req.get("args") or {}
                result = await asyncio.wait_for(self._probe(args.get("config"), op, args),
                                                max(req.get("timeout_ms", 10000) / 1000 - 0.2, 0.5))
            else:
                raise ConnectorError("OP_UNSUPPORTED", f"agent operation '{op}' is not supported")
            res.update(ok=True, result=result)
        except ConnectorError as exc:
            res.update(ok=False, error=exc.as_dict())
        except asyncio.TimeoutError:
            res.update(ok=False, error={"code": "TIMEOUT", "message": "test did not finish in time"})
        except Exception as exc:                          # noqa: BLE001
            log.exception("probe failed")
            res.update(ok=False, error={"code": "INTERNAL", "message": str(exc)[:300]})
        self.bus.publish(f"opcare/v1/{site}/admin/{component}/res", json.dumps(res))

    async def _probe(self, cfg: dict | None, op: str = "test_connection", args: dict | None = None) -> dict:
        if not isinstance(cfg, dict) or cfg.get("type") not in self.factories:
            raise ConnectorError("OP_UNSUPPORTED", f"no connector available for type {cfg and cfg.get('type')}")
        errors = self.validate(f"protocols/{cfg['type']}.config.schema.json", cfg)
        connector = self.factories[cfg["type"]]()
        connector.secrets_dir = self.secrets
        if not errors:
            errors = await connector.validate(cfg)
        if errors:
            raise ConnectorError("CFG_INVALID", "; ".join(errors)[:1000])
        running = self.running.get((cfg["site"], cfg["source_id"]))
        if running and running[0].running and running[0].c.type == cfg["type"]:
            connector = running[0].c        # the saved source runs: reuse it (a UDP port or serial line opens once)
        if op == "browse":
            if not getattr(connector, "capabilities", {}).get("browse"):
                raise ConnectorError("OP_UNSUPPORTED", f"the {cfg['type']} connector cannot browse")
            return await connector.browse({**(args or {}), "config": cfg})
        return await connector.test_connection(cfg)       # opens its own short-lived connection


def agent_component(edge_id: str) -> str:
    """The admin component of the agent of edge node `edge_id` (spec 6 rule 9)."""
    return f"agent-{edge_id}"


def probe_request(op: str, args: dict, user: str, timeout_ms: int = 10000) -> dict:
    return {"spec": "1.0", "request_id": str(uuid.uuid4()), "op": op, "args": args, "timeout_ms": timeout_ms,
            "requested_by": user, "ts": now_iso()}
