"""Alembic's entry point: runs the migrations in `versions/` against the database.

`platform-api migrate` passes DATABASE_URL in `config.attributes`: the migrations run as
the API's own role, so it owns every table in `api`, Alembic's version table included.
The schema itself was made before, by platform-db's owner (access.py): the role may not
create one.
"""

from alembic import context
from sqlalchemy import create_engine, pool

from platform_api.store import SCHEMA, metadata

config = context.config
url: str = config.attributes["database_url"]

engine = create_engine(url, poolclass=pool.NullPool)
with engine.connect() as connection:
    context.configure(
        connection=connection,
        target_metadata=metadata,
        version_table_schema=SCHEMA,
        include_schemas=True,
        include_name=lambda name, kind, _: kind != "schema" or name == SCHEMA,
    )
    with context.begin_transaction():
        context.run_migrations()
engine.dispose()
