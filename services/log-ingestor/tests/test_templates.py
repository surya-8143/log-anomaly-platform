"""Templates found by the shared parser, and the parser's state handed over for storing."""

from log_ingestor.templates import Templates

# Ten words, one of which varies: similar enough (9/10) for Drain to merge them.
LONG = "cache refresh for region {} took longer than the configured limit"


def test_messages_that_differ_in_numbers_share_a_template() -> None:
    templates = Templates()

    first = templates.parse("payment of 10 cents declined")
    second = templates.parse("payment of 20 cents declined")

    assert first == second
    assert templates.texts()[first] == "payment of <NUM> cents declined"


def test_new_templates_are_reported_once() -> None:
    templates = Templates()
    paid = templates.parse("order paid")
    failed = templates.parse("order payment failed")

    assert templates.new_ids() == sorted([paid, failed])
    templates.parse("order paid")
    assert templates.new_ids() == []


def test_a_template_text_can_change_but_its_id_does_not() -> None:
    templates = Templates()
    first = templates.parse(LONG.format("north"))
    assert templates.texts()[first] == LONG.format("north")

    second = templates.parse(LONG.format("south"))

    assert second == first
    assert templates.texts()[first] == LONG.format("<*>")
    assert templates.new_ids() == [first]  # changed, not new


def test_the_state_is_handed_over_only_when_it_changed() -> None:
    templates = Templates()
    templates.parse("order paid")
    assert templates.take_state() is not None  # a new template
    assert templates.take_state() is None  # taken already

    templates.parse("order paid")  # nothing new learnt
    assert templates.take_state() is None


def test_a_parser_started_from_a_stored_state_knows_its_templates() -> None:
    before = Templates()
    ids = [before.parse(text) for text in ("order paid", LONG.format("north"))]
    before.parse(LONG.format("south"))
    state = before.take_state()
    assert state is not None

    after = Templates(state)

    assert after.texts() == before.texts()
    assert after.new_ids() == []  # known from the state, not new
    assert after.parse("order paid") == ids[0]
    assert after.parse(LONG.format("east")) == ids[1]
    assert after.new_ids() == []
    assert after.parse("order shipped") not in ids  # and it goes on learning
