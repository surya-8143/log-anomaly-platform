"""Calling chaos-controller (controller.py): with FAULT_TOKEN on every call, and a
ControllerError, with the status the API answers, for every failure."""

from collections.abc import Iterator

import httpx
import pytest
from pydantic import SecretStr

from api_testing import FAULT_TOKEN, SCENARIOS, FakeController
from platform_api.controller import Controller, ControllerError


@pytest.fixture
def fake() -> FakeController:
    return FakeController()


@pytest.fixture
def controller(fake: FakeController) -> Iterator[Controller]:
    controller = Controller("http://chaos.test", SecretStr(FAULT_TOKEN), transport=fake.transport())
    yield controller
    controller.close()


def test_it_lists_starts_and_stops_with_the_token(
    fake: FakeController, controller: Controller
) -> None:
    assert controller.scenarios() == SCENARIOS
    started = controller.start("slow_payments", 30)
    assert (started["id"], started["scenario"], started["duration_s"]) == (1, "slow_payments", 30)
    assert controller.start("db_outage", None)["duration_s"] == 60  # its own
    assert fake.started == [
        {"scenario": "slow_payments", "duration_s": 30},
        {"scenario": "db_outage"},
    ]
    assert controller.stop(2)["status"] == "stopped"
    assert fake.stopped == [2]


def test_without_a_token_it_asks_nothing() -> None:
    fake = FakeController()
    controller = Controller("http://chaos.test", None, transport=fake.transport())
    with pytest.raises(ControllerError) as failed:
        controller.start("db_outage", None)
    assert (failed.value.status, failed.value.message) == (503, "chaos is not set up here")
    assert fake.started == []


def test_a_wrong_token_is_the_platforms_problem_not_the_users(fake: FakeController) -> None:
    controller = Controller(
        "http://chaos.test", SecretStr("not the token"), transport=fake.transport()
    )
    with pytest.raises(ControllerError) as failed:
        controller.scenarios()
    assert (failed.value.status, failed.value.message) == (
        503,
        "chaos controller refused the API's token",
    )


def test_a_controller_down_is_a_503_whose_details_stay_in_the_log(
    fake: FakeController, controller: Controller
) -> None:
    fake.down = True
    with pytest.raises(ControllerError) as failed:
        controller.start("db_outage", None)
    assert (failed.value.status, failed.value.message) == (503, "chaos controller not reachable")
    assert "connection refused" in failed.value.reason


@pytest.mark.parametrize(
    ("answer", "status"),
    [
        ((400, "unknown_scenario"), 422),
        ((404, "not_found"), 404),
        ((409, "busy"), 409),
        ((502, "target_failed"), 502),
        ((500, "oops"), 502),
        ((599, "odd"), 502),
    ],
)
def test_the_controllers_refusals_are_passed_on_with_its_words(
    fake: FakeController, controller: Controller, answer: tuple[int, str], status: int
) -> None:
    fake.refuse = answer
    with pytest.raises(ControllerError) as failed:
        controller.start("db_outage", None)
    assert (failed.value.status, failed.value.message) == (status, f"{answer[1]}, as asked")


@pytest.mark.parametrize(
    "answer",
    [
        httpx.Response(201, text="<html>a proxy's page</html>"),
        httpx.Response(201, json={"scenario": "db_outage"}),  # no id
        httpx.Response(201, json=[1, 2]),
    ],
)
def test_an_answer_that_is_no_fault_is_a_502(answer: httpx.Response) -> None:
    controller = Controller(
        "http://chaos.test", SecretStr(FAULT_TOKEN), transport=httpx.MockTransport(lambda _: answer)
    )
    with pytest.raises(ControllerError) as failed:
        controller.start("db_outage", None)
    assert failed.value.status == 502
    controller.close()
