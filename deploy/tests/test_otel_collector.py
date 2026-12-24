"""The OpenTelemetry Collector (deploy/otel-collector/config.yaml, ADR 0024) with its real
config: Docker log files written by the test go in, records in Redpanda's logs.raw come out."""

import json
import secrets
import time
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import pytest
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
PROBE = "collector-probe"  # the service name of wait_until_reading's lines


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


@pytest.fixture(scope="module")
def collector(
    redpanda: DockerContainer, network: Network, tmp_path_factory: pytest.TempPathFactory
) -> Iterator[Path]:
    """The Collector reading a folder laid out like Docker's /var/lib/docker/containers.
    Yields that folder once the Collector reads it: files written there from then on are
    read from the beginning."""
    ok(redpanda, CREATE_TOPICS)
    logs = tmp_path_factory.mktemp("docker-containers")
    write_probe(logs, 0)  # there at the Collector's first look, every time: see below
    container = (
        DockerContainer(compose_image("otel-collector"))
        .with_network(network)
        .with_kwargs(user="0")  # as in Compose
        .with_env("COMPOSE_PROJECT", SHOP)
        .with_volume_mapping(
            ROOT / "deploy" / "otel-collector" / "config.yaml", "/etc/otelcol-contrib/config.yaml"
        )
        .with_volume_mapping(logs, "/var/lib/docker/containers")
        .waiting_for(LogMessageWaitStrategy("Everything is ready"))
    )
    with container:
        wait_until_reading(logs, redpanda)
        yield logs


def wait_until_reading(logs: Path, redpanda: DockerContainer) -> None:
    """ "Everything is ready" can come before the reader's first look at the folder, and a
    file already there at that look is read from its end (start_at: end), so its lines
    are skipped. Write a new probe file each second until a probe line reaches logs.raw."""
    deadline = time.monotonic() + 30
    number = 0
    while time.monotonic() < deadline:
        number += 1
        write_probe(logs, number)
        time.sleep(1)
        if any(record.service == PROBE for record in records(redpanda)):
            return
    pytest.fail("the Collector read no new file in 30 s")


def write_probe(logs: Path, number: int) -> None:
    """Numbered, so no two are alike: the Collector knows a file by its first bytes, and
    takes one that begins like a file it skipped for that file, and skips it too."""
    write_docker_log(
        logs, shop(PROBE), [line(level="info", msg="collector is reading", probe=number)]
    )


def write_docker_log(
    logs: Path, labels: dict[str, str] | None, lines: list[tuple[str, str]]
) -> None:
    """A container's log file as Docker's json-file driver writes it: (stream, text) lines,
    with the labels as "attrs" when the container asks for them."""
    container_id = secrets.token_hex(32)
    folder = logs / container_id
    folder.mkdir()
    entries = []
    for stream, text in lines:
        entry: dict[str, Any] = {"log": text + "\n", "stream": stream}
        if labels is not None:
            entry["attrs"] = labels
        entry["time"] = "2026-12-16T10:00:00.000000000Z"
        entries.append(json.dumps(entry))
    # Written under another name, then renamed: the Collector never sees half a file.
    partial = folder / "partial.tmp"
    partial.write_text("\n".join(entries) + "\n", encoding="utf-8")
    partial.rename(folder / f"{container_id}-json.log")


def shop(service: str) -> dict[str, str]:
    return {"com.docker.compose.project": SHOP, "com.docker.compose.service": service}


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
def sent(collector: Path, redpanda: DockerContainer) -> list[Record]:
    """Writes the shop's lines and two other containers' lines, then waits for logs.raw."""
    write_docker_log(
        collector,
        shop("shop-orders"),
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
    write_docker_log(collector, shop("shop-payments"), [line(level="warn", msg="payment declined")])
    write_docker_log(
        collector,
        {"com.docker.compose.project": "another-project", "com.docker.compose.service": "api"},
        [line(level="info", msg="not ours")],
    )
    write_docker_log(
        collector,
        {"com.docker.compose.project": EVERYDAY, "com.docker.compose.service": "shop-orders"},
        [line(level="info", msg="another copy of the stack")],
    )
    write_docker_log(collector, None, [("stdout", "a container without labels")])

    def written() -> list[Record]:
        return [record for record in records(redpanda) if record.service != PROBE]

    expected = 2 + STEPS + 1
    deadline = time.monotonic() + 30
    while len(written()) < expected and time.monotonic() < deadline:
        time.sleep(0.5)
    time.sleep(2)  # anything else (the other containers' lines) would have arrived by now
    return written()


def test_only_the_shops_lines_are_sent(sent: list[Record]) -> None:
    assert sorted({record.service for record in sent}) == ["shop-orders", "shop-payments"]
    assert len(sent) == 2 + STEPS + 1
    others = ("not ours", "another copy of the stack", "a container without labels")
    assert not any(record.body in others for record in sent)


def test_a_json_line_becomes_a_record_with_its_fields_in_place(sent: list[Record]) -> None:
    failed = next(record for record in sent if record.body == "payment failed")

    assert failed.service == "shop-orders"
    assert failed.severity == "error"
    # 2026-12-16T09:11:55.463Z: the service's time, not Docker's.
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

    assert traceback.service == "shop-orders"  # from Docker's labels, not the line
    assert traceback.body == "Traceback (most recent call last):"  # without its newline
    assert traceback.severity in (None, "")
    assert traceback.attributes == {"log.iostream": "stderr"}


def test_one_services_lines_stay_on_one_partition_in_order(sent: list[Record]) -> None:
    orders = [record for record in sent if record.service == "shop-orders"]
    steps = [record.attributes["step"] for record in orders if record.body == "step done"]

    assert len({record.partition for record in orders}) == 1
    assert steps == [float(n) for n in range(STEPS)]
