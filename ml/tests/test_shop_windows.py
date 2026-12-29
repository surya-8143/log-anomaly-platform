"""Tests for the shop's window model (ADR 0033): features, which minutes train and set the
threshold, the dev-set counting, the ONNX export and the MLflow registry.

The windows are small and made up, in the shape `logad export` writes (``SHOP_WINDOWS``).
"""

from __future__ import annotations

import itertools
import json
from collections import Counter
from collections.abc import Sequence
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import numpy as np
import polars as pl
import pytest

from logad import shop_windows as sw
from logad.cli import main
from logad.files import sha256
from logad.models.base import AnomalyScorer
from logad.schemas import SHOP_TIME, SHOP_WINDOWS
from logad.shop_registry import CHAMPION

T0 = datetime(2026, 12, 16, 14, 0, tzinfo=UTC)
MINUTE = timedelta(minutes=1)
SERVICES = ("shop-a", "shop-b")
REQUEST, QUERY, CACHE, BOOM = "req GET /", "db query", "cache miss", "err boom"
COLUMNS: dict[str, Any] = {
    "service": pl.String,
    "start": SHOP_TIME,
    "end": SHOP_TIME,
    "keys": pl.List(pl.String),
    "lines": pl.UInt32,
    "errors": pl.UInt32,
    "warnings": pl.UInt32,
    "requests": pl.UInt32,
    "server_errors": pl.UInt32,
    "duration_p50_ms": pl.Float64,
    "duration_p95_ms": pl.Float64,
    "duration_max_ms": pl.Float64,
    "fault_id": pl.Int64,
}


def window(
    service: str,
    minute: int,
    keys: Sequence[str],
    *,
    p50: float = 20.0,
    p95: float = 40.0,
    longest: float = 60.0,
    fault_id: int | None = None,
) -> dict[str, Any]:
    """One service-minute; request keys start with "req", error keys with "err"."""
    start = T0 + minute * MINUTE
    requests = sum(key.startswith("req") for key in keys)
    timed = requests > 0
    return {
        "service": service,
        "start": start,
        "end": start + MINUTE,
        "keys": list(keys),
        "lines": len(keys),
        "errors": sum(key.startswith("err") for key in keys),
        "warnings": 0,
        "requests": requests,
        "server_errors": 0,
        "duration_p50_ms": p50 if timed else None,
        "duration_p95_ms": p95 if timed else None,
        "duration_max_ms": longest if timed else None,
        "fault_id": fault_id,
    }


def frame(rows: Sequence[dict[str, Any]]) -> pl.DataFrame:
    return SHOP_WINDOWS.validate(pl.DataFrame(rows, schema=COLUMNS))


def normal(minutes: range, seed: int = 0) -> list[dict[str, Any]]:
    """Every service's normal minutes: each request writes a request and a query line,
    a few cache misses come and go, and request times wobble."""
    rng = np.random.default_rng(seed)
    rows = []
    for minute in minutes:
        for service in SERVICES:
            n = int(rng.poisson(10)) + 1
            keys = [REQUEST, QUERY] * n + [CACHE] * int(rng.poisson(1))
            p50 = float(rng.normal(20, 2))
            p95 = p50 * 2 + float(rng.normal(0, 2))
            rows.append(window(service, minute, keys, p50=p50, p95=p95, longest=p95 + 20))
    return rows


def shifted(row: dict[str, Any], minute: int, fault_id: int | None = None) -> dict[str, Any]:
    """The same window at another minute."""
    start = T0 + minute * MINUTE
    return {**row, "start": start, "end": start + MINUTE, "fault_id": fault_id}


# ---------------------------------------------------------------- settings and features


def test_settings_reject_unknown_keys_and_bad_values() -> None:
    assert sw.WindowSettings.from_mapping(None) == sw.WindowSettings()
    assert sw.WindowSettings.from_mapping({"seed": 3}).seed == 3
    with pytest.raises(ValueError, match="unknown shop_windows settings"):
        sw.WindowSettings.from_mapping({"train_shar": 0.5})
    with pytest.raises(ValueError, match="train_share"):
        sw.WindowSettings(train_share=1.0)
    with pytest.raises(ValueError, match="pca_variance"):
        sw.WindowSettings(pca_variance=0.0)
    with pytest.raises(ValueError, match="least_duration_spread_ms"):
        sw.WindowSettings(least_duration_spread_ms=-1.0)
    with pytest.raises(ValueError, match="iforest_trees"):
        sw.WindowSettings(iforest_trees=0)


def test_features_count_each_training_key_then_unseen_lines_counts_and_times() -> None:
    rows = frame([window("shop-a", 0, [REQUEST, QUERY, REQUEST, BOOM], p50=12, p95=30)])

    x = sw.feature_matrix(rows, [QUERY, REQUEST])

    assert sw.feature_names([QUERY, REQUEST]) == [
        f"key={QUERY}",
        f"key={REQUEST}",
        "unseen",
        "lines",
        "errors",
        "warnings",
        "requests",
        "server_errors",
        "duration_p50_ms",
        "duration_p95_ms",
        "duration_max_ms",
    ]
    np.testing.assert_array_equal(x, [[1, 2, 1, 4, 1, 0, 2, 0, 12, 30, 60]])
    assert x.dtype == np.float64


