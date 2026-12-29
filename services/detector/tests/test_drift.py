"""Drift (ADR 0103): the measure itself, over which minutes it is taken, and what a restart
and a new model do to it."""

from __future__ import annotations

import dataclasses
from collections.abc import Mapping
from datetime import timedelta

import numpy as np
import pytest

from detector.detect import WindowScore
from detector.drift import (
    LINES_OVER,
    SCORES_OVER,
    Drift,
    DriftWatch,
    Scored,
    Written,
    divergence,
)
from detector.models import Models, Normal
from detector_testing import MINUTE, ORDERS, PAYMENTS, T0, models, window_model, window_score

HOUR, SIX_HOURS = LINES_OVER // MINUTE, SCORES_OVER // MINUTE
A, B, NEW = "a", "b", "never seen"
#: Of 100 lines in training 75 were A. Of 4 normal minutes 3 scored below 1.
NORMAL = Normal(lines={A: 75, B: 25}, score_edges=(1.0,), score_minutes=(30, 10))


# ---------------------------------------------------------------- the measure


def test_the_same_shares_do_not_diverge_however_many_there_are() -> None:
    assert divergence([75, 25], [3, 1]) == 0.0
    assert divergence([1, 2, 3, 4], [10, 20, 30, 40]) == 0.0


def test_nothing_in_common_is_1() -> None:
    assert divergence([5, 5, 0], [0, 0, 9]) == 1.0


def test_it_is_the_jensen_shannon_divergence() -> None:
    """Worked out by hand: against the middle of the two, 3/4 and 1/4."""
    half = 0.5 * np.log2(0.5 / 0.75) + 0.5 * np.log2(0.5 / 0.25)
    expected = (half + np.log2(1 / 0.75)) / 2

    assert divergence([1, 1], [1, 0]) == pytest.approx(expected)
    assert divergence([1, 0], [1, 1]) == pytest.approx(expected)  # either way round


def test_two_in_a_hundred_lines_of_a_new_kind_are_about_a_hundredth() -> None:
    """What the module and the alert's limit say about the scale."""
    assert divergence([1000, 0], [980, 20]) == pytest.approx(0.01, abs=0.0005)


def test_it_never_leaves_its_scale() -> None:
    rng = np.random.default_rng(1)
    for _ in range(300):
        p = [int(n) for n in rng.integers(1, 9, 12)]
        assert 0.0 <= divergence(p, [n * 7 for n in p]) < 1e-12
        assert 1.0 - 1e-12 < divergence([*p, *[0] * 12], [*[0] * 12, *p]) <= 1.0


# ---------------------------------------------------------------- over which minutes


def watched(
    version: int | None = 1, threshold: float = 5.0, normal: Normal | None = NORMAL
) -> Models:
    """Two services whose models have the same normal."""
    windows = window_model({ORDERS: [A, B], PAYMENTS: [A, B]}, threshold)
    services = {
        name: dataclasses.replace(model, normal=normal) for name, model in windows.services.items()
    }
    return dataclasses.replace(
        models(), windows=dataclasses.replace(windows, services=services), window_version=version
    )


def minutes(
    first: int, count: int, counts: Mapping[str, int], score: float = 0.5, service: str = ORDERS
) -> list[WindowScore]:
    return [
        window_score(service=service, start=T0 + i * MINUTE, counts=counts, score=score)
        for i in range(first, first + count)
    ]


def stored(first: int, count: int, score: float, version: int | None = 1) -> list[Scored]:
    """As platform-db gives them, the latest first."""
    return [
        Scored(ORDERS, T0 + i * MINUTE, score, 5.0, version)
        for i in reversed(range(first, first + count))
    ]


