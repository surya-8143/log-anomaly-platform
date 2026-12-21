"""Alembic's entry point: runs the migrations in `versions/` against the database.

`detector migrate` passes the database URL in `config.attributes`. Everything, Alembic's
own version table included, lives in the `detector` schema, so these migrations never
see log-ingestor's or chaos-controller's tables (and the other way round).
"""

from alembic import context
from sqlalchemy import create_engine, pool, text

from detector.store import SCHEMA, metadata

config = context.config
url: str = config.attributes["database_url"]

engine = create_engine(url, poolclass=pool.NullPool)
with engine.connect() as connection:
    # The version table goes in the schema, so the schema must exist first.
    connection.execute(text(f"CREATE SCHEMA IF NOT EXISTS {SCHEMA}"))
    connection.commit()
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
