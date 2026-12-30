"""scripts/docs.py: what it finds in documents that no longer fit, and that ours do."""

import subprocess
from pathlib import Path

import pytest

import docs


def written(root: Path, files: dict[str, str]) -> list[Path]:
    for name, text in files.items():
        (root / name).parent.mkdir(parents=True, exist_ok=True)
        (root / name).write_text(text, encoding="utf-8")
    return [Path(name) for name in files if name.endswith(".md")]


@pytest.mark.parametrize(
    ("heading", "name"),
    [
        ("Two models, for two kinds of trouble", "two-models-for-two-kinds-of-trouble"),
        ("`task up`: the stack", "task-up-the-stack"),
        ("1. Before you start", "1-before-you-start"),
        ("See [the plan](PLAN.md) - now", "see-the-plan---now"),
        ("snake_case stays", "snake_case-stays"),
    ],
)
def test_a_heading_is_named_as_github_names_it(heading: str, name: str) -> None:
    assert docs.anchor(heading) == name


def test_links_that_lead_somewhere_are_left_alone(tmp_path: Path) -> None:
    found = written(
        tmp_path,
        {
            "README.md": "# Top\n[a](docs/a.md) [b](docs/a.md#one) [c](docs/) [d](#top)\n"
            "[web](https://example.org/x.md) ![p](docs/p.png) [m](mailto:a@b.c)\n",
            "docs/a.md": '# One\n## One\n[up](../README.md) [twice](#one-1)\n<img src="p.png">\n',
            "docs/p.png": "",
        },
    )
    assert list(docs.broken_links(tmp_path, found)) == []


@pytest.mark.parametrize(
    "link", ["[x](gone.md)", "![x](gone.png)", '<source srcset="gone.png">', "[x](/docs/a.md)"]
)
def test_a_link_to_nothing_is_found(tmp_path: Path, link: str) -> None:
    found = written(tmp_path, {"docs/a.md": f"# A\n{link}\n"})
    [line] = docs.broken_links(tmp_path, found)
    assert line.startswith("docs/a.md: ")
    assert line.endswith("leads nowhere")


def test_a_link_to_a_heading_that_is_gone_is_found(tmp_path: Path) -> None:
    found = written(
        tmp_path, {"a.md": "# A\n[x](b.md#old) [y](#b)\n", "b.md": "# New\n```sh\n# old\n```\n"}
    )
    assert list(docs.broken_links(tmp_path, found)) == [
        "a.md: b.md#old: no such heading",
        "a.md: #b: no such heading",
    ]


def test_what_only_looks_like_a_link_is_not_one() -> None:
    text = (
        "`[x](gone.md)`\n\n```md\n[y](gone.md)\n```\n  ```\n  [z](gone.md)\n  ```\n[real](a.md)\n"
    )
    assert docs.links(text) == ["a.md"]


def test_every_decision_has_to_be_listed_once_with_its_title(tmp_path: Path) -> None:
    written(
        tmp_path,
        {
            "docs/adr/0001-a.md": "# 1. First\n",
            "docs/adr/0002-b.md": "# 2. Second\n",
            "docs/adr/0003-c.md": "# 3. Third\n",
            "docs/adr/template.md": "# N. Title\n",
            "docs/adr/README.md": "- [0001](0001-a.md) First\n- [0002](0002-b.md) Old title\n"
            "- [0003](0003-c.md) Third\n- [0003](0003-c.md) Third\n",
        },
    )
    assert list(docs.decisions_not_listed(tmp_path)) == [
        "docs/adr/README.md does not list 0002 once as: Second",
        "docs/adr/README.md does not list 0003 once as: Third",
    ]


def test_every_alert_and_no_other_has_to_be_explained(tmp_path: Path) -> None:
    written(
        tmp_path,
        {
            "observability/prometheus/alerts.yml": "      - alert: Down\n      - alert: Late\n",
            "docs/runbooks/alerts.md": "## A service\n\n### Down\n\n### Gone\n",
        },
    )
    assert list(docs.alerts_not_explained(tmp_path)) == [
        "docs/runbooks/alerts.md does not explain the alert Late",
        "docs/runbooks/alerts.md explains Gone, and there is no such alert",
    ]


def test_the_documents_are_gits_and_new_ones_but_not_ignored_ones(tmp_path: Path) -> None:
    def git(*args: str) -> None:
        subprocess.run(["git", *args], cwd=tmp_path, check=True, capture_output=True)  # noqa: S603, S607

    git("init", "--quiet")
    texts = {".gitignore": "kept-out/\n", "a.md": "", "gone.md": "", "kept-out/b.md": ""}
    written(tmp_path, texts)
    git("add", ".")
    (tmp_path / "gone.md").unlink()
    written(tmp_path, {"docs/new.md": "", "code.py": ""})
    assert sorted(docs.documents(tmp_path)) == [Path("a.md"), Path("docs/new.md")]


def in_order(root: Path) -> list[Path]:
    return written(
        root,
        {
            "docs/adr/0001-a.md": "# 1. First\n",
            "docs/adr/README.md": "- [0001](0001-a.md) First\n",
            "docs/runbooks/alerts.md": "### Down\n",
            "observability/prometheus/alerts.yml": "      - alert: Down\n",
        },
    )


def test_documents_in_order_pass(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    found = in_order(tmp_path)
    monkeypatch.setattr(docs, "documents", lambda root: found)
    assert docs.main(tmp_path) == 0


@pytest.mark.parametrize(
    ("file", "text", "said"),
    [
        ("docs/runbooks/alerts.md", "### Down\n[x](gone.md)\n", "gone.md leads nowhere"),
        ("docs/adr/README.md", "", "does not list 0001"),
        ("docs/runbooks/alerts.md", "", "does not explain the alert Down"),
    ],
)
def test_one_mistake_fails_the_check(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    file: str,
    text: str,
    said: str,
) -> None:
    found = in_order(tmp_path)
    written(tmp_path, {file: text})
    monkeypatch.setattr(docs, "documents", lambda root: found)
    assert docs.main(tmp_path) == 1
    assert said in capsys.readouterr().err