def test_a_silent_window_has_no_counts_and_no_request_times() -> None:
    rows = frame([window("shop-a", 0, [])])

    np.testing.assert_array_equal(sw.feature_matrix(rows, [REQUEST]), [[0.0] * 10])


def test_no_windows_give_a_matrix_with_no_rows_and_every_column() -> None:
    assert sw.feature_matrix(frame([]), [REQUEST, QUERY]).shape == (0, 11)


def test_keys_of_gives_back_the_keys_of_a_feature_list() -> None:
    names = sw.feature_names([QUERY, REQUEST])

    assert sw.keys_of(names) == [QUERY, REQUEST]
    with pytest.raises(ValueError, match="not a window model"):
        sw.keys_of(names[:-1])
    with pytest.raises(ValueError, match="not a window model"):
        sw.keys_of(["T1", "T2", "OOV"])  # an HDFS model's


# ---------------------------------------------------------------- which minutes do what


def test_minutes_next_to_a_gap_are_marked_but_not_the_periods_ends() -> None:
    minutes = [0, 1, 2, 5, 6]  # nothing ran at 3 and 4
    rows = frame([window(s, m, [REQUEST]) for m in minutes for s in SERVICES])

    edge = dict(
        zip(
            zip(rows.get_column("service"), rows.get_column("start"), strict=True),
            sw.next_to_gap(rows),
            strict=True,
        )
    )

    for service in SERVICES:
        marked = [m for m in minutes if edge[(service, T0 + m * MINUTE)]]
        assert marked == [2, 5]


def test_windows_of_mixed_lengths_are_rejected() -> None:
    rows = frame([window("shop-a", 0, [REQUEST])]).with_columns(
        end=pl.col("start") + pl.duration(seconds=30)
    )
    both = pl.concat([rows, frame([window("shop-a", 1, [REQUEST])])])

    with pytest.raises(ValueError, match="2 different lengths"):
        sw.window_length(both)


def test_roles_split_in_time_and_set_apart_errors_gaps_and_faults() -> None:
    rows = [window("shop-a", m, [REQUEST]) for m in range(8) if m != 5]  # a gap at 5
    rows[1] = window("shop-a", 1, [REQUEST, BOOM])  # an error while training: still trains
    rows[2] = window("shop-a", 2, [REQUEST], fault_id=7)
    rows[6] = window("shop-a", 7, [REQUEST, BOOM])  # held out, with an error

    with_roles, cut = sw.roles(frame(rows), train_share=0.5)

    assert cut == T0 + 3 * MINUTE  # 7 minutes: the first 3 train
    by_minute = {
        int((start - T0) / MINUTE): role
        for start, role in with_roles.select("start", "role").iter_rows()
    }
    assert by_minute == {
        0: sw.TRAIN,
        1: sw.TRAIN,
        2: sw.SKIPPED,  # labelled with a fault
        3: sw.CALIBRATE,
        4: sw.SKIPPED,  # next to the gap
        6: sw.SKIPPED,
        7: sw.UNUSUAL,
    }


def test_roles_need_two_minutes() -> None:
    with pytest.raises(ValueError, match="two minutes"):
        sw.roles(frame([window("shop-a", 0, [REQUEST])]), 0.75)


# ---------------------------------------------------------------- probes


def test_each_probe_changes_what_it_says() -> None:
    features = sw.feature_names([REQUEST])  # key, unseen, 5 counts, 3 durations
    x = np.array([[4.0, 1.0, 5.0, 1.0, 0.0, 4.0, 0.0, 20.0, 40.0, 60.0]])

    def changed(probe: str) -> list[float]:
        return list(sw.probed(x, features, probe)[0])

    assert changed("barely_slower") == [4, 1, 5, 1, 0, 4, 0, 21, 41, 61]
    assert changed("slower") == [4, 1, 5, 1, 0, 4, 0, 520, 540, 560]
    assert changed("new_errors") == [4, 6, 10, 6, 0, 4, 0, 20, 40, 60]
    assert changed("silent") == [0] * 10
    assert changed("double") == [8, 2, 10, 2, 0, 8, 0, 20, 40, 60]
    assert changed("one_new_line") == [4, 2, 6, 1, 0, 4, 0, 20, 40, 60]
    assert list(x[0]) == [4, 1, 5, 1, 0, 4, 0, 20, 40, 60]  # a copy is changed
    named = {"barely_slower", "slower", "new_errors", "silent", "double", "one_new_line"}
    assert set(sw.PROBES) == named
    with pytest.raises(ValueError, match="unknown probe"):
        sw.probed(x, features, "louder")


# ---------------------------------------------------------------- the models and the threshold


