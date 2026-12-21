"""`correlator migrate` (create or update the incidents schema in platform-db) and
`correlator run`. Settings come from environment variables (config.py)."""

import argparse
import logging

from alembic import command
from alembic.config import Config as AlembicConfig
from alembic.script import ScriptDirectory
from confluent_kafka import KafkaException
from pydantic import ValidationError
from sqlalchemy import exc as sa_exc

from correlator import runner
from correlator.config import SERVICE, Settings
from py_common.logs import configure_logging, get_logger

logger = get_logger()


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="correlator", description="Groups the detector's anomalies into incidents."
    )
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("run", help="read the anomalies topic until stopped (SIGTERM or Ctrl+C)")
    commands.add_parser("migrate", help="create or update the incidents schema in platform-db")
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

    if args.command == "run":
        return run(settings)
    try:
        revision = migrate(settings.database_url)
    except sa_exc.OperationalError as exc:
        logger.critical("database migration failed", database=settings.database_for_logs, err=exc)
        return 1
    logger.info("database migrated", revision=revision, database=settings.database_for_logs)
    return 0


def run(settings: Settings) -> int:
    try:
        runner.run(settings)
    except (sa_exc.SQLAlchemyError, KafkaException, runner.TopicError, OSError) as exc:
        # Crash-only: stop, and let Compose or Kubernetes start a fresh process. What was
        # not marked as read is read again; its anomalies stored already are repeats.
        logger.critical("correlator failed", err=exc)
        return 1
    return 0


def alembic_config(database_url: str) -> AlembicConfig:
    """Alembic's settings for this service, without an alembic.ini file."""
    config = AlembicConfig()
    config.set_main_option("script_location", "correlator:migrations")
    config.attributes["database_url"] = database_url
    return config


def migrate(database_url: str) -> str:
    """Apply every migration not applied yet; returns the database's revision."""
    config = alembic_config(database_url)
    logging.getLogger("alembic").setLevel(logging.WARNING)  # values inside the text
    command.upgrade(config, "head")
    return ScriptDirectory.from_config(config).get_current_head() or "none"
