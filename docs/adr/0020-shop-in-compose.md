# 20. The shop in Compose: small images, health checks, memory limits

- **Status:** Accepted
- **Date:** 2026-12-15

## Context

Until now the three shop services ran as programs on the Windows host (`task shop:*`), next to Postgres and Toxiproxy in Docker. Task 3.7 asks for a Compose `shop` profile with health checks, memory limits, Postgres and Toxiproxy. Phase 3 is done when, after `task up`, traffic flows and the JSON logs carry `trace_id`s that match across all three services.

Later phases depend on the shop running in containers:

- **The log pipeline (Phase 4)** collects the containers' output.
- **The chaos controller (task 5.1)** stops, kills and restarts containers through the Docker API.
- **Kubernetes (Phases 10 and 11)** runs the same images.

The constraints: $0, Docker capped at 8 GB with the default stack under about 6 GB, a Windows host, and a download only after the user's OK.

## Decision

### One image per service, small, not root

Each image is built from the repo root, so that it installs the versions in the repo's lockfiles. A root `.dockerignore` lets in only the lockfiles, workspace manifests, `libs/` and `services/`; the repo's gigabytes of data and caches never reach Docker.

| Service    | Build stage                                            | Image                                                                           | Size   |
| ---------- | ------------------------------------------------------ | ------------------------------------------------------------------------------- | ------ |
| payments   | `golang:1.27`: a static binary (`CGO_ENABLED=0`)       | `scratch`: the binary alone, as user 65534 (nobody)                             | 17 MB  |
| orders     | `uv sync --frozen --no-dev --no-editable` (uv 0.13.14) | `python:3.12-slim-bookworm` with the virtual environment only, as user `orders` | 288 MB |
| storefront | `npm ci` and `tsc` (`dist/`)                           | `node:24.24.0-alpine` with runtime packages and `dist/` only, as user `node`    | 293 MB |

- Every base image is pinned to the version used on the laptop: Go 1.27, Python 3.12, Node 24.24.0 (24.15.0 until ADR 0021), uv 0.13.14. `GOTOOLCHAIN=local` and `UV_PYTHON_DOWNLOADS=never` stop the builds from fetching another toolchain.
- Go modules, uv's cache and npm's cache are BuildKit cache mounts. A rebuild after a code change does not download packages again.
- `task up` now runs `docker compose up --build`. Changed code is rebuilt, and unchanged images come from the cache: a rebuild and restart of the shop took 18 s.

### Health checks: each service asks its own `/healthz`

| Service    | Command                                                                                   |
| ---------- | ----------------------------------------------------------------------------------------- |
| payments   | `/shop-payments healthcheck`: a new subcommand, because `scratch` has no `curl` or `wget` |
| orders     | `python -c "urllib.request.urlopen(...)"`                                                 |
| storefront | `node -e "fetch(...)"`                                                                    |

- **Timing:** every 10 s, 3 s timeout, 3 retries. During start-up, Docker checks every second (`start_interval`), so the next service starts as soon as one is ready.
- **The checks use `/healthz` (liveness), not orders' `/readyz`.** A database fault must show in the logs as a failing shop, not as a container Compose considers unhealthy.
- **The health checks are normal traffic.** Each one is a request with its own trace and a `request completed` line on `/healthz`, as Kubernetes probes will be. The detector learns them as part of normal.

### Start order

orders-db (healthy) → Toxiproxy (healthy) → `orders-migrate` (exits 0) → payments → orders → storefront → `shop-traffic` (once all three services are healthy).

- **`orders-migrate`** is a one-off container that runs `shop-orders migrate` and exits. orders starts only after it succeeds (`service_completed_successfully`). It plays the part of a Kubernetes Job or init container later.
- orders reaches Postgres through Toxiproxy (`toxiproxy:5433`), as on the laptop (ADR 0015).
- Services reach each other by their Compose names: `http://shop-orders:8101` and `http://shop-payments:8102`.
- k6 reaches the storefront as `http://shop-storefront:8100`, and moves from its own `traffic` profile into `shop` (ADR 0019).

### Memory limits and restarts

