"""The link for others (scripts/share.py, ADR 0110): what it starts, what it says, and that it
always ends. Docker and the internet are played here. What the door lets through is tested on
the real web server (deploy/tests/test_dashboard_server.py)."""

from __future__ import annotations

import http.server
import subprocess
import threading
from collections.abc import Callable, Iterator
from types import SimpleNamespace
from typing import Any

import pytest
import share
import yaml
from scan import ROOT, output

COMPOSE = yaml.safe_load((ROOT / "docker-compose.yml").read_text(encoding="utf-8"))
VISITORS, TUNNEL = (COMPOSE["services"][name] for name in share.BOTH)

ADDRESS = "https://some-four-plain-words.trycloudflare.com"
MADE = f"INF |  {ADDRESS}  |\n"
WORKS = MADE + "INF Registered tunnel connection connIndex=0\n"
REFUSED = 'ERR failed to request quick Tunnel: Post "https://api.trycloudflare.com/tunnel"\n'


class Machine:
    """Docker, the platform and the clock: what was asked of them, and what they answer."""

    def __init__(self, monkeypatch: pytest.MonkeyPatch) -> None:
        self.asked: list[str] = []
        self.running: set[str] = set()
        self.log = WORKS
        self.platform = True
        self.way_out = True
        self.reached = True
        self.known_after = 0.0
        self.opens_after = 0.0
        self.fails = ""
        self.now = 0.0
        self.then: Callable[[], None] = self.interrupt  # what happens while the link is open
        monkeypatch.setattr(share, "output", self.output)
        monkeypatch.setattr(share, "run", self.run)
        monkeypatch.setattr(share, "ask", self.ask)
        monkeypatch.setattr(share, "way_out", lambda: self.way_out)
        clock = SimpleNamespace(monotonic=lambda: self.now, sleep=self.sleep)
        monkeypatch.setattr(share, "time", clock)

    def interrupt(self) -> None:
        raise KeyboardInterrupt

    def sleep(self, seconds: float) -> None:
        self.now += seconds
        if seconds == share.LOOK_EVERY_S:
            self.then()

    def ask(self, address: str, **headers: str) -> bytes | None:
        if address == share.READY:
            return b"{}" if self.platform else None
        if address.startswith("https://cloudflare-dns.com/"):
            assert address.endswith(f"name={ADDRESS.removeprefix('https://')}")
            assert headers == {"Accept": "application/dns-json"}
            return b'{"Status": 0}' if self.now >= self.known_after else b'{"Status": 3}'
        assert address == f"{ADDRESS}/healthz"
        assert self.now >= self.known_after  # else this machine keeps "no such name" for a while
        return b"ok" if self.reached and self.now >= self.opens_after else None

    def run(self, *command: str) -> subprocess.CompletedProcess[str]:
        assert command[-3:] == ("logs", "--no-log-prefix", "tunnel")
        return subprocess.CompletedProcess(command, 0, "", self.log)

    def output(self, *command: str) -> str:
        line = " ".join(command).removeprefix("docker compose --profile share ")
        self.asked.append(line)
        if self.fails and self.fails in line:
            raise SystemExit("docker compose failed: container visitors is unhealthy")
        if line.startswith("ps "):
            return "\n".join(sorted(self.running))
        if line.startswith("up "):
            self.running.add(command[-1])
        if line.startswith("rm "):
            assert set(command[-2:]) == set(share.BOTH)
            self.running.clear()
        return ""

    @property
    def done(self) -> list[str]:
        """Without the questions."""
        return [line for line in self.asked if not line.startswith("ps ")]


@pytest.fixture
def machine(monkeypatch: pytest.MonkeyPatch) -> Machine:
    return Machine(monkeypatch)


END = "rm --stop --force visitors tunnel"
START = [
    END,
    "docker compose --profile * build dashboard",
    "up --detach --no-build --wait visitors",
    "up --detach --no-build tunnel",
]


def test_the_link_is_there_until_ctrl_c(
    machine: Machine, capsys: pytest.CaptureFixture[str]
) -> None:
    assert share.main([]) == 0
    assert machine.done == [*START, END]  # the door first, checked, then the way to it
    assert not machine.running
    told = capsys.readouterr().out
    assert f"  {ADDRESS}\n" in told
    assert "do not type your password there" in told
    assert "for 8 hours at most" in told


def test_without_the_platform_nothing_is_opened(machine: Machine) -> None:
    machine.platform = False
    with pytest.raises(SystemExit, match="Start it first"):
        share.main([])
    assert machine.asked == []


def test_on_a_network_without_a_way_out_it_says_what_helps(machine: Machine) -> None:
    machine.way_out = False
    with pytest.raises(SystemExit, match="hotspot"):
        share.main([])
    assert machine.asked == []


def test_a_link_that_is_there_stays_the_same(
    machine: Machine, capsys: pytest.CaptureFixture[str]
) -> None:
    machine.running = set(share.BOTH)
    share.main([])
    assert machine.done == [END]
    assert ADDRESS in capsys.readouterr().out


@pytest.mark.parametrize("left", share.BOTH)
def test_half_a_link_is_made_anew(machine: Machine, left: str) -> None:
    """Its door has closed, or its tunnel has ended. The old address must not work again."""
    machine.running = {left}
    share.main([])
    assert machine.done == [*START, END]


@pytest.mark.parametrize("step", ["build", "up --detach --no-build --wait visitors"])
def test_a_door_that_is_not_safe_has_no_way_to_it(machine: Machine, step: str) -> None:
    machine.fails = step
    with pytest.raises(SystemExit):
        share.main([])
    assert "up --detach --no-build tunnel" not in machine.done
    assert machine.done[-1] == END