@pytest.fixture(scope="module")
def baseline() -> pl.DataFrame:
    return frame(normal(range(160)))


@pytest.fixture(scope="module")
def with_roles(baseline: pl.DataFrame) -> pl.DataFrame:
    return sw.roles(baseline, sw.WindowSettings().train_share)[0]


@pytest.mark.parametrize("model", sw.MODELS)
def test_the_threshold_is_just_above_every_held_out_normal_minute(
    with_roles: pl.DataFrame, model: sw.ModelName
) -> None:
    fitted = sw.train_service(with_roles, "shop-a", model, sw.WindowSettings())
    held = with_roles.filter((pl.col("service") == "shop-a") & (pl.col("role") == sw.CALIBRATE))

    scores = fitted.score(held)

    assert fitted.keys == sorted([CACHE, QUERY, REQUEST])
    assert not fitted.alerts(held).any()
    expected = sw.threshold_above(scores)
    if model == sw.DEPLOYED:  # these made-up minutes are so regular that the least applies
        assert expected < sw.LEAST_THRESHOLD == fitted.threshold
    else:
        assert fitted.threshold == expected


def test_minutes_that_vary_set_a_threshold_above_the_least() -> None:
    rng = np.random.default_rng(1)
    rows = [
        window(
            "shop-a", m, [REQUEST] * int(rng.integers(5, 15)) + [QUERY] * int(rng.integers(5, 15))
        )
        for m in range(160)
    ]
    for row in rows:  # one held-out minute further out than any that trained
        if row["start"] == T0 + 150 * MINUTE:
            row["warnings"] = 3
    with_roles, _ = sw.roles(frame(rows), 0.75)
    fitted = sw.train_service(with_roles, "shop-a", "pca", sw.WindowSettings())
    held = with_roles.filter(pl.col("role") == sw.CALIBRATE)

    assert fitted.threshold == sw.threshold_above(fitted.score(held)) >= 9.0
    # One new line scores 1 by itself, far below that: the rule is what makes it alert, and
    # it adds this threshold, not the least one.
    new_line = frame([window("shop-a", 200, [REQUEST] * 10 + [QUERY] * 10 + [STARTED])])
    x = sw.feature_matrix(new_line, fitted.keys)
    residual = fitted.scorer.score(x)[0]
    assert residual < fitted.threshold / 2
    assert fitted.score(new_line)[0] == residual + fitted.threshold
    assert fitted.alerts(new_line).all()
    assert fitted.alerts_on(x).all()


def test_training_needs_training_and_held_out_minutes(with_roles: pl.DataFrame) -> None:
    only_training = with_roles.filter(pl.col("role") == sw.TRAIN)

    with pytest.raises(ValueError, match="held-out normal"):
        sw.train_service(only_training, "shop-a", "pca", sw.WindowSettings())


def test_new_error_lines_raise_the_pca_score_but_isolation_forest_cannot_see_them(
    with_roles: pl.DataFrame,
) -> None:
    """The reason PCA is deployed (ADR 0033). Errors and unseen lines never varied in
    training, so no Isolation Forest split uses them: its score does not move at all."""
    settings = sw.WindowSettings()
    pca = sw.train_service(with_roles, "shop-a", "pca", settings)
    forest = sw.train_service(with_roles, "shop-a", "iforest", settings)
    held = with_roles.filter((pl.col("service") == "shop-a") & (pl.col("role") == sw.CALIBRATE))
    x = sw.feature_matrix(held, pca.keys)
    burst = x.copy()
    for name in ("unseen", "errors"):
        burst[:, pca.features.index(name)] = 20.0

    assert (pca.scorer.score(burst) >= pca.threshold).all()
    np.testing.assert_array_equal(forest.scorer.score(burst), forest.scorer.score(x))
    assert not (forest.scorer.score(burst) >= forest.threshold).any()


def test_the_threshold_has_room_for_the_runtimes_rounding() -> None:
    """ONNX Runtime may differ from the trained model by PCA_TOLERANCE; the highest
    held-out minute must stay below the threshold in both."""
    pytest.importorskip("onnx")
    from logad.export import PCA_TOLERANCE

    highest = np.array([0.5, 2.0])
    threshold = sw.threshold_above(highest)

    assert sw.THRESHOLD_MARGIN > 10 * PCA_TOLERANCE
    assert 2.0 * (1 + PCA_TOLERANCE) < threshold < 2.0 * (1 + 2 * sw.THRESHOLD_MARGIN)
    assert sw.threshold_above(np.array([0.0])) == sw.THRESHOLD_MARGIN  # at least this much
    assert sw.threshold_above(np.array([-3.0, -2.0])) > -2.0


