# 29. Pipeline integration tests: the real ingestor, in a thread, against Testcontainers

- **Status:** Accepted
- **Date:** 2026-12-16

## Context

Until task 4.6, log-ingestor's tests covered its parts one at a time:

- **Unit tests:** decoding the Collector's records and making event IDs (`test_events.py`); templates (`test_templates.py`, plus the masking properties in `ml/tests/test_parsing_properties.py`); the batch logic (`test_ingest.py`).
- **The database parts** against a real Postgres (`test_store.py`, `test_retention.py`).
- **The Kafka loop** against a fake Kafka (`test_runner.py`).
- **The writer side of the contract** (`test_contract.py`).

What none of them checks is the wiring: the real consumer and producer settings, the order of storing, passing on and marking as read with real Redpanda, the parser state reloaded at start, and retention running as a chore. ADR 0026's promises (nothing lost, nothing stored twice, one service's lines in order) were checked by hand on the stack in task 4.3.

Some constraints:

- The tests must run in CI and on the laptop, in seconds.
- They must not depend on the Compose stack running.
- `runner.run` sets signal handlers for SIGTERM and Ctrl+C, which Python allows only in the main thread.

## Decision

`services/log-ingestor/tests/test_pipeline.py` runs the ingestor's real code against a **real Redpanda and a real Postgres** started by Testcontainers, with the same images Compose runs. It runs **in a thread of the test process**.

- **A seam in the runner:** `runner.run(settings)` now only sets the signal handlers and calls `runner.serve(settings, stop)`, which does everything else. A test runs `serve` in a thread (`RunningIngestor` in `ingestor_testing.py`) and sets `stop` at the end, as SIGTERM would. An error that stopped it is kept for the test to check.
- **Redpanda:** Testcontainers' `RedpandaContainer`, with Compose's image. It tells clients to use the port Docker gave it, on 127.0.0.1, so programs on the laptop reach it. It starts once per test run (about 6 s); Postgres is the existing `database` fixture.
- **Isolation:** each test makes its own `logs.raw.<id>` and `logs.parsed.<id>` topics, with 3 partitions as in production. The database is emptied after each test.
- **Times:** lines carry today's time, so retention never drops them in the middle of a test, whatever day the tests run.
- **The four tests:**

  | Test                                                                    | Promise checked                                                                                                                                                               |
  | ----------------------------------------------------------------------- | ----------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
  | `test_lines_go_through_to_postgres_and_logs_parsed`                     | every line is stored and passed on; each message keeps the contract and is keyed by its service; one service's lines stay on one partition, in order; retention runs at start |
  | `test_a_restart_goes_on_where_the_last_run_stopped`                     | nothing passed on twice across a restart; the stored parser state gives a line the same template ID                                                                           |
  | `test_lines_read_again_are_stored_once_and_passed_on_with_the_same_ids` | a fresh consumer group (like a rewind) stores nothing new and passes on identical copies, which readers drop by `event_id`                                                    |
  | `test_after_a_database_failure_nothing_is_lost`                         | when storing fails, the ingestor stops before passing anything on or marking anything as read; the next start delivers everything                                             |

- **Failure without containers going down:** renaming `log_templates` makes storing a batch fail after its events were inserted in the same transaction. That is the case that matters, and it needs no stopping or pausing of containers (a restarted container gets a new port).

Each test was checked against a deliberate break of the runner:

| Break                                              | Caught by        |
| -------------------------------------------------- | ---------------- |
| the parser state not loaded at start               | the restart test |
| a batch marked as read before it is stored         | the failure test |
| a retention that never drops anything              | the flow test    |
| `logs.parsed` keyed by event ID instead of service | the flow test    |

## Consequences

- `task test` runs the four tests in about 20 s, container start included.
- They need Docker: without it they are skipped on the laptop and fail in CI, like every Testcontainers test (root `conftest.py`).
- They run the ingestor's code, not its image. The image itself is built in CI (the `images` job) and was run on the stack in tasks 4.3 to 4.5.
- Later services (the detector in Phase 5) can follow the same pattern: a `serve(settings, stop)` seam, a thread, and the `kafka` and `database` fixtures.
- Not covered here: a database that disappears mid-run (it was checked by hand in task 4.3: 26,638 records, each stored once), and two ingestors handing over the writer lock (`test_store.py` checks the lock itself).

## Alternatives considered

- **The Compose stack in CI** (`task up PROFILES=pipeline`, then checks): closest to production, but minutes per run, and the checks would have to wait on whole containers.
- **The ingestor as a subprocess, or its image as a container:** a SIGTERM can't be sent to a process on Windows the way Compose sends it (`terminate()` kills it at once), and a container would need a rebuild for each code change.
- **The deploy tests' Redpanda fixture:** it advertises `redpanda:9092` on a Docker network, so containers reach it but programs on the laptop do not.
- **Fake Kafka only** (as `test_runner.py` does): it checks the loop's order, but not librdkafka's real behaviour, such as offsets, keys, partitions and consumer groups.
