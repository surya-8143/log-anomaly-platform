"""The command line, as Compose runs it (environment variables as in config.py):

platform-api migrate    create or update the API's role and its `api` schema in platform-db,
                        then the admin account from API_ADMIN_USERNAME / API_ADMIN_PASSWORD
"""

import argparse
import logging

import psycopg
from alembic import command
from alembic.config import Config as AlembicConfig
from alembic.script import ScriptDirectory
from pydantic import ValidationError
from sqlalchemy import create_engine, make_url
from sqlalchemy import exc as sa_exc

from platform_api.access import prepare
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
    parser.parse_args(argv)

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
    try:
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
