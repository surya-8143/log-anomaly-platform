# 24. The OpenTelemetry Collector sends the shop's Docker logs to logs.raw

- **Status:** Accepted
- **Date:** 2026-12-16

## Context

The shop's services write one JSON object per line to stdout (ADR 0014). Docker saves each container's output to a file in its Linux VM: `/var/lib/docker/containers/<id>/<id>-json.log`, one JSON wrapper per line (`{"log": "<the line>\n", "stream": "stdout", "time": "..."}`). Task 4.2 must get those lines into the `logs.raw` topic (ADR 0023) without changing the services, the way a real platform collects any application's output. In Kubernetes (Phase 10), the same lines will sit in `/var/log/pods`.

The same Docker also runs other projects' containers (crop_diagnosis, chronosmesh, paved-road), and their lines must stay out. Two findings from experiments on the laptop shaped the design:

- Docker Desktop shares its VM's log folder with containers, but only root can list it (`drwx--x---`, files `0640`).
- A Collector that reads every container's file also reads its own output, and sends it again in a loop.

## Decision

**The contrib build of the OpenTelemetry Collector reads Docker's log files, keeps the lines that carry the shop's Compose label, turns each into an OpenTelemetry log record and sends them to `logs.raw` as OTLP JSON, keyed by service.** Config: `deploy/otel-collector/config.yaml`. Compose service: `otel-collector`, profile `pipeline`.

- **Image:** `otel/opentelemetry-collector-contrib:0.167.0`. It runs as root, because Docker's log folder can be read by root only, and the folder is mounted read-only. It publishes no ports.
- **Choosing the lines.** The three shop services get a `logging` block in Compose:
  - `json-file` with the `labels` option, so Docker adds `attrs: {"com.docker.compose.project", "com.docker.compose.service"}` to each line.
  - Rotation at 10 MB, 3 files kept.

  The Collector drops every line whose project is not `log-anomaly-platform`. That leaves out other projects, Redpanda, MLflow, and its own output (no loop). (_Amended by ADR 0045_: the name comes from `COMPOSE_PROJECT`, which Compose sets to the project's own name, so a second copy of the stack, the end-to-end test's, keeps its own lines.)

- **The record** (the OpenTelemetry log data model):

  | Record field            | Comes from                                                                                |
  | ----------------------- | ----------------------------------------------------------------------------------------- |
  | resource `service.name` | the Docker label, so it is known even for a line that is not JSON                         |
  | body                    | `msg`, the fixed text that Drain3 will parse (task 4.3)                                   |
  | severity                | `level` (`debug` … `fatal`)                                                               |
  | timestamp               | the service's `time`, not Docker's                                                        |
  | trace ID, span ID       | `trace_id`, `span_id`                                                                     |
  | attributes              | the other fields (`status_code`, `route`, `err`, …) and `log.iostream` (stdout or stderr) |

  A line that is not JSON (a crash's stack trace) keeps its text as the body, without its newline, and has no severity.

- **To Redpanda:**
  - **Encoding:** `otlp_json`. It can be read in Redpanda Console and in Python without extra packages. One message holds a batch of one service's records.
  - **Key:** `partition_logs_by_resource_attributes` makes the service the key, so one service's lines go to one partition and stay in order.
  - **One sender** (`num_consumers: 1`): with several, two batches of one service could arrive swapped.
  - **Batches:** a message is sent after 1 s or at 100 records, with at most 500 records. That stays under Redpanda's 1 MB message limit, even with stack traces. Messages are compressed with zstd.
  - Batching sits in the exporter, because the `batch` processor is deprecated for logs in 0.167.
- **Restarts:** the `file_storage` extension, on a Docker volume, stores where each file was read up to and the queue of lines waiting for Redpanda. A restart neither sends lines again nor skips any. On the very first start, files already there are read from their end (`start_at: end`); later files are read from their beginning.
- **Memory:** `memory_limiter` at 200 MiB in a 256 MB container. Above that it stops taking lines, and the reader waits instead of being killed. (_Corrected by [ADR 0091](0091-the-collector-on-kubernetes.md)_: the reader did not wait, it dropped the lines, also when Redpanda was away for more than about 5 minutes. Now it waits.)
- **Health:** the image holds only the Collector, with no shell to run a Compose health check. The `health_check` extension (`:13133`, not published) is there for Kubernetes' probes in Phase 10.
- **Tests:** `deploy/tests/test_otel_collector.py` runs the Collector with the real config against a fake Docker log folder and a test Redpanda. It checks:
  - only the shop's lines are sent;
  - a JSON line becomes a record with its fields in place;
  - a line that is not JSON is kept as text;
  - one service's lines stay on one partition, in order.

  Removing the filter, or the newline trim, makes them fail.

## Consequences

- Measured with the shop and k6 running:
  - The Collector uses about 81 MiB and 2 % of a core. The image takes 526 MB on D:.
  - In 2,180 records, all 50 checkouts had their trace ID in all three services.
  - A restart of the Collector sent no line twice.
- JSON numbers arrive as floats (`"status_code": 502.0`). The ingestor turns them back into integers (task 4.3).
- The Collector reads every container's file before it drops the other projects' lines. As root, it could read them all; it keeps none.
- With three services and three partitions, the key's hash put two services on one partition. Order per service still holds, but in practice at most two ingestor copies have work.
- A multi-line output written before a service's logging starts (a Python traceback) arrives line by line.
- Compose does not watch mounted files. After editing the config, run `docker compose restart otel-collector`.
- Phase 10 changes only the input: `include` becomes `/var/log/pods/*/*/*.log`, the container parser takes the format from each file, and the filter uses the pod's namespace. Parsing, keying, batching and sending stay the same.

## Alternatives considered

- **The Docker socket with the Collector's Docker observer,** to open only the shop's files: the Collector could then control Docker (root on the VM). Labels in the log lines select the same containers without that power.
- **Docker's fluentd logging driver** into the Collector's `fluentforward` receiver: the shop's containers would depend on the Collector being up when they start, and Kubernetes collects logs from files instead.
- **The services sending logs over OTLP themselves:** three services would change, lines would be lost while the Collector is down, and the detector should see what an ordinary app writes to stdout.
- **OTLP protobuf encoding:** smaller and faster, but unreadable in Console. Switch if the volume grows.
- **`raw` encoding** (one message per original line): no severity, trace or resource fields in a standard shape, and one Kafka message per line.
- **Reading files from their beginning on the first start:** every container's whole history would be read, including days-old shop lines with old timestamps.
