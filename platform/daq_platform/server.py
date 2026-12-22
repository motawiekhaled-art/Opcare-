"""Production entry point: python -m daq_platform.server

Environment:
  OPCARE_DB_URL        postgresql://opcare@localhost/opcare   (or sqlite:///var/lib/opcare/daq.db)
  OPCARE_MQTT_URL      mqtts://broker:8883
  OPCARE_MQTT_USERNAME / OPCARE_MQTT_PASSWORD_FILE / OPCARE_MQTT_CA / OPCARE_MQTT_CERT / OPCARE_MQTT_KEY
  OPCARE_API_TOKENS_FILE  optional: JSON {"<token>": {"user": "scada-gw", "role": "viewer"}} for machines and scripts
  OPCARE_ADMIN_USER / OPCARE_ADMIN_PASSWORD_FILE  first admin, created only when the database has no users yet
                       (no file: a random password is generated and written once to the log)
  OPCARE_SCHEMA_DIR    directory with the connector spec schemas
  OPCARE_SECRETS_DIR   optional: folder shared with the main edge agent (same computer) where device passwords entered
                       on the screens are stored; without it they are managed on the edge nodes themselves
  OPCARE_AVAILABLE_TYPES  optional: comma-separated connector types installed at the sites (others are refused)
  OPCARE_HTTP_HOST / OPCARE_HTTP_PORT (default 0.0.0.0:8080)
  OPCARE_HTTPS_CERT / OPCARE_HTTPS_KEY / OPCARE_HTTPS_PORT (default 8443): HTTPS (TLS 1.2 or newer) on a second port;
                       deploy/ publishes only this port to the network and keeps plain HTTP on the computer itself
  OPCARE_SESSION_IDLE_MIN  sign people out after this many idle minutes (default 60; 0 = only the 12-hour limit)
  OPCARE_LOGIN_BANNER  optional system use notification shown above the sign-in box
  OPCARE_MAX_BODY_MB   largest request body accepted (default 32)
  OPCARE_LOGIN_IP_FAILURES  failed sign-ins from one address in 5 minutes before it is blocked for 5 minutes (default 20)
  OPCARE_LICENCE_FILE  optional: a licence file Opcare issued, installed at start when newer than the one installed (7.2)
"""
from __future__ import annotations

import asyncio
import json
import logging
import os
import secrets
import ssl

import uvicorn

from opcare_connector_sdk import SchemaValidator

from .accounts import Accounts
from .api import create_app
from .bus import PahoBus
from .services import Platform
from .store import Store


async def serve(platform: Platform, tokens: dict, host: str, port: int) -> None:
    await platform.start()
    accounts = Accounts(platform.store)
    e = os.environ
    admin = e.get("OPCARE_ADMIN_USER", "admin")
    if e.get("OPCARE_ADMIN_PASSWORD_FILE"):
        with open(e["OPCARE_ADMIN_PASSWORD_FILE"]) as fh:
            password, generated = fh.read().strip(), False
    else:
        password, generated = secrets.token_urlsafe(12) + "7", True
    if await accounts.ensure_admin(admin, password) and generated:
        logging.getLogger("daq.platform").warning("first admin '%s' created with password %s - sign in and change it",
                                                  admin, password)
    app = create_app(platform, tokens, accounts=accounts)
    servers = [uvicorn.Server(uvicorn.Config(app, host=host, port=port, log_level="warning", access_log=False,
                                             server_header=False))]
    cert, key = e.get("OPCARE_HTTPS_CERT"), e.get("OPCARE_HTTPS_KEY")
    if cert and key:
        if os.path.exists(cert) and os.path.exists(key):
            servers.append(uvicorn.Server(https_config(app, host, int(e.get("OPCARE_HTTPS_PORT", "8443")), cert, key)))
        else:
            logging.getLogger("daq.platform").warning("HTTPS certificate %s or key %s missing: serving plain HTTP only "
                                                      "(run deploy/setup.py https)", cert, key)
    try:
        await run_servers(servers)
    finally:
        await platform.stop()


def https_config(app, host: str, port: int, cert: str, key: str) -> uvicorn.Config:
    """TLS 1.2 or newer only, the platform's own certificate (deploy/setup.py issues it from the site CA)."""
    cfg = uvicorn.Config(app, host=host, port=port, log_level="warning", access_log=False, server_header=False,
                         ssl_certfile=cert, ssl_keyfile=key, ssl_version=ssl.PROTOCOL_TLS_SERVER)
    cfg.load()
    cfg.ssl.minimum_version = ssl.TLSVersion.TLSv1_2
    return cfg


async def run_servers(servers: list) -> None:
    """Serve on every port; when one server stops (a signal reaches only one of them), stop the others too."""
    tasks = [asyncio.create_task(s.serve()) for s in servers]
    await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
    for s in servers:
        s.should_exit = True
    await asyncio.gather(*tasks, return_exceptions=True)


def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s")
    e = os.environ
    with open(e["OPCARE_MQTT_PASSWORD_FILE"]) as fh:
        password = fh.read().strip()
    bus = PahoBus(e["OPCARE_MQTT_URL"], "opcare-platform", e["OPCARE_MQTT_USERNAME"], password,
                  e.get("OPCARE_MQTT_CA"), e.get("OPCARE_MQTT_CERT"), e.get("OPCARE_MQTT_KEY"))
    tokens = {}
    if e.get("OPCARE_API_TOKENS_FILE"):
        with open(e["OPCARE_API_TOKENS_FILE"]) as fh:
            tokens = json.load(fh)
    types = {t.strip() for t in e.get("OPCARE_AVAILABLE_TYPES", "").split(",") if t.strip()} or None
    platform = Platform(Store(e["OPCARE_DB_URL"]), bus, SchemaValidator(e.get("OPCARE_SCHEMA_DIR", "/opcare/schemas")),
                        available_types=types, secrets_dir=e.get("OPCARE_SECRETS_DIR") or None)
    asyncio.run(serve(platform, tokens, e.get("OPCARE_HTTP_HOST", "0.0.0.0"), int(e.get("OPCARE_HTTP_PORT", "8080"))))


if __name__ == "__main__":
    main()
