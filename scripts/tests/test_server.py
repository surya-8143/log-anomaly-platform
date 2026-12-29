"""The owner's commands for the server (scripts/server.py, ADR 0100): what they would do. SSH
and kubeseal are played here."""

from __future__ import annotations

import json
import re
import shlex
import subprocess
from collections.abc import Callable
from pathlib import Path
from typing import IO

import k8s
import pytest
import server
import yaml
from scan import ROOT

URL = "https://objectstorage.ap-mumbai-1.oraclecloud.com/p/the-token/n/mine/b/copies/o/"
MADE_UP = sorted(
    {name for keys in server.SECRETS.values() for name in keys.values()} - server.OWNERS
)
FILLED = {
    "SERVER": "203.0.113.7",
    "API_ADMIN_PASSWORD": "the-admin-password",
    "DISCORD_WEBHOOK_URL": "",
    "BACKUP_URL": URL,
    **{name: f"the-{name}" for name in MADE_UP},
}


class Played:
    """What was run and what it was sent. `answers`: by a part of the command, its exit code
    and what it says; the first that fits."""

    def __init__(self) -> None:
        self.asked: list[tuple[str, ...]] = []
        self.sent: list[str] = []
        self.answers: list[tuple[str, Callable[[], tuple[int, str]]]] = []

    def run(
        self, *command: str, sent: bytes | IO[bytes] | None = None
    ) -> subprocess.CompletedProcess[str]:
        self.asked.append(command)
        given = sent if isinstance(sent, bytes | None) else sent.read()
        self.sent.append((given or b"").decode())
        for part, answer in self.answers:
            if part in " ".join(command):
                code, said = answer()
                return subprocess.CompletedProcess(command, code, said, said)
        return subprocess.CompletedProcess(command, 0, "", "")

    def there(self) -> list[str]:
        """What the server was asked."""
        return [command[-1] for command in self.asked if command[0] == "ssh"]


