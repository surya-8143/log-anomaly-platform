"""Reader side of the message contracts (ADR 0027): for every topic, the schema and the
generated Pydantic model agree on every example message.

A writer's own tests check that what it sends keeps the contract (for logs.parsed:
services/log-ingestor/tests/test_contract.py).
"""

import json
from typing import Any

import pytest
from jsonschema import Draft202012Validator
from pydantic import BaseModel, ValidationError

import py_common.contracts
from contracts_testing import Example, errors, examples, schema, topics, undeclared_fields

pytestmark = pytest.mark.contract


def model(topic: str) -> type[BaseModel]:
    """The model generated from a topic's schema (its class is the schema's title)."""
    found: type[BaseModel] = getattr(py_common.contracts, schema(topic)["title"])
    return found


def read(topic: str, message: Any) -> BaseModel:
    """As a Python reader does: strict, so "7" is not an integer and 1797… is not a date."""
    return model(topic).model_validate_json(json.dumps(message), strict=True)


def cases(kind: str) -> list[Any]:
    return [
        pytest.param(topic, example, id=f"{topic}/{example.name}")
        for topic in topics()
        for example in examples(topic, kind)
    ]


def test_there_are_contracts() -> None:
    assert "logs.parsed" in topics()


@pytest.mark.parametrize("topic", topics())
def test_each_schema_is_valid_json_schema_with_a_model_and_examples(topic: str) -> None:
    Draft202012Validator.check_schema(schema(topic))
    assert schema(topic)["title"] in py_common.contracts.__all__
    assert examples(topic, "valid"), "a contract needs valid examples"
    assert examples(topic, "invalid"), "a contract needs invalid examples"


@pytest.mark.parametrize(("topic", "example"), cases("valid"))
def test_a_valid_example_keeps_the_schema_and_is_read(topic: str, example: Example) -> None:
    assert errors(topic, example.message) == []

    read(topic, example.message)


@pytest.mark.parametrize(("topic", "example"), cases("invalid"))
def test_an_invalid_example_breaks_the_schema_and_is_refused(topic: str, example: Example) -> None:
    assert errors(topic, example.message) != [], "the schema lets it through"

    with pytest.raises(ValidationError):
        read(topic, example.message)


@pytest.mark.parametrize(("topic", "example"), cases("valid"))
def test_what_the_model_writes_keeps_the_schema(topic: str, example: Example) -> None:
    # Python writers build their messages with the model (log-ingestor does).
    written = json.loads(read(topic, example.message).model_dump_json())

    assert errors(topic, written) == []
    assert undeclared_fields(topic, written) == set()
    assert read(topic, written) == read(topic, example.message)


def test_a_reader_ignores_fields_it_does_not_know() -> None:
    [example] = [e for e in examples("logs.parsed", "valid") if e.name.startswith("unknown")]
    assert undeclared_fields("logs.parsed", example.message) == {"region"}

    event = read("logs.parsed", example.message)

    assert "region" not in event.model_dump()


def test_the_time_is_read_as_a_date_with_its_zone() -> None:
    [example] = [e for e in examples("logs.parsed", "valid") if e.name == "payment-failed"]

    event = py_common.contracts.ParsedLogEvent.model_validate_json(
        json.dumps(example.message), strict=True
    )

    assert event.time.isoformat() == "2026-12-15T22:04:38.566000+00:00"
    assert event.model_dump_json().count('"time":"2026-12-15T22:04:38.566000Z"') == 1
