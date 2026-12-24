"""The OpenTelemetry Collector (deploy/otel-collector/config.yaml, ADR 0024) with its real
config: log files written by the test go in, records in Redpanda's logs.raw come out. The same
ones, whether the files are as Docker writes them or as Kubernetes does (ADR 0091)."""

import json
import secrets
import time
import uuid
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Any, ClassVar

import pytest
import yaml
from testcontainers.core.container import DockerContainer
from testcontainers.core.network import Network
from testcontainers.core.wait_strategies import LogMessageWaitStrategy

from deploy_testing import CREATE_TOPICS, ROOT, compose_image, ok

# The Compose project's name, as COMPOSE_PROJECT gives it to the Collector. Not the
# everyday project's, which the test writes lines of too: they must be dropped.
SHOP = "collector-test"
EVERYDAY = "log-anomaly-platform"
TRACE_ID = "0af7651916cd43dd8448eb211c80319c"
SPAN_ID = "b7ad6b7169203331"
STEPS = 20
PROBE = "shop-storefront"  # the service and message of wait_until_reading's lines
LONG = "x" * 40_000
CONFIG = "/etc/otelcol-contrib/config.yaml"


@dataclass(frozen=True)
class Record:
    """One log record from logs.raw, flattened for the asserts."""

    partition: str
    service: str
    body: Any
    severity: str | None
    time_ns: int
    trace_id: str
    span_id: str
    attributes: dict[str, Any]


type Lines = list[tuple[str, str]]  # (stream, text)


class DockerLogs:
    """Laid out like Docker's /var/lib/docker/containers, as its json-file driver writes it."""

    where = "/var/lib/docker/containers"
    env: ClassVar = {"COMPOSE_PROJECT": SHOP}

    def __init__(self, folder: Path) -> None:
        self.folder = folder

    def write(self, service: str, lines: Lines) -> None:
        self.labelled(SHOP, service, lines)

    def others(self) -> None:
        self.labelled("another-project", "api", [NOT_OURS])
        self.labelled(EVERYDAY, "shop-orders", [NOT_OURS])  # another copy of this stack
        self.labelled(None, "", [NOT_OURS])

    def labelled(self, project: str | None, service: str, lines: Lines) -> None:
        """The labels are "attrs", when the container asks for them."""
        labels = {"com.docker.compose.project": project, "com.docker.compose.service": service}
        entries = [
            {"log": f"{text}\n", "stream": stream}
            | ({"attrs": labels} if project else {})
            | {"time": "2026-12-16T10:00:00.000000000Z"}
            for stream, text in lines
        ]
        container_id = secrets.token_hex(32)
        save(
            self.folder / container_id / f"{container_id}-json.log",
            [json.dumps(entry) for entry in entries],
        )


class KubernetesLogs:
    """Laid out like /var/log/pods, as containerd writes it, with the chart's settings."""

    where = "/var/log/pods"
    env: ClassVar = {
        name: value
        for name, value in yaml.safe_load(
            (ROOT / "deploy/helm/collector/values.yaml").read_text(encoding="utf-8")
        )["env"].items()
        if name != "KAFKA_BROKERS"
    }

    def __init__(self, folder: Path) -> None:
        self.folder = folder

    def write(self, service: str, lines: Lines) -> None:
        self.pod("shop", service, service, lines)

    def others(self) -> None:
        self.pod("platform", "platform-api", "platform-api", [NOT_OURS])
        self.pod("shop", "orders-db", "orders-db", [NOT_OURS])
        self.pod("shop", "shop-orders", "migrate", [NOT_OURS])

    def pod(self, namespace: str, name: str, container: str, lines: Lines) -> None:
        """Long lines come in pieces of 16 KB: P is a part, F the full or last one."""
        entries = []
        for stream, text in lines:
            for at in range(0, len(text), PIECE):
                part = "F" if at + PIECE >= len(text) else "P"
                entries.append(f"{SAVED} {stream} {part} {text[at : at + PIECE]}")
        pod = f"{namespace}_{name}-{secrets.token_hex(4)}_{uuid.uuid4()}"
        save(self.folder / pod / container / "0.log", entries)


NOT_OURS = ("stdout", '{"level": "info", "msg": "not ours"}')
SAVED = "2026-12-16T10:00:00.000000000Z"  # when it was, after the service had written it
PIECE = 16 * 1024


