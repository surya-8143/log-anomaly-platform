"""`log-ingestor migrate` and `log-ingestor run`. Settings come from environment variables."""

import argparse
import logging

from alembic import command
from alembic.config import Config as AlembicConfig
from alembic.script import ScriptDirectory
from confluent_kafka import KafkaException
from pydantic import ValidationError
from sqlalchemy import exc as sa_exc

from log_ingestor import runner
from log_ingestor.config import SERVICE, Settings
from py_common.logs import configure_logging, get_logger

logger = get_logger()


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="log-ingestor", description="Reads logs.raw, stores templated events in Postgres."
    )
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("run", help="read logs.raw until stopped (SIGTERM or Ctrl+C)")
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
    return run(settings)


def alembic_config(database_url: str) -> AlembicConfig:
    """Alembic's settings for this service, without an alembic.ini file."""
    config = AlembicConfig()
    config.set_main_option("script_location", "log_ingestor:migrations")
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


def run(settings: Settings) -> int:
    try:
        runner.run(settings)
    except (
        sa_exc.SQLAlchemyError,
        KafkaException,
        runner.PublishError,
        runner.TopicError,
        OSError,
    ) as exc:
        # Crash-only: stop, and let Compose or Kubernetes start a fresh process. What was
        # not marked as read is read again (runner.py).
        logger.critical("ingestor failed", err=exc)
        return 1
    return 0
