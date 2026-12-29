"""The models the registry calls champion (champion.py, ADR 0038): against a fake MLflow
for every way it can go wrong, then against a real one with versions registered by
logad. The model files are real ones, trained by logad (the `trained` fixture)."""

from __future__ import annotations

import json
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest
from prometheus_client import REGISTRY

from detector.champion import (
    CHALLENGER,
    CHAMPION,
    NOTE,
    TRACES,
    WINDOWS,
    Champions,
    Registry,
    RegistryError,
    VersionError,
)
from detector.model_events import ModelEvent
from detector.models import TRACE_MANIFEST, WINDOW_MANIFEST, Models, sha256
from detector_testing import FakeMlflow, Trained, retuned
from logad import shop_traces as st
from logad import shop_windows as sw

REFUSED = "detector_model_versions_refused_total"
REGISTRY_ERRORS = "detector_registry_errors_total"
WRONG_SHA = {"sha256": "0" * 64}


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


def champions(mlflow: FakeMlflow, cache: Path) -> Champions:
    return Champions(mlflow.registry(), cache)


def count(name: str, **labels: str) -> float:
    return REGISTRY.get_sample_value(name, labels) or 0.0


def thresholds(models: Models) -> dict[str, float]:
    return {service: model.threshold for service, model in models.windows.services.items()}


def cached(cache: Path, name: str) -> list[str]:
    return sorted(child.name for child in (cache / name).iterdir())


def note(cache: Path, name: str) -> dict[str, Any]:
    loaded: dict[str, Any] = json.loads((cache / name / NOTE).read_text(encoding="utf-8"))
    return loaded


# ---------------------------------------------------------------- at start


def test_it_loads_both_champions_into_the_cache(
    mlflow: FakeMlflow, trained: Trained, cache: Path
) -> None:
    models = champions(mlflow, cache).load()

    assert (models.trace_version, models.window_version) == (1, 1)
    from_folders = Models.load(trained.traces, trained.windows)
    assert thresholds(models) == thresholds(from_folders)
    assert models.traces.patterns == from_folders.traces.patterns
    assert sorted(p.name for p in (cache / WINDOWS / "1").iterdir()) == sorted(
        p.name for p in trained.windows.iterdir()
    )
    assert note(cache, WINDOWS) == {
        "version": 1,
        "sha256": sha256(trained.windows / WINDOW_MANIFEST),
    }
    assert cached(cache, TRACES) == ["1", NOTE]


def test_a_restart_loads_the_copies_already_in_the_cache(mlflow: FakeMlflow, cache: Path) -> None:
    champions(mlflow, cache).load()
    downloads = mlflow.downloads()

    models = champions(mlflow, cache).load()

    assert (models.trace_version, models.window_version) == (1, 1)
    assert mlflow.downloads() == downloads


def test_a_copy_that_no_longer_matches_its_tag_is_downloaded_again(
    mlflow: FakeMlflow, trained: Trained, cache: Path
) -> None:
    champions(mlflow, cache).load()
    manifest = cache / WINDOWS / "1" / WINDOW_MANIFEST
    manifest.write_text("{}", encoding="utf-8")
    downloads = mlflow.downloads()

    assert champions(mlflow, cache).load().window_version == 1

    assert mlflow.downloads() > downloads
    assert sha256(manifest) == sha256(trained.windows / WINDOW_MANIFEST)


def test_with_the_registry_down_a_restart_loads_the_versions_loaded_last(
    mlflow: FakeMlflow, trained: Trained, tmp_path: Path, cache: Path
) -> None:
    champions(mlflow, cache).load()
    mlflow.register(WINDOWS, retuned(trained.windows, tmp_path / "v2"))  # never loaded
    mlflow.down = True

    models = champions(mlflow, cache).load()

    assert (models.trace_version, models.window_version) == (1, 1)


def test_a_first_start_with_the_registry_down_is_an_error(mlflow: FakeMlflow, cache: Path) -> None:
    mlflow.down = True

    with pytest.raises(RegistryError, match="connection refused"):
        champions(mlflow, cache).load()


