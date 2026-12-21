"""A service's window as the row the window model scores, built as logad builds it."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import numpy as np
import polars as pl
import pytest
from hypothesis import given, settings
from hypothesis import strategies as st

from detector.windows import (
    ServiceWindow,
    expected_features,
    keys_of,
    quantile,
    window_start,
)
from detector_testing import (
    ORDERS,
    SF,
    T0,
    attributes_of,
    line,
    lines_of,
    request,
    shop_rows,
)
from logad import shop_windows as sw
from logad.shop import READ_COLUMNS, Period, build_windows, with_keys

MINUTE = timedelta(minutes=1)


@pytest.mark.parametrize(
    ("time", "length", "start"),
    [
        (T0, MINUTE, T0),
        (T0 + timedelta(seconds=59, microseconds=999_999), MINUTE, T0),
        (T0 + MINUTE, MINUTE, T0 + MINUTE),
        (T0 + timedelta(seconds=7), timedelta(seconds=5), T0 + timedelta(seconds=5)),
        (
            datetime(1969, 12, 31, 23, 59, 30, tzinfo=UTC),
            MINUTE,
            datetime(1969, 12, 31, 23, 59, tzinfo=UTC),
        ),
    ],
)
def test_a_window_starts_on_a_whole_multiple_of_its_length(
    time: datetime, length: timedelta, start: datetime
) -> None:
    assert window_start(time, length) == start


@settings(max_examples=200, deadline=None)
@given(
    st.datetimes(
        min_value=datetime(2020, 1, 1),
        max_value=datetime(2040, 1, 1),
        timezones=st.just(UTC),
    ),
    st.sampled_from([1, 5, 30, 60, 300]),
)
def test_windows_are_cut_as_polars_truncates(time: datetime, seconds: int) -> None:
    truncated = pl.Series([time], dtype=pl.Datetime("us", "UTC")).dt.truncate(f"{seconds}s")

    assert window_start(time, timedelta(seconds=seconds)) == truncated.item()


@settings(max_examples=300, deadline=None)
@given(
    st.lists(
        st.floats(min_value=0, max_value=1e6, allow_nan=False, allow_infinity=False),
        min_size=1,
        max_size=60,
    ),
    st.sampled_from([0.0, 0.5, 0.95, 1.0]),
)
def test_quantiles_are_polars_to_the_last_bit(values: list[float], q: float) -> None:
    expected = pl.Series(values, dtype=pl.Float64).quantile(q, "linear")

    assert quantile(sorted(values), q) == expected
    if q == 0.5:  # the export's p50 is polars' median
        assert quantile(sorted(values), q) == pl.Series(values, dtype=pl.Float64).median()


def test_the_features_are_logads_and_give_back_their_keys() -> None:
    keys = ["a | info | x", "b | warn | y | GET / 200"]

    assert expected_features(keys) == sw.feature_names(keys)
    assert keys_of(expected_features(keys)) == keys
    assert keys_of(expected_features([])) == []


def test_a_row_counts_keys_unseen_lines_levels_and_requests() -> None:
    window = ServiceWindow()
    for added in [
        request(ORDERS, "POST", "/orders", 201, at=T0, duration_ms=10.0),
        request(ORDERS, "POST", "/orders", 201, at=T0, duration_ms=30.0),
        request(ORDERS, "POST", "/orders", 503, at=T0, duration_ms=20.0),
        request(ORDERS, "GET", "/healthz", 200, at=T0),  # a request without a duration
        line(ORDERS, "payment declined", severity="warn"),
        line(ORDERS, "database error", severity="error"),
        line(ORDERS, "something new", severity="fatal"),
    ]:
        window.add(added)
    known = [
        "shop-orders | info | request completed | POST /orders 201",
        "shop-orders | warn | payment declined",
        "shop-orders | info | never in this window",
    ]

    row = window.row(known)

    assert dict(zip(expected_features(known), row.tolist(), strict=True)) == {
        f"key={known[0]}": 2.0,
        f"key={known[1]}": 1.0,
        f"key={known[2]}": 0.0,
        "unseen": 4.0,
        "lines": 7.0,
        "errors": 3.0,  # error and fatal
        "warnings": 1.0,
        "requests": 4.0,
        "server_errors": 1.0,
        "duration_p50_ms": 20.0,
        "duration_p95_ms": 29.0,  # linear between 20 and 30
        "duration_max_ms": 30.0,
    }
    assert window.unseen(known) == {
        "shop-orders | error | request completed | POST /orders 503": 1,
        "shop-orders | info | request completed | GET /healthz 200": 1,
        "shop-orders | error | database error": 1,
        "shop-orders | fatal | something new": 1,
    }


def test_a_silent_window_is_all_zeros() -> None:
    row = ServiceWindow().row(["a", "b"])

    assert row.tolist() == [0.0] * len(expected_features(["a", "b"]))


def test_durations_of_lines_that_are_not_requests_do_not_count() -> None:
    window = ServiceWindow()
    window.add(line(SF, "slow thing", duration_ms=900.0))
    window.add(request(SF, "GET", "/products", 200, at=T0, duration_ms=10.0))

    assert window.row([])[-3:].tolist() == [10.0, 10.0, 10.0]


def test_rows_are_the_ones_logad_builds_for_every_service_and_minute() -> None:
    rows = shop_rows(T0, 12, seed=3, broken=[2], silent_payments=[4], slow=[6], new_route=[7])
    events = with_keys(pl.DataFrame(rows, schema=READ_COLUMNS, orient="row"))
    windows, _ = build_windows(events, Period.aligned(T0, T0 + 12 * MINUTE, 60))
    built: dict[tuple[str, datetime], ServiceWindow] = {}
    for added in lines_of(rows):
        at = (added.service, window_start(added.time, MINUTE))
        built.setdefault(at, ServiceWindow()).add(added)
    # Training saw only some of each service's keys; the rest are unseen.
    keys = sorted(set(events.get_column("key").to_list()))[::2]

    expected = sw.feature_matrix(windows, keys)
    got = np.stack(
        [
            built.get((w["service"], w["start"]), ServiceWindow()).row(keys)
            for w in windows.iter_rows(named=True)
        ]
    )

    assert windows.height == 3 * 12  # silent shop-payments in minute 4 too
    np.testing.assert_array_equal(got, expected)


def test_float_attributes_give_back_the_columns_the_export_reads() -> None:
    rows = shop_rows(T0, 2, seed=5)

    for row, got in zip(rows, lines_of(rows), strict=True):
        status = attributes_of(row).get("status_code")
        assert status is None or isinstance(status, float)
        read = (got.method, got.route, got.status_code, got.duration_ms)
        assert read == (row["method"], row["route"], row["status_code"], row["duration_ms"])
