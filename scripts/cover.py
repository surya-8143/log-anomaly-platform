"""The coverage gates (ADR 0080): what each component's own tests run of it, against its
language's floor. A floor catches a component left without tests, or a large addition
without any; it is not a target, and what the tests leave out is still read (ADR 0022).

    python scripts/cover.py run [component ...]    its tests with coverage, then the gate
    python scripts/cover.py check [component ...]  the gate, on the reports there are
    python scripts/cover.py erase                  remove the reports

`run` goes from the quickest tests to the slowest (docs/testing.md) and stops at the first
layer that fails: the unit tests of every language, then Python's integration tests, then
its contract tests. With no component it runs everything but the end-to-end tests. CI names
the components that a pull request can affect (scripts/affected.py, ADR 0081).
"""

from __future__ import annotations

import argparse
import io
import json
import os
import re
import shutil
import subprocess
import sys
import tomllib
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path

import coverage

ROOT = Path(__file__).resolve().parent.parent
FLOORS = {"Python": 85.0, "TypeScript": 80.0, "Go": 80.0}  # percent; each measure of each tool
LAYERS = ("unit", "integration", "contract")  # the markers the root conftest.py gives
NO_TESTS = 5  # pytest's exit code when a component has none in a layer


@dataclass(frozen=True)
class Component:
    folder: str  # from the repo's root
    language: str
    source: str  # Python: the folder measured, or "" when it has tests and no code of its own

    @property
    def name(self) -> str:
        return self.folder.rsplit("/", 1)[-1]


@dataclass(frozen=True)
class Measured:
    component: Component
    percents: dict[str, float]  # by what the tool counts
    problem: str | None = None  # why there is nothing to compare: that fails too

    @property
    def passed(self) -> bool:
        floor = FLOORS[self.component.language]
        return self.problem is None and all(p >= floor for p in self.percents.values())


def components() -> list[Component]:
    """What is measured: pyproject.toml's coverage sources, the npm workspaces with a src/
    folder and tests, and the Go modules."""
    settings = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))
    python = [
        Component(source.split("/src/")[0], "Python", source)
        for source in settings["tool"]["coverage"]["run"]["source"]
    ]
    workspaces = json.loads((ROOT / "package.json").read_text(encoding="utf-8"))["workspaces"]
    typescript = [
        Component(folder, "TypeScript", f"{folder}/src")
        for folder in workspaces
        if has_tests(folder) and (ROOT / folder / "src").is_dir()
    ]
    go = [
        Component(module.parent.relative_to(ROOT).as_posix(), "Go", "")
        for module in sorted(ROOT.glob("services/*/go.mod"))
    ]
    return [*python, *typescript, *go]


def unmeasured(measured: Sequence[Component]) -> list[Component]:
    """pytest's folders that are no component's: deploy/, whose tests check configuration."""
    settings = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))
    return [
        Component(folder, "Python", "")
        for folder in settings["tool"]["pytest"]["ini_options"]["testpaths"]
        if not any(f"{component.folder}/".startswith(f"{folder}/") for component in measured)
    ]


def has_tests(workspace: str) -> bool:
    package = json.loads((ROOT / workspace / "package.json").read_text(encoding="utf-8"))
    return "test" in package.get("scripts", {})


# ---------------------------------------------------------------- the reports
def python_data() -> Path:
    return ROOT / ".coverage"


def typescript_report(component: Component) -> Path:
    return ROOT / component.folder / "coverage" / "coverage-summary.json"


def go_profile(component: Component) -> Path:
    return ROOT / component.folder / "coverage" / "cover.out"


def erase(chosen: Sequence[Component]) -> None:
    """Removes the reports, so that none from an earlier run can pass for this one's."""
    for component in chosen:
        if component.language == "Python":
            python_data().unlink(missing_ok=True)
        elif component.language == "TypeScript":
            typescript_report(component).unlink(missing_ok=True)
        else:
            go_profile(component).unlink(missing_ok=True)


# ---------------------------------------------------------------- measuring
def measure(component: Component) -> Measured:
    if component.language == "Python":
        return measure_python(component)
    if component.language == "TypeScript":
        return measure_typescript(component)
    return measure_go(component)