def test_a_champion_failing_its_checks_at_start_gives_way_to_the_version_loaded_last(
    mlflow: FakeMlflow, trained: Trained, tmp_path: Path, cache: Path
) -> None:
    champions(mlflow, cache).load()
    mlflow.register(WINDOWS, retuned(trained.windows, tmp_path / "v2"), tags=WRONG_SHA)
    refused = count(REFUSED, model=WINDOWS)

    models = champions(mlflow, cache).load()

    assert models.window_version == 1
    assert count(REFUSED, model=WINDOWS) == refused + 1
    assert note(cache, WINDOWS)["version"] == 1
    assert cached(cache, WINDOWS) == ["1", NOTE]  # nothing of version 2 left


def test_a_champion_failing_its_checks_at_a_first_start_is_an_error(
    mlflow: FakeMlflow, trained: Trained, cache: Path
) -> None:
    mlflow.register(WINDOWS, trained.windows, tags=WRONG_SHA)

    with pytest.raises(VersionError, match="does not match the version's sha256 tag"):
        champions(mlflow, cache).load()

    assert cached(cache, WINDOWS) == []


# ---------------------------------------------------------------- while running


def test_check_changes_nothing_while_the_alias_stays(mlflow: FakeMlflow, cache: Path) -> None:
    loader = champions(mlflow, cache)
    running = loader.load()
    downloads = mlflow.downloads()

    assert loader.check(running) is None

    assert mlflow.downloads() == downloads


def test_check_loads_the_version_the_alias_moved_to(
    mlflow: FakeMlflow, trained: Trained, tmp_path: Path, cache: Path
) -> None:
    loader = champions(mlflow, cache)
    running = loader.load()
    mlflow.register(WINDOWS, retuned(trained.windows, tmp_path / "v2", factor=2.0))

    new = loader.check(running)

    assert new is not None
    assert (new.trace_version, new.window_version) == (1, 2)
    assert new.traces is running.traces  # only the model that moved is loaded again
    assert thresholds(new) == {s: 2 * t for s, t in thresholds(running).items()}
    assert cached(cache, WINDOWS) == ["2", NOTE]  # version 1's copy is dropped
    assert note(cache, WINDOWS)["version"] == 2
    assert loader.check(new) is None


def test_moving_the_alias_back_rolls_back(
    mlflow: FakeMlflow, trained: Trained, tmp_path: Path, cache: Path
) -> None:
    loader = champions(mlflow, cache)
    first = loader.load()
    mlflow.register(WINDOWS, retuned(trained.windows, tmp_path / "v2"))
    second = loader.check(first)
    assert second is not None
    mlflow.aliases[WINDOWS, CHAMPION] = 1

    third = loader.check(second)

    assert third is not None
    assert third.window_version == 1
    assert thresholds(third) == thresholds(first)


def test_a_version_failing_its_checks_is_refused_and_never_tried_again(
    mlflow: FakeMlflow, trained: Trained, tmp_path: Path, cache: Path
) -> None:
    loader = champions(mlflow, cache)
    running = loader.load()
    mlflow.register(WINDOWS, retuned(trained.windows, tmp_path / "v2"), tags=WRONG_SHA)
    refused = count(REFUSED, model=WINDOWS)

    assert loader.check(running) is None
    downloads = mlflow.downloads()
    assert loader.check(running) is None

    assert mlflow.downloads() == downloads  # not fetched again
    assert count(REFUSED, model=WINDOWS) == refused + 1
    assert cached(cache, WINDOWS) == ["1", NOTE]
    assert note(cache, WINDOWS)["version"] == 1


def test_a_bad_window_version_does_not_hold_back_a_good_trace_version(
    mlflow: FakeMlflow, trained: Trained, tmp_path: Path, cache: Path
) -> None:
    loader = champions(mlflow, cache)
    running = loader.load()
    broken = retuned(trained.windows, tmp_path / "v2")
    next(broken.glob("*.onnx")).write_bytes(b"not a model")  # windows.json no longer matches
    mlflow.register(WINDOWS, broken)
    mlflow.register(TRACES, trained.traces)
    refused = count(REFUSED, model=WINDOWS)

    new = loader.check(running)

    assert new is not None
    assert (new.trace_version, new.window_version) == (2, 1)
    assert new.windows is running.windows
    assert count(REFUSED, model=WINDOWS) == refused + 1


def test_with_the_registry_down_check_keeps_the_running_models(
    mlflow: FakeMlflow, cache: Path
) -> None:
    loader = champions(mlflow, cache)
    running = loader.load()
    mlflow.down = True
    errors = count(REGISTRY_ERRORS)

    assert loader.check(running) is None

    assert count(REGISTRY_ERRORS) == errors + 1


