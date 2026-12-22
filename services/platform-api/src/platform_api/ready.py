"""/readyz (ADR 0059): whether the API can serve, for Compose's health check and, later,
k3s's readiness probe. /healthz says only that the process answers.

Ready means platform-db answers and the API's own migrations are all applied: without
either, no route works, signing in included. The tables of the other services the API
reads (sources.py) are checked too, but a missing one does not make it unready: only
the routes reading it fail, and its own service's migrations create it. They are listed,
so that the answer says which.

The live feed's state is shown (reading, or waiting for Redpanda and its topics), not
required: the REST routes work without it (ADR 0056).
"""

from __future__ import annotations

from dataclasses import dataclass

from alembic.config import Config as AlembicConfig
from alembic.script import ScriptDirectory
from sqlalchemy import Engine, String, bindparam, column, select, table, text
from sqlalchemy.dialects.postgresql import ARRAY
from sqlalchemy.exc import SQLAlchemyError

from platform_api import sources, store
from py_common.logs import get_logger

logger = get_logger()

STATEMENT_TIMEOUT_MS = 2_000  # a database too slow for this is not ready either


def head() -> str:
    """The revision the code's migrations end at."""
    config = AlembicConfig()
    config.set_main_option("script_location", "platform_api:migrations")
    return ScriptDirectory.from_config(config).get_current_head() or "none"


def tables() -> list[str]:
    """Every table the API reads, its own and the other services', as schema.name."""
    metadatas = (
        store.metadata,
        sources.log_ingestor,
        sources.detector,
        sources.correlator,
        sources.chaos_controller,
    )
    return sorted(
        f"{table.schema or 'public'}.{table.name}"
        for metadata in metadatas
        for table in metadata.tables.values()
    )


@dataclass(frozen=True)
class Readiness:
    ready: bool
    reason: str | None  # why not, for people
    migrations: str | None  # the database's revision
    missing: list[str]  # tables not there


_VERSION = table("alembic_version", column("version_num"), schema=store.SCHEMA)
_MISSING = text(
    "SELECT name FROM unnest(:names) AS name WHERE to_regclass(name) IS NULL ORDER BY name"
).bindparams(bindparam("names", type_=ARRAY(String)))


def check(engine: Engine, wanted: str, names: list[str]) -> Readiness:
    """Asks platform-db, as the API's role."""
    try:
        with engine.connect() as connection:
            connection.execute(text(f"SET LOCAL statement_timeout = {STATEMENT_TIMEOUT_MS}"))
            revision = connection.execute(select(_VERSION.c.version_num)).scalar()
            missing = list(connection.execute(_MISSING, {"names": names}).scalars())
    except SQLAlchemyError as exc:
        logger.warning("not ready: platform-db not reachable", reason=type(exc).__name__)
        return Readiness(False, "platform-db not reachable", None, [])
    if revision != wanted:
        reason = f"the API's migrations are at {revision}, not {wanted}: run migrate"
        return Readiness(False, reason, revision, missing)
    return Readiness(True, None, revision, missing)
