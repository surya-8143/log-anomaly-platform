"""The challengers beside the champions (shadow.py, ADR 0106): what they say of a minute is
what the core would have found with them, whom the registry's alias puts on trial, and that
nothing that goes wrong with one of them reaches the detector.

The whole of it, with a real registry, database and topics, is in test_service.py."""

from __future__ import annotations

import json
from collections import Counter
from collections.abc import Iterator, Sequence
from dataclasses import dataclass, replace
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, cast

import onnxruntime as ort
import pytest
from prometheus_client import REGISTRY

from detector.champion import CHALLENGER, TRACES, WINDOWS, Champions
from detector.detect import Detector, WindowScore
from detector.model_events import ModelEvent
from detector.models import WINDOW_MANIFEST, ModelError, Models, TraceModel, sha256
from detector.shadow import Said, Shadow, ShadowMinute, say
from detector.training import TrainingMinute, TrainingTraces, TrainingWindow
from detector.windows import ServiceWindow, window_start
from detector_testing import (
    MINUTE,
    ORDERS,
    PAYMENTS,
    SF,
    T0,
    FakeMlflow,
    Trained,
    lines_of,
    models,
    retuned,
    shop_rows,
    trace_model,
    window_model,
)

AT = datetime(2026, 12, 30, 9, 0, tzinfo=UTC)
REFUSED = "detector_model_versions_refused_total"
REGISTRY_ERRORS = "detector_registry_errors_total"
WRONG_SHA = {"sha256": "0" * 64}
STARTED, CREATED = f"{SF} | info | checkout started", f"{ORDERS} | info | order created"
FAILED = f"{ORDERS} | error | database error"


def sample(name: str, **labels: str) -> float | None:
    return REGISTRY.get_sample_value(name, labels)


def window(service: str, n: int = 1, **keys: int) -> TrainingWindow:
    """A service's minute with some lines of each key; a line's sum in the stand-in model is
    2 (its key and `lines`)."""
    start = T0 + n * MINUTE
    return TrainingWindow(service, start, start + MINUTE, keys, sum(keys.values()), 0, 0, 0, 0,
                          None, None, None)  # fmt: skip


def minute(n: int = 1, *, orders: int = 3, failed: int = 0) -> TrainingMinute:
    """Some checkouts, `failed` more of which ended in an error."""
    start = T0 + n * MINUTE
    traces = [TrainingTraces(start, tuple(sorted((STARTED, CREATED))), orders, 0)]
    if failed:
        traces.append(TrainingTraces(start, tuple(sorted((STARTED, FAILED))), failed, 1))
    windows = (window(ORDERS, n, **{CREATED: orders, FAILED: failed}), window(SF, n, page=5))
    return TrainingMinute(start, windows, tuple(traces))


# ---------------------------------------------------------------- what a model says of a minute


def test_the_window_model_scores_every_service_it_knows() -> None:
    """A stand-in model's score is the sum of the row: 2 for each line."""
    knows = {ORDERS: [CREATED], SF: ["page"], PAYMENTS: ["paid"]}
    told = minute(orders=3)  # orders 6, storefront 10, payments silent: 0

    assert say(window_model(knows, threshold=10.0), told) == Said(3, 1, 3)  # at the threshold
    assert say(window_model(knows, threshold=10.1), told) == Said(3, 0, 3)
    assert say(window_model(knows, threshold=0.0), told) == Said(3, 3, 3)  # the silent one too
    # A service the model does not know is nothing it could judge.
    assert say(window_model({ORDERS: [CREATED]}, threshold=1.0), told) == Said(1, 1, 1)


def test_the_trace_model_counts_requests_but_looks_a_pattern_up_once() -> None:
    known = trace_model([[STARTED, CREATED]])

    assert say(known, minute(orders=3, failed=2)) == Said(judged=5, alerts=2, verdicts=2)
    assert say(known, minute(orders=3)) == Said(3, 0, 1)
    assert say(trace_model([]), minute(orders=3, failed=2)).alerts == 5


@pytest.mark.parametrize("score", [float("nan"), float("inf")])
def test_a_score_that_is_no_number_is_an_error(score: float) -> None:
    """It would never alert, and look better than any other model."""
    broken = window_model({ORDERS: []})
    broken = replace(broken, services={ORDERS: replace(
        broken.services[ORDERS], session=cast(ort.InferenceSession, Always(score)))})  # fmt: skip

    with pytest.raises(ModelError, match=f"{ORDERS}: a score of {score}"):
        say(broken, minute())


@dataclass
class Always:
    """Stands in for an ONNX session."""

    score: float

    def run(self, outputs: Sequence[str], feeds: dict[str, Any]) -> list[Any]:
        return [[self.score]]


