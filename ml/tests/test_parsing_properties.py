"""Property-based tests for log parsing (Hypothesis).

An example test checks one input someone thought of. A property test states a
rule that must hold for every input; Hypothesis generates many inputs to break
it, and shrinks a failure to the smallest input that still fails.

Hypothesis found "/+0/0", which masked differently from "/0/0" (see the PATH rule
in log_templates/parser.py). ``@example`` pins that input, so every run checks it, while the
generated examples keep looking for new failures.
"""

from __future__ import annotations

import re

from hypothesis import example, given, settings
from hypothesis import strategies as st

from log_templates import DEFAULT_MASKS, TemplateParser
from logad.hdfs import block_ids, parse_line

NUMBER = re.compile(next(m.pattern for m in DEFAULT_MASKS if m.name == "NUM"))

# Short strings from the few characters the mask patterns care about: a letter,
# "_", a digit, signs, dots, slashes, a colon, the mask brackets and a space. A small
# alphabet makes rare shapes such as "/+0/0" likely enough to be found.
mask_text = st.text(alphabet="a_0.-+/:<> ", max_size=16)
# Wider free text, closer to real lines.
free_text = st.text(alphabet="blk_019.-+/:<> aZ=,;()\t", max_size=40)

# Words without digits: masking leaves them alone.
words = st.from_regex(r"[A-Za-z][A-Za-z_]{0,11}", fullmatch=True)

octets = st.integers(0, 255).map(str)
# Values that masking replaces, by mask name.
values: dict[str, st.SearchStrategy[str]] = {
    "BLK": st.integers(-(2**63), 2**63 - 1).map(lambda n: f"blk_{n}"),
    "IP": st.builds(
        lambda parts, port: ".".join(parts) + ("" if port is None else f":{port}"),
        st.lists(octets, min_size=4, max_size=4),
        st.none() | st.integers(0, 65_535),
    ),
    "PATH": st.lists(
        st.from_regex(r"[A-Za-z0-9_.\-]{1,10}", fullmatch=True), min_size=2, max_size=5
    ).map(lambda parts: "/" + "/".join(parts)),
    "NUM": st.integers(-(10**12), 10**12).map(str)
    | st.floats(0, 1e9, allow_nan=False).map(lambda f: f"{f:.3f}"),
}

# A message skeleton: fixed words and slots for values, e.g. ["Deleting", "block", BLK].
skeletons = st.lists(
    st.tuples(st.just("word"), words) | st.tuples(st.just("slot"), st.sampled_from(sorted(values))),
    min_size=1,
    max_size=12,
)


def fill(draw: st.DrawFn, skeleton: list[tuple[str, str]]) -> str:
    return " ".join(draw(values[x]) if kind == "slot" else x for kind, x in skeleton)


@st.composite
def messages(draw: st.DrawFn) -> str:
    return fill(draw, draw(skeletons))


@st.composite
def same_event_twice(draw: st.DrawFn) -> tuple[str, str]:
    """Two messages of one kind of event: same words, independently drawn values."""
    skeleton = draw(skeletons)
    return fill(draw, skeleton), fill(draw, skeleton)


@settings(max_examples=3000)  # masking takes microseconds; 3000 examples take ~1.5 s
@given(mask_text)
@example("/+0/0")  # found by Hypothesis: masked to "/<NUM>/<NUM>", then to "<PATH>"
def test_masking_is_idempotent(text: str) -> None:
    # A masked message has nothing left to mask. If masking again changes it, two
    # messages that differ only in a value can end up with different masked forms.
    parser = TemplateParser()
    once = parser.mask(text)
    assert parser.mask(once) == once


@given(free_text | messages())
def test_masking_real_looking_messages_is_idempotent(text: str) -> None:
    parser = TemplateParser()
    once = parser.mask(text)
    assert parser.mask(once) == once


@given(mask_text | free_text | messages())
def test_no_standalone_number_survives_masking(text: str) -> None:
    assert NUMBER.search(TemplateParser().mask(text)) is None


@given(same_event_twice())
def test_messages_that_differ_only_in_values_get_one_template(pair: tuple[str, str]) -> None:
    first, second = pair
    parser = TemplateParser()
    assert parser.mask(first) == parser.mask(second)
    assert parser.add(first) == parser.add(second)
    assert len(parser.templates()) == 1


@settings(max_examples=100)  # each example builds a Drain tree: the slow part of this file
@given(st.lists(messages(), min_size=1, max_size=10), st.lists(messages(), max_size=10))
def test_match_never_learns(learned: list[str], probes: list[str]) -> None:
    parser = TemplateParser()
    for message in learned:
        parser.add(message)
    before = parser.templates()
    for message in probes:
        parser.match(message)
    assert parser.templates() == before


@settings(max_examples=100)
@given(st.lists(messages(), max_size=15))
def test_same_input_gives_same_templates(stream: list[str]) -> None:
    # The pipeline and the live ingestor must agree on template IDs for the same log.
    a, b = TemplateParser(), TemplateParser()
    assert [a.add(m) for m in stream] == [b.add(m) for m in stream]
    assert a.templates() == b.templates()


@given(
    st.from_regex(r"[0-9]{6}", fullmatch=True),
    st.from_regex(r"[0-9]{6}", fullmatch=True),
    st.integers(0, 2**31),
    st.from_regex(r"[A-Z]{1,8}", fullmatch=True),
    st.from_regex(r"[A-Za-z0-9_.$\-]{1,40}", fullmatch=True),
    st.text(st.characters(exclude_characters="\r\n"), max_size=80),
)
def test_parse_line_round_trips(
    date: str, time: str, pid: int, level: str, component: str, content: str
) -> None:
    line = parse_line(f"{date} {time} {pid} {level} {component}: {content}\n")
    assert line is not None
    assert (line.timestamp, line.pid, line.level, line.component, line.content) == (
        date + time,
        pid,
        level,
        component,
        content,
    )


@given(st.lists(st.integers(-(2**63), 2**63 - 1), max_size=10), st.lists(words, max_size=10))
def test_block_ids_are_distinct_in_order_of_first_mention(
    blocks: list[int], filler: list[str]
) -> None:
    ids = [f"blk_{n}" for n in blocks]
    content = " ".join(ids + filler)
    assert block_ids(content) == list(dict.fromkeys(ids))
