"""Retention: keep at least the last N days of log lines in Postgres; drop older days whole
(ADR 0028).

A day goes only once every line in it is older than N days, so readers can count on the
last N days being there. The ingestor runs this at start and then every hour, between two
batches. It is the only process that makes day partitions, so it is also the one that drops
them: the two never get in each other's way.
"""

from datetime import UTC, date, datetime, timedelta
from typing import Protocol

from log_ingestor import metrics
from py_common.logs import get_logger

logger = get_logger()


class DayStore(Protocol):
    """The part of the store retention uses (store.Store)."""

    def days(self) -> dict[date, int]: ...
    def drop_day(self, day: date) -> bool: ...


def expired(day: date, keep_from: datetime) -> bool:
    """True once all of `day` (a UTC day) is older than `keep_from`."""
    end = datetime(day.year, day.month, day.day, tzinfo=UTC) + timedelta(days=1)
    return end <= keep_from


def drop_old_days(store: DayStore, keep_days: int, now: datetime) -> list[date]:
    """Drops every day whose lines are all older than `keep_days` days; returns those
    dropped. A day that readers keep busy is left for the next run."""
    keep_from = now - timedelta(days=keep_days)
    days = store.days()
    dropped: list[date] = []
    busy: list[date] = []
    for day in (day for day in days if expired(day, keep_from)):
        (dropped if store.drop_day(day) else busy).append(day)

    kept = {day: size for day, size in days.items() if day not in dropped}
    metrics.DAYS_DROPPED.inc(len(dropped))
    metrics.STORED_DAYS.set(len(kept))
    metrics.STORED_BYTES.set(sum(kept.values()))
    if dropped:
        logger.info(
            "old days dropped",
            days=[day.isoformat() for day in dropped],
            freed_bytes=sum(days[day] for day in dropped),
            keep_days=keep_days,
        )
    if busy:
        # Readers held log_events for longer than the lock timeout (store.drop_day).
        logger.warning(
            "old days not dropped yet", days=[day.isoformat() for day in busy], reason="busy"
        )
    return dropped
