# 45. The end-to-end test: a fault in a separate Compose stack must open an incident

- **Status:** Accepted. [ADR 0082](0082-one-outage-for-the-end-to-end-tests.md): both end-to-end tests now share one outage, which the browser starts, and it counts as caught in an incident that was already open.
- **Date:** 2026-12-22

## Context

Task 5.7 ends with an integration test: "injecting a fault in the Compose test environment creates an incident row".

Every service already has tests against real Postgres and Redpanda (Testcontainers), and the detector's behaviour tests run the deployed models on real minutes (ADR 0044). What none of them run is **the wiring**: Docker's log files → the OpenTelemetry Collector → Redpanda → log-ingestor → the detector → the correlator, as `docker-compose.yml` connects them, with a fault injected by chaos-controller. A wrong topic name, label, environment variable or dependency in Compose passes every other test.

On 2026-12-22 the user chose to run it both in CI and on the laptop (`task test:e2e`).

Three things make that harder than it sounds:

- **The everyday stack may be running.** It publishes fixed ports, and its Collector reads every container's log file on the machine, the test's too. The Collector's filter and chaos-controller both had the project's name `log-anomaly-platform` hard-coded.
- **`.env` holds the user's secrets.** These are the Discord webhook and the fault token. `task` loads `.env` into the environment of its commands, and Compose prefers the environment to any env file. A test that starts the stack through `task` would post its incidents to the user's Discord channel.
- **The stack's own start opens an incident.** Three shop services starting at once look like a crash (`docs/runbooks/chaos-eval.md`). The correlator keeps one incident open at a time (ADR 0041), so a fault injected too early joins that incident and creates no row of its own.

## Decision

**A separate Compose project.** `deploy/tests/test_e2e.py` runs `docker compose --project-name log-anomaly-e2e --env-file deploy/e2e/e2e.env -f docker-compose.yml -f deploy/e2e/compose.yml` with the profiles `shop`, `pipeline`, `chaos` and `detector`.

- **Its own containers, network and volumes**, from the project name. The test removes them with `down --volumes` before and after the run, for this project only.
- **No fixed ports.** The override resets every published port (`!reset []`). platform-db alone is published, on a free port Docker picks, and the test reads it there with psycopg.
- **The project's name is a setting.** `docker-compose.yml` passes `COMPOSE_PROJECT: ${COMPOSE_PROJECT_NAME}` to the Collector and to chaos-controller. The everyday stack gets `log-anomaly-platform` from `name:` as before. Each project's Collector keeps only its own lines, and each chaos-controller touches only its own containers. The Collector's filter reads `${env:COMPOSE_PROJECT:-log-anomaly-platform}`: the default keeps a Collector container created before the variable existed working after a restart, because its config file is mounted from the working tree.
- **The detector runs the repo's copy of the deployed models** (`MODELS_FROM=folders`, the ADR 0044 fixtures, mounted read-only). Its dependency on MLflow is removed (`depends_on: !override`), and MLflow does not start. The result does not depend on what this machine has registered.

**None of the user's settings.** `deploy/e2e/e2e.env` replaces `.env`: test passwords, an empty `DISCORD_WEBHOOK_URL`, and `TRAFFIC_START_HOUR=18`, the evening peak, so that the outage has checkouts to fail.

- Before calling Compose, the test removes from its environment every variable the Compose files read (`${NAME}`) and every `COMPOSE_*`.
- It adds a new random `FAULT_TOKEN` for each run, and the Docker socket's group (the `docker` group on Linux, 0 in Docker Desktop's VM).
- Before starting anything, it reads `docker compose config` and fails if any of these is wrong:
  - the project's name;
  - a fixed port;
  - MLflow, or a model source other than the copy;
  - a Discord webhook, or a fault token other than its own;
  - the project name that the Collector and chaos-controller get.

  It never shows a value.

- A quick test, run by `task test`, checks the same with a made-up filled-in `.env` in the environment. Another checks that the everyday project still gets its own name.

**The run.**

1. **Start.** Build and start shop-traffic, the Collector, log-ingestor, chaos-controller, the detector and the correlator, and everything they depend on (`up --build --wait`).
2. **Wait for quiet.** Wait until the detector has scored 3 minutes and no incident is open. By the third scored minute the start's incident has been opened if it is coming; the wait then lasts until it resolves.
3. **Inject.** Start `db_outage` for 60 s, as `task chaos` does, from inside chaos-controller's container (its API is published nowhere).
4. **The new incident.** Wait for an incident whose **first** anomaly's lines meet the fault's span: its injection to 120 s after its end (ADR 0043). An incident's ID is its first anomaly's, so this is an incident the fault opened. If the fault's anomalies join an incident opened earlier, the test fails at once and says so: that is a false alarm in the quiet minutes.
5. **Its errors.** Wait until the incident lists shop-orders among its services with error lines, then require severity major or critical. No incident event may be marked sent to Discord.

On a failed wait the message shows the containers' states, platform-db's counts (log events, scored minutes, anomalies, incidents) and the last lines of the services that judge.

**Not part of `task test`.** pytest's `addopts` deselect the `e2e` mark (`-m "not e2e"`). `task test:e2e` runs it (`-m e2e`), and so does CI's new `e2e` job.

**Measured.** Two runs on the laptop, next to the everyday stack, with images already built: 7 min 27 s and 6 min 6 s in all. The second ran through `task test:e2e` with the user's `.env` loaded. It was quiet after 256 s (the start had opened one incident, which then resolved), and the fault opened its own incident 24 s after the injection (33 s in the first run).

## Consequences

- The wiring of every service in the four profiles is tested on every pull request, with the configuration that the laptop runs, except for the override's changes.
- Rebuilding images under the tags the everyday stack uses (`log-anomaly-platform/*:local`) changes nothing for it. They are built from the same code, and `task up` rebuilds with `--build` anyway.
- The test is slow: 6 to 8 minutes on the laptop. Most of it is waiting for quiet: the warm-up minute, 3 scored minutes, and the start's incident resolving (`RESOLVE_AFTER_S`, 180 s). It runs the real setting rather than a shorter one.
- It can fail by chance. A false alarm right before the fault makes the fault's anomalies join it. In campaign 4 the deployed models opened 1 false alarm in 1.7 hours of normal traffic, so the chance is small, and the failure message names it.
- The `e2e` job is not a required check by itself. Since [ADR 0086](0086-one-required-check.md), merging needs `ci`, which waits for it.
- Running it on the laptop with the everyday stack up needs about 1.5 GB more memory. Without MLflow and Redpanda Console, it fits the 8 GB cap.

## Alternatives considered

- **Use the everyday stack.** It is often already running, but its data, its registered models and the user's Discord would all be part of the test. A run would also leave faults and incidents in the user's database.
- **Testcontainers for each service.** That is fast and already done per service, but it does not test `docker-compose.yml`, the thing this test is for.
- **MLflow in the loop.** It would test the champion's download too. But the result would depend on what is registered, and the registry path has its own tests against the stack's real MLflow image (ADR 0038).
- **A shorter `RESOLVE_AFTER_S`, or no waiting for the start's incident.** That would be faster, but it would test a setting that is not deployed, or accept a fault that joins an incident rather than opening one.
- **A random scenario.** That would cover more of the shop, but campaign 4 missed one fault in 24 (an `error_spike`). `db_outage` was caught all 4 times (median 25 s, each incident critical) and needs no Docker API.