def save(file: Path, entries: list[str]) -> None:
    """Written under another name, then renamed: the Collector never sees half a file."""
    file.parent.mkdir(parents=True)
    partial = file.with_name("partial.tmp")
    partial.write_text("\n".join(entries) + "\n", encoding="utf-8", newline="\n")
    partial.rename(file)


type Logs = DockerLogs | KubernetesLogs


@pytest.fixture(scope="module", params=[DockerLogs, KubernetesLogs])
def collector(
    request: pytest.FixtureRequest,
    redpanda: DockerContainer,
    network: Network,
    tmp_path_factory: pytest.TempPathFactory,
) -> Iterator[Logs]:
    """The Collector with an empty topic. Yields the folder that it reads once it does: files
    written there from then on are read from the beginning."""
    redpanda.exec("rpk topic delete logs.raw")
    logs: Logs = request.param(tmp_path_factory.mktemp("logs"))
    with collecting(logs, redpanda, network):
        yield logs


@contextmanager
def collecting(
    logs: Logs, redpanda: DockerContainer, network: Network, *more: str
) -> Iterator[None]:
    """`more`: settings on top of the configuration."""
    ok(redpanda, CREATE_TOPICS)
    write_probe(logs, 0)  # there at the Collector's first look, every time: see below
    container = (
        DockerContainer(compose_image("otel-collector"))
        .with_network(network)
        .with_kwargs(user="0")  # as in Compose
        .with_command([f"--config={one}" for one in (CONFIG, *more)])
        .with_envs(**logs.env)
        .with_volume_mapping(ROOT / "deploy" / "otel-collector" / "config.yaml", CONFIG)
        .with_volume_mapping(logs.folder, logs.where)
        .waiting_for(LogMessageWaitStrategy("Everything is ready"))
    )
    with container:
        wait_until_reading(logs, redpanda)
        yield


def wait_until_reading(logs: Logs, redpanda: DockerContainer) -> None:
    """ "Everything is ready" can come before the reader's first look at the folder, and a
    file already there at that look is read from its end (start_at: end), so its lines
    are skipped. Write a new probe file each second until a probe line reaches logs.raw."""
    deadline = time.monotonic() + 30
    number = 0
    while time.monotonic() < deadline:
        number += 1
        write_probe(logs, number)
        time.sleep(1)
        if any(record.body == PROBE for record in records(redpanda)):
            return
    pytest.fail("the Collector read no new file in 30 s")


def write_probe(logs: Logs, number: int) -> None:
    """Numbered, so no two are alike: the Collector knows a file by its first bytes, and
    takes one that begins like a file it skipped for that file, and skips it too."""
    logs.write(PROBE, [line(level="info", msg=PROBE, probe=number)])


def line(**fields: Any) -> tuple[str, str]:
    return ("stdout", json.dumps(fields))


def value(any_value: dict[str, Any]) -> Any:
    """An OTLP JSON value ({"stringValue": "x"}, {"doubleValue": 1.5}, ...) as Python."""
    ((kind, raw),) = any_value.items()
    return int(raw) if kind == "intValue" else raw


def records(redpanda: DockerContainer) -> list[Record]:
    """Every record in logs.raw so far, in the order of each partition."""
    output = ok(redpanda, "rpk topic consume logs.raw -o :end --format '%p %v\\n'")
    found = []
    for message in output.splitlines():
        partition, _, payload = message.partition(" ")
        for resource_logs in json.loads(payload)["resourceLogs"]:
            resource = {
                a["key"]: value(a["value"]) for a in resource_logs["resource"]["attributes"]
            }
            for scope_logs in resource_logs["scopeLogs"]:
                for record in scope_logs["logRecords"]:
                    found.append(
                        Record(
                            partition=partition,
                            service=resource["service.name"],
                            body=value(record["body"]),
                            severity=record.get("severityText"),
                            time_ns=int(record["timeUnixNano"]),
                            trace_id=record.get("traceId", ""),
                            span_id=record.get("spanId", ""),
                            attributes={
                                a["key"]: value(a["value"]) for a in record.get("attributes", [])
                            },
                        )
                    )
    return found


