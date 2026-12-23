# 74. Load tests: k6 into Redpanda's HTTP Proxy, in a project of their own, judged by lag

- **Status:** Accepted
- **Date:** 2026-12-23

## Context

Task 8.2: "k6 load tests: the ingestion rate where consumer lag starts to grow, and API p95 latency. Results go to `docs/results/performance.md`." This ADR covers the first half, the ingestion rate. The API's latency is the second part of the task.

A consumer's **lag** is how many messages of its topic it has not read yet. While it keeps up, its lag stays about flat. Once the lines come faster than it can read them, its lag grows every second. Two consumers matter:

- **log-ingestor** reads `logs.raw` (the Collector's OTLP JSON), parses each line with Drain3, stores it in platform-db, and writes it to `logs.parsed`.
- **The detector** reads `logs.parsed` and judges each minute and each trace.

Both already report `*_consumer_lag_messages`, refreshed every 5 s, and how many lines they have read (`ingestor_records_total`, `detector_lines_total`).

The constraints:

- $0, and nothing downloaded: the `grafana/k6:2.4.0` image is already here, for the shop's traffic.
- The Collector reads only Docker's container log files: it has no endpoint a load test could send to.
- The user's Discord webhook and data must not be touched, and the laptop's numbers must not be shared with the everyday stack's load.

The user's choices: lines go in through Redpanda's HTTP Proxy; the tests run in their own Compose project, with the everyday stack stopped during the runs; the API test reads what this test stored; the laptop only, not CI.

## Decision

**k6 sends the recorded busy minute's traces into `logs.raw` through Redpanda's HTTP Proxy, in steps of rising rates. Meanwhile it reads both consumers' metrics. A consumer keeps up with a step while its lag grows by no more than 5 % of the lines it is offered.**

**The project.**

- `log-anomaly-perf` is `docker-compose.yml`, the end-to-end test's override (`deploy/e2e/compose.yml`: no fixed ports, platform-db on a free one, the detector on the deployed models' copy) and `deploy/perf/compose.yml`. It reads `deploy/e2e/e2e.env`, never `.env`.
- It runs Redpanda, log-ingestor, the detector and the correlator, and their migrations. There is no shop, no Collector and no MLflow.
- `deploy/perf/compose.yml` adds a `k6` service in the `perf` profile. It runs on the project's network, so it reaches `redpanda:8082` (the HTTP Proxy, on by default, published nowhere) and `log-ingestor:8110` and `detector:8130` by name. It writes its summary to `loadtest/results/` (gitignored).
- `deploy/tests/stack_testing.py` holds what the end-to-end tests and these share: a `Project` (name, files, profiles, env file) and its `Stack`, and the settings removed from the environment. `test_e2e.py` moved onto it.

**The lines.** `loadtest/src/ingest.ts` and its pure parts, `ingest-data.ts` (tested with Vitest):

- **Source.** The recorded busy minute of campaign 4: ADR 0044's `normal-busy` case, 602 lines in 362 traces.
- **Chunks.** The traces are packed in order into chunks of whole traces, at least 200 lines each; the minute's last few lines make a short fourth chunk. That is about 150 lines a request on average.
- **New each time.** Each send makes its chunk's trace IDs new: the send's number, then the end of the recorded ID. Every trace starts at the current time, and its lines are as far apart as when they were recorded.
- **As the Collector writes.** One Kafka message per service, keyed by the service, in OTLP JSON: the message as the body, the fields as typed attributes, numbers as doubles.
- **The steps.** 125, 250, 500, 1,000, 2,000 and 4,000 lines a second, each for 120 s, as constant-arrival-rate scenarios: requests start on time whether or not the proxy keeps up. 8,000 is left out: with it, the storefront's partition of `logs.raw` would near its 1 GB, and lines could be deleted before they are read.

**The watch.** A second scenario per step reads both `/metrics` every 5 s, from the step's 20th second to its end. From that:

