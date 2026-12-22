"""The API's own tables in platform-db, in their own schema, `api` (ADR 0047).

- **users:** who may sign in to the dashboard, with what role. The password is stored as
  an argon2 hash (task 6.2), never as itself.

Everything else the API shows belongs to another service, in that service's schema:
log-ingestor's `log_events` and `log_templates`, the detector's `detector`, the
correlator's `incidents`, chaos-controller's `chaos`. The API only reads those (its role
can do nothing else, access.py). The services are the ones the detector scores, so they
need no table here.
"""

from sqlalchemy import (
    BigInteger,
    CheckConstraint,
    Column,
    DateTime,
    Identity,
    MetaData,
    String,
    Table,
    func,
)

SCHEMA = "api"
ROLES = ("admin", "viewer")

metadata = MetaData(
    schema=SCHEMA,
    naming_convention={
        "ix": "ix_%(table_name)s_%(column_0_name)s",
        "uq": "uq_%(table_name)s_%(column_0_name)s",
        "ck": "ck_%(table_name)s_%(constraint_name)s",
        "pk": "pk_%(table_name)s",
    },
)

users = Table(
    "users",
    metadata,
    Column("user_id", BigInteger, Identity(always=True), primary_key=True),
    Column("username", String(64), nullable=False, unique=True),
    Column("password_hash", String(255), nullable=False),  # argon2, encoded with its settings
    Column("role", String(8), nullable=False),
    Column("created_at", DateTime(timezone=True), nullable=False, server_default=func.now()),
    CheckConstraint(f"role IN {ROLES}", name="role"),
    # Lower case, so "Admin" and "admin" are one user; 3 to 64 characters.
    CheckConstraint("username ~ '^[a-z0-9][a-z0-9._-]{2,63}$'", name="username"),
)