def test_lines_that_vanish_are_caught_even_when_request_times_vary_a_lot() -> None:
    """Counts and milliseconds differ in units: weighing each feature by its spread in
    training keeps request times that vary by hundreds of ms from hiding a change in the
    counts (without it, about 1 in 5 of these minutes alerts)."""
    rng = np.random.default_rng(0)
    rows = []
    for minute in range(160):
        for service in SERVICES:
            n = int(rng.poisson(10)) + 1
            p50 = float(rng.normal(200, 40))
            p95 = p50 + abs(float(rng.normal(150, 60)))
            longest = p95 + abs(float(rng.normal(300, 120)))
            keys = [REQUEST, QUERY] * n + [CACHE] * int(rng.poisson(1))
            rows.append(window(service, minute, keys, p50=p50, p95=p95, longest=longest))
    with_roles, _ = sw.roles(frame(rows), 0.75)
    pca = sw.train_service(with_roles, "shop-a", "pca", sw.WindowSettings())
    held = with_roles.filter((pl.col("service") == "shop-a") & (pl.col("role") == sw.CALIBRATE))
    no_queries = frame(
        [
            {
                **r,
                "keys": [k for k in r["keys"] if k != QUERY],
                "lines": r["lines"] - r["keys"].count(QUERY),
            }
            for r in held.drop("role").to_dicts()
        ]
    )

    assert pca.alerts(no_queries).mean() >= 0.75


def quick(minutes: range) -> list[dict[str, Any]]:
    """Normal minutes of a service that answers in a third of a millisecond, which hardly
    varies, as the storefront's median does; its slowest requests vary by tens of ms."""
    rng = np.random.default_rng(0)
    return [
        {
            **row,
            "duration_p50_ms": float(rng.normal(0.33, 0.06)),
            "duration_p95_ms": 1.0 + abs(float(rng.normal(0, 25))),
            "duration_max_ms": 80.0 + abs(float(rng.normal(0, 45))),
        }
        for row in normal(minutes)
    ]


@pytest.mark.parametrize(("least", "alerting"), [(0.0, 1.0), (5.0, 0.0)])
def test_a_fraction_of_a_millisecond_does_not_alert(least: float, alerting: float) -> None:
    """On another machine every request took 0.24 ms longer: 4 times what the median
    usually varies by, and nothing anyone would notice (ADR 0095). Fewer components than
    usual are kept, so that the median is left over in this small model, as it is in the
    storefront's: a component of its own would hide it."""
    with_roles, _ = sw.roles(frame(quick(range(160))), 0.75)
    settings = sw.WindowSettings(least_duration_spread_ms=least, pca_variance=0.7)
    pca = sw.train_service(with_roles, "shop-a", "pca", settings)
    held = with_roles.filter((pl.col("service") == "shop-a") & (pl.col("role") == sw.CALIBRATE))
    x = sw.feature_matrix(held, pca.keys)
    times = [pca.features.index(name) for name in sw.DURATIONS]

    def slower_by(ms: float) -> float:
        moved = x.copy()
        moved[:, times] += ms
        return float(pca.alerts_on(moved).mean())

    # The machine's difference, with room.
    assert slower_by(0.6) == pytest.approx(alerting, abs=0.05)
    assert slower_by(50.0) == 1.0  # a delay worth knowing about still alerts


def with_minute(minute: int, keys: Sequence[str]) -> list[dict[str, Any]]:
    """The normal minutes, with one of shop-a's replaced by `keys`."""
    rows = normal(range(160))
    start = T0 + minute * MINUTE
    at = next(i for i, r in enumerate(rows) if (r["service"], r["start"]) == ("shop-a", start))
    rows[at] = window("shop-a", minute, keys)
    return rows


USUAL = [REQUEST, QUERY] * 10  # shop-a's typical minute
STARTED = "service started"


@pytest.mark.parametrize(
    ("minute", "keys", "always"),
    [
        (3, USUAL, ["silent", "never_seen"]),  # nothing unusual anywhere
        (3, [], ["never_seen"]),  # silent in a minute that trains
        (150, [], ["never_seen"]),  # and in one that is held out
        (150, [*USUAL, STARTED], ["silent"]),  # a new line in a held-out normal minute
        (3, [*USUAL, STARTED], ["silent", "never_seen"]),  # in training: a key like others
    ],
)
def test_silence_and_a_line_never_seen_alert_unless_a_normal_minute_had_them(
    minute: int, keys: list[str], always: list[str]
) -> None:
    with_roles, _ = sw.roles(frame(with_minute(minute, keys)), 0.75)
    a, b = (sw.train_service(with_roles, s, "pca", sw.WindowSettings()) for s in SERVICES)

    assert a.always == always
    assert b.always == ["silent", "never_seen"]  # each service's own minutes decide


def test_a_rule_adds_the_threshold_to_the_minutes_it_names_and_to_no_other(
    with_roles: pl.DataFrame,
) -> None:
    model = sw.train_service(with_roles, "shop-a", "pca", sw.WindowSettings())
    minutes = frame(
        [
            window("shop-a", 200, []),
            window("shop-a", 201, [*USUAL, STARTED]),  # one line is enough
            window("shop-a", 202, [*USUAL, BOOM, BOOM]),
            window("shop-a", 203, USUAL),
            window("shop-a", 204, [QUERY]),  # nearly silent
        ]
    )
    residual = model.scorer.score(sw.feature_matrix(minutes, model.keys))

    np.testing.assert_allclose(
        model.score(minutes) - residual, model.threshold * np.array([1, 1, 1, 0, 0])
    )
    assert list(model.alerts(minutes))[:4] == [True, True, True, False]


