"""Tests for the retraining's history (logad.runs, logad retrain --by, ADR 0108): every run is
stored with who asked for it and what came of it, and an admin's request is answered once."""

from __future__ import annotations

from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest

from api_testing import as_role
from detector.cli import migrate as migrate_detector
from ingestor_testing import Database, database_container
from logad import cli, runs
from logad.retrain import NoChampionError
from logad.runs import DETAIL_CHARS, By, NobodyAskedError, asked, recorded
from logad.shop import ExportError, UnreachableError
from logad.training_data import NotEnoughDataError, NothingKeptError
from platform_api.cli import migrate as migrate_api

RESULTS = [{"model": "shop_windows", "version": 5, "passed": True, "why": "better"}]


@pytest.fixture(scope="module")
def database_once(docker: None) -> Iterator[Database]:
    with database_container() as database:
        migrate_detector(database.url)
        migrate_api(database.url, as_role(database.url))
        yield database


@pytest.fixture
def database(database_once: Database) -> Iterator[Database]:
    yield database_once
    database_once.execute("TRUNCATE detector.retrainings, api.retraining_requests")


def ask(database: Database, times: int = 1) -> int:
    """An admin presses the button; the newest request's number."""
    for _ in range(times):
        database.execute(
            "INSERT INTO api.retraining_requests (user_id, at) SELECT user_id, now() FROM api.users"
        )
    return int(database.scalar("SELECT max(request_id) FROM api.retraining_requests"))


def stored(database: Database) -> list[dict[str, Any]]:
    return database.rows("SELECT * FROM detector.retrainings ORDER BY run_id")


# ---------------------------------------------------------------- how a run is stored


@pytest.mark.parametrize("by", ["hand", "schedule"])
def test_a_run_is_stored_when_it_begins_and_when_it_ends(database: Database, by: By) -> None:
    database.execute(
        "INSERT INTO detector.retrainings (asked_by, started_at, status, detail, results)"
        " VALUES ('schedule', now() - interval '7 days', 'nothing', '0 faults', '[]')"
    )
    before = datetime.now(UTC)
    with recorded(database.url, by) as run:
        [_, row] = stored(database)
        assert (row["status"], row["asked_by"], row["ended_at"]) == ("running", by, None)
        assert (row["request_id"], row["detail"], row["results"]) == (None, None, [])
        run.detail, run.results = "trained on much", RESULTS

    [earlier, row] = stored(database)
    assert (earlier["status"], earlier["detail"]) == ("nothing", "0 faults")  # as it was
    assert before <= row["started_at"] <= row["ended_at"] <= datetime.now(UTC)
    assert (row["status"], row["detail"], row["results"]) == ("trained", "trained on much", RESULTS)


@pytest.mark.parametrize(
    ("error", "status", "detail"),
    [
        (NotEnoughDataError("0 faults"), "nothing", "0 faults"),
        (NothingKeptError("no minutes"), "nothing", "no minutes"),
        (NoChampionError("no champion"), "failed", "no champion"),
        (UnreachableError("MLflow is away"), "failed", "MLflow is away"),
        # Everyone who may sign in can read it, and others' errors may name anything.
        (ValueError("secret-word"), "failed", "ValueError: the run's own log says more"),
        (KeyboardInterrupt(), "failed", "KeyboardInterrupt: the run's own log says more"),
        (ExportError("x" * 2_000), "failed", "x" * DETAIL_CHARS),
    ],
    ids=lambda value: type(value).__name__ if isinstance(value, BaseException) else "",
)
def test_a_run_that_trained_nothing_says_why(
    database: Database, error: BaseException, status: str, detail: str
) -> None:
    def half_done() -> None:
        with recorded(database.url, "hand") as run:
            run.results = RESULTS
            raise error

    with pytest.raises(type(error)):
        half_done()

    [row] = stored(database)
    assert (row["status"], row["detail"], row["results"]) == (status, detail, [])
    assert row["ended_at"] is not None


def test_a_run_that_was_cut_off_is_found_by_the_next(database: Database) -> None:
    database.execute(
        "INSERT INTO detector.retrainings (asked_by, started_at, status, results) VALUES"
        " ('schedule', now() - interval '7 days', 'running', '[]'),"
        " ('schedule', now() - interval '8 days', 'trained', '[]')"
    )

    with recorded(database.url, "schedule"):
        cut_off, trained, running = stored(database)

    assert (cut_off["status"], cut_off["detail"]) == ("failed", "it was cut off")
    assert cut_off["ended_at"] is None  # nobody knows when
    assert (trained["status"], running["status"]) == ("trained", "running")


