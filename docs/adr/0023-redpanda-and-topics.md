# 23. Redpanda in Compose: one dev node, topics made by an init job

- **Status:** Accepted
- **Date:** 2026-12-16

## Context

Phase 4 moves the shop's logs through stages: the OpenTelemetry Collector collects them, log-ingestor parses them, the detector scores them, and the API shows the results. Each stage runs at its own speed and can be down for a while. Between them we need a queue that keeps messages until they are read, lets several readers read the same stream, and can give a day of logs again after a bug fix.

The plan names Redpanda: it speaks Kafka's protocol, so standard clients work (the Collector's Kafka exporter, confluent-kafka in Python), but it is one program without a JVM. Limits: the laptop has 16 GB, Docker is capped at 8 GB, and the default stack should stay under about 6 GB. Everything must be free.

Licensing (checked on 2026-12-16, [Redpanda's licensing page, v26.3](https://docs.redpanda.com/current/get-started/licensing/overview)): the Community Edition is free, also in production, on up to 50 cores in total; we use one. Every new cluster gets a 30-day trial of the enterprise features; we enable none, and the cluster keeps working when the trial ends. In Redpanda Console, only login, access control (RBAC), debug bundles and partition reassignment need a license.

## Decision

**One Redpanda node in dev mode, in the Compose profile `pipeline`. A one-shot init job creates the topics and keeps their settings, and Redpanda Console shows them.** `task up PROFILES=pipeline` starts all three.

- **Broker:** `redpandadata/redpanda:v26.3.2` with `--mode=dev-container`, one core (`--smp=1`), 768 MB for Redpanda's own memory, 1 GB for the container.
  - Dev mode does not wait for the disk on each write. It is fast, but a crash of Docker itself may lose the last messages. That is fine for local logs.
  - Two listeners: containers use `redpanda:9092`, and programs on the laptop use `127.0.0.1:19092`. Each listener tells its clients the address that works from their side.
- **Topics** (`deploy/redpanda/create-topics.sh`):

  | Topic         | Partitions | Kept for | At most, per partition | File closed every |
  | ------------- | ---------- | -------- | ---------------------- | ----------------- |
  | `logs.raw`    | 3          | 24 h     | 1 GiB                  | 1 h               |
  | `logs.parsed` | 3          | 24 h     | 512 MiB                | 1 h               |
  | `anomalies`   | 1          | 7 days   | 64 MiB                 | 1 day             |
  | `events.live` | 1          | 1 h      | 64 MiB                 | 10 min            |
  - **Logs for a day:** a fixed ingestor can read the day again; Postgres keeps the parsed logs longer (task 4.5).
  - **Three partitions** for the logs: order is kept within a partition, and three let up to three ingestor copies share the work. Task 4.2 keys each line by its service, so one service's lines stay in order.
  - **Files closed on a schedule (`segment.ms`):** Redpanda deletes whole files only. A quiet topic's file would stay open for its default 2 weeks (or until it holds 128 MiB), and its old messages with it. 10 minutes is the shortest Redpanda allows.

- **The init job** runs the script with `rpk` in the same image, after the broker is healthy, then exits. It creates a missing topic and puts an existing topic's settings back to the script's values, so running it again is safe and settings changed by hand do not last. It also turns off **automatic topic creation** (on in dev mode): a program that names a missing topic gets an error, not a new, empty topic that nothing reads. It does not change partition counts: adding partitions moves keys to other partitions, so that is a person's decision.
- **Redpanda Console** `redpandadata/console:v3.15.0` on http://127.0.0.1:8085 (8080 is taken by another project), reachable from this machine only, because it has no login.
- **Tests:** `deploy/tests/test_redpanda_topics.py` starts the image Compose names (read from `docker-compose.yml`) with Testcontainers and runs the script in it. It checks four things: every topic and setting, a run that puts changed settings back, a missing topic refused even when the client asks for it to be created, and a failure (not "done") when the broker cannot be reached. The pinned Ryuk image and the `docker` fixture (skip on the laptop without Docker, fail in CI) moved to a root `conftest.py`, so every test folder shares them.

## Consequences

- Measured on the laptop: Redpanda uses about 145 MiB when idle and Console about 50 MiB. The images take 543 MB and 262 MB on D: (Docker's disk).
- At most about 4.6 GiB of topic data on D:, when every partition is full. Usually far less: time ends a message's life before size does.
- Topic settings live in one file. Changing them means editing the script and running `task up PROFILES=pipeline` again; for partitions, `rpk topic add-partitions` by hand.
- The CI test job pulls the Redpanda image (about 141 MB) and spends about 20 s on these tests.
- Kubernetes (Phase 10) can reuse the same script as a Job. It will decide separately whether dev mode is still right there.

## Alternatives considered

- **Apache Kafka (single node, KRaft):** the same protocol, so clients would not change, but it needs a JVM with a heap to size, and the plan already chose Redpanda for one small program. Switching later stays possible.
- **No queue** (the Collector writing straight to the ingestor or to Postgres): no buffer while a stage is down, no second reader, no replay of a day.
- **Each program creating its topics at startup:** the settings would be spread over several services, and the first one to start would decide them. One script keeps them in one place, and can run as a Kubernetes Job later.
- **Automatic topic creation left on:** a typo in a topic name would silently make a new topic.
- **The init script in Python:** the Redpanda image has `rpk` and `sh` but no Python, and a Python image would be another download. The rule that helper scripts are Python is about scripts on the Windows host; this one runs inside Linux.
- **Kafka UI (kafbat) instead of Redpanda Console:** also free. Console also reads Redpanda's admin API (broker and cluster details), and it comes from the same publisher as the broker.