def test_the_silence_of_a_skipped_minute_does_not_make_silence_normal() -> None:
    """A minute cut short by a gap may have no line; it is left out everywhere."""
    rows = [r for r in normal(range(160)) if not T0 + 50 * MINUTE < r["start"] < T0 + 60 * MINUTE]
    at = next(i for i, r in enumerate(rows) if r["start"] == T0 + 60 * MINUTE)
    rows[at] = window("shop-a", 60, [])
    with_roles, _ = sw.roles(frame(rows), 0.75)

    assert "silent" in sw.train_service(with_roles, "shop-a", "pca", sw.WindowSettings()).always


def test_isolation_forest_is_compared_without_the_rules(with_roles: pl.DataFrame) -> None:
    assert sw.train_service(with_roles, "shop-a", "iforest", sw.WindowSettings()).always == []


# ---------------------------------------------------------------- the dev set


class ErrorCount(AnomalyScorer):
    """A stand-in model: the score is the window's error count."""

    name = "errors"
    title = "Error count"

    def fit(self, x: Any, y: Any = None) -> ErrorCount:
        return self

    def score(self, x: Any) -> Any:
        return np.asarray(x)[:, sw.feature_names([]).index("errors")]


def test_a_fault_is_caught_when_any_window_labelled_with_it_alerts() -> None:
    models = {s: sw.ServiceModel(s, "pca", [], ErrorCount(), threshold=1.0) for s in SERVICES}
    dev = frame(
        [
            window("shop-a", 0, [REQUEST, BOOM], fault_id=1),
            window("shop-b", 0, [REQUEST], fault_id=1),
            window("shop-b", 1, [REQUEST, BOOM, BOOM], fault_id=1),
            window("shop-a", 3, [REQUEST], fault_id=2),
            window("shop-b", 3, [REQUEST], fault_id=2),
            window("shop-a", 5, [REQUEST]),
            window("shop-b", 5, [BOOM]),  # an alarm with no fault
        ]
    )

    result = sw.evaluate_dev(models, dev, "pca")

    assert result.caught == {1: ["shop-a", "shop-b"]}
    assert result.missed == [2]
    assert result.faults == 2
    assert result.alarms_outside_faults == [("shop-b", (T0 + 5 * MINUTE).isoformat())]


# ---------------------------------------------------------------- the stage, end to end


def write_export(folder: Path, windows: pl.DataFrame, faults: list[dict[str, Any]]) -> Path:
    folder.mkdir(parents=True)
    windows.write_parquet(folder / "windows.parquet")
    summary = {"window_s": 60, "faults": faults}
    (folder / "summary.json").write_text(json.dumps(summary), encoding="utf-8")
    return folder


@pytest.fixture(scope="module")
def exports(tmp_path_factory: pytest.TempPathFactory, with_roles: pl.DataFrame) -> dict[str, Path]:
    """A baseline, and a dev set built from its own held-out minutes: fault 1 adds a burst
    of a new error in shop-a, fault 2 is a copy of normal minutes, and one quiet minute of
    shop-b has the burst too."""
    root = tmp_path_factory.mktemp("shop")
    held = with_roles.filter(pl.col("role") == sw.CALIBRATE).drop("role")
    a, b = (held.filter(pl.col("service") == s).to_dicts() for s in SERVICES)
    burst = [BOOM] * 20
    dev = [
        window("shop-a", 1000, [*a[0]["keys"], *burst], fault_id=1),
        shifted(b[0], 1000, fault_id=1),
        shifted(a[1], 1001, fault_id=2),
        shifted(b[1], 1001, fault_id=2),
        shifted(a[2], 1002),
        window("shop-b", 1002, [*b[2]["keys"], *burst]),
    ]
    faults = [
        {"id": 1, "scenario": "payments_crash", "status": "ended"},
        {"id": 2, "scenario": "slow_payments", "status": "stopped"},
    ]
    return {
        "baseline": write_export(root / "baseline", with_roles.drop("role"), []),
        "dev": write_export(root / "dev", frame(dev), faults),
        "root": root,
    }


@pytest.fixture(scope="module")
def trained(exports: dict[str, Path]) -> dict[str, Any]:
    pytest.importorskip("onnx")
    out = exports["root"] / "model"
    report = sw.train_shop_windows(
        exports["baseline"],
        out,
        exports["root"] / "reports" / "metrics.json",  # folders made as needed
        sw.WindowSettings(),
        dev_dir=exports["dev"],
        results_path=exports["root"] / "results" / "shop-windows.md",
    )
    return {"report": report, "out": out, "root": exports["root"]}


