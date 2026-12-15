"""Redpanda's init job (deploy/redpanda/create-topics.sh, ADR 0023), run against a real
broker in a throwaway container, the way Compose runs it."""

import json
from typing import NamedTuple

from testcontainers.core.container import DockerContainer

from deploy_testing import CREATE_TOPICS, ok, run


class Topic(NamedTuple):
    partitions: int
    keep_ms: int  # retention.ms
    keep_bytes: int  # retention.bytes, per partition
    segment_ms: int


MINUTE = 60_000
HOUR = 60 * MINUTE
DAY = 24 * HOUR
MIB = 1024 * 1024
# What the pipeline's stages rely on (ADR 0023).
TOPICS = {
    "logs.raw": Topic(3, DAY, 1024 * MIB, HOUR),
    "logs.parsed": Topic(3, DAY, 512 * MIB, HOUR),
    "anomalies": Topic(1, 7 * DAY, 64 * MIB, DAY),
    "events.live": Topic(1, HOUR, 64 * MIB, 10 * MINUTE),
}


def topics(container: DockerContainer) -> dict[str, Topic]:
    """Every topic with its partition count and retention settings, as the broker has them."""
    found = {}
    for entry in json.loads(ok(container, "rpk topic list --format json")):
        name = entry["name"]
        described = json.loads(ok(container, f"rpk topic describe {name} --format json"))[0]
        config = {item["key"]: item["value"] for item in described["configs"]}
        assert config["cleanup.policy"] == "delete"
        found[name] = Topic(
            partitions=entry["partitions"],
            keep_ms=int(config["retention.ms"]),
            keep_bytes=int(config["retention.bytes"]),
            segment_ms=int(config["segment.ms"]),
        )
    return found


def test_it_creates_every_topic_with_its_retention(redpanda: DockerContainer) -> None:
    ok(redpanda, CREATE_TOPICS)

    assert topics(redpanda) == TOPICS


def test_running_it_again_puts_changed_settings_back(redpanda: DockerContainer) -> None:
    ok(redpanda, CREATE_TOPICS)
    ok(redpanda, "rpk topic alter-config logs.raw --set retention.ms=60000 --set segment.ms=1")

    output = ok(redpanda, CREATE_TOPICS)

    assert "updated logs.raw" in output
    assert topics(redpanda) == TOPICS


def test_a_missing_topic_is_refused_not_created(redpanda: DockerContainer) -> None:
    ok(redpanda, CREATE_TOPICS)

    # The client asks for the topic to be made, as Kafka clients can; the broker says no.
    produce = "echo hello | rpk topic produce no.such.topic --allow-auto-topic-creation"
    code, output = run(redpanda, produce)

    assert code != 0
    assert "UNKNOWN_TOPIC_OR_PARTITION" in output
    assert "no.such.topic" not in topics(redpanda)


def test_it_fails_when_the_broker_cannot_be_reached(redpanda: DockerContainer) -> None:
    # Nothing listens on port 1: the job must fail, not report the topics as done.
    code, output = run(
        redpanda, f"RPK_BROKERS=localhost:1 RPK_ADMIN_HOSTS=localhost:1 {CREATE_TOPICS}"
    )

    assert code != 0
    assert "created" not in output
    assert "updated" not in output
