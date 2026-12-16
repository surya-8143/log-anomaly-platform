"""Test helpers for the message contracts (ADR 0027): the schemas in contracts/, their
example messages, and a validator that also checks `format` (such as date-time).

Imported by name from the tests (the root pyproject adds this folder to pytest's path):
the contract tests of py-common (readers) and of each service that writes a topic.
"""

import json
import re
from dataclasses import dataclass
from datetime import datetime
from functools import cache
from pathlib import Path
from typing import Any

from jsonschema import Draft202012Validator, FormatChecker

ROOT = Path(__file__).resolve().parents[3]
CONTRACTS = ROOT / "contracts"
EXAMPLES = CONTRACTS / "examples"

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
