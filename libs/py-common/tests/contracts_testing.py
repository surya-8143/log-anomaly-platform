"""Test helpers for the message contracts (ADR 0027, 0078): the schemas in contracts/,
their example messages, a validator that also checks `format` (such as date-time), and
contracts/parties.json, the table of who writes and who reads each message.

Imported by name from the tests (the root pyproject adds this folder to pytest's path):
py-common's own contract tests, and each party's tests/test_contract.py.
"""

import json
import re
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import datetime
from functools import cache
from pathlib import Path
from typing import Any

from confluent_kafka import KafkaError, Message
from jsonschema import Draft202012Validator, FormatChecker

ROOT = Path(__file__).resolve().parents[3]
CONTRACTS = ROOT / "contracts"
EXAMPLES = CONTRACTS / "examples"
PARTIES = CONTRACTS / "parties.json"

# JSON Schema 2020-12 treats `format` as a note, not a rule, unless the validator is told
# to check it. jsonschema checks date-time only with an extra package, so it is done here:
# RFC 3339, always with a time zone.
FORMATS = FormatChecker()
_RFC3339 = re.compile(r"\d{4}-\d{2}-\d{2}[Tt]\d{2}:\d{2}:\d{2}(\.\d+)?([Zz]|[+-]\d{2}:\d{2})")


def _date_time(value: object) -> bool:
    if not isinstance(value, str):
        return True  # `format` applies to strings only; `type` decides the rest
    if not _RFC3339.fullmatch(value):
        return False
    datetime.fromisoformat(value.upper())  # raises ValueError for month 13, hour 25, ...
    return True


FORMATS.checks("date-time", raises=ValueError)(_date_time)


@dataclass(frozen=True)
class Example:
    name: str  # the file name says what is wrong with an invalid one
    message: Any


def topics() -> list[str]:
    """Every topic with a contract, from the schema files: logs.parsed, ..."""
    return sorted(
        path.name.removesuffix(".schema.json") for path in CONTRACTS.glob("*.schema.json")
    )


@cache
def schema(topic: str) -> dict[str, Any]:
    loaded: dict[str, Any] = json.loads(
        (CONTRACTS / f"{topic}.schema.json").read_text(encoding="utf-8")
    )
    return loaded


def validator(topic: str) -> Draft202012Validator:
    return Draft202012Validator(schema(topic), format_checker=FORMATS)


def errors(topic: str, message: Any) -> list[str]:
    """Why `message` breaks the contract; empty if it keeps it."""
    return [error.message for error in validator(topic).iter_errors(message)]


def examples(topic: str, kind: str) -> list[Example]:
    """The example messages of a topic: kind "valid" or "invalid"."""
    return [
        Example(path.stem, json.loads(path.read_text(encoding="utf-8")))
        for path in sorted((EXAMPLES / topic / kind).glob("*.json"))
    ]


def undeclared_fields(topic: str, message: dict[str, Any]) -> set[str]:
    """Top-level fields the contract does not name. Readers ignore them, but a writer must
    not send them: a new field goes into the schema first (ADR 0027)."""
    return set(message) - set(schema(topic)["properties"])


# ---------------------------------------------------------------- who writes, who reads

#: Kafka headers as the tests compare them: (name, bytes) pairs, in order.
Headers = list[tuple[str, bytes]]


@dataclass(frozen=True)
class Contract:
    """One message's row of contracts/parties.json."""

    schema: str  # contracts/<schema>.schema.json, and its examples' folder
    topic: str  # the Kafka topic it is sent on
    headers: tuple[tuple[str, bytes], ...]  # what tells it from the topic's other messages
    writers: tuple[str, ...]  # parties: a folder of services/, or "dashboard"
    readers: tuple[str, ...]
    frame: str | None  # its type on the live feed, if platform-api sends it on


@cache
def _table() -> dict[str, Any]:
    loaded: dict[str, Any] = json.loads(PARTIES.read_text(encoding="utf-8"))
    return loaded


@cache
def contracts() -> dict[str, Contract]:
    """Every message of contracts/parties.json, by schema."""
    return {
        name: Contract(
            schema=name,
            topic=row["topic"],
            headers=tuple((key, value.encode()) for key, value in row["headers"].items()),
            writers=tuple(row["writers"]),
            readers=tuple(row["readers"]),
            frame=row["frame"],
        )
        for name, row in _table()["messages"].items()
    }


