"""What a run needs that nobody watches: the timed jobs of the cluster (task 12.3, ADR 0107).

- **Patience** (:func:`wait_until_up`). A new pod is let through the network's rules some
  seconds after it starts, and each new try is a new pod. So a job waits for MLflow and
  platform-db by itself. A person at the keyboard hears at once that something is not running.
- **One at a time** (:func:`alone`). The retraining may put a new challenger in the place of
  the one that the promotion is judging. Both hold the same lock of platform-db while they
  work, wherever they run: in a job, or by hand on a laptop.
"""

from __future__ import annotations

import logging
import time
from collections.abc import Callable, Iterator
from contextlib import contextmanager

from logad.shop import UnreachableError, connect
from logad.tracking import server_is_up

log = logging.getLogger(__name__)

# The number of the Postgres advisory lock (the services have such ones too: store.py).
MODELS_LOCK = 0x4D4F44  # "MOD"
LONGEST_RUN_S = 600.0  # a retraining takes about a minute


class BusyError(RuntimeError):
    """Another run is at work, and does not end."""


def wait_until_up(uri: str, database_url: str, seconds: float) -> None:
    """Returns when both answer, or when the time is over. What is missing then is found, and
    said, by whoever needs it."""
    _wait(lambda: server_is_up(uri) and _answers(database_url), seconds)


def wait_for_database(database_url: str, seconds: float) -> None:
    """The same for platform-db alone, all that a look into it needs."""
    _wait(lambda: _answers(database_url), seconds)


def _wait(done: Callable[[], bool], seconds: float) -> None:
    end = time.monotonic() + seconds
    while time.monotonic() < end and not done():
        time.sleep(1)


def _answers(database_url: str) -> bool:
    try:
        connect(database_url).close()
    except UnreachableError:
        return False
    return True


@contextmanager
def alone(database_url: str, longest_s: float = LONGEST_RUN_S) -> Iterator[None]:
    """Nobody else retrains or promotes inside this block: a second one waits for the first,
    `longest_s` at most. The lock goes with the connection, so a run that dies leaves none."""
    import psycopg

    with connect(database_url) as connection:
        connection.autocommit = True  # no transaction that stays open for the whole run
        found = connection.execute("SELECT pg_try_advisory_lock(%s)", (MODELS_LOCK,)).fetchone()
        if not (found and found[0]):
            log.warning("another run is at work on the models: waiting for it")
            connection.execute(
                "SELECT set_config('lock_timeout', %s, false)", (f"{longest_s * 1_000:.0f}ms",)
            )
            try:
                connection.execute("SELECT pg_advisory_lock(%s)", (MODELS_LOCK,))
            except psycopg.errors.LockNotAvailable as error:
                raise BusyError(
                    f"another run has been at work on the models for {longest_s:.0f} s"
                ) from error
        yield
