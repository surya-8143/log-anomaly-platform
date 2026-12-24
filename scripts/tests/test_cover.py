"""The coverage gates (scripts/cover.py, ADR 0080), on reports made for each rule: a
component is judged by its own tests, on every measure its tool has, and one with no
report fails. And that every component of this repository is measured."""

from __future__ import annotations

import json
import tomllib
from collections.abc import Callable
from pathlib import Path

import pytest
from coverage import CoverageData

import cover
from cover import ROOT, Component, check, components, measure

PYTHON = Component("services/a", "Python", "services/a/src/a")
TYPESCRIPT = Component("dashboard", "TypeScript", "dashboard/src")
GO = Component("services/pay", "Go", "")

# Ten lines, all statements.
MODULE = "".join(f"line_{n} = {n}\n" for n in range(1, 11))


@pytest.fixture
def repo(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """An empty repository in the script's place, with component a's one module."""
    (tmp_path / "pyproject.toml").write_text(
        '[tool.coverage.run]\n[tool.pytest.ini_options]\ntestpaths = ["services", "deploy"]\n',
        encoding="utf-8",
    )
    module = tmp_path / PYTHON.source / "module.py"
    module.parent.mkdir(parents=True)
    module.write_text(MODULE, encoding="utf-8")
    monkeypatch.setattr(cover, "ROOT", tmp_path)
    return tmp_path


def python_ran(repo: Path, lines: dict[str, list[int]]) -> None:
    """The report of a run: the module's lines, by the test that ran them ("": on import)."""
    data = CoverageData(str(repo / ".coverage"))
    for context, numbers in lines.items():
        data.set_context(context)
        data.add_lines({str(repo / PYTHON.source / "module.py"): numbers})
    data.write()


def typescript_ran(repo: Path, **covered: int) -> None:
    """Vitest's summary: how many of 100 of each measure ran (90 unless given)."""
    report = repo / "dashboard/coverage/coverage-summary.json"
    report.parent.mkdir(parents=True, exist_ok=True)
    total = {
        what: {"total": 100, "covered": covered.get(what, 90)}
        for what in ("lines", "statements", "functions", "branches")
    }
    report.write_text(json.dumps({"total": total}), encoding="utf-8")


def go_ran(repo: Path, *blocks: str) -> None:
    profile = repo / "services/pay/coverage/cover.out"
    profile.parent.mkdir(parents=True, exist_ok=True)
    profile.write_text("\n".join(["mode: set", *blocks, ""]), encoding="utf-8")


# ---------------------------------------------------------------- what is measured
def test_every_component_of_the_repository_is_measured() -> None:
    """A new package, workspace or module without a gate fails here."""
    listed = {(c.language, c.source or c.folder) for c in components()}
    packages = {
        ("Python", init.parent.relative_to(ROOT).as_posix())
        for pattern in ("libs/*/src/*", "services/*/src/*", "ml/src/*")
        for init in ROOT.glob(f"{pattern}/__init__.py")
    }
    folders = {("Python", "contracts"), ("Python", "scripts")}
    modules = {("Go", mod.parent.relative_to(ROOT).as_posix()) for mod in ROOT.glob("*/*/go.mod")}
    vitest = {
        ("TypeScript", f"{config.parent.relative_to(ROOT).as_posix()}/src")
        for pattern in ("*/vite*.config.ts", "services/*/vite*.config.ts")
        for config in ROOT.glob(pattern)
    } - {("TypeScript", "contracts/src")}  # types only: nothing to run
    assert listed == packages | folders | modules | vitest
    assert len({c.name for c in components()}) == len(components())  # names say which


def test_no_source_is_left_out_but_the_generator() -> None:
    settings = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))
    assert settings["tool"]["coverage"]["run"]["omit"] == ["contracts/generate.py"]


# ---------------------------------------------------------------- each language's report
def test_a_python_component_is_judged_by_its_own_tests(repo: Path) -> None:
    python_ran(
        repo,
        {
            "": [1, 2],  # as it was imported
            "services/a/tests/test_a.py::test_one|run": [2, 3, 4],
            "services/a/tests/test_a.py::test_one|setup": [5],
            "services/ab/tests/test_ab.py::test_two|run": [6, 7, 8, 9, 10],  # another's
        },
    )
    assert measure(PYTHON).percents == {"lines and branches": 50.0}


