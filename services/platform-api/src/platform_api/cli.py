"""The command line, as Compose runs it (environment variables as in config.py):

platform-api migrate    create or update the API's role and its `api` schema in platform-db,
                        then the admin account from API_ADMIN_USERNAME / API_ADMIN_PASSWORD
platform-api serve      answer HTTP requests on HOST:PORT (needs JWT_SECRET)
platform-api openapi    write the OpenAPI document to contracts/openapi.json, or with
                        --check fail if it is not up to date (no settings needed)
"""

import argparse
import logging
import socket
import threading
from pathlib import Path
from wsgiref.simple_server import WSGIServer

import psycopg
import uvicorn
from alembic import command
from alembic.config import Config as AlembicConfig
from alembic.script import ScriptDirectory
from fastapi import FastAPI
from prometheus_client import start_http_server
from pydantic import ValidationError
from sqlalchemy import create_engine, make_url
from sqlalchemy import exc as sa_exc

from platform_api import openapi
from platform_api.access import alone, check_not_owner, prepare
from platform_api.app import create_app
from platform_api.config import SERVICE, Settings
from platform_api.users import Seeded, seed_admin
from py_common.logs import configure_logging, get_logger

logger = get_logger()


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="platform-api", description="The dashboard's API over platform-db."
    )
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser(
        "migrate", help="create or update the API's role and its schema in platform-db"
    )
    commands.add_parser("serve", help="answer HTTP requests on HOST:PORT")
    document = commands.add_parser(
        "openapi", help=f"write the OpenAPI document ({openapi.DOCUMENT}) from the code"
    )
    document.add_argument("--check", action="store_true", help="only check it is up to date")
    document.add_argument("--output", type=Path, default=openapi.DOCUMENT, help="%(default)s")
    args = parser.parse_args(argv)

    if args.command == "openapi":  # from the code alone: the settings do not matter
        configure_logging(SERVICE)
        return export(args.output, check=args.check)
    try:
        settings = Settings()
    except ValidationError as exc:
        configure_logging(SERVICE)
        problems = "; ".join(
            f"{'.'.join(map(str, error['loc'])).upper() or 'SETTINGS'}: {error['msg']}"
            for error in exc.errors(include_input=False)  # never a password
        )
        logger.critical("invalid settings", detail=problems)
        return 2
    configure_logging(SERVICE, settings.log_level)
    if args.command == "serve":
        return serve(settings)
    try:
        settings.check_owner_url()
    except ValueError as exc:
        logger.critical("invalid settings", detail=f"SETTINGS: {exc}")
        return 2
    try:
        # One at a time, until the admin account is there too: several can start at once.
        with alone(settings.admin_database_url):
            revision = migrate(settings.admin_database_url, settings.database_url)
            admin = seed(settings)
    except (psycopg.OperationalError, sa_exc.OperationalError) as exc:
        logger.critical(
            "database migration failed", database=settings.admin_database_for_logs, err=str(exc)
        )
        return 1
    logger.info(
        "database migrated",
        revision=revision,
        role=settings.role,
        database=settings.database_for_logs,
    )
    if admin is None:
        logger.warning(
            "no admin account set up", hint="put API_ADMIN_PASSWORD in .env, then migrate again"
        )
    else:
        logger.info(f"admin account {admin}", username=settings.api_admin_username)
    return 0


def serve(settings: Settings) -> int:
    if settings.jwt_secret is None:
        logger.critical("invalid settings", detail="JWT_SECRET: not set (put it in .env, ADR 0049)")
        return 2
    try:
        refused = check_not_owner(settings.database_url)
    except (psycopg.OperationalError, sa_exc.OperationalError) as exc:
        logger.critical("database not reachable", database=settings.database_for_logs, err=str(exc))
        return 1
    if refused is not None:
        logger.critical("invalid settings", detail=refused)
        return 2
    logger.info(
        "api starting",
        port=settings.port,
        metrics_port=settings.metrics_port,
        database=settings.database_for_logs,
    )
    try:
        listener = bind(settings.host, settings.port)
        metrics, _ = start_metrics(settings)
    except OSError as exc:
        logger.critical("api failed to start", err=str(exc))
        return 1
    try:
        build_server(settings).run(sockets=[listener])  # until SIGTERM or Ctrl+C
    finally:
        metrics.shutdown()  # stops serving ...
        metrics.server_close()  # ... and closes its socket
    return 0


def export(path: Path, *, check: bool) -> int:
    """The OpenAPI document (ADR 0060): written, or with `check` compared with `path`."""
    if check:
        if openapi.is_current(path):
            return 0
        logger.error("openapi document out of date: run `task api:openapi`", path=path.as_posix())
        return 1
    openapi.write(path)
    logger.info("openapi document written", path=path.as_posix())
    return 0


def start_metrics(settings: Settings) -> tuple[WSGIServer, threading.Thread]:
    """Prometheus's /metrics on METRICS_PORT, in a thread of its own (ADR 0059)."""
    return start_http_server(settings.metrics_port, addr=settings.host)


def bind(host: str, port: int) -> socket.socket:
    """The listening socket, opened before the server starts (as in chaos-controller)."""
    family = socket.AF_INET6 if ":" in host else socket.AF_INET
    return socket.create_server((host, port), family=family)


def build_server(settings: Settings, app: FastAPI | None = None) -> uvicorn.Server:
    """The HTTP server as `serve` runs it. Tests pass their own `app`."""
    # uvicorn's own lines put values inside the text: warnings only.
    logging.getLogger("uvicorn.error").setLevel(logging.WARNING)
    return uvicorn.Server(
        uvicorn.Config(
            app or create_app(settings),
            host=settings.host,
            port=settings.port,
            log_config=None,  # keep the logging set up by configure_logging
            access_log=False,
            server_header=False,
            # /api/ws/live (ADR 0056): dashboards send a few small messages only. Pings every
            # 20 s (uvicorn's default) close the sockets of dashboards that went away.
            ws="wsproto",
            ws_max_size=65_536,
        )
    )


def seed(settings: Settings) -> Seeded | None:
    """As the API's role, creates or updates the admin account; None without a password."""
    if settings.api_admin_password is None:
        return None
    engine = create_engine(settings.database_url)
    try:
        return seed_admin(
            engine, settings.api_admin_username, settings.api_admin_password.get_secret_value()
        )
    finally:
        engine.dispose()


def alembic_config(database_url: str) -> AlembicConfig:
    """Alembic's settings for this service, without an alembic.ini file."""
    config = AlembicConfig()
    config.set_main_option("script_location", "platform_api:migrations")
    config.attributes["database_url"] = database_url
    return config


def migrate(admin_database_url: str, database_url: str) -> str:
    """As platform-db's owner, creates or updates the API's role (DATABASE_URL's user and
    password) and its schema; then, as that role, applies every migration not applied
    yet. Returns the database's revision."""
    own = make_url(database_url)
    prepare(admin_database_url, str(own.username), str(own.password))
    config = alembic_config(database_url)
    logging.getLogger("alembic").setLevel(logging.WARNING)  # values inside the text
    command.upgrade(config, "head")
    return ScriptDirectory.from_config(config).get_current_head() or "none"
