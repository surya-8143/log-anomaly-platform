"""Faults between shop-orders and Postgres, made with Toxiproxy (ADR 0015).

A slow or unreachable database must give a quick 503 or 504 with a log line saying why,
not a request that hangs until the storefront gives up.
"""

import time

from orders_testing import Database, an_order, log_line, running_shop


def test_a_database_that_is_down_answers_503_quickly(database: Database) -> None:
    with running_shop(database) as shop:
        database.toxiproxy.cut()

        started = time.monotonic()
        response = shop.http.post("/orders", json=an_order())
        elapsed = time.monotonic() - started

        assert response.status_code == 503
        assert response.json()["error"] == "database_unavailable"
        assert elapsed < 2
        assert shop.payments.received == []  # nothing is paid for an order not saved
        line = log_line(shop.lines, msg="database error")
        assert line["level"] == "error"
        assert line["reason"] == "unavailable"
        assert line["detail"].startswith("connection failed")  # a real connection error

        ready = shop.http.get("/readyz")
        assert ready.status_code == 503


def test_a_slow_database_answers_504_after_the_deadline(database: Database) -> None:
    with running_shop(database, db_timeout_ms=300) as shop:
        database.toxiproxy.slow_down(latency_ms=2000)

        started = time.monotonic()
        response = shop.http.post("/orders", json=an_order())
        elapsed = time.monotonic() - started

        assert response.status_code == 504
        assert response.json()["error"] == "database_timeout"
        # At the deadline, not after the database's 2 s. (Windows' clock ticks every ~16 ms,
        # so the deadline can fire a little before 300 ms.)
        assert 0.2 < elapsed < 1.5
        line = log_line(shop.lines, msg="database error")
        assert line["reason"] == "timeout"
        assert line["detail"] == "no answer from the database within 300 ms"


def test_timeouts_do_not_use_up_the_connections(database: Database) -> None:
    # More timed-out requests than pooled connections: each must give its connection back.
    # The first and the last request open connections under the deadline, and must
    # succeed. The shop runs inside pytest's process, where a full garbage collection
    # stops every thread for 0.3-0.6 s in CI: the deadline leaves room for one.
    with running_shop(database, db_timeout_ms=1000, db_pool_size=2) as shop:
        shop.http.post("/orders", json=an_order()).raise_for_status()  # connections opened
        database.toxiproxy.slow_down(latency_ms=2000)
        for _ in range(3):
            assert shop.http.post("/orders", json=an_order()).status_code == 504

        database.toxiproxy.reset()

        assert shop.http.post("/orders", json=an_order()).status_code == 201


def test_the_service_recovers_when_the_database_comes_back(database: Database) -> None:
    with running_shop(database) as shop:
        assert shop.http.post("/orders", json=an_order()).status_code == 201
        database.toxiproxy.cut()  # also closes the pooled connections
        assert shop.http.post("/orders", json=an_order()).status_code == 503

        database.toxiproxy.reset()

        assert shop.http.post("/orders", json=an_order()).status_code == 201
        assert database.scalar("SELECT count(*) FROM orders WHERE status = 'paid'") == 2
