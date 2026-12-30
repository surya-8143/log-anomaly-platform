"""Whether the documents still fit what they talk about. `task lint` runs it, since a pull
request that changes only documents runs no tests (ADR 0081).

    python scripts/docs.py

- Every link to a file of the repository leads to one, and to a heading that exists.
- docs/adr/README.md lists every decision, with the title it has.
- docs/runbooks/alerts.md has a part for every alert, and for no other.

Links to other websites are not followed: a check that fails when somebody else's server is
down would soon be ignored.
"""

from __future__ import annotations

import re
import subprocess
import sys
from collections.abc import Iterable, Iterator
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DECISIONS = Path("docs/adr")
ALERTS = Path("observability/prometheus/alerts.yml")
RUNBOOK = Path("docs/runbooks/alerts.md")

FENCED = re.compile(r"^[ \t]*(```|~~~).*?^[ \t]*\1[ \t]*$", re.MULTILINE | re.DOTALL)
CODE = re.compile(r"`[^`\n]*`")
LINK = re.compile(r"\]\(<?([^)\s>]+)>?(?:\s+\"[^\"]*\")?\)")
PICTURE = re.compile(r"(?:src|srcset|href)=\"([^\"]+)\"")
HEADING = re.compile(r"^#{1,6} +(.+?) *$", re.MULTILINE)
ELSEWHERE = re.compile(r"[a-z][a-z+.-]*:|//", re.IGNORECASE)


def anchor(heading: str) -> str:
    """The name GitHub gives a heading: small letters, no punctuation, hyphens for spaces."""
    text = re.sub(r"!?\[([^\]]*)\]\([^)]*\)", r"\1", heading)
    return re.sub(r"[^\w\- ]", "", text.lower()).strip().replace(" ", "-")


def anchors(text: str) -> set[str]:
    found: dict[str, int] = {}
    for heading in HEADING.findall(FENCED.sub("", text)):
        name = anchor(heading)
        found[name] = found.get(name, 0) + 1
    # The second heading of a name gets -1, the third -2.
    return set(found) | {f"{name}-{n}" for name, times in found.items() for n in range(1, times)}


def links(text: str) -> list[str]:
    text = CODE.sub("", FENCED.sub("", text))
    found = LINK.findall(text) + PICTURE.findall(text)
    return [link for link in found if not ELSEWHERE.match(link)]


def broken_links(root: Path, documents: Iterable[Path]) -> Iterator[str]:
    for document in documents:
        text = (root / document).read_text(encoding="utf-8")
        for link in links(text):
            path, _, heading = link.partition("#")
            target = root / document.parent / path if path else root / document
            if not target.exists():
                yield f"{document.as_posix()}: {link} leads nowhere"
            elif (
                heading
                and target.suffix == ".md"
                and heading not in anchors(target.read_text(encoding="utf-8"))
            ):
                yield f"{document.as_posix()}: {link}: no such heading"


def decisions_not_listed(root: Path) -> Iterator[str]:
    index = (root / DECISIONS / "README.md").read_text(encoding="utf-8")
    for file in sorted((root / DECISIONS).glob("[0-9]*.md")):
        first = file.read_text(encoding="utf-8").partition("\n")[0]
        title = re.sub(r"^# \d+\. ", "", first)
        if index.count(f"- [{file.name[:4]}]({file.name}) {title}\n") != 1:
            yield f"docs/adr/README.md does not list {file.name[:4]} once as: {title}"


def alerts_not_explained(root: Path) -> Iterator[str]:
    rules = set(re.findall(r"- alert: (\w+)", (root / ALERTS).read_text(encoding="utf-8")))
    explained = set(re.findall(r"^### (\w+)$", (root / RUNBOOK).read_text(encoding="utf-8"), re.M))
    for name in sorted(rules - explained):
        yield f"{RUNBOOK.as_posix()} does not explain the alert {name}"
    for name in sorted(explained - rules):
        yield f"{RUNBOOK.as_posix()} explains {name}, and there is no such alert"


def documents(root: Path) -> list[Path]:
    """Git's, and those not added yet: what is ignored is not ours to check."""
    listed = subprocess.run(
        ["git", "ls-files", "--cached", "--others", "--exclude-standard", "*.md"],  # noqa: S607
        cwd=root,
        capture_output=True,
        text=True,
        encoding="utf-8",
        check=True,
    )
    return [Path(line) for line in listed.stdout.splitlines() if (root / line).exists()]


def main(root: Path = ROOT) -> int:
    found = documents(root)
    wrong = [
        *broken_links(root, found),
        *decisions_not_listed(root),
        *alerts_not_explained(root),
    ]
    for line in wrong:
        print(line, file=sys.stderr)
    if wrong:
        return 1
    print(f"{len(found)} documents: every link leads somewhere, nothing is left out")
    return 0


if __name__ == "__main__":
    sys.exit(main())
