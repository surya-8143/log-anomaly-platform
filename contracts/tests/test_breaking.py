"""The OpenAPI breaking-change check (contracts/breaking.py, ADR 0079), with the real oasdiff
image on small documents made for each rule of the policy: what breaks a client fails,
what adds to the API passes, and a route goes away only after its deprecation's sunset,
or as a change the pull request accepts in contracts/openapi-accepted.md."""

from __future__ import annotations

import json
import subprocess
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from fastapi import FastAPI
from pydantic import Field, create_model

import breaking
from breaking import ACCEPTED, DEPRECATION_DAYS, DOCUMENT, ROOT, Verdict, check, newly_accepted

pytestmark = [pytest.mark.contract, pytest.mark.usefixtures("docker")]

THINGS = "/api/things"
ONE = "/api/things/{thing_id}"


def day(offset: int) -> str:
    """A date `offset` days from today (oasdiff's own clock is UTC too)."""
    return (datetime.now(UTC) + timedelta(days=offset)).date().isoformat()


def route(
    *,
    fields: tuple[str, ...] = ("id", "name"),
    query: dict[str, bool] | None = None,  # parameter name: required
    deprecated: bool = False,
    sunset: str | None = None,
) -> dict[str, Any]:
    """A GET whose 200 answer has `fields`, all required."""
    operation: dict[str, Any] = {
        "parameters": [
            {"name": name, "in": "query", "required": required, "schema": {"type": "string"}}
            for name, required in (query or {}).items()
        ],
        "responses": {
            "200": {
                "description": "OK",
                "content": {
                    "application/json": {
                        "schema": {
                            "type": "object",
                            "properties": {name: {"type": "string"} for name in fields},
                            "required": list(fields),
                        }
                    }
                },
            }
        },
    }
    if deprecated:
        operation["deprecated"] = True
    if sunset is not None:
        operation["x-sunset"] = sunset
    return {"get": operation}


def document(**paths: dict[str, Any]) -> str:
    """An OpenAPI 3.1 document, as FastAPI writes them; paths by keyword (THINGS, ONE)."""
    return json.dumps(
        {
            "openapi": "3.1.0",
            "info": {"title": "made up", "version": "0.1.0"},
            "paths": paths,
        }
    )


def api(*, things: dict[str, Any] | None = None, one: dict[str, Any] | None = None) -> str:
    paths = {THINGS: things, ONE: one}
    return document(**{path: ops for path, ops in paths.items() if ops is not None})


BASE = api(things=route(), one=route())


# ---------------------------------------------------------------- what passes, what fails


def test_the_same_document_does_not_break_anything() -> None:
    verdict = check(BASE, BASE)

    assert verdict == Verdict(breaking=False, report="No changes detected")


def test_a_new_route_an_optional_parameter_and_a_new_field_do_not() -> None:
    added = document(
        **{
            THINGS: route(fields=("id", "name", "colour"), query={"colour": False}),
            ONE: route(),
            "/api/more": route(),
        }
    )

    assert not check(BASE, added).breaking


@pytest.mark.parametrize(
    ("revision", "rule"),
    [
        (api(things=route()), "api-path-removed-without-deprecation"),
        (api(things=route(fields=("id",)), one=route()), "response-required-property-removed"),
        (api(things=route(query={"colour": True}), one=route()), "new-required-request-parameter"),
    ],
    ids=["a route removed", "an answer's field removed", "a new required parameter"],
)
def test_what_breaks_a_client_fails(revision: str, rule: str) -> None:
    verdict = check(BASE, revision)

    assert verdict.breaking
    assert f"[{rule}]" in verdict.report


def test_a_warning_alone_passes() -> None:
    """An optional parameter removed: FastAPI ignores a query parameter it does not know,
    so a client still sending it still gets its answer."""
    with_colour = api(things=route(query={"colour": False}), one=route())

    verdict = check(with_colour, BASE)

    assert not verdict.breaking
    assert "[request-parameter-removed]" in verdict.report


# ---------------------------------------------------------------- deprecate, then remove


def test_a_route_is_deprecated_with_its_sunset_at_least_a_week_ahead() -> None:
    later = api(things=route(), one=route(deprecated=True, sunset=day(DEPRECATION_DAYS + 23)))
    too_soon = api(things=route(), one=route(deprecated=True, sunset=day(DEPRECATION_DAYS - 5)))
    no_date = api(things=route(), one=route(deprecated=True))

    assert not check(BASE, later).breaking
    assert "[api-sunset-date-too-small]" in check(BASE, too_soon).report
    assert "[api-deprecated-sunset-missing]" in check(BASE, no_date).report


def test_a_deprecated_route_goes_only_after_its_sunset() -> None:
    gone = api(things=route())
    waiting = api(things=route(), one=route(deprecated=True, sunset=day(10)))
    over = api(things=route(), one=route(deprecated=True, sunset=day(-1)))

    assert "[api-path-removed-before-sunset]" in check(waiting, gone).report
    assert not check(over, gone).breaking


# ---------------------------------------------------------------- accepted as it is


def test_a_change_the_pull_request_accepts_passes_and_no_other() -> None:
    gone = api(things=route())
    accepted = f"- {day(0)} GET {ONE} api path removed without deprecation: no client used it\n"
    elsewhere = f"- {day(0)} GET /api/other api path removed without deprecation\n"

    assert not check(BASE, gone, accepted).breaking
    assert check(BASE, gone, elsewhere).breaking


def test_an_accepted_line_is_the_reports_words() -> None:
    """The method, the path and the change as the report words them, with text around."""
    narrower = api(things=route(fields=("id",)), one=route())
    report = check(BASE, narrower).report
    words = "removed the required property `name` from the response with the `200` status"
    assert words in report

    assert not check(BASE, narrower, f"- {day(0)} GET {THINGS} {words} (#103: unused)\n").breaking


