# Log Anomaly Detection Platform

> Real-time log anomaly detection with self-trained ML models: a mini "Datadog with ML".

**Status:** 🚧 in development. Phases 0-10 are done: the models, the demo shop, the log pipeline, live detection with chaos evaluation, the platform API, the React dashboard, cross-system testing (end-to-end tests in a browser, load tests, message and API contracts, coverage gates), CI/CD, and all of it on Kubernetes on a laptop. A pull request is tested by what it can affect, up to the whole stack running, and scanned for secrets, unsafe code and known vulnerabilities ([how](docs/adr/0084-security-scans.md)), and every merge publishes signed images for amd64 and arm64 ([how](docs/releasing.md)). Results so far: the [HDFS benchmark](docs/results/hdfs-benchmark.md), the [chaos evaluation](docs/results/chaos-eval.md) (23 of 24 faults detected, median 35 s) and the [load tests](docs/results/performance.md). Next is Phase 11, a free place on the internet. See the [plan](docs/PLAN.md).

## What it does

1. A small demo shop (Node, Python, Go) serves traffic and writes structured JSON logs.
2. An OpenTelemetry + Redpanda pipeline collects them; Drain3 parses each line into a log template.
3. Anomaly models trained on the logs (PCA, Isolation Forest, DeepLog LSTM, a small transformer) score them in real time with ONNX Runtime.
4. Anomalies are grouped into incidents, shown in a React dashboard and sent as Discord alerts.
5. A chaos controller injects faults (database outage, crashes, latency) and records the ground truth, so detection can be measured.

## Quickstart

Requires: [uv](https://docs.astral.sh/uv/), [Task](https://taskfile.dev/), Node 24 LTS, Go, Docker.

```sh
task setup   # install dependencies and git hooks
task lint    # run every linter
task test    # run the tests (Docker for those with a real Postgres or Redpanda)
task test:all  # every layer in order, the whole stack in a browser last (about 30 minutes)
```

The whole platform on this machine, on Kubernetes (also needs [k3d](https://k3d.io/), [Helm](https://helm.sh/) and [kubectl](https://kubernetes.io/docs/tasks/tools/), and 8 GB of memory for Docker). `.env.example` says how to make the two secrets it asks for.

```sh
task k8s:up    # make a cluster and install everything (about six minutes the first time)
task k8s:open  # the dashboard is on http://127.0.0.1:8260
task k8s:down  # delete it again
```

## Docs

- [Implementation plan](docs/PLAN.md)
- [Testing](docs/testing.md): the layers, what to run, and how to add a test
- [The free machine at Oracle](docs/oracle.md): how to put the platform on the internet
- [Architecture decision records](docs/adr/)

## License

[MIT](LICENSE)