def test_a_python_component_whose_tests_did_not_run_fails(repo: Path) -> None:
    python_ran(repo, {"": [1], "services/ab/tests/test_ab.py::test_two|run": list(range(1, 11))})
    assert measure(PYTHON).problem == "none of its tests ran"
    assert not measure(PYTHON).passed


def test_typescript_has_a_floor_for_lines_statements_and_branches(repo: Path) -> None:
    typescript_ran(repo, functions=10)
    assert measure(TYPESCRIPT).percents == {"lines": 90.0, "statements": 90.0, "branches": 90.0}
    assert measure(TYPESCRIPT).passed
    for what in ("lines", "statements", "branches"):
        typescript_ran(repo, **{what: 80})
        assert measure(TYPESCRIPT).passed
        typescript_ran(repo, **{what: 79})
        assert not measure(TYPESCRIPT).passed


def test_go_counts_each_blocks_statements_once(repo: Path) -> None:
    go_ran(
        repo,
        "example.com/pay/main.go:10.2,12.3 6 1",
        "example.com/pay/main.go:10.2,12.3 6 0",  # another package's tests did not run it
        "example.com/pay/main.go:14.2,15.3 2 40",
        "example.com/pay/run.go:3.20,5.2 2 0",
    )
    assert measure(GO).percents == {"statements": 80.0}
    assert measure(GO).passed


@pytest.mark.usefixtures("repo")
@pytest.mark.parametrize("component", [PYTHON, TYPESCRIPT, GO], ids=lambda c: c.language)
def test_no_report_fails(component: Component) -> None:
    assert measure(component).problem == "no report"
    assert not measure(component).passed