def test_only_the_lines_a_pull_request_adds_are_accepted() -> None:
    before = "# Accepted\n\n- 2026-12-01 GET /api/old api path removed without deprecation\n"
    now = before + "- 2026-12-24 GET /api/new api path removed without deprecation\n\n"

    assert newly_accepted(before, now) == (
        "- 2026-12-24 GET /api/new api path removed without deprecation\n"
    )
    assert newly_accepted(None, "a\n\nb\n") == "a\nb\n"
    assert newly_accepted(before, before) == ""


# ---------------------------------------------------------------- the API's own document


def test_the_apis_document_against_itself_and_with_a_route_less() -> None:
    """FastAPI's own output (contracts/openapi.json) reads, and a route removed from it is
    caught."""
    text = (ROOT / "contracts" / "openapi.json").read_text(encoding="utf-8")
    fewer = json.loads(text)
    del fewer["paths"]["/api/templates"]

    assert not check(text, text).breaking
    verdict = check(text, json.dumps(fewer))
    assert verdict.breaking
    assert "GET /api/templates" in verdict.report


# ---------------------------------------------------------------- the way, in FastAPI


def fastapi_document(*, sunset: str | None, removed: bool = False) -> str:
    """An app with a route and an answer's field, deprecated as ADR 0079 says (`sunset`), or
    `removed`: the route with `deprecated` and `openapi_extra`, the field with Pydantic's
    `deprecated` and `json_schema_extra`."""
    deprecation: dict[str, Any] = {} if sunset is None else {"deprecated": True}
    field: dict[str, Any] = {} if sunset is None else {"json_schema_extra": {"x-sunset": sunset}}
    route: dict[str, Any] = {} if sunset is None else {"openapi_extra": {"x-sunset": sunset}}
    fields: dict[str, Any] = {"id": (str, ...)}
    if not removed:
        fields["colour"] = (str, Field(**deprecation, **field))
    thing = create_model("Thing", **fields)
    app = FastAPI(title="made up", version="0.1.0")
    app.get("/api/things", response_model=thing)(lambda: None)
    if not removed:
        app.get("/api/old", response_model=thing, **deprecation, **route)(lambda: None)
    return json.dumps(app.openapi())


def test_the_way_to_deprecate_works_with_fastapis_document() -> None:
    first, ahead = fastapi_document(sunset=None), fastapi_document(sunset=day(30))
    over = fastapi_document(sunset=day(-1))

    assert not check(first, ahead).breaking  # 1. deprecated, a sunset a month ahead
    early = check(ahead, fastapi_document(sunset=day(30), removed=True)).report
    assert "[api-path-removed-before-sunset]" in early
    assert "[response-required-property-removed-before-sunset]" in early
    assert not check(over, fastapi_document(sunset=day(-1), removed=True)).breaking  # 2. after it


# ---------------------------------------------------------------- the command, with git


def git(repo: Path, *args: str) -> None:
    subprocess.run(  # noqa: S603 (a fixed program; arguments made here)
        [
            breaking.program("git"),
            "-c",
            "user.name=test",
            "-c",
            "user.email=t@example.invalid",
            *args,
        ],
        cwd=repo,
        check=True,
        capture_output=True,
    )


def test_the_command_compares_with_the_base_and_its_accepted_lines(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """In a repository of its own: a base commit, then a working copy that removes a
    route. A line the base already had does not excuse it; one the change adds does."""
    old = f"- 2026-12-01 GET {ONE} api path removed without deprecation\n"
    (tmp_path / "contracts").mkdir()
    (tmp_path / DOCUMENT).write_text(BASE, encoding="utf-8")
    (tmp_path / ACCEPTED).write_text(f"# Accepted\n\n{old}", encoding="utf-8")
    git(tmp_path, "init", "-q", "-b", "main")
    git(tmp_path, "add", ".")
    git(tmp_path, "commit", "-q", "-m", "base")
    monkeypatch.setattr(breaking, "ROOT", tmp_path)

    (tmp_path / DOCUMENT).write_text(api(things=route()), encoding="utf-8")
    assert breaking.main(["--base", "main"]) == 1  # the base's own line is not this change's

    new = f"- {day(0)} GET {ONE} api path removed without deprecation (accepted here)\n"
    with (tmp_path / ACCEPTED).open("a", encoding="utf-8") as accepted:
        accepted.write(new)
    assert breaking.main(["--base", "main"]) == 0


# ---------------------------------------------------------------- when it cannot compare
def test_a_document_oasdiff_cannot_read_stops_the_check() -> None:
    """Never a pass: a check that could not look must not say that nothing broke."""
    with pytest.raises(SystemExit, match="oasdiff did not run"):
        check(BASE, "openapi: [this is not a document")


def test_a_base_without_the_document_has_nothing_to_compare(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    (tmp_path / "README.md").write_text("before the API", encoding="utf-8")
    git(tmp_path, "init", "-q", "-b", "main")
    git(tmp_path, "add", ".")
    git(tmp_path, "commit", "-q", "-m", "base")
    monkeypatch.setattr(breaking, "ROOT", tmp_path)
    assert breaking.main(["--base", "main"]) == 0
    assert "nothing to compare with" in capsys.readouterr().out
    # A base git does not have is a mistake, not a base without the document.
    with pytest.raises(SystemExit, match="git cannot read"):
        breaking.main(["--base", "no-such-branch"])


def test_a_program_that_is_missing_is_named() -> None:
    with pytest.raises(SystemExit, match="this check needs no-such-program"):
        breaking.program("no-such-program")
