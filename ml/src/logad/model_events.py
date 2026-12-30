"""What logad decided about the live models, for everyone to read (ADR 0106).

The detector's table ``detector.model_events`` (ADR 0046) says what it ran and from when. The
decisions about new versions go there too, so one list tells the whole way of a version:

- ``passed``, ``rejected``: what the retraining's exam said (``logad.retrain``);
- ``promoted``, ``dropped``: what came of its time beside the champion (``logad.promotion``).
"""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from datetime import UTC, datetime
from typing import Literal

from logad.shop import connect

Kind = Literal["passed", "rejected", "promoted", "dropped"]
DETAIL_CHARS = 500  # as the detector's own (model_events.py there)

INSERT_SQL = """
INSERT INTO detector.model_events (at, model, kind, version, sha256, previous, detail)
VALUES (%s, %s, %s, %s, %s, %s, %s)
"""


@contextmanager
def told(
    database_url: str,
    model: str,
    kind: Kind,
    version: int,
    *,
    sha256: str | None,
    detail: str,
    previous: int | None = None,
) -> Iterator[None]:
    """Stores the event once the block has done what it tells of; not if the block fails."""
    with connect(database_url) as connection:  # commits at the end, or rolls back
        row = (datetime.now(UTC), model, kind, version, sha256, previous, detail[:DETAIL_CHARS])
        connection.execute(INSERT_SQL, row)
        yield
