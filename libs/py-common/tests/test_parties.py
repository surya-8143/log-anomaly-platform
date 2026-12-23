"""contracts/parties.json against the code (ADR 0078): the table of who writes and who
reads each message must be the one the services' code shows, and every party in it must
have the contract test that reads the table.

The code is read, not run: every place in services/*/src that builds a contract's model
is a writer of that message (`Model(...)`, `Model.model_validate(...)`), and every place
that parses one from bytes is a reader (`Model.model_validate_json(...)`, as ADR 0027
asks readers to). A new reader or writer fails here until the table names it, and the
table names it only with a contract test beside it.
"""

import ast
import re
from collections.abc import Iterator

import pytest

from contracts_testing import ROOT, contracts, frame_parties, schema, topics

pytestmark = pytest.mark.contract

SERVICES = ROOT / "services"
DASHBOARD_TEST = ROOT / "dashboard" / "src" / "live" / "contract.test.ts"
TOPICS_SCRIPT = ROOT / "deploy" / "redpanda" / "create-topics.sh"
MODULE = "py_common.contracts"
# A model's method and what calling it says about the code.
METHODS = {"model_validate_json": "reads", "model_validate": "writes", "model_construct": "writes"}


def models() -> dict[str, str]:
    """Each contract's model (its class is the schema's title), and its schema."""
    return {schema(name)["title"]: name for name in topics()}


def uses(source: str) -> Iterator[tuple[str, str]]:
    """What one file does with the contracts' models: ("reads" or "writes", schema)."""
    known = models()
    tree = ast.parse(source)
    names: dict[str, str] = {}  # a model's name in this file -> its class
    modules: set[str] = set()  # how this file names py_common.contracts itself
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom) and node.module == MODULE:
            names |= {a.asname or a.name: a.name for a in node.names if a.name in known}
        elif isinstance(node, ast.ImportFrom) and node.module == "py_common":
            modules |= {a.asname or a.name for a in node.names if a.name == "contracts"}
        elif isinstance(node, ast.Import):
            modules |= {a.asname or a.name for a in node.names if a.name == MODULE}

    def model(node: ast.expr) -> str | None:
        if isinstance(node, ast.Name):
            return names.get(node.id)
        if isinstance(node, ast.Attribute) and ast.unparse(node.value) in modules:
            return node.attr if node.attr in known else None
        return None

    for node in ast.walk(tree):
        if not isinstance(node, ast.Call):
            continue
        func = node.func
        if (built := model(func)) is not None:
            yield "writes", known[built]
            continue
        if not isinstance(func, ast.Attribute) or func.attr not in METHODS:
            continue
        if (called := model(func.value)) is not None:
            yield METHODS[func.attr], known[called]


def in_the_code() -> set[tuple[str, str, str]]:
    """(party, "reads" or "writes", schema) for every service's own code."""
    return {
        (path.relative_to(SERVICES).parts[0], use, name)
        for path in SERVICES.glob("*/src/**/*.py")
        for use, name in uses(path.read_text(encoding="utf-8"))
    }


def in_the_table() -> set[tuple[str, str, str]]:
    return {
        (party, use, c.schema)
        for c in contracts().values()
        for use, parties in (("reads", c.readers), ("writes", c.writers))
        for party in parties
    }


def parties() -> set[str]:
    writers, readers = frame_parties()
    return {party for party, _, _ in in_the_table()} | set(writers) | set(readers)


# ---------------------------------------------------------------- the table itself


def test_every_contract_has_a_row() -> None:
    assert sorted(contracts()) == topics()


def test_every_topic_is_one_the_pipeline_creates() -> None:
    created = re.findall(r"^topic (\S+) ", TOPICS_SCRIPT.read_text(encoding="utf-8"), re.M)
    assert {c.topic for c in contracts().values()} <= set(created)


def test_the_messages_of_one_topic_differ_by_their_headers() -> None:
    """A reader tells them apart by the headers alone (a progress marker's `kind`)."""
    by_topic: dict[str, list[tuple[tuple[str, bytes], ...]]] = {}
    for c in contracts().values():
        by_topic.setdefault(c.topic, []).append(c.headers)
    for topic, headers in by_topic.items():
        assert len(set(headers)) == len(headers), topic


def test_every_message_is_written_and_read() -> None:
    for c in contracts().values():
        assert c.writers, f"no one writes {c.schema}"
        assert c.readers, f"no one reads {c.schema}"


def test_each_frame_type_is_one_messages() -> None:
    framed = [c.frame for c in contracts().values() if c.frame is not None]
    assert len(set(framed)) == len(framed)


# ---------------------------------------------------------------- the table and the code


def test_the_scan_finds_a_reader_and_a_writer() -> None:
    """The scan itself, on a file made up for it: aliases, the module by name, and calls
    that are neither."""
    source = (
        "import py_common.contracts\n"
        "from py_common import contracts as c\n"
        "from py_common.contracts import Anomaly as A, ParsedLogEvent\n"
        "ParsedLogEvent.model_validate_json(b'')\n"
        "A(kind='window')\n"
        "c.DetectorProgress.model_validate({})\n"
        "py_common.contracts.IncidentEvent.model_validate_json(b'')\n"
        "ParsedLogEvent.model_json_schema()\n"  # neither
        "Other.model_validate_json(b'')\n"  # not a contract's model
    )

    assert sorted(uses(source)) == [
        ("reads", "events.live"),
        ("reads", "logs.parsed"),
        ("writes", "anomalies"),
        ("writes", "anomalies.progress"),
    ]


def test_the_table_is_what_the_services_code_does() -> None:
    """Python parties only: the dashboard reads frames, never Kafka."""
    python = {path.name for path in SERVICES.iterdir() if (path / "src").is_dir()}
    table = {row for row in in_the_table() if row[0] in python}

    code = in_the_code()

    assert code - table == set(), "the code does this; add it to contracts/parties.json"
    assert table - code == set(), "the table says this; the code no longer does it"


def test_every_party_is_a_service_or_the_dashboard() -> None:
    python = {path.name for path in SERVICES.iterdir() if (path / "src").is_dir()}
    assert parties() <= python | {"dashboard"}


def test_every_party_has_its_contract_test() -> None:
    for party in parties():
        test = (
            DASHBOARD_TEST
            if party == "dashboard"
            else SERVICES / party / "tests" / "test_contract.py"
        )
        assert test.is_file(), f"{party} has no contract test: {test.relative_to(ROOT)}"
        names = re.findall(r'^(?:const )?PARTY = "([^"]+)"', test.read_text(encoding="utf-8"), re.M)
        assert names == [party], f"{test.relative_to(ROOT)} must say PARTY = {party!r}"


def test_every_contract_test_is_a_partys() -> None:
    for test in SERVICES.glob("*/tests/test_contract.py"):
        assert test.parent.parent.name in parties(), f"{test} is not in contracts/parties.json"