def frame_parties() -> tuple[tuple[str, ...], tuple[str, ...]]:
    """Who writes the live feed's frames, and who reads them."""
    frames = _table()["frames"]
    return tuple(frames["writers"]), tuple(frames["readers"])


def writes(party: str) -> list[str]:
    """The schemas a party sends to Kafka."""
    return [c.schema for c in contracts().values() if party in c.writers]


def reads(party: str) -> list[str]:
    """The schemas a party reads from Kafka."""
    return [c.schema for c in contracts().values() if party in c.readers]


@dataclass(frozen=True)
class Delivery:
    """An example message as a reader gets it from Kafka: on its topic, with its headers."""

    contract: Contract
    example: Example

    def __str__(self) -> str:  # the test's ID
        return f"{self.contract.schema}/{self.example.name}"

    @property
    def value(self) -> bytes:
        return json.dumps(self.example.message).encode()

    @property
    def headers(self) -> list[tuple[str, str | bytes | None]] | None:
        """As confluent-kafka gives them to a reader: None for a message without any."""
        pairs: list[tuple[str, str | bytes | None]] = [*self.contract.headers]
        return pairs or None

    def message(self, partition: int = 0, offset: int = 0) -> Message:
        """As confluent-kafka hands it to a reader."""
        return Message(
            topic=self.contract.topic,
            partition=partition,
            offset=offset,
            value=self.value,
            headers=self.headers,
        )


def _deliveries(schemas: Sequence[str], kind: str) -> list[Delivery]:
    return [
        Delivery(contracts()[schema], example)
        for schema in schemas
        for example in examples(schema, kind)
    ]


def to_read(party: str) -> list[Delivery]:
    """The valid examples of every message the party reads: it must read each, and get
    what the example says."""
    return _deliveries(reads(party), "valid")


def to_refuse(party: str) -> list[Delivery]:
    """The invalid examples of every message the party reads: it must skip each, and go
    on reading."""
    return _deliveries(reads(party), "invalid")


def to_skip(party: str) -> list[Delivery]:
    """The valid examples of the other messages on the topics the party reads (such as
    progress markers it has no use for): it must skip each, never read one as its own."""
    topics = {contracts()[schema].topic for schema in reads(party)}
    others = [
        c.schema for c in contracts().values() if c.topic in topics and party not in c.readers
    ]
    return _deliveries(others, "valid")


@dataclass(frozen=True)
class Sent:
    """One message a writer gave the producer."""

    topic: str
    value: bytes
    key: bytes | None
    headers: Headers  # empty when it gave none


Delivered = Callable[[KafkaError | None, Message], None]


class Producer:
    """A Kafka producer for writer tests: it keeps what it is given, and the topic
    confirms all of it at the next flush."""

    def __init__(self) -> None:
        self.sent: list[Sent] = []
        self._waiting: list[tuple[str, Delivered]] = []

    def produce(
        self,
        topic: str,
        *,
        value: bytes,
        key: bytes | None = None,
        partition: int = -1,
        headers: list[tuple[str, str | bytes | None]] | None = None,
        on_delivery: Delivered,
    ) -> None:
        pairs = [
            (name, v.encode() if isinstance(v, str) else v or b"") for name, v in headers or []
        ]
        self.sent.append(Sent(topic, value, key, pairs))
        self._waiting.append((topic, on_delivery))

    def poll(self, timeout: float) -> int:
        return 0

    def flush(self, timeout: float) -> int:
        for topic, delivered in self._waiting:
            delivered(None, Message(topic=topic))
        self._waiting.clear()
        return 0


def check_written(schema: str, sent: Sequence[Sent]) -> None:
    """A writer's real messages of one schema: some were sent, each on the contract's
    topic with its headers, keeping the schema and naming no field it does not."""
    contract = contracts()[schema]
    assert sent, f"nothing was sent as {schema}"
    for one in sent:
        assert (one.topic, one.headers) == (contract.topic, list(contract.headers))
        message = json.loads(one.value)
        assert errors(schema, message) == []
        assert undeclared_fields(schema, message) == set()
