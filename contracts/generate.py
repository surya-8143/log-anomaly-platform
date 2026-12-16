"""Writes the code generated from the message contracts, or checks that it is up to date
(ADR 0027).

    uv run python contracts/generate.py           # task contracts:generate
    uv run python contracts/generate.py --check   # task lint: fails if anything is stale

For each contracts/<topic>.schema.json, such as logs.parsed.schema.json:

- Pydantic models for Python readers and writers:
  libs/py-common/src/py_common/contracts/<topic>.py (logs_parsed.py), with datamodel-code-generator.
- TypeScript types: contracts/ts/<topic>.ts (logs-parsed.ts), with json-schema-to-typescript.
- An index of both: py_common/contracts/__init__.py and contracts/ts/index.ts.

The output is formatted with the repo's own ruff and Prettier, so `task lint` leaves it as it is.
"""

import argparse
import json
import shutil
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
CONTRACTS = ROOT / "contracts"
PY_OUT = ROOT / "libs" / "py-common" / "src" / "py_common" / "contracts"
TS_OUT = CONTRACTS / "ts"
NODE_MODULES = ROOT / "node_modules"
JSON2TS = NODE_MODULES / "json-schema-to-typescript" / "dist" / "src" / "cli.js"
PRETTIER = NODE_MODULES / "prettier" / "bin" / "prettier.cjs"

# Every generated file starts with this line; files that do not are never deleted.
MARK = "Generated from contracts/"
EDIT = "Do not edit: change the schema, then run `task contracts:generate`."


@dataclass(frozen=True)
class Contract:
    schema: Path
    topic: str  # logs.parsed
    title: str  # ParsedLogEvent: the generated class or interface

    @property
    def py_module(self) -> str:
        return self.topic.replace(".", "_").replace("-", "_")

    @property
    def ts_module(self) -> str:
        return self.topic.replace(".", "-").replace("_", "-")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--check", action="store_true", help="only check; write nothing")
    args = parser.parse_args(argv)

    expected = generated_files(contracts())
    stale = [path for path, text in expected.items() if _read(path) != text]
    extra = [path for path in _generated_on_disk() if path not in expected]

    if args.check:
        for path in stale:
            print(f"out of date: {path.relative_to(ROOT).as_posix()}")
        for path in extra:
            print(f"no schema any more: {path.relative_to(ROOT).as_posix()}")
        if stale or extra:
            print("Run `task contracts:generate`, then commit the result.")
            return 1
        print(f"generated code is up to date ({len(expected)} files)")
        return 0

    for path in stale:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(expected[path], encoding="utf-8", newline="\n")
        print(f"wrote {path.relative_to(ROOT).as_posix()}")
    for path in extra:
        path.unlink()
        print(f"deleted {path.relative_to(ROOT).as_posix()}")
    if not stale and not extra:
        print("nothing to do: generated code is up to date")
    return 0


def contracts() -> list[Contract]:
    found = []
    for schema in sorted(CONTRACTS.glob("*.schema.json")):
        title = json.loads(schema.read_text(encoding="utf-8")).get("title")
        if not title:
            raise SystemExit(f"{schema.name}: a schema needs a title (the type's name)")
        found.append(Contract(schema, schema.name.removesuffix(".schema.json"), title))
    return found


def generated_files(found: list[Contract]) -> dict[Path, str]:
    files: dict[Path, str] = {}
    for contract in found:
        files[PY_OUT / f"{contract.py_module}.py"] = python_module(contract)
        files[TS_OUT / f"{contract.ts_module}.ts"] = typescript_module(contract)
    files[PY_OUT / "__init__.py"] = python_index(found)
    files[TS_OUT / "index.ts"] = typescript_index(found)
    return files