def test_the_first_error_matters_more_than_a_database_that_is_gone(
    database: Database, monkeypatch: pytest.MonkeyPatch
) -> None:
    def gone(url: str) -> None:
        raise UnreachableError("platform-db is gone")

    run = recorded(database.url, "hand")
    run.__enter__()
    monkeypatch.setattr(runs, "connect", gone)
    error = NoChampionError("no champion")
    assert not run.__exit__(NoChampionError, error, None)  # so it goes on


# ---------------------------------------------------------------- an admin's request


@pytest.mark.parametrize("by", ["admin", "schedule", "hand"])
def test_whatever_run_comes_next_answers_the_request(database: Database, by: By) -> None:
    assert not asked(database.url)
    newest = ask(database, times=2)
    assert asked(database.url)

    with recorded(database.url, by):
        assert not asked(database.url)  # nobody else needs to begin
        later = ask(database)  # wants what this run cannot know of
        assert asked(database.url)

    [row] = stored(database)
    assert (row["asked_by"], row["request_id"]) == (by, newest)
    assert later > newest
    assert asked(database.url)


def test_a_request_is_not_tried_for_ever(database: Database) -> None:
    ask(database)
    with pytest.raises(NoChampionError), recorded(database.url, "admin"):
        raise NoChampionError("no champion")
    assert not asked(database.url)


def test_nothing_runs_for_an_admin_who_did_not_ask(database: Database) -> None:
    """Such as when the weekly run answered the request while this one waited for its turn."""
    ask(database)
    with recorded(database.url, "schedule"):
        pass
    with pytest.raises(NobodyAskedError), recorded(database.url, "admin"):
        pytest.fail("it ran")
    assert len(stored(database)) == 1


def test_without_the_other_services_tables(docker: None) -> None:
    with database_container() as bare:
        assert not asked(bare.url)
        with pytest.raises(ExportError, match="start the detector"), recorded(bare.url, "hand"):
            pytest.fail("it ran")
        migrate_detector(bare.url)
        assert not asked(bare.url)  # no API yet, so nobody to ask by it
        with recorded(bare.url, "hand"):
            pass
        assert [row["status"] for row in stored(bare)] == ["trained"]


# ---------------------------------------------------------------- the command


def command(database: Database, work: Path, *more: str) -> list[str]:
    return ["retrain", "--database-url", database.url, "--work-dir", str(work), *more]


def test_a_look_for_a_request_needs_only_the_database(
    database: Database,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """It happens every few minutes, mostly for nothing: so MLflow is not even waited for."""
    monkeypatch.setenv("MLFLOW_TRACKING_URI", "http://127.0.0.1:1")

    assert cli.main(command(database, tmp_path, "--by", "admin", "--wait", "60")) == 0

    assert capsys.readouterr().out == "not trained: nobody asked for a retraining\n"
    assert stored(database) == []


def test_an_admin_learns_that_mlflow_is_away(
    database: Database,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.setenv("MLFLOW_TRACKING_URI", "http://127.0.0.1:1")
    request = ask(database)

    assert cli.main(command(database, tmp_path, "--dry-run")) == 1
    assert stored(database) == []  # a dry run leaves no trace, and answers nobody
    assert cli.main(command(database, tmp_path, "--by", "admin")) == 1

    assert capsys.readouterr().out.count("not trained: MLflow is not reachable") == 2
    [row] = stored(database)
    assert (row["asked_by"], row["request_id"]) == ("admin", request)
    assert row["status"] == "failed"
    assert row["detail"].startswith("MLflow is not reachable")


def test_a_request_during_another_run_is_answered_after_it(
    database: Database,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """The look finds a request. Then the weekly run, which was first, answers it."""
    monkeypatch.setenv("MLFLOW_TRACKING_URI", "file:///nowhere")
    ask(database)

    def first(*_: Any) -> None:
        with recorded(database.url, "schedule"):
            pass

    monkeypatch.setattr("logad.unattended.wait_until_up", first)

    assert cli.main(command(database, tmp_path, "--by", "admin", "--wait", "5")) == 0

    assert "nobody asked for a retraining" in capsys.readouterr().out
    [row] = stored(database)
    assert row["asked_by"] == "schedule"
    assert row["ended_at"] - row["started_at"] < timedelta(minutes=1)
