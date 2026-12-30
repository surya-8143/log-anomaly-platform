"""What happened to the models: which the detector ran, and from when (ADR 0046), and how
new ones fared (ADR 0106).

MLflow's alias says which versions should run; only the detector knows which ones did.
So every load at start, swap, refused version and fallback to the cache becomes one row
in `detector.model_events` (store.py). The platform API reads them to say which version
judged a past incident, also after the alias has moved.

The same table holds the way of a new version: what the retraining decided about it
(``logad retrain``), from when it judged beside the champion (shadow.py), and what was
decided after that (``logad promote``). logad writes its decisions there itself.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Literal, get_args

Kind = Literal[
    "loaded", "cached", "swapped", "refused",
    "passed", "rejected", "shadow", "promoted", "dropped",
]  # fmt: skip
KINDS: tuple[Kind, ...] = get_args(Kind)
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
      A challenger is also refused when it fails while judging;
    - **shadow:** a challenger judges the same minutes beside the champion from now on, and
      alerts nobody (`detail`: beside which version).

    And written by logad (ml/src/logad/promotion.py):

    - **passed**, **rejected:** what the retraining's exam said of a new version;
    - **promoted**, **dropped:** what was decided about a challenger after its time beside
      the champion.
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