| Container       | Limit  | Measured under traffic and the smoke test |
| --------------- | ------ | ----------------------------------------- |
| shop-payments   | 64 MB  | 3 MB                                      |
| shop-orders     | 256 MB | 78 MB                                     |
| shop-storefront | 192 MB | 34 MB                                     |
| shop-traffic    | 256 MB | 59 MB                                     |
| orders-migrate  | 256 MB | runs for a moment                         |

Together with orders-db (256 MB) and Toxiproxy (64 MB), the shop is capped at about 1.3 GB.

- **The services restart unless stopped** (`restart: unless-stopped`). Two faults end in a restart, as they would in production:
  - **A crash** (`POST /admin/crash`, ADR 0018): the process exits with code 1 and Docker restarts it. Tested: the restart count went from 0 to 1.
  - **A memory leak:** it reaches the container's limit long before the 512 MB cap in the code. The kernel kills the process (an `oom` event, exit code 137), and Docker restarts it. Tested with 50 MB/s on the storefront: killed about 6 s later, running again 1 s after that.
  - **No swap** (added in task 5.1): unless `memswap_limit` says otherwise, Docker gives a container as much swap as its memory limit. At 2 MB/s (the chaos controller's `memory_leak`, ADR 0030), the leak went to swap instead: the storefront slowed down and was never killed. The three services therefore set `memswap_limit` equal to `mem_limit`, so the limit kills, as in Kubernetes, where containers have no swap. The 50 MB/s test above filled the swap within seconds as well, which hid the difference.
- `FAULT_TOKEN` from `.env` reaches all three services. Empty, the hooks are off.

### Ports and settings

- The three services publish their ports on this machine only: `127.0.0.1:8100` to `8102`. `curl`, the fault hooks and `task shop:traffic-smoke` work the same as with `task shop:*`. The two cannot run at once, since they use the same ports.
- `SHOP_LOG_LEVEL` in `.env` sets `LOG_LEVEL` for all three services (default `info`).
- Other settings keep the defaults in each service's config.

### CI

A new `images (shop)` job builds the three images on every pull request: a Dockerfile is code too. Nothing is pushed. Publishing, signing and multi-arch builds come in Phase 9.

## Consequences

- **`task up PROFILES=shop` starts the whole shop with traffic** in about 30 s once the images are built (26 s measured), with nothing installed on the host but Docker.
  - Checked: every line in the three containers' logs was JSON with `service` and `level`.
  - Every request line carried `trace_id` and `span_id`.
  - Each checkout's `trace_id` appeared in all three services' logs.
- **The chaos controller** can use Docker's own actions on these containers: stop, kill, pause, restart.
- **Each image runs as a user other than root,** and the payments image holds nothing but the program.
- **We must look after:**
  - the pinned base image versions, which should follow the laptop's tools (Dependabot can watch Dockerfiles in Phase 9);
  - the memory limits, if a service grows;
  - the storefront writing one `storefront started` line per network address when it listens on every interface, two in a container. The message is the same; only the `address` field differs.
- **`task shop:*` remains** for working on one service with quick restarts on the host. The Compose shop and the host services cannot run at once.

## Alternatives considered

- **`distroless` for payments:** small and with CA certificates, but another download. The service makes no outgoing calls, and the `healthcheck` subcommand replaces `curl`, so `scratch` is enough.
- **Alpine or `slim` for payments, for the shell and `wget`:** a bigger image, with a shell an attacker could use, only to run the health check.
- **Running the storefront's TypeScript directly** (Node 24 can strip types): no build step, but the image would carry the TypeScript sources and have Node strip the types at every start. `tsconfig.build.json` was already set up to build `dist/` for the image.
- **Migrating inside the orders container** (`migrate && serve`): one container fewer, but every restart would run Alembic again. It would also hide a failed migration inside a crash loop, and it does not match a Kubernetes Job.
- **Health checks on `/readyz` for orders:** Compose would mark orders unhealthy during a database fault, but it does not act on that. It would only make `task up` wait or fail when the database is slow.
- **Building each image from its own folder:** simpler contexts, but the lockfiles are at the root, and orders needs `libs/py-common`.
