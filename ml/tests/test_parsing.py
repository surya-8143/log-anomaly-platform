"""Tests for masking and Drain template mining."""

from __future__ import annotations

import pytest

from logad.parsing import DrainSettings, TemplateParser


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
        (
            "allocateBlock: /user/root/rand/_temporary/_task_200811092030_0001_m_000259_0/part-00259. blk_5",
            "allocateBlock: <PATH> <BLK>",
        ),
        (
            "Deleting block blk_-12 file /mnt/hadoop/dfs/data/current/subdir51/blk_-12",
            "Deleting block <BLK> file <PATH>",
        ),
        ("served to /10.0.0.1:50010", "served to /<IP>"),  # a lone /<IP> is not a path
        ("/data/+1/x and /data/2/x", "<PATH> and <PATH>"),  # a signed number inside a path
    ],
)
def test_masking(parser: TemplateParser, message: str, masked: str) -> None:
    assert parser.mask(message) == masked


def test_numbers_inside_words_are_not_masked(parser: TemplateParser) -> None:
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


def test_drain_generalises_a_varying_token_at_low_similarity() -> None:
    loose = TemplateParser(DrainSettings(sim_th=0.5))
    loose.add("Verification succeeded for blk_1")
    loose.add("Verification failed for blk_2")

    [template] = loose.templates()
    assert template.template == "Verification <*> for <BLK>"


# Regression test for the HDFS finding (docs/results/hdfs-parsing.md): the two
# messages differ only in their last word, which Drain never uses for routing.
TERMINATING = "PacketResponder 1 for block blk_7 terminating"  # normal (E11)
INTERRUPTED = "PacketResponder 1 for block blk_8 Interrupted."  # always anomalous (E8)


def test_tuned_settings_keep_a_failure_word_apart(parser: TemplateParser) -> None:
    assert parser.add(TERMINATING) != parser.add(INTERRUPTED)


def test_common_similarity_merges_them() -> None:
    """Documents why sim_th is not left at the common 0.5: similarity 5/6 merges them."""
    loose = TemplateParser(DrainSettings(sim_th=0.5))

    assert loose.add(TERMINATING) == loose.add(INTERRUPTED)


def test_match_does_not_learn(parser: TemplateParser) -> None:
    known = parser.add("Served block blk_1 to /10.0.0.1")

    assert parser.match("Served block blk_99 to /10.9.9.9") == known
    assert parser.match("Something completely different happened here") is None
    assert len(parser.templates()) == 1
