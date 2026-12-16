# 30. The chaos controller: named faults, one at a time, with their ground truth in platform-db

- **Status:** Accepted
- **Date:** 2026-12-16

## Context

Phase 5 proves that the detector works on the running shop, not only on HDFS_v1. To do that, two things are needed:

- **Faults on demand:** the shop must break in ways a real shop breaks (its database gone or slow, a service crashing, errors, a memory leak, a slow payment provider).
- **Ground truth:** for each fault, when it really started and ended, kept where the evaluation (task 5.6) and the dashboard can read it. Precision, recall and time-to-detect are measured against these windows. A wrong window makes every number wrong.

The shop already has three ways in:

- **Toxiproxy** sits between shop-orders and orders-db (ADR 0015), with an HTTP API on port 8474.
- **Fault hooks** (ADR 0018): each shop service has `PUT/DELETE /admin/faults` (error rate, latency, memory leak), behind a bearer token. A fault set with `duration_s` ends by itself.
- **Docker** restarts a crashed container (`restart: unless-stopped`, ADR 0020).

Some constraints:

- Faults may run for hours (campaign mode, next PR), so the controller must be a running service. A script that ends with the terminal is not enough.
- Each fault's window must be clean. Two overlapping faults would make it impossible to say which one the detector noticed.
- The controller itself may crash or be restarted mid-fault. No fault may stay in place forever because of that.
- The detector must see only the shop's symptoms, never the controller's own log lines ("injecting db_outage" would be cheating).
- In Kubernetes (Phase 10), crashing a service means deleting its pod, with RBAC (role-based access control) that allows only that.

## Decision

`services/chaos-controller` is a small FastAPI service (port 8120, Compose profile `chaos`) with a command-line client. It runs **one named fault at a time** and records each one in **platform-db, schema `chaos`, table `faults`**.

- **Scenarios** are fixed and named (`scenarios.py`), each with a target, a default duration and an injection and healing step:

  | Scenario         | Target          | How                                                 | Default |
  | ---------------- | --------------- | --------------------------------------------------- | ------- |
  | `db_outage`      | orders-db       | Toxiproxy: proxy disabled                           | 60 s    |
  | `db_latency`     | orders-db       | Toxiproxy: latency toxic, 500 ± 100 ms              | 120 s   |
  | `payments_crash` | shop-payments   | Docker: kill, then start, again every 15 s          | 60 s    |
  | `error_spike`    | shop-orders     | fault hook: 30 % of requests fail                   | 120 s   |
  | `memory_leak`    | shop-storefront | fault hook: 2 MB/s, until its 192 MB limit kills it | 120 s   |
  | `slow_payments`  | shop-payments   | fault hook: 2 s more per request                    | 120 s   |

  A request may set its own duration (1 s to 1 h), but not its own parameters. Named faults keep results comparable from run to run.

- **The ground-truth row** goes through these steps (`faults.py`):
  1. It is written before anything is touched (status `starting`).
  2. The fault is injected. If that fails, the scenario is healed anyway (part of it may have taken) and the row says `failed`.
  3. `started_at` is the moment injection succeeded.
  4. `ended_at` is the moment healing succeeded.
  5. The status says how it ended: `ended` (its time ran out), `stopped` (someone stopped it), `failed` (injecting, a repeated crash or healing failed; the error is kept), or `aborted` (the controller died; see below).

  The evaluation uses only `started_at` and `ended_at`, never the requested times.

- **One at a time:** a second `POST /faults` while one runs is refused with 409 `busy`, which names the running fault and when it ends.

- **Crash safety:**
  - The hook faults are set with `duration_s`, so the shop drops them by itself even if the controller never comes back.
  - At every start, the controller marks unfinished rows `aborted` and heals every scenario: it enables the proxy, removes the toxic, clears the hooks and starts any stopped shop container.
  - An aborted row's `ended_at` is the moment the restarted controller found and healed it. That is exact for the Toxiproxy faults, which stay in place until then. For a hook fault it is only an upper bound, because the shop drops it at its planned end. The status says the end is uncertain, so the evaluation (5.6) can leave aborted rows out.

- **Crashes through the Docker API** (`backend.py`), behind a `Backend` interface so a Kubernetes backend can replace it in Phase 10:
  - `docker kill` counts as a manual stop, so the restart policy does **not** start the container again (checked by hand). The backend therefore kills, then starts. That is what Kubernetes does when a pod is deleted: a new one replaces it.
  - **Allow-list:** it touches only containers labelled with this Compose project and one of shop-storefront, shop-orders or shop-payments. Docker filters by those labels, and the labels are checked again in Python. Asking for anything else raises `NotAllowedError`.