def test_a_kept_minute_gives_the_row_that_the_core_scored() -> None:
    wrote = ServiceWindow(Counter({CREATED: 3, FAILED: 2}), 5, 2, 1, 4, 2, [7.5, 1.25, 30.0])
    p50, p95, longest = wrote.duration_ms or (0, 0, 0)
    kept = TrainingWindow(ORDERS, T0, T0 + MINUTE, wrote.keys, 5, 2, 1, 4, 2, p50, p95, longest)

    for keys in ([CREATED], [FAILED, CREATED], ["never written"], []):
        assert kept.row(keys).tolist() == wrote.row(keys).tolist()
    assert kept.row([CREATED]).tolist() == [3, 2, 5, 2, 1, 4, 2, 7.5, p95, 30.0]
    silent = window(PAYMENTS)
    assert silent.row(["paid"]).tolist() == ServiceWindow().row(["paid"]).tolist() == [0.0] * 10


def test_a_challenger_says_what_the_core_would_have_found(trained: Trained) -> None:
    """The deployed kind of models, on minutes with faults: as many alerts, minute by minute."""
    loaded = Models.load(trained.traces, trained.windows)
    detector = Detector(loaded, keep_training=True)
    rows = shop_rows(T0, 12, seed=3, broken=[3], silent_payments=[5], slow=[6], new_route=[7])
    found = [finding for one in lines_of(rows) for finding in detector.add(one)]
    minutes = detector.take_training()

    alerting: dict[str, Counter[datetime]] = {WINDOWS: Counter(), TRACES: Counter()}
    for finding in found:
        if not isinstance(finding, WindowScore):
            alerting[TRACES][window_start(finding.end, MINUTE)] += 1
        elif finding.alert:
            alerting[WINDOWS][finding.start] += 1
    assert min(sum(counts.values()) for counts in alerting.values()) > 1
    judged = [m.start for m in minutes]
    assert judged == [T0 + n * MINUTE for n in range(1, 11)]
    for name, model in ((WINDOWS, loaded.windows), (TRACES, loaded.traces)):
        assert {m.start: say(model, m).alerts for m in minutes} == {
            start: alerting[name][start] for start in judged
        }


# ---------------------------------------------------------------- who is on trial


@pytest.fixture
def mlflow(trained: Trained) -> FakeMlflow:
    """Both models registered once, champion pointing at version 1 of each."""
    fake = FakeMlflow()
    fake.register(TRACES, trained.traces)
    fake.register(WINDOWS, trained.windows)
    return fake


@pytest.fixture
def cache(tmp_path: Path) -> Path:
    return tmp_path / "cache"


@pytest.fixture
def running(mlflow: FakeMlflow, tmp_path: Path) -> Models:
    """The champions, as the detector loaded them."""
    return Champions(mlflow.registry(), tmp_path / "champions").load()


@pytest.fixture
def shadow(mlflow: FakeMlflow, cache: Path) -> Iterator[Shadow]:
    one = Shadow(mlflow.registry(), cache, clock=lambda: AT)
    yield one
    mlflow.down = False
    mlflow.aliases = {key: n for key, n in mlflow.aliases.items() if key[1] != CHALLENGER}
    one.check(models())  # no trial is left in the metrics


@pytest.fixture
def second(trained: Trained, tmp_path: Path) -> Path:
    """A window model that is stricter: half of each threshold."""
    return retuned(trained.windows, tmp_path / "second", factor=0.5)


def told(shadow: Shadow) -> list[tuple[str, str, int | None]]:
    return [(event.model, event.kind, event.version) for event in shadow.take_events()]


def test_without_a_challenger_nobody_is_on_trial(
    mlflow: FakeMlflow, shadow: Shadow, running: Models
) -> None:
    downloads = mlflow.downloads()

    shadow.check(running)

    assert (shadow.versions, told(shadow), mlflow.downloads()) == ({}, [], downloads)
    assert shadow.judge(running, [minute()]) == []


def test_a_challenger_is_on_trial_from_the_next_check(
    mlflow: FakeMlflow, shadow: Shadow, running: Models, second: Path, cache: Path
) -> None:
    assert mlflow.register(WINDOWS, second, alias=CHALLENGER) == 2

    shadow.check(running)

    assert shadow.versions == {WINDOWS: 2}
    assert shadow.take_events() == [
        ModelEvent(AT, WINDOWS, "shadow", 2, sha256(second / WINDOW_MANIFEST),
                   detail="beside version 1")
    ]  # fmt: skip
    assert sample("detector_challenger_version", model=WINDOWS) == 2
    assert sample("detector_challenger_version", model=TRACES) is None
    assert [path.name for path in (cache / WINDOWS).iterdir()] == ["2"]
    downloads = mlflow.downloads()
    shadow.check(running)  # and stays: nothing is fetched or told again
    assert (shadow.versions, told(shadow), mlflow.downloads()) == ({WINDOWS: 2}, [], downloads)