def test_a_download_cut_short_leaves_no_copy_and_is_tried_again(
    mlflow: FakeMlflow, trained: Trained, tmp_path: Path, cache: Path
) -> None:
    loader = champions(mlflow, cache)
    running = loader.load()
    mlflow.register(WINDOWS, retuned(trained.windows, tmp_path / "v2"))
    mlflow.broken = {WINDOW_MANIFEST}  # the last file: the others are already written
    errors = count(REGISTRY_ERRORS)

    assert loader.check(running) is None
    assert count(REGISTRY_ERRORS) == errors + 1
    assert cached(cache, WINDOWS) == ["1", NOTE]  # no half-written folder

    mlflow.broken = set()
    new = loader.check(running)
    assert new is not None
    assert new.window_version == 2


# ---------------------------------------------------------------- answers not to trust


def test_a_version_whose_files_are_not_in_its_run_is_not_used(
    mlflow: FakeMlflow, trained: Trained
) -> None:
    mlflow.register(WINDOWS, trained.windows, source="s3://models/shop_windows")

    with pytest.raises(RegistryError, match="not in its run"):
        mlflow.registry().version(WINDOWS, CHAMPION)


def test_a_version_logad_did_not_tag_is_not_used(mlflow: FakeMlflow, trained: Trained) -> None:
    mlflow.register(WINDOWS, trained.windows, tags={})

    with pytest.raises(RegistryError, match="no sha256 tag"):
        mlflow.registry().version(WINDOWS, CHAMPION)


def test_an_alias_that_points_nowhere_is_an_error(mlflow: FakeMlflow) -> None:
    with pytest.raises(RegistryError, match="HTTP 400"):
        mlflow.registry().version(WINDOWS, CHALLENGER)


def test_an_alias_can_be_looked_for(mlflow: FakeMlflow, trained: Trained) -> None:
    registry = mlflow.registry()
    assert registry.find(WINDOWS, CHALLENGER) is None  # an answer, not an error
    assert registry.find(WINDOWS, CHAMPION) == registry.version(WINDOWS, CHAMPION)

    mlflow.register(WINDOWS, trained.windows, alias=CHALLENGER)
    found = {alias: registry.find(WINDOWS, alias) for alias in (CHAMPION, CHALLENGER)}
    assert {alias: version and version.number for alias, version in found.items()} == {
        CHAMPION: 1, CHALLENGER: 2,
    }  # fmt: skip

    mlflow.aliases.clear()
    assert registry.find(WINDOWS, CHAMPION) is None
    with pytest.raises(RegistryError, match="HTTP 404"):
        registry.find("no_such_model", CHAMPION)


def extra_file(path: str) -> Callable[[dict[str, Any]], dict[str, Any]]:
    return lambda answer: {**answer, "files": [*answer["files"], {"path": path, "is_dir": False}]}


@pytest.mark.parametrize(
    ("listing", "problem"),
    [
        (lambda a: {**a, "root_uri": "s3://bucket/1/run/artifacts"}, "not served by"),
        (lambda a: {key: v for key, v in a.items() if key != "files"}, "no files"),
        (extra_file("model/../../outside.json"), "unexpected file"),
        (extra_file("model/.."), "unexpected file"),
        (extra_file("other/windows.json"), "unexpected file"),
    ],
)
def test_a_file_list_it_cannot_trust_downloads_nothing(
    mlflow: FakeMlflow,
    tmp_path: Path,
    listing: Callable[[dict[str, Any]], dict[str, Any]],
    problem: str,
) -> None:
    mlflow.listing = listing
    registry = mlflow.registry()
    version = registry.version(WINDOWS, CHAMPION)

    with pytest.raises(RegistryError, match=problem):
        registry.download(version, tmp_path)

    assert list(tmp_path.iterdir()) == []
    assert mlflow.downloads() == 0


# ---------------------------------------------------------------- a real MLflow