- **The API** (`app.py`):
  - Routes: `GET /scenarios`, `POST /faults`, `GET /faults`, `GET /faults/{id}`, `POST /faults/{id}/stop`.
  - Every route except `/healthz` and `/metrics` needs `Authorization: Bearer <FAULT_TOKEN>`, the same token as the shop's hooks. The token is compared in constant time.
  - Errors are `{"error", "message"}`, as in the shop.
  - The port is published on 127.0.0.1 only.
  - The client (`chaos-controller inject|faults|stop|scenarios`, `task chaos*`) prints the ground-truth window in UTC.

- **Its own logs stay out of the pipeline:** the controller's Compose service has no `logging: *shop-logs`. Its lines therefore carry no Compose labels, and the Collector drops them (ADR 0024).

- **Its tables** are made by its own Alembic migrations, run by the one-shot `chaos-migrate` container. Alembic's version table is `chaos.alembic_version`, so it does not clash with log-ingestor's in `public`.

## Consequences

- **Every fault has a recorded window:** the evaluation (5.6) and the dashboard can join incidents to `chaos.faults` by time, with no hand-written notes.
- **The Docker socket is powerful:** mounting `/var/run/docker.sock` gives a container root-like control of Docker.
  - Mitigations: the allow-list, the token, a non-root user (uid 10001, given the socket's group with `group_add: ["${DOCKER_SOCKET_GID:-0}"]`) and the port on 127.0.0.1 only.
  - It is acceptable on a laptop. On Kubernetes, the backend becomes a Role that may only delete pods (task 10.4).
- **One clock for everything:** the wall clock of Docker's VM stamps `started_at`, `ended_at` and the shop's log lines, and it also times how long a fault lasts. The runner looks at it every 0.5 s (`TICK_S`).
  - The event loop's own clock was not good enough. In Docker Desktop's VM it runs about 6 % slow: a 30 s sleep took 32.1 s by Windows' clock. The VM's wall clock is stepped forward by about 1.7 s every 30 s to catch up.
  - Timed by the loop, a 120 s `memory_leak` ended 5 to 8 s late. storefront's hook, which expires by the wall clock, had already ended on time, so the recorded window was too long.
  - After the change, on the stack: a 120 s `db_latency` ended 0.01 s after its planned end, a 32 s crash loop 0.05 s after. The evaluation should still not judge detections to the second.
- **It needs `FAULT_TOKEN`:** with the token empty, the shop's hooks do not exist, and the controller refuses to start (the token is required, 16 to 256 characters). The user sets it in `.env`.
- **Faults wait for each other:** a campaign (next PR) must run them one after another, with gaps between them.
- **`memory_leak` ends before its window does:** at 2 MB/s, shop-storefront reaches its 192 MB limit after about 80 s. It is killed and restarted, and the restart forgets the hook. This needed the shop's containers to have no swap; before, the leak went to swap and storefront only slowed down (ADR 0020, `memswap_limit`). The recorded window still runs for the full 120 s. That is deliberate: the slow growth, the out-of-memory kill and the restart are all part of the incident the detector should report.
- **Tests** (`services/chaos-controller/tests/`, 75):
  - Toxiproxy and Postgres are real (Testcontainers, Compose's images).
  - The Docker backend runs against real throwaway containers, with labels from a made-up Compose project. Another project's containers, and services outside the allow-list, are checked to stay untouched.
  - The shop's hooks are a recorded fake transport.
  - The API runs in real uvicorn in a thread.

## Alternatives considered

- **Chaos Toolkit, Pumba or Chaos Mesh:**
  - Chaos Toolkit runs experiments from JSON files but keeps no ground-truth store the dashboard could read.
  - Pumba covers Docker only, with no API, and adds a download.
  - Chaos Mesh needs Kubernetes, which arrives only in Phase 10.
  - All three would still need the table and the one-at-a-time rule written here.
- **A script per fault** (`task chaos:db-outage`): simpler, but there would be no long campaigns, no place for the ground truth, and nothing to heal after a crash.
- **`docker restart` or `POST /admin/crash` for crashes:**
  - `restart` stops the container politely (SIGTERM), which is not a crash.
  - The crash hook makes the service crash itself, which a real crash does not ask for.
  - Kill, then start is the closest to a pod being deleted.
- **Letting the restart policy bring the container back:** it does not, after `docker kill` (see above). Waiting for it would leave shop-payments down for good.
- **Ground truth in log lines or Kafka:** the controller's lines must not reach the detector. A row in Postgres can also be updated as the fault moves on, and queried by time.