def own_tests(component: Component) -> list[str]:
    """The contexts that count, as patterns: the component's own tests (pytest-cov names
    each by its path), and what runs before any test, as a module is imported. Another
    component's tests run its code too (platform-api's run every service's migrations),
    but they do not check it."""
    return ["^$", f"^{re.escape(component.folder)}/"]


def loaded() -> coverage.Coverage:
    data = coverage.Coverage(
        data_file=str(python_data()), config_file=str(ROOT / "pyproject.toml"), messages=False
    )
    data.load()
    return data


def measure_python(component: Component, words: io.StringIO | None = None) -> Measured:
    if not python_data().exists():
        return Measured(component, {}, "no report")
    data = loaded()
    contexts = data.get_data().measured_contexts()
    if not any(context.startswith(f"{component.folder}/") for context in contexts):
        return Measured(component, {}, "none of its tests ran")
    percent = data.report(
        include=[str(ROOT / component.source / "*")],
        contexts=own_tests(component),
        file=words or io.StringIO(),
    )
    return Measured(component, {"lines and branches": percent})


def measure_typescript(component: Component) -> Measured:
    report = typescript_report(component)
    if not report.exists():
        return Measured(component, {}, "no report")
    total = json.loads(report.read_text(encoding="utf-8"))["total"]
    return Measured(
        component,
        {
            what: percent(total[what]["covered"], total[what]["total"])
            for what in ("lines", "statements", "branches")
        },
    )


BLOCK = re.compile(r"^(?P<where>\S+:[\d.]+,[\d.]+) (?P<statements>\d+) (?P<runs>\d+)$")


def measure_go(component: Component) -> Measured:
    """From Go's profile: a line a block, with its statements and how often it ran. A block
    can have a line for each package whose tests saw it."""
    profile = go_profile(component)
    if not profile.exists():
        return Measured(component, {}, "no report")
    statements: dict[str, int] = {}
    ran: set[str] = set()
    for line in profile.read_text(encoding="utf-8").splitlines():
        if block := BLOCK.match(line):
            statements[block["where"]] = int(block["statements"])
            if int(block["runs"]) > 0:
                ran.add(block["where"])
    covered = sum(statements[where] for where in ran)
    return Measured(component, {"statements": percent(covered, sum(statements.values()))})


def percent(covered: int, total: int) -> float:
    return 100.0 if total == 0 else 100 * covered / total


# ---------------------------------------------------------------- the gate
def check(chosen: Sequence[Component]) -> bool:
    """Prints each component against its floor; whether they all pass."""
    results = [measure(component) for component in chosen]
    if not results:
        print("Nothing here is measured.")
        return True
    width = max(len(result.component.name) for result in results)
    for result in results:
        said = result.problem or ", ".join(f"{p:.1f} % {what}" for what, p in measures(result))
        floor = FLOORS[result.component.language]
        verdict = "ok  " if result.passed else "FAIL"
        print(f"{verdict} {result.component.name:<{width}}  floor {floor:.0f} %: {said}")
    failed = [result.component.name for result in results if not result.passed]
    if summary := os.environ.get("GITHUB_STEP_SUMMARY"):  # the run's page, in GitHub Actions
        with Path(summary).open("a", encoding="utf-8", newline="\n") as file:
            file.write(table(results))
    if failed:
        print(
            f"\nBelow its floor, or not measured: {', '.join(failed)}."
            f" `task test:cover -- {failed[0]}` shows what its tests leave out (ADR 0080)."
        )
    return not failed


def table(results: Sequence[Measured]) -> str:
    """The gate in Markdown."""
    lines = [
        "### Coverage, each component by its own tests",
        "",
        "| Component | Covered | Floor | |",
        "| --- | --- | ---: | --- |",
    ]
    for result in results:
        said = result.problem or ", ".join(f"{p:.1f} % {what}" for what, p in measures(result))
        floor = FLOORS[result.component.language]
        verdict = "ok" if result.passed else "**below its floor**"
        lines.append(f"| {result.component.name} | {said} | {floor:.0f} % | {verdict} |")
    return "\n".join(lines) + "\n"