def test_each_model_has_its_own_trial(
    mlflow: FakeMlflow, shadow: Shadow, running: Models, second: Path, trained: Trained
) -> None:
    mlflow.register(WINDOWS, second, alias=CHALLENGER)
    mlflow.register(TRACES, trained.traces, alias=CHALLENGER)

    shadow.check(running)

    assert shadow.versions == {WINDOWS: 2, TRACES: 2}
    assert {(one.model, one.version, one.champion_version) for one in shadow.judge(
        running, [minute()])} == {(WINDOWS, 2, 1), (TRACES, 2, 1)}  # fmt: skip


def test_a_trial_is_over_when_the_alias_is_gone(
    mlflow: FakeMlflow, shadow: Shadow, running: Models, second: Path
) -> None:
    mlflow.register(WINDOWS, second, alias=CHALLENGER)
    shadow.check(running)
    told(shadow)

    del mlflow.aliases[WINDOWS, CHALLENGER]
    shadow.check(running)

    assert (shadow.versions, told(shadow)) == ({}, [])
    assert sample("detector_challenger_version", model=WINDOWS) is None
    assert shadow.judge(running, [minute()]) == []


def test_a_trial_is_over_when_the_challenger_runs_as_the_champion(
    mlflow: FakeMlflow, shadow: Shadow, running: Models, second: Path
) -> None:
    """Promoted, and its alias not taken away yet."""
    mlflow.register(WINDOWS, second, alias=CHALLENGER)
    shadow.check(running)

    shadow.check(replace(running, window_version=2))

    assert shadow.versions == {}


def test_a_newer_challenger_takes_the_place_of_the_one_before(
    mlflow: FakeMlflow, shadow: Shadow, running: Models, second: Path, tmp_path: Path, cache: Path
) -> None:
    mlflow.register(WINDOWS, second, alias=CHALLENGER)
    shadow.check(running)
    mlflow.register(WINDOWS, retuned(second, tmp_path / "third"), alias=CHALLENGER)

    shadow.check(running)

    assert shadow.versions == {WINDOWS: 3}
    assert told(shadow) == [(WINDOWS, "shadow", 2), (WINDOWS, "shadow", 3)]
    assert [path.name for path in (cache / WINDOWS).iterdir()] == ["3"]


def test_a_registry_that_is_down_changes_nothing(
    mlflow: FakeMlflow, shadow: Shadow, running: Models, second: Path
) -> None:
    mlflow.register(WINDOWS, second, alias=CHALLENGER)
    shadow.check(running)
    told(shadow)
    errors = sample(REGISTRY_ERRORS) or 0.0
    mlflow.down = True

    shadow.check(running)

    assert (shadow.versions, told(shadow)) == ({WINDOWS: 2}, [])
    assert sample(REGISTRY_ERRORS) == errors + 2  # asked about each model


def test_a_download_cut_short_is_tried_again(
    mlflow: FakeMlflow, shadow: Shadow, running: Models, second: Path
) -> None:
    mlflow.register(WINDOWS, second, alias=CHALLENGER)
    mlflow.broken = {WINDOW_MANIFEST}
    shadow.check(running)
    assert (shadow.versions, told(shadow)) == ({}, [])

    mlflow.broken = set()
    shadow.check(running)

    assert told(shadow) == [(WINDOWS, "shadow", 2)]


def bad_tag(folder: Path) -> dict[str, str]:
    return WRONG_SHA


def broken_file(folder: Path) -> None:
    next(folder.glob("*.onnx")).write_bytes(b"not a model")


def no_services(folder: Path) -> None:
    path = folder / WINDOW_MANIFEST
    manifest = json.loads(path.read_text(encoding="utf-8"))
    del manifest["services"]
    path.write_text(json.dumps(manifest), encoding="utf-8")


@pytest.mark.parametrize(
    ("damage", "why"),
    [
        (bad_tag, "VersionError: shop_windows 2: windows.json does not match"),
        (broken_file, "ModelError: "),
        (no_services, "KeyError: "),
    ],
)
def test_a_bad_challenger_is_refused_once(
    mlflow: FakeMlflow, shadow: Shadow, running: Models, second: Path, damage: Any, why: str
) -> None:
    mlflow.register(WINDOWS, second, alias=CHALLENGER, tags=damage(second))
    refused = sample(REFUSED, model=WINDOWS) or 0.0

    shadow.check(running)
    downloads = mlflow.downloads()
    shadow.check(running)

    assert (shadow.versions, mlflow.downloads()) == ({}, downloads)
    [event] = shadow.take_events()
    assert (event.model, event.kind, event.version) == (WINDOWS, "refused", 2)
    assert event.detail is not None
    assert event.detail.startswith(why)
    assert sample(REFUSED, model=WINDOWS) == refused + 1


