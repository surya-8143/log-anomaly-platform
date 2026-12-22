"""The demo account: a viewer with no password (ADR 0048).

api.users.password_hash may now be empty: such a user never signs in with a password.
Only a viewer may be one. The row `demo` is that account; a user already named demo
becomes it.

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
    op.alter_column(
        "users", "password_hash", existing_type=sa.String(255), nullable=True, schema="api"
    )
    op.create_check_constraint(
        op.f("ck_users_password"),
        "users",
        "password_hash IS NOT NULL OR role = 'viewer'",
        schema="api",
    )
    op.execute(
        "INSERT INTO api.users (username, password_hash, role) VALUES ('demo', NULL, 'viewer')"
        " ON CONFLICT (username) DO UPDATE SET password_hash = NULL, role = 'viewer'"
    )


def downgrade() -> None:
    op.execute("DELETE FROM api.users WHERE password_hash IS NULL")
    op.drop_constraint(op.f("ck_users_password"), "users", schema="api", type_="check")
    op.alter_column(
        "users", "password_hash", existing_type=sa.String(255), nullable=False, schema="api"
    )
