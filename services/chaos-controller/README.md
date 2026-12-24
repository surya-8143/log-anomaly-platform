# chaos-controller

Breaks the demo shop on purpose, one named fault at a time, and records in platform-db when each fault really started and ended: the **ground truth** that the detector is evaluated against (Phase 5). A **campaign** runs many faults in a row, drawn at random from a seed, with quiet gaps between them. Design and reasons: [ADR 0030](../../docs/adr/0030-chaos-controller.md) (faults) and [ADR 0031](../../docs/adr/0031-chaos-campaigns.md) (campaigns), [ADR 0092](../../docs/adr/0092-the-chaos-controller-on-kubernetes.md) (Kubernetes).

| Scenario         | Target          | What happens                                                     | Default |
| ---------------- | --------------- | ---------------------------------------------------------------- | ------- |
| `db_outage`      | orders-db       | Toxiproxy cuts shop-orders off its database                      | 60 s    |
| `db_latency`     | orders-db       | Toxiproxy delays every answer of the database by 500 ± 100 ms    | 120 s   |
| `payments_crash` | shop-payments   | killed and replaced at once, then again every 15 s               | 60 s    |
| `error_spike`    | shop-orders     | 30 % of its requests fail (fault hook)                           | 120 s   |
| `memory_leak`    | shop-storefront | leaks 2 MB a second until its memory limit kills it (fault hook) | 120 s   |
| `slow_payments`  | shop-payments   | every payment request takes 2 s longer (fault hook)              | 120 s   |

## Run it

`FAULT_TOKEN` must be set in `.env` (see `.env.example`): the shop's fault hooks need it, and so does the controller's API.

- `task up PROFILES=shop,pipeline,chaos` starts it in Compose, on http://127.0.0.1:8120, after `chaos-migrate` created its tables.
- `task chaos -- db_outage` starts a fault (`-- db_outage --duration 30 --wait` to choose the length and wait for the end).
- `task chaos:faults` lists the latest faults; `task chaos:stop` heals the running one now; `task chaos:scenarios` lists the scenarios.
- `task chaos:campaign -- --wait` runs a campaign: by default each of the six scenarios once, in random order, with 5 to 10 quiet minutes before each fault and after the last (about an hour). Options: `--count`, `--gap-min`, `--gap-max` (seconds), `--scenarios a,b`, `--duration` (every fault's length), `--seed` (the same seed gives the same campaign).
- `task chaos:campaigns` lists the latest campaigns; `task chaos:campaign-stop` ends the running one now. While a campaign runs, no other fault or campaign starts.

Commands (`chaos-controller --help`):

- Server side: `migrate`, `serve`. Settings are environment variables (`config.py`): `FAULT_TOKEN`, `DATABASE_URL`, `TOXIPROXY_URL`, `STOREFRONT_URL`, `ORDERS_URL`, `PAYMENTS_URL`, `COMPOSE_PROJECT`, `PORT`, `LOG_LEVEL`. On Kubernetes `KUBERNETES_URL` and `SHOP_NAMESPACE` take the place of `COMPOSE_PROJECT`: a crash then deletes the service's pods.
- Client side: `scenarios`, `inject`, `faults`, `stop`, `campaign`, `campaigns`, `stop-campaign`. They use `CHAOS_URL` (default http://127.0.0.1:8120) and `FAULT_TOKEN`.

## Look at it

- The ground truth: `task pipeline:psql`, then `SELECT id, scenario, started_at, ended_at, status, campaign_id FROM chaos.faults ORDER BY id DESC;`
- Campaigns: `SELECT id, seed, started_at, ended_at, status, error FROM chaos.campaigns ORDER BY id DESC;` A campaign's stretch of time is what the detector is evaluated over: alerts inside a fault's window are hits, alerts in its gaps are false alarms.
- Metrics: http://127.0.0.1:8120/metrics (`chaos_faults_total`, `chaos_fault_active`, `chaos_campaigns_total`, `chaos_campaign_active`).

## Tests

`uv run pytest services/chaos-controller`. They need Docker running: Testcontainers starts a throwaway Postgres and Toxiproxy, small containers that the Docker backend may, or may not, touch, and the API of a real Kubernetes (k3s, which starts no pods) with the rights that the shop's chart gives the controller.
