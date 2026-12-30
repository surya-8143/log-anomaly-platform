"""What a service wrote in one window, as the row the window model scores (ADR 0035).

The row's columns are the model's features, in the order ``windows.json`` lists them
(``logad.shop_windows.feature_names``):

- ``key=<key>``, one per key the service wrote in training: how many lines had that key;
- ``unseen``: lines with any other key;
- ``lines``, ``errors``, ``warnings``, ``requests``, ``server_errors``: counts, as
  ``logad export`` counts them (``build_windows``);
- ``duration_p50_ms``, ``duration_p95_ms``, ``duration_max_ms``: the requests' durations
  (the median, the 95th percentile with linear interpolation, the maximum), or 0 when the
  window has no request with a duration, such as a silent service's. They are computed
  as polars computes them, to the last bit (`quantile`).

A window's lines are kept as they came (their keys), not as counts: the columns are only
fixed when the window is scored, by whichever model is loaded then.
"""

from __future__ import annotations

import math
from collections import Counter
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta

import numpy as np
import numpy.typing as npt

from detector.lines import Line

KEY = "key="
UNSEEN = "unseen"
FIELDS = ("lines", "errors", "warnings", "requests", "server_errors")
DURATIONS = ("duration_p50_ms", "duration_p95_ms", "duration_max_ms")
EPOCH = datetime(1970, 1, 1, tzinfo=UTC)

Row = npt.NDArray[np.float64]


def window_start(time: datetime, length: timedelta) -> datetime:
    """The start of the window `time` falls in: windows are whole multiples of `length`
    since 1970 (UTC), as polars' ``dt.truncate`` cuts them."""
    step = length // timedelta(microseconds=1)
    micros = (time - EPOCH) // timedelta(microseconds=1)
    return EPOCH + timedelta(microseconds=micros // step * step)


def keys_of(features: Sequence[str]) -> list[str]:
    """The training keys named by a model's features, in order."""
    return [name.removeprefix(KEY) for name in features if name.startswith(KEY)]


def expected_features(keys: Sequence[str]) -> list[str]:
    """The features of a model trained on `keys`: what ``windows.json`` must list."""
    return [f"{KEY}{key}" for key in keys] + [UNSEEN, *FIELDS, *DURATIONS]


def quantile(ordered: Sequence[float], q: float) -> float:
    """The `q` quantile of `ordered` (sorted, not empty), interpolating linearly, with
    the arithmetic polars uses (``logad export``'s median and 95th percentile). NumPy's
    gives the same value but can differ in the last bit."""
    at = (len(ordered) - 1) * q
    below = int(at)
    lower, upper = ordered[below], ordered[math.ceil(at)]
    if lower == upper:
        return float(lower)
    return float((at - below) * (upper - lower) + lower)


def feature_row(
    known: Sequence[str],
    keys: Mapping[str, int],
    counts: Sequence[int],
    durations: Sequence[float],
) -> Row:
    """The features of a model trained on the keys `known`, in ``expected_features`` order,
    of a window whose lines had `keys`; `counts` are its FIELDS, `durations` its DURATIONS."""
    unseen = sum(keys.values()) - sum(keys.get(key, 0) for key in known)
    return np.asarray(
        [*(keys.get(key, 0) for key in known), unseen, *counts, *durations], dtype=np.float64
    )


@dataclass
class ServiceWindow:
    """One service's lines in one window."""

    keys: Counter[str] = field(default_factory=Counter)
    lines: int = 0
    errors: int = 0
    warnings: int = 0
    requests: int = 0
    server_errors: int = 0
    durations: list[float] = field(default_factory=list)

    def add(self, line: Line) -> None:
        self.keys[line.key] += 1
        self.lines += 1
        self.errors += line.is_error
        self.warnings += line.is_warning
        if line.is_request:
            self.requests += 1
            self.server_errors += line.is_server_error
            if line.duration_ms is not None:
                self.durations.append(line.duration_ms)

    def unseen(self, known: Sequence[str]) -> Counter[str]:
        """This window's keys that are not in `known`, with their counts."""
        known_set = set(known)
        return Counter({k: n for k, n in self.keys.items() if k not in known_set})

    @property
    def duration_ms(self) -> tuple[float, float, float] | None:
        """The requests' durations: median, 95th percentile and maximum. None without any."""
        if not self.durations:
            return None
        values = sorted(self.durations)
        return quantile(values, 0.5), quantile(values, 0.95), values[-1]

    def row(self, keys: Sequence[str]) -> Row:
        """The features of a model trained on `keys`, in ``expected_features`` order."""
        counts = [self.lines, self.errors, self.warnings, self.requests, self.server_errors]
        return feature_row(keys, self.keys, counts, self.duration_ms or (0.0, 0.0, 0.0))
