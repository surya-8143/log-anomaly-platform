# Log Anomaly Detection Platform

[![ci](https://github.com/surya-8143/log-anomaly-platform/actions/workflows/ci.yml/badge.svg?branch=main)](https://github.com/surya-8143/log-anomaly-platform/actions/workflows/ci.yml)
[![release](https://github.com/surya-8143/log-anomaly-platform/actions/workflows/release.yml/badge.svg?branch=main)](https://github.com/surya-8143/log-anomaly-platform/actions/workflows/release.yml)

**It reads a system's logs as they are written and finds out by itself that something broke, and where.** Its machine learning models are trained in this repository, on normal traffic only. To prove that it works, it breaks its own demo shop on purpose and measures how fast it notices.

![A visitor starts a database outage in the Chaos Lab. The platform detects it, opens an incident that names the services concerned, and the anomaly scores jump above their thresholds.](docs/img/demo.gif)

_A real run, with the waits cut out. The times in the captions are the measured ones._

**[Click through it yourself](https://surya-8143.github.io/log-anomaly-platform/)**, without installing anything: the real dashboard, playing back the recording of a real outage ([how](docs/adr/0111-a-recording-that-is-always-online.md)).

## In numbers

| Measured                                                         | Result                    | Source                                           |
| ---------------------------------------------------------------- | ------------------------- | ------------------------------------------------ |
| Faults found, of 24 put into the shop over 3.6 hours             | **23** (96 %)             | [Chaos evaluation](docs/results/chaos-eval.md)   |
| Time from a fault's start to its incident, median                | **35 seconds**            | [Chaos evaluation](docs/results/chaos-eval.md)   |
| Incidents that were a real fault                                 | **18 of 19**              | [Chaos evaluation](docs/results/chaos-eval.md)   |
| F1 score on a public benchmark (HDFS), best model without labels | **0.979**                 | [HDFS benchmark](docs/results/hdfs-benchmark.md) |
| Log lines it keeps up with, all on one laptop                    | **2,000 a second**        | [Load tests](docs/results/performance.md)        |
| Automated tests                                                  | **3,500**, in four layers | [Testing](docs/testing.md)                       |

## How it works

```mermaid
flowchart TB
  chaos["Chaos controller"] -. "breaks something, and notes when" .-> shop

  subgraph shop["Demo shop"]
    direction LR
    shoppers(["Simulated<br/>shoppers"]) --> storefront["Storefront<br/>Node.js"] --> orders["Orders<br/>Python"] --> payments["Payments<br/>Go"]
    orders --> ordersdb[("Orders<br/>database")]
  end

  shop -- "log lines" --> pipeline

  subgraph pipeline["Log pipeline"]
    direction LR
    collector["OpenTelemetry<br/>Collector"] --> redpanda[["Redpanda<br/>(Kafka)"]] --> ingestor["Ingestor<br/>finds each line's template"]
  end

  pipeline -- "lines and their templates" --> detection

  subgraph detection["Detection"]
    direction LR
    detector["Detector<br/>ONNX Runtime"] -- anomalies --> correlator["Correlator<br/>groups them into incidents"]
  end

  detection -- "every minute, counted" --> learning
  learning -- "a new model, if it is better" --> detection

  subgraph learning["Learning"]
    direction LR
    retraining["Weekly retraining<br/>and its exam"] --> mlflow["MLflow<br/>model registry"]
  end

  detection -- "incidents, scores" --> people

  subgraph people["What people see"]
    direction LR
    api["API<br/>FastAPI, WebSocket"] --> dashboard["Dashboard<br/>React"]
    discord(["Discord alerts"])
  end
```

1. **The shop** serves simulated customers and writes ordinary log lines.
2. **The pipeline** finds each line's _template_: its text without what changes from line to line, such as numbers and addresses. Lines with the same template are of the same kind, and can be counted.
3. **The detector** judges every minute of each service, and every single request on its way through the services. It asks one question: does this look like normal traffic?
4. **The correlator** groups what belongs together into one incident, so that an outage is one alert and not fifty.
5. **The chaos controller** knows when each fault really began and ended. That is what makes the numbers above possible.

PostgreSQL keeps the lines, scores and incidents. Prometheus and Grafana watch the platform itself. More in [Architecture](docs/architecture.md).

## Worth a closer look

- **The simplest model that wins is the one that runs.** The plan named an Isolation Forest and a transformer for the shop. On its first 12 faults, PCA for each service found 10 and the Isolation Forest 1, so PCA runs, in files of a few kilobytes. Requests are looked up among the patterns seen in training, which found as much as the transformer. → [Comparison](docs/results/shop-windows.md), [ADR 0033](docs/adr/0033-shop-window-model.md), [ADR 0034](docs/adr/0034-shop-trace-model.md)
- **A new model has to earn its place.** It is trained each week and has to beat the old one in an exam on recent faults and normal hours. Then it judges live traffic silently beside it for 24 hours, and takes over only if it was at least as good, without a restart. → [ADR 0105](docs/adr/0105-retraining-and-its-gate.md), [ADR 0106](docs/adr/0106-shadow-mode-and-promotion.md)
- **The tests are tested too.** For each larger change, bugs are planted one at a time to see whether a test notices. A pull request runs what it can affect, up to the whole platform with a real outage in a real browser. → [Testing](docs/testing.md)
- **A server runs only what this repository's own release has signed.** Each merge publishes signed images for amd64 and arm64. Argo CD brings them to the server, and its cluster refuses every other image, but for a short list of named ones such as Postgres. → [ADR 0085](docs/adr/0085-signed-images.md), [ADR 0101](docs/adr/0101-only-our-images.md)
- **Every larger decision is written down,** with what was tried and what went wrong: [more than a hundred](docs/adr/README.md), with the most asked ones on top.

## Results

### The models, on a public benchmark

[HDFS_v1](docs/results/hdfs-benchmark.md) is the usual benchmark for this task: 11 million log lines of a Hadoop cluster, 575,061 sessions. Each model's threshold was chosen on one part of the data and used once on another, of 115,012 sessions.

| Model                                             | Precision | Recall |        F1 | One session |   Size |
| ------------------------------------------------- | --------: | -----: | --------: | ----------: | -----: |
| **PCA residual**                                  |     0.997 |  0.963 | **0.979** |     0.02 ms |   5 kB |
| LogBERT-lite, a small transformer                 |     0.869 |  0.970 |     0.916 |      9.7 ms | 2.4 MB |
| DeepLog, an LSTM                                  |     0.709 |  1.000 |     0.830 |      0.5 ms | 234 kB |
| Isolation Forest                                  |     0.158 |  0.299 |     0.207 |       20 ms | 3.6 MB |
| _Logistic regression, for reference: uses labels_ |     0.999 |  0.992 |     0.995 |      0.5 ms |   3 kB |

The first four never see a labelled fault in training, as in real life. On the validation part the transformer was the best of them, on the test part the small PCA model was: [both are reported](docs/results/hdfs-benchmark.md#validation-and-test-side-by-side).

### The whole platform, on faults of its own

A campaign broke the shop 24 times at random moments, with quiet minutes between.

| Fault                                |  Found | Median time |
| ------------------------------------ | -----: | ----------: |
| The orders database is gone          | 4 of 4 |        25 s |
| The payments service crashes         | 4 of 4 |        30 s |
| Payments are slow                    | 4 of 4 |        34 s |
| Some orders fail                     | 3 of 4 |        35 s |
| The orders database is slow          | 4 of 4 |        38 s |
| The storefront leaks memory and dies | 4 of 4 |        98 s |

It raised one false alarm, or 0.58 for each hour of normal traffic. A later campaign on Kubernetes, with the model that runs today, found 11 of 12 ([ADR 0095](docs/adr/0095-what-the-window-model-must-not-mind.md)).

### Load

On one laptop the pipeline keeps up with 2,000 log lines a second, about 200 times the shop's busy traffic. The API answers 50 requests a second with 95 % of them within 57 ms. [How it was measured](docs/results/performance.md).

## Run it yourself

You need Docker with 8 GB of memory, [uv](https://docs.astral.sh/uv/), [Task](https://taskfile.dev/), Node.js 24, Go, [k3d](https://k3d.io/), [Helm](https://helm.sh/) and [kubectl](https://kubernetes.io/docs/tasks/tools/). It costs nothing and needs no account anywhere.

```sh
git clone https://github.com/surya-8143/log-anomaly-platform.git
cd log-anomaly-platform
task setup      # installs what the code needs, and makes the file .env
                # put FAULT_TOKEN and JWT_SECRET into .env: it says how
task k8s:up     # the whole platform in a small Kubernetes cluster, about 6 minutes
task k8s:open   # the dashboard: http://127.0.0.1:8260
```

Press **Try the demo**, open the **Chaos Lab** and start **Database outage**. `task k8s:down` removes everything again.

### Show it to somebody

With the platform running in Docker (`task up PROFILES=shop,pipeline,chaos,ml,detector,api`), this prints a link that anybody can open:

```sh
task share
```

It works while your machine is on, until Ctrl+C or for 8 hours at most, and it needs no account. Start it early: Cloudflare can take 15 minutes until a new address works. If your network blocks it, the command says so, and a phone's hotspot helps. Visitors can only use the demo: nobody can sign in as the admin there. [How it is kept safe](docs/adr/0110-a-link-from-the-laptop.md).

### Work on it

Run `task lint` and `task test`. `task --list` shows the rest, and [Testing](docs/testing.md) says what to run when.

## Known limits

- **It knows one system.** The models learn what is normal for this shop. Another system needs about a day of its own normal logs first, and models trained on them.
- **It sees only what reaches the logs.** An outage in the quietest minutes of the simulated night was missed: no customer met it, so no line told of it.
- **A busy machine looks like a slow shop.** On a laptop that also does other work, the shipped model calls 5.5 minutes of an ordinary hour unusual, and one retrained there 2.4 ([ADR 0105](docs/adr/0105-retraining-and-its-gate.md)).
- **One detector at a time.** While it restarts, detection waits. No line is lost: it goes on where it stopped.
- **It runs on a laptop so far.** The free server is [prepared](docs/oracle.md) and was rehearsed on a local cluster, so what is always online is [a recording](https://surya-8143.github.io/log-anomaly-platform/). [A link](#show-it-to-somebody) to the running platform can be made for as long as the laptop is on.

## Where to find what

| Folder                             | What is in it                                                                                                                          |
| ---------------------------------- | -------------------------------------------------------------------------------------------------------------------------------------- |
| [`services/`](services/)           | The shop's three services, and the platform's: ingestor, detector, correlator, API, chaos controller                                   |
| [`dashboard/`](dashboard/)         | The React dashboard                                                                                                                    |
| [`ml/`](ml/)                       | Data, training, evaluation, the models' exam                                                                                           |
| [`contracts/`](contracts/)         | The messages between the services, as JSON Schema                                                                                      |
| [`deploy/`](deploy/)               | Helm charts, Argo CD, Terraform, and the tests of the whole stack                                                                      |
| [`observability/`](observability/) | Prometheus alerts and Grafana dashboards                                                                                               |
| [`docs/`](docs/)                   | [All documents](docs/README.md): [architecture](docs/architecture.md), [decisions](docs/adr/README.md), results, model cards, runbooks |

**Built with** Python, TypeScript, Go · FastAPI, React · scikit-learn, PyTorch, ONNX Runtime, MLflow, DVC · Redpanda, PostgreSQL, OpenTelemetry · Docker, Kubernetes, Helm, Argo CD, Terraform · Prometheus, Grafana · GitHub Actions.

## License

[MIT](LICENSE)