def test_the_stage_writes_one_onnx_file_per_service_and_the_manifest(
    trained: dict[str, Any],
) -> None:
    out: Path = trained["out"]
    manifest = json.loads((out / sw.MANIFEST).read_text(encoding="utf-8"))
    report = trained["report"]

    assert sorted(manifest["services"]) == list(SERVICES)
    assert manifest["model"] == "pca"
    assert manifest["alert_rule"] == "score >= threshold"
    assert manifest["window_s"] == 60
    for service, entry in manifest["services"].items():
        assert (out / entry["file"]).is_file()
        assert entry["sha256"] == sha256(out / entry["file"])
        assert entry["threshold"] == report["services"][service]["thresholds"]["pca"]
        assert entry["always_alerts"] == ["silent", "never_seen"]
        assert sw.keys_of(entry["features"]) == sorted([CACHE, QUERY, REQUEST])
    assert set(manifest["always_alerts"]) == {"silent", "never_seen"}
    assert manifest["least_duration_spread_ms"] == 5.0
    assert manifest["baseline"]["windows_sha256"] == report["baseline"]["windows_sha256"]


def test_the_manifest_says_what_was_normal(
    trained: dict[str, Any], with_roles: pl.DataFrame
) -> None:
    """What the detector measures drift against (ADR 0103)."""
    manifest = json.loads((trained["out"] / sw.MANIFEST).read_text(encoding="utf-8"))
    for service, entry in manifest["services"].items():
        own = with_roles.filter(pl.col("service") == service)
        train, held = (own.filter(pl.col("role") == role) for role in (sw.TRAIN, sw.CALIBRATE))
        written = Counter(key for keys in train.get_column("keys").to_list() for key in keys)
        assert entry["normal"]["lines"] == written

        edges, minutes = entry["normal"]["scores"]["edges"], entry["normal"]["scores"]["minutes"]
        assert len(edges) == 9
        assert edges == sorted(edges)
        scores = sw.train_service(with_roles, service, "pca", sw.WindowSettings()).score(held)
        bounds = [-np.inf, *edges, np.inf]
        assert minutes == [int(((lo <= scores) & (scores < hi)).sum())
                           for lo, hi in itertools.pairwise(bounds)]  # fmt: skip
        assert sum(minutes) == held.height
        assert max(minutes) - min(minutes) <= 1  # a tenth of them each


def test_minutes_of_the_same_score_stay_in_one_part() -> None:
    """A service as regular as clockwork: its parts cannot be equal."""
    windows, _ = sw.roles(frame([window("shop-a", i, USUAL) for i in range(80)]), 0.75)
    model = sw.train_service(windows, "shop-a", "pca", sw.WindowSettings())

    scores = sw.normal_of(model, windows)["scores"]

    assert scores["edges"] == [0.0] * 9
    assert scores["minutes"] == [0] * 9 + [20]


def test_onnx_runtime_scores_every_minute_like_the_trained_model(trained: dict[str, Any]) -> None:
    for service, check in trained["report"]["parity"].items():
        assert check["windows"] == 160 + 3, service  # every baseline minute, and the dev set's
        assert check["max_rel_score_diff"] <= 1e-9
        assert check["alerts_differing"] == 0


def test_the_exported_model_has_the_rules_in_it(
    trained: dict[str, Any], with_roles: pl.DataFrame
) -> None:
    """The detector only compares score and threshold (ADR 0095)."""
    from logad.runtime import PCARuntime

    manifest = json.loads((trained["out"] / sw.MANIFEST).read_text(encoding="utf-8"))
    for service, entry in manifest["services"].items():
        model = sw.train_service(with_roles, service, "pca", sw.WindowSettings())
        rows = frame([window(service, 200, []), window(service, 201, [*USUAL, STARTED])])
        x = sw.feature_matrix(rows, model.keys)

        scores = PCARuntime(trained["out"] / entry["file"]).score_counts(x)

        assert (scores >= entry["threshold"]).all()
        np.testing.assert_allclose(scores, model.scorer.score(x) + entry["threshold"])


def test_the_report_counts_minutes_and_the_dev_set(trained: dict[str, Any]) -> None:
    report = trained["report"]
    shop_a = report["services"]["shop-a"]
    pca = report["dev"]["models"]["pca"]

    assert shop_a["windows"] == {"train": 120, "calibrate": 40, "unusual": 0, "skipped": 0}
    assert shop_a["keys"] == 3
    assert shop_a["features"] == 3 + 9
    assert 1 <= shop_a["pca_components"] < 12
    assert set(shop_a["probes"]) == set(sw.PROBES)
    assert all(0 <= share <= 1 for p in shop_a["probes"].values() for share in p.values())
    assert shop_a["probes"]["new_errors"]["pca"] == 1.0
    assert shop_a["probes"]["slower"]["pca"] == 1.0
    assert shop_a["probes"]["silent"] == {"pca": 1.0, "iforest": 0.0}
    assert shop_a["probes"]["one_new_line"] == {"pca": 1.0, "iforest": 0.0}
    assert shop_a["always_alerts"] == ["silent", "never_seen"]
    assert report["dev"]["windows"] == 6
    assert report["dev"]["quiet_windows"] == 2
    assert pca["faults_caught"] == 1
    assert pca["faults"] == 2
    assert pca["alarms_outside_faults"] == [["shop-b", (T0 + 1002 * MINUTE).isoformat()]]
    first, second = report["dev"]["faults"]
    assert first == {**first, "id": 1, "scenario": "payments_crash", "pca": ["shop-a"]}
    assert second == {**second, "id": 2, "status": "stopped", "pca": []}


