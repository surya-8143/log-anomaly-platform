"""Tests for masking and Drain template mining."""

from __future__ import annotations

import pytest

from logad.parsing import TemplateParser


@pytest.fixture
def parser() -> TemplateParser:
    return TemplateParser()


@pytest.mark.parametrize(
    ("message", "masked"),
    [
        ("Deleting block blk_-1608999687919862906 file", "Deleting block <BLK> file"),
        ("Receiving block blk_42 src: /10.250.19.102:54106", "Receiving block <BLK> src: /<IP>"),
        (
            "PacketResponder 1 for block blk_7 terminating",
            "PacketResponder <NUM> for block <BLK> terminating",
        ),
        ("of size 67108864 from /10.251.73.220", "of size <NUM> from /<IP>"),
        ("took -3 ms, ratio 0.75", "took <NUM> ms, ratio <NUM>"),
    ],
)
def test_masking(parser: TemplateParser, message: str, masked: str) -> None:
    assert parser.mask(message) == masked


def test_numbers_inside_words_are_not_masked(parser: TemplateParser) -> None:
    # Drain generalises these by position instead.
    assert parser.mask("job_200811092030_0001 v2") == "job_200811092030_0001 v2"


def test_messages_that_differ_only_in_values_share_a_template(parser: TemplateParser) -> None:
    first = parser.add("Receiving block blk_1 src: /10.0.0.1:50010 dest: /10.0.0.2:50010")
    second = parser.add("Receiving block blk_2 src: /10.0.0.3:41000 dest: /10.0.0.4:50010")

    assert first == second
    [template] = parser.templates()
    assert template.template == "Receiving block <BLK> src: /<IP> dest: /<IP>"
    assert template.occurrences == 2


def test_different_messages_get_different_templates(parser: TemplateParser) -> None:
    receiving = parser.add("Receiving block blk_1 src: /10.0.0.1:50010 dest: /10.0.0.2:50010")
    deleting = parser.add("Deleting block blk_1 file /mnt/hadoop/dfs/data/current/subdir1/blk_1")

    assert receiving != deleting
    assert len(parser.templates()) == 2


def test_drain_generalises_a_varying_token(parser: TemplateParser) -> None:
    parser.add("Verification succeeded for blk_1")
    parser.add("Verification failed for blk_2")

    [template] = parser.templates()
    assert template.template == "Verification <*> for <BLK>"


def test_match_does_not_learn(parser: TemplateParser) -> None:
    known = parser.add("Served block blk_1 to /10.0.0.1")

    assert parser.match("Served block blk_99 to /10.9.9.9") == known
    assert parser.match("Something completely different happened here") is None
    assert len(parser.templates()) == 1
