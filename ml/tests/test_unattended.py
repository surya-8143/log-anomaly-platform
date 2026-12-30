"""Tests for what the timed jobs need (logad.unattended, ADR 0107): they wait for MLflow and
platform-db to answer, and nobody retrains while another decides."""

from __future__ import annotations

import threading
import time
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any

import pytest

from detector.cli import migrate as migrate_detector
from ingestor_testing import Database, database_container
from logad import cli
from logad.promotion import Answer, promote
from logad.retrain import retrain
from logad.shop import UnreachableError
from logad.unattended import BusyError, alone, wait_until_up

NOWHERE = "postgresql://platform:secret-word@127.0.0.1:1/platform"


@pytest.fixture(scope="module")
def database(docker: None) -> Iterator[Database]:
    with database_container() as found:
        migrate_detector(found.url)  # its table for the runs (ADR 0108)
        yield found


# ---------------------------------------------------------------- one at a time


def locks(database: Database, *, granted: bool = True) -> int:
    """How many are held, or waited for."""
    found = database.rows("SELECT granted FROM pg_locks WHERE locktype = 'advisory'")
    return sum(one["granted"] is granted for one in found)


def until(done: Callable[[], bool], seconds: float = 20.0) -> None:
    end = time.monotonic() + seconds
    while not done():
        assert time.monotonic() < end, "it did not happen"
        time.sleep(0.02)


def test_a_second_run_waits_for_the_first(database: Database) -> None:
    order = []

    def second() -> None:
        with alone(database.url):
            order.append("second")

    late = threading.Thread(target=second)
    with alone(database.url):
        late.start()
        until(lambda: locks(database, granted=False) == 1)
        order.append("first")
    late.join(timeout=20)

    assert order == ["first", "second"]


def test_it_does_not_wait_for_ever(database: Database) -> None:
    with (
        alone(database.url),
        pytest.raises(BusyError, match="another run has been at work on the models"),
        alone(database.url, longest_s=0.2),
    ):
        pass
    with alone(database.url, longest_s=0.2):  # the first has given it back
        assert locks(database) == 1
        # A transaction open for the whole run would keep Postgres from tidying up.
        assert not database.rows(
            "SELECT 1 FROM pg_stat_activity WHERE state = 'idle in transaction'"
            " AND datname = current_database()"
        )


def test_a_run_that_fails_leaves_no_lock(database: Database) -> None:
    with pytest.raises(ZeroDivisionError), alone(database.url):
        raise ZeroDivisionError
    assert locks(database) == 0


class StopHereError(Exception):
    """Ends a run at the point a test is about."""


@pytest.mark.parametrize("dry_run", [False, True])
def test_a_run_is_alone_from_its_first_look_to_its_last_change(
    database: Database, dry_run: bool, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """What it reads would otherwise be old when it acts on it. A dry run changes nothing."""
    alone_at: list[tuple[str, bool]] = []

    def look(step: str, answer: Any = None) -> Callable[..., Any]:
        def done(*_: Any, **__: Any) -> Any:
            alone_at.append((step, locks(database) == 1))
            if isinstance(answer, Exception):
                raise answer
            return answer

        return done

    monkeypatch.setattr("logad.promotion._answer", look("aliases", Answer("m", "none", "")))
    monkeypatch.setattr("logad.promotion.carry_out", look("moved"))
    promote(database.url, uri="", dry_run=dry_run)
    assert alone_at == [
        (step, not dry_run)
        for step in ("aliases", "moved", "aliases", "moved")
        if step == "aliases" or not dry_run
    ]

    alone_at.clear()
    monkeypatch.setattr("logad.retrain.read_training", look("minutes"))
    for name in ("build_training", "split", "fetch_champions"):
        monkeypatch.setattr(f"logad.retrain.{name}", lambda *_, **__: None)
    trained = StopHereError() if dry_run else [None]
    monkeypatch.setattr("logad.retrain.compete", look("trained", trained))
    monkeypatch.setattr("logad.retrain.record", look("registered", StopHereError()))
    with pytest.raises(StopHereError):
        retrain(database.url, tmp_path, uri="", dry_run=dry_run)
    steps = ["minutes", "trained", *([] if dry_run else ["registered"])]
    assert alone_at == [(step, not dry_run) for step in steps]


# ---------------------------------------------------------------- patience


class Clock:
    def __init__(self) -> None:
        self.now = 100.0

    def monotonic(self) -> float:
        return self.now

    def sleep(self, seconds: float) -> None:
        self.now += seconds


@pytest.mark.parametrize(
    ("mlflow_after", "database_after", "waited"),
    [(0, 0, 0), (3, 0, 3), (0, 5, 5), (4, 2, 4), (99, 0, 10), (0, 99, 10)],
)
def test_it_waits_until_both_answer_or_the_time_is_over(
    mlflow_after: float, database_after: float, waited: float, monkeypatch: pytest.MonkeyPatch
) -> None:
    clock = Clock()
    closed = []

    class Connection:
        def close(self) -> None:
            closed.append(clock.now)

    def connect(url: str) -> Connection:
        assert url == "a database"
        if clock.now < 100 + database_after:
            raise UnreachableError("not yet")
        return Connection()

    monkeypatch.setattr("logad.unattended.time", clock)
    monkeypatch.setattr(
        "logad.unattended.server_is_up",
        lambda uri: uri == "a server" and clock.now >= 100 + mlflow_after,
    )
    monkeypatch.setattr("logad.unattended.connect", connect)

    wait_until_up("a server", "a database", 10)

    assert clock.now - 100 == waited
    assert closed if waited < 10 else True  # none is left open


@pytest.mark.parametrize("command", ["retrain", "promote"])
def test_only_a_run_that_nobody_watches_waits(
    command: str, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    waited = []
    monkeypatch.setenv("MLFLOW_TRACKING_URI", "file:///nowhere")
    monkeypatch.setattr("logad.unattended.wait_until_up", lambda *args: waited.append(args))

    assert cli.main([command, "--database-url", NOWHERE]) == 1
    assert waited == []
    assert cli.main([command, "--database-url", NOWHERE, "--wait", "90"]) == 1
    assert waited == [("file:///nowhere", NOWHERE, 90.0)]
    said = capsys.readouterr().out
    assert said.count("platform-db at 127.0.0.1:1/platform is not answering") == 2
    assert "secret-word" not in said


@pytest.mark.parametrize(
    ("command", "said"), [("retrain", "not trained: "), ("promote", "nothing decided: ")]
)
def test_a_run_that_waited_in_vain_says_so(
    command: str,
    said: str,
    database: Database,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.setenv("MLFLOW_TRACKING_URI", "file:///nowhere")
    monkeypatch.setattr(f"logad.{'retrain' if command == 'retrain' else 'promotion'}.alone",
                        lambda url: alone(url, longest_s=0.2))  # fmt: skip

    with alone(database.url):
        assert cli.main([command, "--database-url", database.url]) == 1

    assert f"{said}another run has been at work" in capsys.readouterr().out