def measures(result: Measured) -> list[tuple[str, float]]:
    # Rounded down: 84.96 is under 85, and must not be written as 85.0.
    return [(what, int(p * 10) / 10) for what, p in result.percents.items()]


def show_missing(chosen: Sequence[Component]) -> None:
    """Python's missing lines, and its HTML; Vitest prints and writes its own, and Go's
    comes from its tool."""
    for component in chosen:
        if component.language == "Python":
            words = io.StringIO()
            if measure_python(component, words).problem is None:
                print(words.getvalue())
                loaded().html_report(
                    directory=str(ROOT / component.folder / "coverage"),
                    include=[str(ROOT / component.source / "*")],
                    contexts=own_tests(component),
                )
        elif component.language == "Go" and go_profile(component).exists():
            for form in ("-func=coverage/cover.out", "-html=coverage/cover.out"):
                output = ["-o", "coverage/index.html"] if form.startswith("-html") else []
                call("go", "tool", "cover", form, *output, cwd=ROOT / component.folder)


# ---------------------------------------------------------------- running the tests
def call(program: str, *args: str, cwd: Path) -> int:
    """Runs a program, its output shown as it comes; its exit code."""
    found = shutil.which(program)
    if found is None:
        raise SystemExit(f"this needs {program}: install it first")
    return subprocess.run([found, *args], cwd=cwd, check=False).returncode  # noqa: S603 (fixed programs; arguments made here)


def run_layer(layer: str, chosen: Sequence[Component], everything: bool) -> int:
    """A layer's tests, with coverage; the first exit code that is a failure, or 0. Vitest's
    and Go's tests need no other program, so they are all in the unit layer."""
    folders = [component.folder for component in chosen if component.language == "Python"]
    if folders:
        code = call(
            sys.executable,
            *("-m", "pytest", "-m", layer),
            *("--cov", "--cov-append", "--cov-context=test", "--cov-report="),
            *([] if everything else folders),
            cwd=ROOT,
        )
        if code not in (0, NO_TESTS):
            return code
    if layer != "unit":
        return 0
    for component in chosen:
        if component.language == "TypeScript":
            code = call("npm", "test", "-w", component.folder, "--", "--coverage", cwd=ROOT)
        elif component.language == "Go":
            go_profile(component).parent.mkdir(exist_ok=True)
            profile = "-coverprofile=coverage/cover.out"
            code = call("go", "test", profile, "./...", cwd=ROOT / component.folder)
        else:
            continue
        if code != 0:
            return code
    # The contracts' TypeScript is types only: tests, but nothing to measure.
    contracts = everything or any(component.folder == "contracts" for component in chosen)
    return call("npm", "test", "-w", "contracts", cwd=ROOT) if contracts else 0


def run(chosen: Sequence[Component], *, everything: bool) -> int:
    erase(chosen)
    for layer in LAYERS:
        print(f"\n== {layer} tests\n", flush=True)
        code = run_layer(layer, chosen, everything)
        if code != 0:
            print(f"\nThe {layer} tests failed: the coverage gates were not checked.")
            return code
    print("\n== coverage gates\n", flush=True)
    measured = [component for component in chosen if component.source or component.language == "Go"]
    if not everything:
        show_missing(measured)
    return 0 if check(measured) else 1


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=(__doc__ or "").split("\n\n")[0])
    parser.add_argument("action", choices=["run", "check", "erase"])
    parser.add_argument("components", nargs="*", help="their folders' names; none: every one")
    args = parser.parse_args(argv)
    measured = components()
    known = {component.name: component for component in measured}
    if args.action == "run":
        known |= {component.name: component for component in unmeasured(measured)}
    if unknown := [name for name in args.components if name not in known]:
        parser.error(f"no component {', '.join(unknown)}; there are {', '.join(known)}")
    chosen = [known[name] for name in args.components] or list(known.values())
    everything = len(chosen) == len(known)  # named or not: CI names every one it runs
    if args.action == "erase":
        erase(chosen)
        return 0
    if args.action == "check":
        return 0 if check(chosen) else 1
    return run(chosen, everything=everything)


if __name__ == "__main__":
    sys.exit(main())
