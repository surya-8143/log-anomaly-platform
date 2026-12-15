"""Alembic's entry point: runs the migrations in `versions/` against the database.

`shop-orders migrate` passes the database URL in `config.attributes`. The alembic
command line (see `alembic.ini`) falls back to the DATABASE_URL setting.
"""

from alembic import context
from sqlalchemy import create_engine, pool

from shop_orders.config import Settings
from shop_orders.models import Base

config = context.config
url: str = config.attributes.get("database_url") or Settings().database_url

if context.is_offline_mode():
    # `alembic upgrade --sql`: print the SQL instead of running it.
    context.configure(url=url, target_metadata=Base.metadata, literal_binds=True)
    with context.begin_transaction():
        context.run_migrations()
else:
    # Migrations run once, before the service starts: a plain (not async) connection.
    engine = create_engine(url, poolclass=pool.NullPool)
    with engine.connect() as connection:
        context.configure(connection=connection, target_metadata=Base.metadata)
        with context.begin_transaction():
            context.run_migrations()
    engine.dispose()
