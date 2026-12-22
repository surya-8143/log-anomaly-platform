"""What the detector ran, and from when (ADR 0046).

MLflow's alias says which versions should run; only the detector knows which ones did.
So every load at start, swap, refused version and fallback to the cache becomes one row
in `detector.model_events` (store.py), written by the detector alone. The platform API
reads them to say which version judged a past incident, also after the alias has moved.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Literal

Kind = Literal["loaded", "cached", "swapped", "refused"]
KINDS: tuple[Kind, ...] = ("loaded", "cached", "swapped", "refused")
DETAIL_CHARS = 500  # a reason is a sentence; an exception's text can run much longer


@dataclass(frozen=True)
class ModelEvent:
    """One thing that happened to one model:

    - **loaded:** at start, the version the alias points at, now judging (with
      MODELS_FROM=folders: the folder's files, no version);
    - **cached:** at start, the version loaded last, from the cache, because the registry
      could not be asked or refused the alias's version (`detail` says why);
    - **swapped:** while running, the alias moved and this version now judges
      (`previous`: the version it replaced);
    - **refused:** a version failed its checks and is never tried again (`detail`: why).
    """

    at: datetime  # the detector's clock
    model: str  # shop_windows or shop_traces
    kind: Kind
    version: int | None  # None: from a folder
    sha256: str | None = None  # the version's manifest (in MLflow, its sha256 tag)
    previous: int | None = None
    detail: str | None = None


def reason(exc: BaseException) -> str:
    """An exception as an event's detail: its type and text, cut to DETAIL_CHARS."""
    return f"{type(exc).__name__}: {exc}"[:DETAIL_CHARS]


def wall_clock() -> datetime:
    return datetime.now(UTC)