@pytest.mark.parametrize("log", ["", MADE, REFUSED], ids=["nothing", "not connected", "refused"])
def test_no_link_is_said_and_nothing_stays_open(machine: Machine, log: str) -> None:
    machine.log = log
    with pytest.raises(SystemExit, match="No link") as why:
        share.main([])
    assert log.strip() in str(why.value)
    assert not machine.running
    assert 60 < machine.now < 65


def test_the_address_of_their_service_is_not_the_link(machine: Machine) -> None:
    machine.log = REFUSED + WORKS
    assert share.link() == ADDRESS


def test_a_link_that_does_not_open_here_is_still_told(
    machine: Machine, capsys: pytest.CaptureFixture[str]
) -> None:
    machine.reached = False
    share.main([])
    told = capsys.readouterr().out
    assert "or on a phone" in told
    assert ADDRESS in told


def test_a_name_that_comes_late_is_waited_for(
    machine: Machine, capsys: pytest.CaptureFixture[str]
) -> None:
    machine.known_after = 14 * 60
    share.main([])
    told = capsys.readouterr().out
    assert told.count("This can take 15 minutes") == 1
    assert told.index("15 minutes") < told.index(ADDRESS)  # which is said once it works
    assert machine.done == [*START, END]


def test_a_known_name_may_need_some_seconds_more(
    machine: Machine, capsys: pytest.CaptureFixture[str]
) -> None:
    machine.opens_after = 20
    share.main([])
    told = capsys.readouterr().out
    assert ADDRESS in told
    assert "cannot open" not in told


def test_a_name_that_never_comes_ends_it(machine: Machine) -> None:
    machine.known_after = 1e9
    with pytest.raises(SystemExit, match="Try again later"):
        share.main([])
    assert not machine.running
    assert machine.now < 21 * 60


def test_it_says_when_the_door_has_closed(
    machine: Machine, capsys: pytest.CaptureFixture[str]
) -> None:
    machine.then = lambda: machine.running.discard("visitors")
    assert share.main([]) == 0
    assert "The link has ended." in capsys.readouterr().out
    assert machine.done[-1] == END


def test_ctrl_c_while_it_opens_ends_it_too(
    machine: Machine, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(share, "link", machine.interrupt)
    assert share.main([]) == 0
    assert machine.done == [*START, END]


def test_it_can_be_ended_without_its_window(
    machine: Machine, capsys: pytest.CaptureFixture[str]
) -> None:
    machine.running = set(share.BOTH)
    assert share.main(["--stop"]) == 0
    assert machine.done == [END]
    assert "No link is open." in capsys.readouterr().out


@pytest.mark.usefixtures("docker")
@pytest.mark.parametrize("profile", ["share", "*"])
def test_compose_takes_the_commands(machine: Machine, profile: str) -> None:
    """The real one: it refuses a profile whose services need one of another."""
    share.main([])
    others = {line.split()[3] for line in machine.asked if line.startswith("docker compose ")}
    assert profile in {"share", *others}
    output(
        "docker", "compose", "--env-file", "deploy/e2e/e2e.env", "--profile", profile,
        "config", "--quiet",
    )  # fmt: skip


# ---------------------------------------------------------------- what Compose starts
def test_the_tunnel_reaches_the_door_and_nothing_else() -> None:
    assert TUNNEL["networks"] == ["link"]
    in_it = {name for name, one in COMPOSE["services"].items() if "link" in one.get("networks", [])}
    assert in_it == set(share.BOTH)
    assert TUNNEL["command"][-2:] == ["--url", "http://visitors:8080"]
    assert "--protocol http2" in " ".join(TUNNEL["command"])  # by TCP, which way_out() tries
    assert TUNNEL["depends_on"] == {"visitors": {"condition": "service_healthy"}}


def test_neither_has_a_secret_or_a_port_or_comes_back() -> None:
    for service in (VISITORS, TUNNEL):
        assert not {"ports", "volumes", "env_file", "secrets"} & set(service)
        assert service["restart"] == "no"
        assert service["profiles"] == ["share"]  # never with `task up`
    assert "environment" not in TUNNEL
    assert "${" not in str(VISITORS["environment"])
    assert VISITORS["environment"]["ADMIN_SIGN_IN"] == "off"


def test_the_door_is_the_dashboard_and_closes_when_it_says() -> None:
    dashboard = COMPOSE["services"]["dashboard"]
    assert VISITORS["image"] == dashboard["image"]
    assert VISITORS["environment"]["API_URL"] == dashboard["environment"]["API_URL"]
    assert VISITORS["entrypoint"][:2] == ["timeout", str(share.HOURS * 3600)]


# ---------------------------------------------------------------- asking an address
@pytest.fixture
def website() -> Iterator[str]:
    class Answers(http.server.BaseHTTPRequestHandler):
        def do_GET(self) -> None:
            self.send_response(200 if self.path == "/ok" else 503)
            self.end_headers()
            self.wfile.write(b"fine")

        def log_message(self, *_: Any) -> None:
            pass

    with http.server.HTTPServer(("127.0.0.1", 0), Answers) as server:
        threading.Thread(target=server.serve_forever, daemon=True).start()
        yield f"http://127.0.0.1:{server.server_port}"
        server.shutdown()


def test_only_a_page_that_is_there_counts_as_an_answer(website: str) -> None:
    assert share.ask(f"{website}/ok") == b"fine"
    assert share.ask(f"{website}/broken") is None


def test_nobody_there_is_no_answer() -> None:
    assert share.ask("http://127.0.0.1:1/") is None


def test_the_way_out_is_tried_for_real(website: str, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(share, "CLOUDFLARE", ("127.0.0.1", int(website.rsplit(":", 1)[1])))
    assert share.way_out()
    monkeypatch.setattr(share, "CLOUDFLARE", ("127.0.0.1", 1))
    assert not share.way_out()
