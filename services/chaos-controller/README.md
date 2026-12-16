# chaos-controller

Breaks the demo shop on purpose, one named fault at a time, and records in platform-db when each fault really started and ended: the **ground truth** that the detector is evaluated against (Phase 5). Design and reasons: [ADR 0030](../../docs/adr/0030-chaos-controller.md).

| Scenario         | Target          | What happens                                                     | Default |
| ---------------- | --------------- | ---------------------------------------------------------------- | ------- |
| `db_outage`      | orders-db       | Toxiproxy cuts shop-orders off its database                      | 60 s    |
| `db_latency`     | orders-db       | Toxiproxy delays every answer of the database by 500 ± 100 ms    | 120 s   |
| `payments_crash` | shop-payments   | killed and started again at once, then every 15 s (Docker API)   | 60 s    |
| `error_spike`    | shop-orders     | 30 % of its requests fail (fault hook)                           | 120 s   |
| `memory_leak`    | shop-storefront | leaks 2 MB a second until its memory limit kills it (fault hook) | 120 s   |
| `slow_payments`  | shop-payments   | every payment request takes 2 s longer (fault hook)              | 120 s   |

## Run it

`FAULT_TOKEN` must be set in `.env` (see `.env.example`): the shop's fault hooks need it, and so does the controller's API.

- `task up PROFILES=shop,pipeline,chaos` starts it in Compose, on http://127.0.0.1:8120, after `chaos-migrate` created its tables.
- `task chaos -- db_outage` starts a fault (`-- db_outage --duration 30 --wait` to choose the length and wait for the end).
- `task chaos:faults` lists the latest faults; `task chaos:stop` heals the running one now; `task chaos:scenarios` lists the scenarios.

Commands (`chaos-controller --help`):

- Server side: `migrate`, `serve`. Settings are environment variables (`config.py`): `FAULT_TOKEN`, `DATABASE_URL`, `TOXIPROXY_URL`, `STOREFRONT_URL`, `ORDERS_URL`, `PAYMENTS_URL`, `COMPOSE_PROJECT`, `PORT`, `LOG_LEVEL`.
- Client side: `scenarios`, `inject`, `faults`, `stop`. They use `CHAOS_URL` (default http://127.0.0.1:8120) and `FAULT_TOKEN`.

## Look at it

- The ground truth: `task pipeline:psql`, then `SELECT id, scenario, started_at, ended_at, status FROM chaos.faults ORDER BY id DESC;`
- Metrics: http://127.0.0.1:8120/metrics (`chaos_faults_total`, `chaos_fault_active`).

## Tests

`uv run pytest services/chaos-controller`. They need Docker running: Testcontainers starts a throwaway Postgres and Toxiproxy, and small containers that the Docker backend may, or may not, touch.
