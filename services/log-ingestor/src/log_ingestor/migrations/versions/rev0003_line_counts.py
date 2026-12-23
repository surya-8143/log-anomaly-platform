"""Lines per minute, and an index of the error lines (ADR 0077).

- **log_counts:** how many lines each UTC minute has, by service and template. The
  platform API sums a span's minutes from it instead of counting every line. It starts
  empty: the ingestor counts the lines stored before it at its next start
  (`Store.check_counts`), not this migration, because in Compose this migration runs while
  the older ingestor is still writing lines it does not count.
- **ix_log_events_errors:** the error and fatal lines only, by service and time, on every
  partition (the ones made later too). An incident's error lines come from it instead of
  from all its services' lines.

Revision ID: 0003
Revises: 0002
Create Date: 2026-12-23
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0003"
down_revision: str | None = "0002"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "log_counts",
        sa.Column("minute", sa.DateTime(timezone=True), nullable=False),
        sa.Column("service", sa.String(64), nullable=False),
        sa.Column("template_id", sa.Integer(), nullable=False),
        sa.Column("lines", sa.Integer(), nullable=False),
        sa.PrimaryKeyConstraint("minute", "service", "template_id", name=op.f("pk_log_counts")),
    )
    op.create_index(op.f("ix_log_counts_template_id"), "log_counts", ["template_id", "minute"])
    op.create_index(
        "ix_log_events_errors",
        "log_events",
        ["service", "time"],
        postgresql_where=sa.text("severity IN ('error', 'fatal')"),
    )


def downgrade() -> None:
    op.drop_index("ix_log_events_errors", table_name="log_events")
    op.drop_table("log_counts")
