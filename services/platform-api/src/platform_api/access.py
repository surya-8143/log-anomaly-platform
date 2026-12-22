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

`check_not_owner` runs when `platform-api serve` starts: the server refuses to run as a
superuser or as the database's owner, whatever its settings say.
"""

import psycopg
from psycopg import sql
from sqlalchemy import create_engine, make_url, text

from platform_api.store import SCHEMA

READ_ALL = "pg_read_all_data"


def prepare(admin_url: str, role: str, password: str) -> None:
    """Creates or updates the role and its schema, in one transaction."""
    conninfo = make_url(admin_url).set(drivername="postgresql").render_as_string(False)
    name = sql.Identifier(role)
    with psycopg.connect(conninfo, connect_timeout=10) as connection:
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