@pytest.fixture(scope="module")
def sent(collector: Logs, redpanda: DockerContainer) -> list[Record]:
    """Writes the shop's lines and other containers' lines, then waits for logs.raw."""
    collector.write(
        "shop-orders",
        [
            line(
                level="error",
                time="2026-12-16T09:11:55.463Z",
                service="shop-orders",
                trace_id=TRACE_ID,
                span_id=SPAN_ID,
                status_code=502,
                reason="unreachable",
                msg="payment failed",
            ),
            ("stderr", "Traceback (most recent call last):"),
            *(
                line(level="info", service="shop-orders", step=n, msg="step done")
                for n in range(STEPS)
            ),
        ],
    )
    collector.write(
        "shop-payments",
        [line(level="warn", msg="payment declined"), line(level="info", msg="long", text=LONG)],
    )
    collector.others()

    def written() -> list[Record]:
        return [record for record in records(redpanda) if record.body != PROBE]

    expected = 2 + STEPS + 2
    deadline = time.monotonic() + 30
    while len(written()) < expected and time.monotonic() < deadline:
        time.sleep(0.5)
    time.sleep(2)  # anything else (the other containers' lines) would have arrived by now
    return written()


def test_only_the_shops_lines_are_sent(sent: list[Record]) -> None:
    assert sorted({record.service for record in sent}) == ["shop-orders", "shop-payments"]
    assert len(sent) == 2 + STEPS + 2
    assert not any(record.body == "not ours" for record in sent)


def test_a_json_line_becomes_a_record_with_its_fields_in_place(sent: list[Record]) -> None:
    failed = next(record for record in sent if record.body == "payment failed")

    assert failed.service == "shop-orders"
    assert failed.severity == "error"
    # 2026-12-16T09:11:55.463Z: the service's time, not that of the file.
    assert failed.time_ns == 1_797_412_315_463_000_000
    assert (failed.trace_id, failed.span_id) == (TRACE_ID, SPAN_ID)
    # Only the values stay attributes; JSON numbers arrive as floats.
    assert failed.attributes == {
        "status_code": 502.0,
        "reason": "unreachable",
        "log.iostream": "stdout",
    }


def test_a_line_that_is_not_json_is_kept_as_text(sent: list[Record]) -> None:
    traceback = next(record for record in sent if record.attributes.get("log.iostream") == "stderr")

    assert traceback.service == "shop-orders"  # from Docker's labels or the path, not the line
    assert traceback.body == "Traceback (most recent call last):"  # without its newline
    assert traceback.severity in (None, "")
    assert traceback.attributes == {"log.iostream": "stderr"}


def test_a_long_line_arrives_whole(sent: list[Record]) -> None:
    long = next(record for record in sent if record.body == "long")

    assert long.attributes == {"text": LONG, "log.iostream": "stdout"}


def test_one_services_lines_stay_on_one_partition_in_order(sent: list[Record]) -> None:
    orders = [record for record in sent if record.service == "shop-orders"]
    steps = [record.attributes["step"] for record in orders if record.body == "step done"]

    assert len({record.partition for record in orders}) == 1
    assert steps == [float(n) for n in range(STEPS)]


def test_lines_wait_while_redpanda_is_away(
    redpanda: DockerContainer, network: Network, tmp_path: Path
) -> None:
    """In their files, once the queue is full. Here that has 2 places, so that it is at once.
    Some may come twice, when Redpanda had them and could not say so: log-ingestor gives both
    the same ID and keeps one."""
    logs = DockerLogs(tmp_path)
    small = "yaml:exporters::kafka::sending_queue::queue_size: 2"
    with collecting(logs, redpanda, network, small):
        broker = redpanda.get_wrapped_container()
        broker.pause()
        try:
            for number in range(STEPS):
                logs.write("shop-orders", [line(level="info", msg="waited", step=number)])
                time.sleep(0.5)
        finally:
            broker.unpause()
        arrived: set[int] = set()
        deadline = time.monotonic() + 60
        while len(arrived) < STEPS and time.monotonic() < deadline:
            time.sleep(1)
            arrived = {
                int(record.attributes["step"])
                for record in records(redpanda)
                if record.body == "waited"
            }
    assert arrived == set(range(STEPS))


@pytest.mark.parametrize("part", ["receivers.file_log", "exporters.kafka"])
def test_it_never_gives_up_on_a_line(part: str) -> None:
    """The default is after 5 minutes, which is too long for the test above."""
    settings = yaml.safe_load((ROOT / "deploy/otel-collector/config.yaml").read_text("utf-8"))
    for name in part.split("."):
        settings = settings[name]
    retry = settings["retry_on_failure"]
    assert retry["max_elapsed_time"] == "0s"
    assert retry.get("enabled", part.startswith("exporters"))  # the default: only the exporter
