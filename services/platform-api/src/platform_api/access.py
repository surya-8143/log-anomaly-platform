"""The API's access to platform-db (ADR 0047): its own role, which reads everything and
writes nothing but its own schema.

`prepare` runs as platform-db's owner (ADMIN_DATABASE_URL), before the API's migrations:

- **The role** (DATABASE_URL's user) is created if missing, and its password set to
  DATABASE_URL's every time, so a changed password takes effect at the next migrate. It
  may log in, and nothing more: no superuser, no new databases or roles, no replication,
  no way around row security.
- **It joins `pg_read_all_data`** (Postgres 14 and later): it may read every table in
  every schema, also tables other services create later, and may do nothing else to
  them.
- **The `api` schema** is created if missing, owned by the role.

The migrations then run as the role itself (migrations/env.py), so every table in `api`
is its own, and nothing else is.

`alone` keeps a second `platform-api migrate` waiting until the first is done: in Kubernetes
each copy of the API migrates before it starts, and several can start at once (ADR 0089).

`check_not_owner` runs when `platform-api serve` starts: the server refuses to run as a
superuser or as the database's owner, whatever its settings say.
"""

from collections.abc import Iterator
from contextlib import contextmanager

import psycopg
from psycopg import sql
from sqlalchemy import create_engine, make_url, text

from platform_api.store import SCHEMA

READ_ALL = "pg_read_all_data"
# The number of the Postgres advisory lock that a running `migrate` holds.
MIGRATE_LOCK = 0x4D4947  # "MIG"


@contextmanager
def alone(admin_url: str) -> Iterator[None]:
    """Runs the block when no other `migrate` runs. The lock belongs to the connection: it is
    gone with it, also when the process is killed."""
    with psycopg.connect(_conninfo(admin_url), connect_timeout=10, autocommit=True) as connection:
        connection.execute("SELECT pg_advisory_lock(%s)", (MIGRATE_LOCK,))
        yield


def prepare(admin_url: str, role: str, password: str) -> None:
    """Creates or updates the role and its schema, in one transaction."""
    name = sql.Identifier(role)
    with psycopg.connect(_conninfo(admin_url), connect_timeout=10) as connection:
        exists = connection.execute("SELECT 1 FROM pg_roles WHERE rolname = %s", (role,)).fetchone()
        if exists is None:
            connection.execute(sql.SQL("CREATE ROLE {}").format(name))
        connection.execute(
            sql.SQL(
                "ALTER ROLE {} WITH LOGIN INHERIT NOSUPERUSER NOCREATEDB NOCREATEROLE"
                " NOREPLICATION NOBYPASSRLS PASSWORD {}"
            ).format(name, sql.Literal(password))
        )
        connection.execute(sql.SQL("GRANT {} TO {}").format(sql.Identifier(READ_ALL), name))
        schema = sql.Identifier(SCHEMA)
        connection.execute(
            sql.SQL("CREATE SCHEMA IF NOT EXISTS {} AUTHORIZATION {}").format(schema, name)
        )
        connection.execute(sql.SQL("ALTER SCHEMA {} OWNER TO {}").format(schema, name))


def _conninfo(url: str) -> str:
    """For psycopg itself, which does not know SQLAlchemy's postgresql+psycopg://."""
    return make_url(url).set(drivername="postgresql").render_as_string(False)


def check_not_owner(database_url: str) -> str | None:
    """Why the login in `database_url` must not serve the API, or None: a superuser, or
    the owner of the database, could change every service's data (ADR 0047)."""
    engine = create_engine(database_url)
    try:
        with engine.connect() as connection:
            row = connection.execute(
                text(
                    "SELECT r.rolsuper, d.datdba = r.oid AS owns FROM pg_roles r, pg_database d"
                    " WHERE r.rolname = current_user AND d.datname = current_database()"
                )
            ).one()
    finally:
        engine.dispose()
    if row.rolsuper:
        return "DATABASE_URL logs in as a superuser: use the API's own role"
    if row.owns:
        return "DATABASE_URL logs in as the database's owner: use the API's own role"
    return None
