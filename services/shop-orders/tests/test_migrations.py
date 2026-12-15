"""The migrations build the tables the models describe, and can be undone."""

from alembic import command
from alembic.autogenerate import compare_metadata
from alembic.migration import MigrationContext
from sqlalchemy import create_engine

from orders_testing import Database
from shop_orders.cli import alembic_config, migrate
from shop_orders.models import Base


def test_the_migrations_match_the_models(database: Database) -> None:
    engine = create_engine(database.url)
    try:
        with engine.connect() as connection:
            differences = compare_metadata(MigrationContext.configure(connection), Base.metadata)
    finally:
        engine.dispose()

    assert differences == []


def test_the_migrations_can_be_undone_and_applied_again(database: Database) -> None:
    command.downgrade(alembic_config(database.url), "base")
    assert database.scalar("SELECT to_regclass('orders')::text") is None

    assert migrate(database.url) == "0001"
    assert database.scalar("SELECT to_regclass('orders')::text") == "orders"