def test_there_is_no_number_until_the_time_is_full() -> None:
    now = watched()
    watch = DriftWatch(now)
    usual = {A: 3, B: 1}

    watch.add(now.windows, minutes(0, HOUR - 1, usual))
    assert watch.now()[ORDERS] == Drift(None, None)
    watch.add(now.windows, minutes(HOUR - 1, 1, usual))
    assert watch.now()[ORDERS] == Drift(lines=0.0, scores=None)
    watch.add(now.windows, minutes(HOUR, SIX_HOURS - HOUR - 1, usual))
    assert watch.now()[ORDERS].scores is None
    watch.add(now.windows, minutes(SIX_HOURS - 1, 1, usual))

    # Every minute scored 0.5, where a quarter of the normal ones scored 1 or more.
    assert watch.now()[ORDERS] == Drift(lines=0.0, scores=divergence([3, 1], [1, 0]))
    assert watch.now()[PAYMENTS] == Drift(None, None)  # each service for itself


def test_the_mix_is_of_the_last_hours_lines_not_of_its_minutes() -> None:
    now = watched()
    watch = DriftWatch(now)
    watch.add(now.windows, minutes(0, 500, {NEW: 1000}))  # long ago
    busy, quiet = minutes(500, HOUR // 2, {A: 90}), minutes(530, HOUR // 2, {B: 9, NEW: 1})

    watch.add(now.windows, [*busy, *quiet])

    assert watch.now()[ORDERS].lines == pytest.approx(divergence([75, 25, 0], [90, 9, 1]))


def test_every_key_training_did_not_know_counts_as_one_more() -> None:
    now = watched()
    watch = DriftWatch(now)

    watch.add(now.windows, minutes(0, HOUR, {A: 75, B: 25, NEW: 60, "another": 40}))

    assert watch.now()[ORDERS].lines == pytest.approx(divergence([75, 25, 0], [75, 25, 100]))


def test_an_hour_of_silence_has_no_mix() -> None:
    now = watched()
    watch = DriftWatch(now)

    watch.add(now.windows, minutes(0, SIX_HOURS, {}, score=9.0))

    assert watch.now()[ORDERS] == Drift(lines=None, scores=divergence([3, 1], [0, 1]))


def test_a_score_on_an_edge_belongs_to_the_part_above() -> None:
    """As logad counts the normal minutes (`normal_of`)."""
    now = watched()
    watch = DriftWatch(now)

    watch.add(now.windows, minutes(0, SIX_HOURS, {A: 1}, score=1.0))

    assert watch.now()[ORDERS].scores == divergence([3, 1], [0, 1])


def test_a_minute_judged_once_more_counts_once() -> None:
    now = watched()
    watch = DriftWatch(now)
    watch.add(now.windows, minutes(0, HOUR - 1, {A: 3, B: 1}))

    watch.add(now.windows, minutes(HOUR - 5, 4, {NEW: 1}))

    assert watch.now()[ORDERS].lines is None
    watch.add(now.windows, minutes(HOUR - 1, 1, {A: 3, B: 1}))
    assert watch.now()[ORDERS].lines == 0.0


# ---------------------------------------------------------------- after a start, and a new model


def written(first: int, count: int, counts: Mapping[str, int]) -> list[Written]:
    """As platform-db gives them, the latest first."""
    return [Written(ORDERS, T0 + i * MINUTE, counts) for i in reversed(range(first, first + count))]


def test_both_go_on_after_a_restart() -> None:
    watch = DriftWatch(
        watched(),
        [*stored(5, SIX_HOURS, 0.5), *stored(0, 5, 9.0)],
        [*written(5, HOUR, {A: 1}), *written(0, 5, {NEW: 99})],
    )

    assert watch.now()[ORDERS] == Drift(
        lines=divergence([3, 1], [1, 0]), scores=divergence([3, 1], [1, 0])
    )
    assert watch.now()[PAYMENTS] == Drift(None, None)


def test_the_lines_read_back_count_whichever_version_scored_them() -> None:
    now = watched(version=2)
    watch = DriftWatch(now, stored(0, HOUR, 0.5, version=1), written(0, HOUR, {A: 3, B: 1}))
    assert watch.now()[ORDERS] == Drift(lines=0.0, scores=None)

    watch.add(now.windows, minutes(HOUR - 1, 1, {NEW: 1}))  # read back already

    assert watch.now()[ORDERS].lines == 0.0


def test_the_lines_read_back_leave_in_their_order() -> None:
    now = watched()
    before = [*written(HOUR // 2, HOUR // 2, {A: 3, B: 1}), *written(0, HOUR // 2, {NEW: 1})]
    watch = DriftWatch(now, wrote=before)
    assert watch.now()[ORDERS].lines != 0.0

    watch.add(now.windows, minutes(HOUR, HOUR // 2, {A: 3, B: 1}))

    assert watch.now()[ORDERS].lines == 0.0


def test_the_minutes_read_back_leave_in_their_order() -> None:
    now = watched()
    quarter = SIX_HOURS // 4
    before = [*stored(3 * quarter, quarter, 9.0), *stored(0, 3 * quarter, 0.5)]
    watch = DriftWatch(now, before)
    assert watch.now()[ORDERS].scores == 0.0

    watch.add(now.windows, minutes(SIX_HOURS - 9, 9, {A: 1}, score=9.0))  # read back already
    assert watch.now()[ORDERS].scores == 0.0
    watch.add(now.windows, minutes(SIX_HOURS, 3 * quarter, {A: 1}, score=9.0))
    assert watch.now()[ORDERS].scores == divergence([3, 1], [0, 1])


@pytest.mark.parametrize(
    "other",
    [stored(1, 1, 0.5, version=2), [dataclasses.replace(stored(1, 1, 0.5)[0], threshold=4.0)]],
    ids=["another version", "another threshold"],
)
def test_only_minutes_since_this_version_took_over_are_read_back(other: list[Scored]) -> None:
    """Version 1 ran, then another, then 1 again: a folder's models have no version, but a
    threshold."""
    now = watched()
    before = [*stored(2, SIX_HOURS - 1, 0.5), *other, *stored(0, 1, 0.5)]

    watch = DriftWatch(now, before)

    assert watch.now()[ORDERS].scores is None
    watch.add(now.windows, minutes(SIX_HOURS + 1, 1, {A: 1}))
    assert watch.now()[ORDERS].scores is not None


def test_a_service_the_model_does_not_know_any_more_is_left_out() -> None:
    gone = [dataclasses.replace(one, service="shop-gone") for one in stored(0, SIX_HOURS, 0.5)]

    wrote = [dataclasses.replace(one, service="shop-gone") for one in written(0, HOUR, {A: 1})]

    nothing = {ORDERS: Drift(None, None), PAYMENTS: Drift(None, None)}
    assert DriftWatch(watched(), gone, wrote).now() == nothing


def test_a_new_model_starts_with_no_scores_but_with_the_lines() -> None:
    now, new = watched(version=1), watched(version=2, threshold=6.0)
    watch = DriftWatch(now)
    watch.add(now.windows, minutes(0, SIX_HOURS, {A: 3, B: 1}))

    watch.add(new.windows, minutes(SIX_HOURS - 1, 2, {A: 3, B: 1}))  # the first again, one new

    assert watch.now()[ORDERS] == Drift(lines=0.0, scores=None)
    watch.add(new.windows, minutes(SIX_HOURS + 1, SIX_HOURS - 2, {A: 3, B: 1}))
    assert watch.now()[ORDERS].scores is None
    watch.add(new.windows, minutes(2 * SIX_HOURS - 1, 1, {A: 3, B: 1}))
    assert watch.now()[ORDERS].scores is not None


def test_a_version_from_before_this_has_no_numbers() -> None:
    old = watched(normal=None)
    watch = DriftWatch(old, stored(0, SIX_HOURS, 0.5))

    watch.add(old.windows, minutes(SIX_HOURS, SIX_HOURS, {A: 1}))

    assert watch.now() == {ORDERS: Drift(None, None), PAYMENTS: Drift(None, None)}


def test_the_times_are_whole_numbers_of_minutes() -> None:
    assert (HOUR, SIX_HOURS) == (60, 360)
    assert timedelta(hours=6) % MINUTE == timedelta(0)
