# Architecture

How the parts work together, for somebody who wants to change one of them. The [README](../README.md) has the short version. Why a part is as it is stands in the [decisions](adr/README.md), linked here as ADR.

## The way of one log line

```mermaid
sequenceDiagram
  participant S as Shop service
  participant C as Collector
  participant R as Redpanda
  participant I as log-ingestor
  participant D as detector
  participant K as correlator
  participant P as Dashboard
  S->>C: a JSON line on stdout
  C->>R: logs.raw
  R->>I: a batch
  I->>I: find the template, store the line
  I->>R: logs.parsed
  R->>D: a batch
  D->>D: count it in its minute and its request
  Note over D: The minute ends, and 15 s later it is judged
  D->>R: anomalies
  R->>K: the anomaly
  K->>K: open an incident, or join the open one
  K->>R: events.live
  R->>P: through the API's WebSocket
```

1. **A service writes one JSON object per line** to its output, and nothing else: it knows nothing of the platform. All three services use one format, with the `trace_id` that a request keeps on its way through them ([ADR 0014](adr/0014-storefront-and-shop-log-format.md), [ADR 0017](adr/0017-shop-traces-and-metrics.md)).
2. **The OpenTelemetry Collector** reads those outputs from the machine's files and sends them on ([ADR 0024](adr/0024-otel-collector-docker-logs.md)).
3. **log-ingestor** finds each line's _template_, its text without what changes, and stores the line once ([ADR 0026](adr/0026-log-ingestor.md)).
4. **The detector** counts lines per service and minute, and gathers the lines of each request. It judges a minute 15 seconds after its end, and a request when it has finished ([ADR 0035](adr/0035-detector-core.md)).
5. **The correlator** keeps at most one incident open. Every anomaly joins it, and it ends after 3 minutes in which nothing unusual was found ([ADR 0041](adr/0041-incident-correlator.md)).

**Time is the lines' own,** never the clock on the wall. After a break of ten minutes the detector judges those ten minutes as if they were now, with the same result. So a slow detector is late, but not wrong. A slow shop is another matter: when the machine under it is overloaded, its answers really take longer, and the detector says so.

## The services

| Service              | Language   | What it does                                                                | It may run                    |
| -------------------- | ---------- | --------------------------------------------------------------------------- | ----------------------------- |
| **shop-storefront**  | TypeScript | The shop's website: products, carts, checkout                               | once: its carts are in memory |
| **shop-orders**      | Python     | Saves an order, then has it paid                                            | several times                 |
| **shop-payments**    | Go         | Pretends to be a card processor, with realistic delays and refusals         | several times                 |
| **chaos-controller** | Python     | Puts one fault at a time into the shop, heals it, and records both times    | once                          |
| **log-ingestor**     | Python     | Lines to templates; deletes old days                                        | once                          |
| **detector**         | Python     | Judges minutes and requests; lets a new model judge silently beside the old | once                          |
| **correlator**       | Python     | Anomalies to incidents, incidents to Discord                                | once                          |
| **platform-api**     | Python     | Everything the dashboard shows, and who may see it                          | several times                 |
| **dashboard**        | TypeScript | React pages, served by nginx, which also passes `/api` on                   | several times                 |
| **retraining**       | Python     | Three timed jobs: train, decide, and look whether an admin has asked        | one job at a time             |

**Why some may run only once:** they remember something between two lines, such as the minute that is being counted. A lock in the database makes a second copy wait ([ADR 0037](adr/0037-detector-service.md)).

## What is kept where

| Place                    | What                                                                                           | How long                                               |
| ------------------------ | ---------------------------------------------------------------------------------------------- | ------------------------------------------------------ |
| Redpanda `logs.raw`      | Lines as the Collector sent them                                                               | 1 day                                                  |
| Redpanda `logs.parsed`   | Lines with their template                                                                      | 1 day                                                  |
| Redpanda `anomalies`     | What the detector found, and how far it has judged                                             | 7 days                                                 |
| Redpanda `events.live`   | Incidents opening, getting worse, ending: for the open dashboards                              | 1 hour                                                 |
| platform-db, `public`    | Log lines, how many of each kind per minute, templates                                         | 7 days, templates for good                             |
| platform-db, `detector`  | Every minute's score, anomalies, model events, trials and retrainings; the minutes to train on | the minutes to train on for 28 days, the rest for good |
| platform-db, `incidents` | Incidents, their anomalies and events                                                          | for good                                               |
| platform-db, `chaos`     | The faults: what, when, healed when                                                            | for good                                               |
| platform-db, `api`       | Accounts, sign-ins until they expire, wishes for a retraining                                  | for good                                               |
| orders-db                | The shop's orders                                                                              | for good                                               |
| MLflow and its database  | Every version of every model, and which one runs                                               | for good                                               |