def test_the_metrics_and_results_page_come_from_the_report(trained: dict[str, Any]) -> None:
    metrics = json.loads((trained["root"] / "reports" / "metrics.json").read_text(encoding="utf-8"))
    page = (trained["root"] / "results" / "shop-windows.md").read_text(encoding="utf-8")

    assert metrics["dev_faults"] == 2
    assert metrics["dev_faults_caught"]["pca"] == 1
    assert metrics["dev_alarms_outside_faults"]["pca"] == 1
    assert metrics["unusual_minutes_alerted"] == {"pca": 0, "iforest": 0}
    assert set(metrics["thresholds"]["shop-a"]) == {"pca", "iforest"}
    assert "do not edit by hand" in page
    assert "| shop-a | 5 more lines of an error never seen | 100% |" in page
    assert "and at least 1: one spread away from normal." in page
    assert "count as varying by at least 5 ms, so" in page
    both = "in shop-a, shop-b: no normal minute had one."
    assert f"- **Always alerts:** a minute without a line, {both}" in page
    assert f"- **Always alerts:** a line never written in training, {both}" in page
    assert "| 1 | payments_crash | ended | shop-a |" in page
    assert "| 2 | slow_payments | stopped | **missed** |" in page
    assert "| PCA residual | 1 of 2 | 1 (shop-b 06:42) |" in page
    assert page == sw.results_markdown(trained["report"])


def test_the_page_names_only_the_services_whose_rules_hold(trained: dict[str, Any]) -> None:
    services = {s: dict(v) for s, v in trained["report"]["services"].items()}
    services["shop-a"]["always_alerts"] = ["never_seen"]
    page = sw.results_markdown({**trained["report"], "services": services})
    assert "a minute without a line, in shop-b: no normal minute had one." in page
    assert "never written in training, in shop-a, shop-b: no normal minute had one." in page

    services["shop-b"]["always_alerts"] = []
    page = sw.results_markdown({**trained["report"], "services": services})
    assert "a line, in no service: each had a normal minute like that." in page


def test_an_unusual_held_out_minute_is_reported_but_never_sets_the_threshold(
    tmp_path: Path, with_roles: pl.DataFrame
) -> None:
    pytest.importorskip("onnx")
    rows = with_roles.drop("role").to_dicts()
    last = rows[-1]  # shop-b's last minute: held out
    rows[-1] = {
        **last,
        "keys": [*last["keys"], *[BOOM] * 5],
        "lines": last["lines"] + 5,
        "errors": 5,
    }
    rows[6] = window("shop-a", 3, [])  # and shop-a was silent in a normal minute
    baseline = write_export(tmp_path / "baseline", frame(rows), [])

    report = sw.train_shop_windows(
        baseline, tmp_path / "model", tmp_path / "metrics.json", sw.WindowSettings()
    )

    manifest = json.loads((tmp_path / "model" / sw.MANIFEST).read_text(encoding="utf-8"))
    for part in (report, manifest):
        always = {name: entry["always_alerts"] for name, entry in part["services"].items()}
        assert always == {"shop-a": ["never_seen"], "shop-b": ["silent", "never_seen"]}
    shop_b = report["services"]["shop-b"]
    assert shop_b["windows"]["unusual"] == 1
    (unusual,) = shop_b["unusual"]
    assert unusual["errors"] == 5
    assert unusual["pca"]["alert"]  # an unseen error line, above every normal minute
    assert report["dev"] is None
    assert "Real faults" not in sw.results_markdown(report)


def test_a_disagreeing_onnx_runtime_stops_the_export(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, with_roles: pl.DataFrame
) -> None:
    pytest.importorskip("onnx")
    from logad.export import ParityError
    from logad.runtime import PCARuntime

    real = PCARuntime.score_counts
    monkeypatch.setattr(PCARuntime, "score_counts", lambda self, x: real(self, x) * 1.001)
    baseline = write_export(tmp_path / "baseline", with_roles.drop("role"), [])

    with pytest.raises(ParityError, match="disagrees"):
        sw.train_shop_windows(
            baseline, tmp_path / "model", tmp_path / "metrics.json", sw.WindowSettings()
        )


# ---------------------------------------------------------------- the registry