def test_versions_registered_by_logad_in_a_real_mlflow(
    mlflow_server: str, trained: Trained, tmp_path: Path, cache: Path
) -> None:
    """The REST calls as MLflow itself answers them."""
    assert st.register(trained.traces, uri=mlflow_server) == 1
    assert sw.register(trained.windows, uri=mlflow_server) == 1
    registry = Registry(mlflow_server)
    try:
        loader = Champions(registry, cache)
        running = loader.load()
        assert (running.trace_version, running.window_version) == (1, 1)
        assert thresholds(running) == thresholds(Models.load(trained.traces, trained.windows))
        assert registry.find(WINDOWS, CHALLENGER) is None
        assert registry.find(WINDOWS, CHAMPION) == registry.version(WINDOWS, CHAMPION)

        retuned_dir = retuned(trained.windows, tmp_path / "v2", factor=3.0)
        assert sw.register(retuned_dir, uri=mlflow_server) == 2
        new = loader.check(running)
    finally:
        registry.close()

    assert new is not None
    assert (new.trace_version, new.window_version) == (1, 2)
    assert thresholds(new) == {s: 3 * t for s, t in thresholds(running).items()}


# ---------------------------------------------------------------- what it tells (ADR 0046)

AT = datetime(2026, 12, 22, 9, 0, tzinfo=UTC)


def told(loader: Champions) -> list[tuple[str, str, int | None]]:
    return [(event.model, event.kind, event.version) for event in loader.take_events()]


def test_a_start_tells_which_versions_it_loaded(
    mlflow: FakeMlflow, trained: Trained, cache: Path
) -> None:
    loader = Champions(mlflow.registry(), cache, clock=lambda: AT)
    loader.load()

    assert loader.take_events() == [
        ModelEvent(AT, TRACES, "loaded", 1, sha256(trained.traces / TRACE_MANIFEST)),
        ModelEvent(AT, WINDOWS, "loaded", 1, sha256(trained.windows / WINDOW_MANIFEST)),
    ]
    assert loader.take_events() == []  # each event is taken once


def test_a_start_from_the_cache_tells_why(mlflow: FakeMlflow, cache: Path) -> None:
    champions(mlflow, cache).load()
    mlflow.down = True
    loader = champions(mlflow, cache)
    loader.load()

    events = loader.take_events()

    assert [(e.model, e.kind, e.version) for e in events] == [
        (TRACES, "cached", 1),
        (WINDOWS, "cached", 1),
    ]
    for event in events:
        assert event.detail is not None
        assert event.detail.startswith("RegistryError: ")
        assert "connection refused" in event.detail


def test_a_champion_refused_at_start_is_told_before_the_cached_version(
    mlflow: FakeMlflow, trained: Trained, tmp_path: Path, cache: Path
) -> None:
    champions(mlflow, cache).load()
    mlflow.register(WINDOWS, retuned(trained.windows, tmp_path / "v2"), tags=WRONG_SHA)
    loader = champions(mlflow, cache)
    loader.load()

    events = loader.take_events()

    assert [(e.model, e.kind, e.version) for e in events] == [
        (TRACES, "loaded", 1),
        (WINDOWS, "refused", 2),
        (WINDOWS, "cached", 1),
    ]
    refused, fallback = events[1:]
    assert refused.detail is not None
    assert refused.detail.startswith("VersionError: ")
    assert fallback.detail == refused.detail


def test_a_swap_tells_the_version_it_replaced(
    mlflow: FakeMlflow, trained: Trained, tmp_path: Path, cache: Path
) -> None:
    loader = champions(mlflow, cache)
    running = loader.load()
    loader.take_events()
    second = retuned(trained.windows, tmp_path / "v2", factor=2.0)
    mlflow.register(WINDOWS, second)

    new = loader.check(running)

    assert new is not None
    (swapped,) = loader.take_events()
    assert (swapped.model, swapped.kind, swapped.version, swapped.previous) == (WINDOWS,
            "swapped", 2, 1)  # fmt: skip
    assert swapped.sha256 == sha256(second / WINDOW_MANIFEST)
    assert loader.check(new) is None
    assert loader.take_events() == []


def test_a_refused_version_is_told_once(
    mlflow: FakeMlflow, trained: Trained, tmp_path: Path, cache: Path
) -> None:
    loader = champions(mlflow, cache)
    running = loader.load()
    loader.take_events()
    mlflow.register(WINDOWS, retuned(trained.windows, tmp_path / "v2"), tags=WRONG_SHA)

    loader.check(running)
    loader.check(running)

    assert told(loader) == [(WINDOWS, "refused", 2)]


def test_a_registry_down_while_running_is_no_event(mlflow: FakeMlflow, cache: Path) -> None:
    loader = champions(mlflow, cache)
    running = loader.load()
    loader.take_events()
    mlflow.down = True

    assert loader.check(running) is None

    assert told(loader) == []
