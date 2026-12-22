"""Full-text search over log_events.message: a GIN index of its 'simple' words (ADR 0050).

On the parent table: Postgres builds it on every partition, and every partition made
later gets it too. About 2 s and 2 MB for half a million lines; `ingestor-migrate` runs
before the ingestor writes.

Then ANALYZE: Postgres knows how often a word occurs only from statistics of the indexed
expression, which ANALYZE collects. Without them a search for a rare word, newest first,
walked back through every line (4.3 s on the laptop's 500,000 lines); with them it uses
the index (0.6 ms). Later partitions are analyzed by autovacuum as they fill.

Revision ID: 0002
Revises: 0001
Create Date: 2026-12-22
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0002"
down_revision: str | None = "0001"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_index(
        "ix_log_events_message_search",
        "log_events",
        [sa.text("to_tsvector('simple'::regconfig, message)")],
        postgresql_using="gin",
    )
    op.execute("ANALYZE log_events")


def downgrade() -> None:
    op.drop_index("ix_log_events_message_search", table_name="log_events")
