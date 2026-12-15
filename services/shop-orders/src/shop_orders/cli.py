"""`shop-orders serve` and `shop-orders migrate`. Settings come from environment variables."""

import argparse
import logging
import socket

import uvicorn
from alembic import command
from alembic.config import Config as AlembicConfig
from alembic.script import ScriptDirectory
from fastapi import FastAPI
from pydantic import ValidationError
from sqlalchemy import exc as sa_exc

from py_common.logs import configure_logging, get_logger
from shop_orders.app import create_app
from shop_orders.config import SERVICE, Settings

logger = get_logger()


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="shop-orders", description="The demo shop's orders.")
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("serve", help="answer HTTP requests on HOST:PORT")
    commands.add_parser("migrate", help="create or update the database tables")
    args = parser.parse_args(argv)

    try:
        settings = Settings()
    except ValidationError as exc:
        configure_logging(SERVICE)
        problems = "; ".join(
            f"{'.'.join(map(str, error['loc'])).upper()}: {error['msg']}" for error in exc.errors()
        )
        logger.critical("invalid settings", detail=problems)
        return 2
    configure_logging(SERVICE, settings.log_level)

    if args.command == "migrate":
        try:
            revision = migrate(settings.database_url)
        except sa_exc.OperationalError as exc:
            logger.critical(
                "database migration failed", database=settings.database_for_logs, err=exc
            )
            return 1
        logger.info("database migrated", revision=revision, database=settings.database_for_logs)
        return 0
    return serve(settings)


def alembic_config(database_url: str) -> AlembicConfig:
    """Alembic's settings for this service, without an alembic.ini file."""
    config = AlembicConfig()
    config.set_main_option("script_location", "shop_orders:migrations")
    config.attributes["database_url"] = database_url
    return config


def migrate(database_url: str) -> str:
    """Apply every migration not applied yet; returns the database's revision."""
    config = alembic_config(database_url)
    # Alembic's lines put values inside the text; "database migrated" is written instead.
    logging.getLogger("alembic").setLevel(logging.WARNING)
    command.upgrade(config, "head")
    head = ScriptDirectory.from_config(config).get_current_head()
    return head or "none"


def serve(settings: Settings) -> int:
    logger.info(
        "orders starting",
        port=settings.port,
        payments_url=settings.payments_url,
        database=settings.database_for_logs,
        fault_hooks=settings.fault_hooks,
    )
    try:
        listener = bind(settings.host, settings.port)
    except OSError as exc:
        logger.critical("orders failed to start", err=exc)
        return 1
    # Stops on SIGTERM or Ctrl+C, after open requests finish.
    build_server(settings).run(sockets=[listener])
    return 0


def bind(host: str, port: int) -> socket.socket:
    """The listening socket, opened before the server starts. Left to uvicorn, a port in
    use would come after "orders started" (written when the app starts), as an error with
    the address inside its text, and exit code 3; here it is one "orders failed to start"
    line and exit code 1, as in the other shop services."""
    family = socket.AF_INET6 if ":" in host else socket.AF_INET
    return socket.create_server((host, port), family=family)


def build_server(settings: Settings, app: FastAPI | None = None) -> uvicorn.Server:
    """The HTTP server as `serve` runs it. Tests pass their own `app`."""
    # uvicorn's own lines put the address inside the text ("Uvicorn running on …");
    # "orders started" is written instead. Its warnings and errors still come through.
    logging.getLogger("uvicorn.error").setLevel(logging.WARNING)
    # httpx logs every call with its URL inside the text ("HTTP Request: POST …/pay_…/
    # capture"): a new template for each payment ID. The request lines and the payments
    # client's own errors already say what happened.
    logging.getLogger("httpx").setLevel(logging.WARNING)
    return uvicorn.Server(
        uvicorn.Config(
            app or create_app(settings),
            host=settings.host,
            port=settings.port,
            log_config=None,  # keep the logging set up by configure_logging
            access_log=False,  # the middleware writes one line per request
            server_header=False,
            # psycopg's async mode needs the "selector" event loop. It is the default on
            # Linux; on Windows uvicorn would pick the "proactor" one, which psycopg refuses.
            loop="asyncio:SelectorEventLoop",
        )
    )