def test_a_challenger_for_other_windows_is_refused(
    mlflow: FakeMlflow, shadow: Shadow, running: Models, second: Path
) -> None:
    """The minutes it would get are not what it was trained on."""
    mlflow.register(WINDOWS, second, alias=CHALLENGER)

    shadow.check(replace(running, windows=replace(running.windows, window=2 * MINUTE)))

    [event] = shadow.take_events()
    assert (event.kind, event.detail) == (
        "refused", "VersionError: made for windows of 0:01:00, and the champion's are 0:02:00"
    )  # fmt: skip


# ---------------------------------------------------------------- its trial


def on_trial(shadow: Shadow, mlflow: FakeMlflow, running: Models, folder: Path) -> None:
    mlflow.register(WINDOWS, folder, alias=CHALLENGER)
    shadow.check(running)
    assert told(shadow) == [(WINDOWS, "shadow", 2)]


def test_what_both_say_of_a_minute_is_one_row(
    mlflow: FakeMlflow, shadow: Shadow, running: Models, second: Path
) -> None:
    on_trial(shadow, mlflow, running, second)
    counts = {
        by: sample("detector_shadow_alerting_minutes_total", model=WINDOWS, by=by) or 0.0
        for by in ("champion", "challenger")
    }
    minutes = sample("detector_shadow_minutes_total", model=WINDOWS) or 0.0
    # The champion says nothing about any minute, the challenger about every one.
    calm = replace(running, windows=window_model({ORDERS: [], SF: []}, threshold=1e9))

    first, last = shadow.judge(calm, [minute(1), minute(2, failed=2)])

    assert first.verdict_ms > 0
    services = len(running.windows.services)
    assert replace(first, verdict_ms=0) == ShadowMinute(
        start_at=T0 + MINUTE, model=WINDOWS, version=2, champion_version=1, end_at=T0 + 2 * MINUTE,
        judged=services, alerts=first.alerts, champion_alerts=0, verdict_ms=0,
    )  # fmt: skip
    assert first.alerts == say(running.windows, minute(1)).alerts > 0
    assert last.start_at == T0 + 2 * MINUTE
    assert sample("detector_shadow_minutes_total", model=WINDOWS) == minutes + 2
    assert {by: sample("detector_shadow_alerting_minutes_total", model=WINDOWS, by=by)
            for by in counts} == {**counts, "challenger": counts["challenger"] + 2}  # fmt: skip


def test_a_minute_without_a_request_was_watched_all_the_same(
    mlflow: FakeMlflow, shadow: Shadow, running: Models, trained: Trained
) -> None:
    """But one in which nobody wrote anything was not: the pipeline was not running then."""
    mlflow.register(TRACES, trained.traces, alias=CHALLENGER)
    shadow.check(running)
    quiet = replace(minute(1), traces=())
    nothing = TrainingMinute(T0 + 2 * MINUTE, (), minute(2).traces)

    [one] = shadow.judge(running, [quiet, nothing])

    assert (one.start_at, one.judged, one.alerts) == (T0 + MINUTE, 0, 0)


def test_a_challenger_that_fails_while_judging_is_refused_and_the_other_goes_on(
    mlflow: FakeMlflow, shadow: Shadow, running: Models, second: Path, trained: Trained,
    monkeypatch: pytest.MonkeyPatch,
) -> None:  # fmt: skip
    mlflow.register(TRACES, trained.traces, alias=CHALLENGER)
    on_trial_too = [(TRACES, "shadow", 2), (WINDOWS, "shadow", 2)]
    mlflow.register(WINDOWS, second, alias=CHALLENGER)
    shadow.check(running)
    assert told(shadow) == on_trial_too

    def fails(model: Any, told: TrainingMinute) -> Said:
        if isinstance(model, TraceModel) and model is not running.traces:  # the first of the two
            raise RuntimeError("out of memory")
        return say(model, told)

    monkeypatch.setattr("detector.shadow.say", fails)

    rows = shadow.judge(running, [minute(1), minute(2)])

    assert [(row.model, row.start_at) for row in rows] == [
        (WINDOWS, T0 + MINUTE), (WINDOWS, T0 + 2 * MINUTE),
    ]  # fmt: skip
    assert shadow.versions == {WINDOWS: 2}  # at once: its next minute is not judged either
    [event] = shadow.take_events()
    assert (event.model, event.kind, event.detail) == (
        TRACES, "refused", "RuntimeError: out of memory"
    )  # fmt: skip
    shadow.check(running)  # and it is not tried again
    assert (shadow.versions, told(shadow)) == ({WINDOWS: 2}, [])
    assert sample("detector_challenger_version", model=TRACES) is None
