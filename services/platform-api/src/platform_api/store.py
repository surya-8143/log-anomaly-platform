"""The API's own tables in platform-db, in their own schema, `api` (ADR 0047).

- **users:** who may sign in to the dashboard, with what role (ADR 0048). The password is
  stored as an argon2 hash (passwords.py), never as itself. A user with no hash never
  signs in with a password: only a viewer may be one, the demo account.
- **refresh_tokens:** every refresh token issued (ADR 0049), by its ID (the JWT's `jti`),
  never the token itself. A sign-in is a family: each refresh replaces its token by a
  new one in the same family (`replaced_at`), and logout or the reuse of a replaced token
  revokes the whole family (`revoked_at`).
- **chaos_starts:** every fault started through the API (ADR 0054): by whom, with what
  role, and the fault chaos-controller made (`chaos.faults`). chaos-controller does not
  know who asked; this does. The viewers' rows are what the demo limit counts.
- **retraining_requests:** an admin's wish to retrain the models now (ADR 0108). A timed job
  in the cluster looks for it: the API can start nothing.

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
    ForeignKey,
    Identity,
    Index,
    Integer,
    MetaData,
    String,
    Table,
    Uuid,
    func,
)

SCHEMA = "api"
ROLES = ("admin", "viewer")
# Lower case, so "Admin" and "admin" are one user; 3 to 64 characters.
USERNAME = r"^[a-z0-9][a-z0-9._-]{2,63}$"

metadata = MetaData(
    schema=SCHEMA,
    naming_convention={
        "ix": "ix_%(table_name)s_%(column_0_name)s",
        "uq": "uq_%(table_name)s_%(column_0_name)s",
        "ck": "ck_%(table_name)s_%(constraint_name)s",
        "pk": "pk_%(table_name)s",
        "fk": "fk_%(table_name)s_%(column_0_name)s",
    },
)

users = Table(
    "users",
    metadata,
    Column("user_id", BigInteger, Identity(always=True), primary_key=True),
    Column("username", String(64), nullable=False, unique=True),
    Column("password_hash", String(255)),  # argon2, with its settings; none: the demo account
    Column("role", String(8), nullable=False),
    Column("created_at", DateTime(timezone=True), nullable=False, server_default=func.now()),
    CheckConstraint(f"role IN {ROLES}", name="role"),
    CheckConstraint(f"username ~ '{USERNAME}'", name="username"),
    CheckConstraint("password_hash IS NOT NULL OR role = 'viewer'", name="password"),
)

refresh_tokens = Table(
    "refresh_tokens",
    metadata,
    Column("token_id", Uuid, primary_key=True),  # the JWT's jti
    Column("family_id", Uuid, nullable=False),  # one sign-in
    Column("user_id", BigInteger, ForeignKey(users.c.user_id, ondelete="CASCADE"), nullable=False),
    Column("issued_at", DateTime(timezone=True), nullable=False),
    Column("expires_at", DateTime(timezone=True), nullable=False),
    Column("replaced_at", DateTime(timezone=True)),  # refreshed: a newer token took over
    Column("revoked_at", DateTime(timezone=True)),  # logout, reuse, or a new password
    Index(None, "family_id"),
    Index(None, "user_id"),
    Index(None, "expires_at"),
)

chaos_starts = Table(
    "chaos_starts",
    metadata,
    Column("start_id", BigInteger, Identity(always=True), primary_key=True),
    Column("user_id", BigInteger, ForeignKey(users.c.user_id, ondelete="CASCADE"), nullable=False),
    Column("role", String(8), nullable=False),  # the user's, when it started
    Column("scenario", String(32), nullable=False),
    Column("duration_s", Integer),  # null: the scenario's own
    Column("at", DateTime(timezone=True), nullable=False),  # the API's clock
    Column("fault_id", BigInteger, nullable=False),  # chaos.faults.id (another schema: no key)
    CheckConstraint(f"role IN {ROLES}", name="role"),
    Index(None, "role", "at"),  # the demo limit: the viewers' latest start
)

retraining_requests = Table(
    "retraining_requests",
    metadata,
    Column("request_id", BigInteger, Identity(always=True), primary_key=True),
    Column("user_id", BigInteger, ForeignKey(users.c.user_id, ondelete="CASCADE"), nullable=False),
    Column("at", DateTime(timezone=True), nullable=False),  # the API's clock
)