@pytest.fixture
def store(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> str:
    """A local MLflow store in a temp folder (MLflow 3 refuses one unless allowed)."""
    monkeypatch.setenv("MLFLOW_ALLOW_FILE_STORE", "true")
    monkeypatch.setenv("MLFLOW_DISABLE_TELEMETRY", "true")
    return (tmp_path / "mlruns").as_uri()


def test_registering_tags_the_version_and_points_champion_at_it(
    trained: dict[str, Any], store: str, tmp_path: Path
) -> None:
    from mlflow import MlflowClient

    assert sw.register(trained["out"], uri=store) == 1
    assert sw.register(trained["out"], uri=store) == 1  # the same files: the same version

    version = MlflowClient(tracking_uri=store).get_model_version_by_alias(
        sw.REGISTERED_MODEL, CHAMPION
    )
    assert int(version.version) == 1
    assert version.tags["model"] == "pca"
    assert version.tags["dev_faults_caught"] == "1/2"
    assert version.tags["sha256"] == sha256(trained["out"] / sw.MANIFEST)
    threshold = trained["report"]["services"]["shop-a"]["thresholds"]["pca"]
    assert float(version.tags["threshold.shop-a"]) == pytest.approx(threshold, rel=1e-5)


def test_a_fetched_version_scores_like_the_trained_model(
    trained: dict[str, Any], store: str, tmp_path: Path, exports: dict[str, Path]
) -> None:
    sw.register(trained["out"], uri=store)

    got = sw.fetch(CHAMPION, tmp_path / "dl", uri=store)

    dev = pl.read_parquet(exports["dev"] / "windows.parquet")
    fault = dev.filter((pl.col("service") == "shop-a") & (pl.col("fault_id") == 1))
    threshold = got.manifest["services"]["shop-a"]["threshold"]
    assert got.version == 1
    assert got.score("shop-a", fault)[0] >= threshold
    local = sw.FetchedWindows(0, {}, trained["out"], got.manifest)
    np.testing.assert_array_equal(got.score("shop-a", dev), local.score("shop-a", dev))


def test_fetching_needs_only_the_uri_it_is_given(
    trained: dict[str, Any], store: str, tmp_path: Path
) -> None:
    """Not MLflow's global tracking or registry URI, as in a fresh process."""
    import mlflow

    sw.register(trained["out"], uri=store)  # sets the globals to the store
    elsewhere = (tmp_path / "elsewhere").as_uri()
    mlflow.set_tracking_uri(elsewhere)
    mlflow.set_registry_uri(elsewhere)
    try:
        assert sw.fetch(CHAMPION, tmp_path / "dl", uri=store).version == 1
    finally:  # None: back to MLflow's defaults (typed as str only)
        mlflow.set_tracking_uri(None)  # type: ignore[arg-type]
        mlflow.set_registry_uri(None)  # type: ignore[arg-type]


def test_new_files_become_a_new_champion_version(
    trained: dict[str, Any], store: str, tmp_path: Path, exports: dict[str, Path]
) -> None:
    sw.register(trained["out"], uri=store)
    other = tmp_path / "other"
    sw.train_shop_windows(
        exports["baseline"], other, tmp_path / "m.json", sw.WindowSettings(pca_variance=0.8)
    )

    assert sw.register(other, uri=store) == 2
    assert sw.fetch(CHAMPION, tmp_path / "dl", uri=store).version == 2


def test_a_file_that_does_not_match_the_manifest_is_refused(
    trained: dict[str, Any], tmp_path: Path
) -> None:
    import shutil

    copy = Path(shutil.copytree(trained["out"], tmp_path / "copy"))
    onnx_file = copy / "shop-a.onnx"
    onnx_file.write_bytes(onnx_file.read_bytes() + b"\0")

    with pytest.raises(ValueError, match=r"does not match windows\.json"):
        sw.version_tags(copy)


# ---------------------------------------------------------------- the commands


def test_training_needs_the_baseline_export(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    assert main(["train-shop-windows", f"--baseline={tmp_path / 'none'}"]) == 1
    assert "export the baseline first" in capsys.readouterr().out


def test_the_commands_train_without_a_dev_set_and_register(
    exports: dict[str, Path],
    tmp_path: Path,
    store: str,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    pytest.importorskip("onnx")
    out = tmp_path / "model"
    args = [
        "train-shop-windows",
        f"--baseline={exports['baseline']}",
        f"--dev={tmp_path / 'no-dev'}",
        f"--out-dir={out}",
        f"--metrics={tmp_path / 'metrics.json'}",
        f"--results={tmp_path / 'page.md'}",
    ]
    assert main(args) == 0
    monkeypatch.setenv("MLFLOW_TRACKING_URI", store)
    assert main(["register-shop-windows", f"--model-dir={out}"]) == 0

    printed = capsys.readouterr().out
    assert "training without the dev set" in printed
    assert "shop-a" in printed
    assert "thresholds: PCA" in printed
    assert "shop_windows version 1 is now champion" in printed


def test_registering_needs_a_tracking_server(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("MLFLOW_TRACKING_URI", raising=False)

    assert main(["register-shop-windows"]) == 1