def python_module(contract: Contract) -> str:
    header = f"# {MARK}{contract.schema.name}.\n# {EDIT}"
    code = _run(
        sys.executable,
        "-m",
        "datamodel_code_generator",
        "--input",
        str(contract.schema),
        "--input-file-type",
        "jsonschema",
        "--output-model-type",
        "pydantic_v2.BaseModel",
        "--target-python-version",
        "3.12",
        # Dates with a zone only; constraints as Field(...); X | None; literals, not enums.
        "--output-datetime-class",
        "AwareDatetime",
        "--use-annotated",
        "--field-constraints",
        "--use-standard-collections",
        "--use-union-operator",
        "--enum-field-as-literal",
        "all",
        "--use-schema-description",
        "--use-field-description",
        "--use-double-quotes",
        # Readers ignore fields they do not know yet (ADR 0027).
        "--extra-fields",
        "ignore",
        "--disable-timestamp",
        "--custom-file-header",
        header,
        "--formatters",
        "ruff-format",
    )
    return _ruff(code, PY_OUT / f"{contract.py_module}.py")


def python_index(found: list[Contract]) -> str:
    lines = [
        f'"""Models of the message contracts. {MARK}*.schema.json by generate.py.',
        "",
        f"{EDIT}",
        "Readers validate with `Model.model_validate_json(value, strict=True)` (ADR 0027).",
        '"""',
        "",
    ]
    lines += [f"from py_common.contracts.{c.py_module} import {c.title}" for c in found]
    lines += ["", f"__all__ = {sorted(c.title for c in found)!r}"]
    return _ruff("\n".join(lines) + "\n", PY_OUT / "__init__.py")


def typescript_module(contract: Contract) -> str:
    code = _run(
        _node(),
        str(JSON2TS),
        "--input",
        str(contract.schema),
        # An object has only the fields its schema names, unless the schema says otherwise
        # (as `attributes` does): readers get exact types.
        "--additionalProperties=false",
        "--bannerComment",
        f"// {MARK}{contract.schema.name}.\n// {EDIT}",
        cwd=CONTRACTS,
    )
    return _prettier(code, TS_OUT / f"{contract.ts_module}.ts")


def typescript_index(found: list[Contract]) -> str:
    lines = [f"// {MARK}*.schema.json by generate.py.", f"// {EDIT}", ""]
    lines += [f'export type {{ {c.title} }} from "./{c.ts_module}.ts";' for c in found]
    return _prettier("\n".join(lines) + "\n", TS_OUT / "index.ts")


def _ruff(code: str, path: Path) -> str:
    """Formatted as `task format` would: imports sorted, then ruff format."""
    name = path.relative_to(ROOT).as_posix()  # so the repo's ruff settings apply
    ruff = (sys.executable, "-m", "ruff")
    fixed = _run(*ruff, "check", "--fix-only", "--quiet", "--stdin-filename", name, "-", stdin=code)
    return _run(*ruff, "format", "--stdin-filename", name, "-", stdin=fixed)


def _prettier(code: str, path: Path) -> str:
    name = path.relative_to(ROOT).as_posix()  # so the repo's Prettier settings apply
    return _run(_node(), str(PRETTIER), "--stdin-filepath", name, stdin=code)


def _node() -> str:
    node = shutil.which("node")
    if node is None:
        raise SystemExit("node not found: install Node (see .nvmrc), then run `npm install`")
    if not JSON2TS.exists():
        raise SystemExit("json-schema-to-typescript not found: run `npm install`")
    return node


def _run(*command: str, stdin: str | None = None, cwd: Path = ROOT) -> str:
    result = subprocess.run(  # noqa: S603 (fixed programs; arguments made here)
        command,
        input=stdin,
        capture_output=True,
        text=True,
        encoding="utf-8",
        cwd=cwd,
        check=False,
    )
    if result.returncode != 0:
        raise SystemExit(f"{' '.join(command[:3])} failed:\n{result.stderr}{result.stdout}")
    return result.stdout.replace("\r\n", "\n")


def _read(path: Path) -> str | None:
    return path.read_text(encoding="utf-8") if path.exists() else None


def _generated_on_disk() -> list[Path]:
    files = [*PY_OUT.glob("*.py"), *TS_OUT.glob("*.ts")]
    return [path for path in files if MARK in path.read_text(encoding="utf-8").split("\n", 2)[0]]


if __name__ == "__main__":
    sys.exit(main())
