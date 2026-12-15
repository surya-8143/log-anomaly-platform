"""Alembic's entry point: runs the migrations in `versions/` against the database.

`log-ingestor migrate` passes the database URL in `config.attributes`. The alembic
command line (see `alembic.ini`) falls back to the DATABASE_URL setting.
"""

from alembic import context
from sqlalchemy import create_engine, pool

from log_ingestor.config import Settings
from log_ingestor.store import metadata

config = context.config
url: str = config.attributes.get("database_url") or Settings().database_url

if context.is_offline_mode():
    # `alembic upgrade --sql`: print the SQL instead of running it.
    context.configure(url=url, target_metadata=metadata, literal_binds=True)
    with context.begin_transaction():
        context.run_migrations()
else:
    engine = create_engine(url, poolclass=pool.NullPool)
    with engine.connect() as connection:
        context.configure(connection=connection, target_metadata=metadata)
        with context.begin_transaction():
            context.run_migrations()
    engine.dispose()