- each consumer's read rate: the counter's growth over the 100 s;
- its lag growth: a least-squares line through the lag readings. log-ingestor's lag is in messages, so it is turned into lines with the step's lines per message.

After the last step, a `drain` scenario times how long each consumer takes to catch up (at most 10 lag messages left), for up to 10 minutes.

**The verdict.** A consumer keeps up with a step while its lag grows by no more than 5 % of what it is offered. log-ingestor is offered what Redpanda took; the detector is offered what log-ingestor passed on. Its **capacity** is the highest step it kept up with.

**Beside k6**, the test samples `docker stats` every 15 s, so each step also shows each service's CPU (% of one core) and memory.

**The results.**

- k6's `handleSummary` writes every step's numbers by tag: thresholds that always pass make k6 report each step's own values.
- `deploy/tests/test_perf.py` turns them into one row a step. It writes `docs/results/performance.json` and, from it, `docs/results/performance.md`. Both are generated, so they are in `.prettierignore`.
- The run is a pytest test marked `perf`, which the default run leaves out, as `e2e` is. `task perf` runs it.
- The test fails only if the first step's sends were refused or a consumer could not keep up with it: then the measurement means nothing.
- Its quick checks always run: the project's isolation (with made-up user settings), the verdict, reading the summary, reading `docker stats`, and the page.

## Consequences

- **The first run (2026-12-23):**
  - log-ingestor kept up to 2,000 lines a second, using 83 % of one core. At 4,000 it read 1,709 at 96 %, and caught up 152 s after the last step.
  - The detector kept up only at 125 lines a second. Busy normal traffic is about 10 lines a second, so that is about 12 times the shop's busiest.
  - Past 125, the detector read _fewer_ lines the higher the rate: 149, 89, 80, 52 and 42 lines a second. It used a whole core throughout, and 224 of its 256 MB at the end.
- **Why the detector slows down.** It brings every finished trace and every window up to date after _each_ line (`Detector._advance`). That scans every open trace, and every trace judged in the last 10 minutes (`remember_traces`). Both grow with the traffic, so each line costs more as the rate rises, and a backlog of dense traffic is read ever more slowly. At the shop's normal rate this costs nothing, so no earlier test saw it. It is a finding of the test, not something the test changes. [ADR 0075](0075-detector-due-queues.md) fixes it.
- **Numbers of this machine.** They depend on the laptop, Docker's 10 CPUs and 7.8 GB, and what else ran. The page says so. CI does not run it.
- **Slightly optimistic for log-ingestor.** The recorded lines carry only the fields the detector reads (method, route, status, duration); the shop's real lines carry a few IDs more. The orders' and payments' messages are smaller than the Collector's batches under load (about 20 lines, against 100 to 500), which costs log-ingestor more per line, not less.
- **The Collector is not measured.** Its file reading and Kafka export sit before `logs.raw`; the shop's own traffic covers them at its rate.
- **A run takes about 25 minutes,** and needs `task down` first. Redpanda's retention sets the highest step: a step above 4,000 needs a larger `logs.raw`.

## Alternatives considered

- **Through the Collector** (a container that prints lines): it would cover the file reading too, but the rate would be less exact, and Docker's own log writing would be part of the result.
- **The shop's traffic, faster:** realistic, but the shop would likely saturate before the pipeline.
- **k6's Kafka extension (xk6-kafka):** a custom k6 build, so a download and a build. The HTTP Proxy is already in Redpanda.
- **Judging by the read rate** (at least 95 % of what was offered): the first trial showed it is noisy at low rates. A short window, ~150-line requests and the consumers' batches make the rate jump, so it failed log-ingestor at 125 lines a second while its lag was flat. The plan asks where lag starts to grow, so the lag's slope is the verdict, and the read rate is reported.
- **The everyday stack:** the synthetic lines would flood its data, and the incidents they open would reach Discord.
- **CI:** shared runners give other, noisy numbers. The user chose the laptop only.
- **Stopping at the first step a consumer falls behind:** it would save minutes, but the steps after it show how log-ingestor degrades, and a fixed plan is simpler to compare between runs.