**Each service writes only its own schema,** and brings its own tables. The API may read the others' and write none of them; the database enforces that ([ADR 0047](adr/0047-platform-api-schema-and-role.md)).

**Every message has a contract.** [`contracts/`](../contracts/) holds its JSON Schema, from which the Python and TypeScript types are generated. A table says who writes and who reads each one, and a test for each of them checks its side ([ADR 0078](adr/0078-who-writes-and-reads-each-message.md)).

## Two models, for two kinds of trouble

| Model            | Question                                                         | Finds, for example                              |
| ---------------- | ---------------------------------------------------------------- | ----------------------------------------------- |
| **Window model** | Is this minute of this service like the minutes in its training? | A slow database, a crashed service, a new error |
| **Trace model**  | Has a request ever written this set of lines?                    | A checkout that ended in an error, or half-way  |

They are described in the [shop's model card](model-card-shop.md). Both come from MLflow. The detector asks there every 30 seconds for the version named `champion` and changes to it between two batches, without a restart ([ADR 0038](adr/0038-detector-models-from-the-registry.md)).

**How a model is replaced:** each Sunday, or when an admin presses a button, a job trains a new version on what the detector has kept. It has to pass an exam against the running one ([ADR 0105](adr/0105-retraining-and-its-gate.md)). Then it judges all live traffic for 24 hours while nobody hears of it ([ADR 0106](adr/0106-shadow-mode-and-promotion.md)). After that it takes over, or is dropped with a reason that the dashboard shows.

## How detection is measured

The chaos controller writes down when each fault began and when it was healed: the _ground truth_. `task chaos:eval` compares it with the incidents ([ADR 0043](adr/0043-chaos-evaluation.md)). The detector never sees it, and it leaves those minutes out when a new model is trained.

## What happens when a part is away

| Away             | Then                                                                                                        |
| ---------------- | ----------------------------------------------------------------------------------------------------------- |
| Redpanda         | The Collector waits and tries again. log-ingestor and the detector go on when it is back. No line is lost.  |
| platform-db      | log-ingestor, the detector and the correlator end themselves, and go on where they stopped once it answers. |
| MLflow           | The detector goes on with the models it has, and starts with its own copy of them.                          |
| The detector     | Lines wait in Redpanda for up to a day. An open incident stays open, as nobody can say that it is over.     |
| Discord          | The messages wait in the database and are sent later. Too old ones are dropped, and an alert says so.       |
| chaos-controller | Everything else goes on. The Chaos Lab says that no fault can be started.                                   |

## Three places where it runs

- **On a laptop, in Docker Compose,** for work on the code. Parts are switched on by profiles: `task up PROFILES=shop,pipeline`. The commands are in [CLAUDE.md](../CLAUDE.md#commands).
- **On a laptop, on Kubernetes** (`task k8s:up`): one chart that all services share, and four releases, `shop`, `platform`, `collector` and `observability` ([ADR 0088](adr/0088-helm-charts.md), [ADR 0094](adr/0094-the-cluster-on-the-laptop.md)).
- **On a server,** with the same charts. Terraform makes a free machine at Oracle, which installs k3s ([ADR 0097](adr/0097-the-machine-at-oracle.md)). From then on nobody copies anything there:

```mermaid
flowchart LR
  merge["A merge to main"] --> tests["All tests"] --> images["Images: built,<br/>scanned, signed"] --> branch["Branch deploy<br/>names the commit"] --> argo["Argo CD<br/>on the server"] --> kyverno{"Kyverno:<br/>signed by us?"} -- yes --> runs["It runs"]
```

Only the dashboard can be reached from the internet, over HTTPS ([ADR 0098](adr/0098-the-way-in-from-the-internet.md)). The passwords are in the repository, encrypted for that one server ([ADR 0100](adr/0100-sealed-secrets.md)). Every night the databases are copied to a storage that the server cannot read ([ADR 0102](adr/0102-nightly-backups.md)).

## Who watches the platform

Prometheus asks each service for its numbers, and [its alerts](runbooks/alerts.md) are about the platform and never about the shop, which is the platform's own work ([ADR 0093](adr/0093-prometheus-and-grafana.md)). Grafana shows two dashboards.