# ---------------------------------------------------------------- the gate
def test_the_gate_names_each_component_and_fails_for_one_below(
    repo: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    typescript_ran(repo)
    go_ran(repo, "example.com/pay/main.go:1.1,2.2 7999 1", "example.com/pay/main.go:3.1,4.2 2001 0")
    assert not check([TYPESCRIPT, GO])
    printed = capsys.readouterr().out
    assert "ok   dashboard  floor 80 %: 90.0 % lines, 90.0 % statements, 90.0 % branches" in printed
    assert "FAIL pay        floor 80 %: 79.9 % statements" in printed  # 79.99, not "80.0"
    assert "not measured: pay." in printed
    assert check([TYPESCRIPT])


Calls = list[tuple[str, ...]]


@pytest.fixture
def ran(repo: Path, monkeypatch: pytest.MonkeyPatch) -> Callable[..., Calls]:
    """Puts three components in the script's place, and its programs' exit codes: given by
    a word of the command, else 0. Returns the commands it ran, as they come."""

    def with_codes(**codes: int) -> Calls:
        calls: Calls = []

        def call(program: str, *args: str, cwd: Path) -> int:
            assert cwd.is_relative_to(repo)
            command = (Path(program).stem, *args)
            calls.append(command)
            return next((code for word, code in codes.items() if word in command), 0)

        monkeypatch.setattr(cover, "call", call)
        monkeypatch.setattr(cover, "components", lambda: [PYTHON, TYPESCRIPT, GO])
        (repo / "services/pay").mkdir(parents=True, exist_ok=True)
        return calls

    return with_codes


def test_run_goes_from_the_quickest_layer_to_the_slowest(ran: Callable[..., Calls]) -> None:
    calls = ran()
    assert cover.main(["run"]) == 1  # these programs write no report
    layers = [call[call.index("-m", 3) + 1] if "pytest" in call else call[0] for call in calls]
    assert layers == ["unit", "npm", "go", "npm", "integration", "contract"]


@pytest.mark.parametrize("layer", ["unit", "integration", "contract"])
def test_run_stops_at_the_first_layer_that_fails(
    ran: Callable[..., Calls], layer: str, capsys: pytest.CaptureFixture[str]
) -> None:
    calls = ran(**{layer: 2})
    assert cover.main(["run"]) == 2
    assert layer in calls[-1]
    assert "were not checked" in capsys.readouterr().out


@pytest.mark.parametrize("program", ["dashboard", "-coverprofile=coverage/cover.out"])
def test_run_stops_when_vitest_or_go_fails(ran: Callable[..., Calls], program: str) -> None:
    calls = ran(**{program: 1})
    assert cover.main(["run"]) == 1
    assert program in calls[-1]


def test_run_takes_components_and_those_alone(ran: Callable[..., Calls]) -> None:
    """A layer they have no test in (pytest's exit code 5) is not a failure."""
    calls = ran(pytest=5)
    cover.main(["run", "a"])
    assert [call[-1] for call in calls] == ["services/a"] * 3
    assert all("--cov" in call for call in calls)


def test_run_takes_a_folder_of_tests_with_nothing_to_measure(
    ran: Callable[..., Calls], capsys: pytest.CaptureFixture[str]
) -> None:
    """deploy/: its tests must pass, and it has no floor. The others are not run for it."""
    calls = ran()
    assert cover.main(["run", "deploy"]) == 0
    assert [call[-1] for call in calls] == ["deploy"] * 3
    assert "Nothing here is measured" in capsys.readouterr().out
    assert cover.main(["run", "deploy", "a"]) == 1  # a wrote no report
    assert calls[-1][-2:] == ("deploy", "services/a")


def test_naming_every_component_is_a_run_of_everything(ran: Callable[..., Calls]) -> None:
    calls = ran()
    cover.main(["run"])
    whole = list(calls)
    calls.clear()
    cover.main(["run", "deploy", "a", "dashboard", "pay"])
    assert calls == whole


def test_the_contracts_types_are_tested_with_the_contracts(
    ran: Callable[..., Calls], monkeypatch: pytest.MonkeyPatch
) -> None:
    contracts = Component("contracts", "Python", "contracts")
    calls = ran()
    monkeypatch.setattr(cover, "components", lambda: [PYTHON, contracts])
    cover.main(["run", "a"])
    assert not any("npm" in call for call in calls)
    cover.main(["run", "contracts"])
    assert ("npm", "test", "-w", "contracts") in calls


def test_the_gates_are_a_table_on_the_runs_page(
    repo: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    page = tmp_path / "summary.md"
    page.write_text("what another step wrote\n", encoding="utf-8")
    monkeypatch.setenv("GITHUB_STEP_SUMMARY", str(page))
    typescript_ran(repo, branches=79)
    assert not check([TYPESCRIPT, GO])
    written = page.read_text(encoding="utf-8")
    assert written.startswith("what another step wrote\n")
    assert (
        "| dashboard | 90.0 % lines, 90.0 % statements, 79.0 % branches | 80 % |"
        " **below its floor** |\n| pay | no report | 80 % | **below its floor** |\n"
    ) in written


def test_run_never_reads_an_earlier_runs_reports(repo: Path, ran: Callable[..., Calls]) -> None:
    python_ran(repo, {"services/a/tests/test_a.py::test_one|run": list(range(1, 11))})
    typescript_ran(repo)
    go_ran(repo, "example.com/pay/main.go:1.1,2.2 1 1")
    ran()
    assert cover.main(["check"]) == 0
    assert cover.main(["run"]) == 1  # the tests "passed", and wrote nothing
    assert cover.main(["check"]) == 1


def test_a_run_of_one_component_shows_what_its_tests_leave_out(
    repo: Path, ran: Callable[..., Calls], capsys: pytest.CaptureFixture[str]
) -> None:
    ran()
    python_ran(repo, {"services/a/tests/test_a.py::test_one|run": list(range(1, 10))})
    go_ran(repo, "example.com/pay/main.go:1.1,2.2 1 1")
    cover.show_missing([PYTHON, TYPESCRIPT, GO])
    assert "90%" in capsys.readouterr().out
    assert (repo / "services/a/coverage/index.html").exists()


def test_an_unknown_component_is_refused(capsys: pytest.CaptureFixture[str]) -> None:
    with pytest.raises(SystemExit):
        cover.main(["check", "detectr"])
    assert "no component detectr; there are" in capsys.readouterr().err


def test_a_program_that_is_missing_is_named(tmp_path: Path) -> None:
    with pytest.raises(SystemExit, match="this needs no-such-program"):
        cover.call("no-such-program", cwd=tmp_path)