@pytest.fixture
def played(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Played:
    played = Played()
    monkeypatch.setattr(server, "run", played.run)
    monkeypatch.setattr(server, "kubeseal", lambda: "kubeseal")
    monkeypatch.setattr(server, "SETTINGS", tmp_path / ".env.server")
    monkeypatch.setattr(server, "SEALED", tmp_path)
    monkeypatch.setattr("time.sleep", lambda seconds: None)
    return played


def fill_in(**changed: str) -> None:
    lines = [f"{name}={value}" for name, value in {**FILLED, **changed}.items()]
    server.SETTINGS.write_text("\n".join(["# a comment = not a setting", "", *lines]))


# ---------------------------------------------------------------- settings
def test_the_first_command_makes_the_file_and_stops(played: Played) -> None:
    with pytest.raises(SystemExit) as told:
        server.main(["seal"])

    assert str(told.value).startswith("made .env.server. Write the server's address in it")
    assert "backups" in str(told.value)
    made = server.settings()
    assert set(made) == set(FILLED)
    # What is the owner's to say is empty; the rest is made up, and long.
    assert {name for name, value in made.items() if not value} == set(FILLED) - set(MADE_UP)
    values = [made[name] for name in MADE_UP]
    assert len(set(values)) == len(values)
    # In a database's address nothing of it may mean something else.
    assert all(re.fullmatch(r"[\w-]{40,}", value) for value in values)
    assert not [value for value in values if value in str(told.value)]
    assert played.asked == []


def test_git_ignores_the_file() -> None:
    done = subprocess.run(
        ["git", "check-ignore", "--quiet", ".env.server"],  # noqa: S607
        cwd=ROOT, check=False,
    )  # fmt: skip
    assert done.returncode == 0


def test_a_file_that_is_there_stays(played: Played) -> None:
    fill_in()
    before = server.SETTINGS.read_text()
    assert server.settings() == FILLED
    assert server.SETTINGS.read_text() == before


def test_the_laptops_passwords_stay_on_the_laptop(
    played: Played, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Task gives every command what is in `.env`."""
    fill_in(JWT_SECRET="")
    monkeypatch.setenv("JWT_SECRET", "the-laptops")
    with pytest.raises(SystemExit, match=r"not set in \.env\.server: JWT_SECRET$"):
        server.seal()
    assert played.asked == []


def test_a_short_password_is_refused_here(played: Played) -> None:
    """On the server the API would refuse it, and not start."""
    fill_in(API_ADMIN_PASSWORD="short-one")
    with pytest.raises(SystemExit) as told:
        server.seal()
    assert "at least 12 characters" in str(told.value)
    assert "short-one" not in str(told.value)
    assert played.asked == []


@pytest.mark.parametrize(
    ("url", "why"),
    [
        ("", "not set in .env.server: BACKUP_URL"),
        (URL.replace("https", "http"), "BACKUP_URL: https"),
        (URL.removesuffix("o/"), "BACKUP_URL: https"),  # copied without its end
        (URL + "platform-db", "BACKUP_URL: https"),
        (URL.replace("the-token", 'a"b'), "BACKUP_URL: https"),
    ],
)
def test_backups_that_would_go_nowhere_are_refused_here(played: Played, url: str, why: str) -> None:
    """On the server nobody would see it before the first night is over."""
    fill_in(BACKUP_URL=url)
    with pytest.raises(SystemExit) as told:
        server.seal()
    assert str(told.value).startswith(why)
    assert "token" not in str(told.value)
    assert played.asked == []


def test_the_laptop_has_no_backups() -> None:
    assert "BACKUP_URL" not in {name for keys in k8s.SECRETS.values() for name in keys.values()}


def test_without_an_address_nobody_is_asked(played: Played) -> None:
    fill_in(SERVER="")
    with pytest.raises(SystemExit, match=r"SERVER is not set in \.env\.server"):
        server.install()
    assert played.asked == []


# ---------------------------------------------------------------- the server
def test_the_server_is_asked_through_ssh_and_reads_the_same_words(played: Played) -> None:
    fill_in()
    words = ("get", "secret", "--output=jsonpath={.data.a}", "it's; $HOME")
    server.kubectl(*words)
    ((program, *options, line),) = played.asked
    assert program == "ssh"
    assert options[:2] == ["-i", str(server.KEY)]
    assert options[-1] == "ubuntu@203.0.113.7"
    assert shlex.split(line) == ["sudo", "k3s", "kubectl", *words]


def test_a_new_server_gets_argo_cd_then_what_it_installs(played: Played) -> None:
    fill_in()
    tries = iter([(1, "not found"), (1, "not found"), (0, "done")])
    played.answers = [("deployment/argocd-repo-server", lambda: next(tries))]
    server.install()

    first, *waited, policy, ready, last = played.there()
    assert " apply " in first
    # All the files of the machine, of which each is whole.
    files = [path.read_text(encoding="utf-8") for path in (ROOT / "deploy/k8s").glob("*.yaml")]
    wanted = [one for text in files for one in yaml.safe_load_all(text)]
    sent = [text for text in played.sent if text]
    given = [one for one in yaml.safe_load_all(sent[0]) if one]
    assert sorted(map(json.dumps, given)) == sorted(map(json.dumps, wanted))
    # The root comes when what reads it is ready: else the next try is minutes later.
    assert ["repo-server" in line for line in waited] == [True, True, True, False, False]
    assert "statefulset/argocd-application-controller" in waited[-2]
    assert "--namespace kyverno" in waited[-1]
    # Before anything is installed, it is said what may run, and Kyverno has understood it.
    assert " apply " in policy
    rule = yaml.safe_load(sent[1])
    assert rule["kind"] == "ImageValidatingPolicy"
    assert " wait " in ready
    assert f"{rule['kind'].lower()}/{rule['metadata']['name']}" in ready
    assert " apply " in last
    assert yaml.safe_load(sent[2])["metadata"]["name"] == "root"


def test_it_does_not_wait_forever(played: Played, monkeypatch: pytest.MonkeyPatch) -> None:
    fill_in()
    monkeypatch.setattr(server, "PATIENCE", -1)
    played.answers = [("rollout", lambda: (1, "no space left"))]
    with pytest.raises(SystemExit, match="argocd-repo-server does not start: no space left"):
        server.install()


# ---------------------------------------------------------------- the passwords
def test_the_passwords_are_encrypted_for_the_server(played: Played) -> None:
    fill_in()
    played.answers = [
        (server.CERTIFICATE, lambda: (0, "the public half")),
        ("kubeseal", lambda: (0, "kind: SealedSecret\n")),
    ]
    server.seal()

    seals = [command for command in played.asked if command[0] == "kubeseal"]
    assert all(command[command.index("--scope") + 1] == "strict" for command in seals)
    given = [json.loads(text) for text in played.sent if text]
    assert [one["metadata"] for one in given] == [
        {"name": release, "namespace": release} for release in server.SECRETS
    ]
    for one in given:
        keys = server.SECRETS[one["metadata"]["name"]]
        assert one["stringData"]["backup-url"] == URL
        # Nobody has to be told: what is empty is not there.
        wanted = {key: FILLED[name] for key, name in keys.items() if FILLED[name]}
        assert one["stringData"] == wanted
        assert "discord-webhook-url" not in one["stringData"]
    assert {path.name for path in server.SEALED.glob("*.yaml")} == {
        f"{release}.yaml" for release in k8s.SECRETS
    }


def test_no_password_is_in_a_command_or_a_message(
    played: Played, capsys: pytest.CaptureFixture[str]
) -> None:
    fill_in()
    server.seal()
    commands = " ".join(word for command in played.asked for word in command)
    assert "the-" not in commands + "".join(capsys.readouterr())  # as in the-token, too
    # And the server gets none of them this way.
    assert [line for line in played.there() if "get --raw" not in line] == []


def test_when_one_cannot_be_encrypted_no_file_changes(played: Played) -> None:
    fill_in()
    answers = iter([(0, "kind: SealedSecret\n"), (1, "no key")])
    played.answers = [("kubeseal", lambda: next(answers))]
    with pytest.raises(SystemExit, match="kubeseal failed: no key"):
        server.seal()
    assert list(server.SEALED.glob("*.yaml")) == []


# ---------------------------------------------------------------- its pages
class Tunnel:
    """In place of the program that keeps the connection."""

    commands: list[list[str]]
    ended: int | None = None  # its exit code

    def __init__(self, command: list[str], **_: object) -> None:
        self.commands.append(command)

    def __enter__(self) -> Tunnel:
        return self

    def __exit__(self, *_: object) -> None: ...
    def terminate(self) -> None: ...
    def poll(self) -> int | None:
        return self.ended

    def wait(self) -> int:
        raise KeyboardInterrupt


@pytest.fixture
def connected(played: Played, monkeypatch: pytest.MonkeyPatch) -> Played:
    fill_in()
    monkeypatch.setattr(Tunnel, "commands", [], raising=False)
    monkeypatch.setattr(server, "program", lambda name: name)
    monkeypatch.setattr(subprocess, "Popen", Tunnel)
    played.answers = [("clusterIP", lambda: (0, "10.43.0.9"))]
    return played


@pytest.mark.usefixtures("connected")
def test_its_pages_are_on_this_machine_only(capsys: pytest.CaptureFixture[str]) -> None:
    assert server.main(["open"]) == 0

    (command,) = Tunnel.commands
    ways = [command[at + 1] for at, word in enumerate(command) if word == "-L"]
    assert ways == [f"127.0.0.1:{ours}:10.43.0.9:{port}" for _, ours, _, _, port in server.PAGES]
    assert "-N" in command  # no shell there
    said = capsys.readouterr().out
    for title, ours, *_ in server.PAGES:
        assert re.search(rf"{title} +http://127\.0\.0\.1:{ours}\n", said)


@pytest.mark.parametrize("given", [True, False])
def test_the_models_go_to_the_servers_mlflow(
    connected: Played, monkeypatch: pytest.MonkeyPatch, given: bool
) -> None:
    asked, filled = [], []
    answers = iter([False, False, True])

    def answer(url: str) -> bool:
        asked.append(url)
        return next(answers)

    def fill(mlflow: str) -> bool:
        filled.append(mlflow)
        return given

    monkeypatch.setattr(server, "answers", answer)
    monkeypatch.setattr(k8s, "fill", fill)
    server.models()

    assert set(asked) == {"http://127.0.0.1:5200/health"}
    assert filled == ["http://127.0.0.1:5200"]
    (command,) = Tunnel.commands
    assert "127.0.0.1:5200:10.43.0.9:5000" in command
    # The detector gave up without them. One that has them goes on working.
    assert ["restart deployment/detector" in line for line in connected.there()][-1] is given


@pytest.mark.usefixtures("connected")
def test_without_a_connection_it_does_not_wait_for_mlflow(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(server, "answers", lambda url: False)
    monkeypatch.setattr(Tunnel, "ended", 255)
    with pytest.raises(SystemExit, match="no connection to the server"):
        server.models()


def test_all_three_can_be_open_at_once() -> None:
    compose = (ROOT / "docker-compose.yml").read_text(encoding="utf-8")
    ours = {port for _, port, *_ in server.PAGES}
    assert len(ours) == len(server.PAGES)
    assert not ours & {port for _, port, *_ in k8s.PAGES}
    assert not [port for port in ours if f":{port}:" in compose]


# ---------------------------------------------------------------- the backups (ADR 0102)
LISTED = """;
; Archive created at 2026-12-29 20:30:02 UTC
;     dbname: platform
;     TOC Entries: 120
"""


@pytest.fixture
def copy(tmp_path: Path, played: Played, monkeypatch: pytest.MonkeyPatch) -> Path:
    fill_in()
    played.answers = [("--list", lambda: (0, LISTED))]
    monkeypatch.setattr("builtins.input", lambda question: "platform-db")
    file = tmp_path / "2026-12-29T2030Z.dump"
    file.write_bytes(b"PGDMP and so on")
    return file


def test_a_copy_takes_the_place_of_a_database(played: Played, copy: Path) -> None:
    assert server.main(["restore", "platform-db", str(copy)]) == 0

    looked, restored, started = map(shlex.split, played.there())
    there = ["--namespace", "platform", "exec", "--stdin", "statefulset/platform-db", "--"]
    assert looked[3:] == [*there, "pg_restore", "--list"]
    # What that does, deploy/tests/test_backups.py tries on a real Postgres.
    assert restored[3:] == [*there, "sh", "-euc", server.REPLACE, "sh", "platform"]
    assert played.sent == ["PGDMP and so on", "PGDMP and so on", ""]
    # An old copy may need a migration, which runs when a program starts.
    assert started[3:] == ["--namespace", "platform", "rollout", "restart", "deployment"]


def test_nothing_is_replaced_unless_the_owner_says_so(
    played: Played, copy: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr("builtins.input", lambda question: "yes")
    with pytest.raises(SystemExit, match="nothing was changed"):
        server.restore("platform-db", copy)
    assert len(played.there()) == 1
    assert "back to 2026-12-29 20:30:02 UTC" in capsys.readouterr().out


@pytest.mark.parametrize(
    ("answer", "why"),
    [
        ((0, LISTED.replace("platform", "orders")), "a copy of another database"),
        ((1, "input file does not appear to be a valid archive"), "cannot be read as a copy"),
    ],
)
def test_the_wrong_file_changes_nothing(
    played: Played, copy: Path, answer: tuple[int, str], why: str
) -> None:
    played.answers = [("--list", lambda: answer)]
    with pytest.raises(SystemExit, match=why):
        server.restore("platform-db", copy)
    assert len(played.there()) == 1


def test_a_copy_that_does_not_fit_is_reported(played: Played, copy: Path) -> None:
    played.answers += [("-euc", lambda: (1, 'role "platform_api" does not exist'))]
    with pytest.raises(SystemExit, match=r"is as it was before: role .* does not exist"):
        server.restore("platform-db", copy)
    assert not [line for line in played.there() if "restart" in line]
