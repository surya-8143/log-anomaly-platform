"""The nightly copies of the databases (ADR 0102): the job's own commands, in its own images,
against a real Postgres and a storage that is played by nginx. Then the way back."""

import re
import shlex
import time
from collections.abc import Callable, Iterator
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any

import pytest
import server
import yaml
from testcontainers.core.container import DockerContainer
from testcontainers.core.network import Network
from testcontainers.core.wait_strategies import ExecWaitStrategy

from deploy_testing import ROOT, compose_image, helm, ok, run

pytestmark = pytest.mark.usefixtures("docker")

NAME = "platform-db"
PLACE = "/p/the-token/n/mine/b/copies/o/"
# Like the address that Oracle gives: it takes files, and does nothing else. The files are
# readable for all: on Linux nginx would keep them from whoever runs the tests.
STORAGE = f"""
server {{
  listen 80;
  location {PLACE} {{
    alias /copies/;
    dav_methods PUT; create_full_put_path on; client_max_body_size 1g;
    dav_access all:r;
    limit_except PUT {{ deny all; }}
  }}
}}
"""
# As the services make it: a table by day, a schema that belongs to another role.
TABLES = """
CREATE ROLE platform_api LOGIN;
CREATE TABLE log_events (time timestamptz, line text, PRIMARY KEY (time, line))
  PARTITION BY RANGE (time);
CREATE INDEX ON log_events (line);
CREATE TABLE log_events_20261228 PARTITION OF log_events
  FOR VALUES FROM ('2026-12-28') TO ('2026-12-29');
CREATE TABLE log_counts (minute timestamptz, lines int);
CREATE SCHEMA detector;
CREATE TABLE detector.training_windows (start_at timestamptz, lines int);
CREATE TABLE detector.shadow_minutes (start_at timestamptz, version int);
CREATE SCHEMA api AUTHORIZATION platform_api;
CREATE TABLE api.users (id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY, name text UNIQUE);
ALTER TABLE api.users OWNER TO platform_api;
"""


@pytest.fixture(scope="module")
def pod(charts: Path) -> dict[str, Any]:
    folder = charts / "platform"
    files = [str(folder / f"values-{name}.yaml") for name in ("local", "prod")]
    done = helm("template", "platform", str(folder), "--values", files[0], "--values", files[1])
    assert done.returncode == 0, done.stderr
    (job,) = [
        one
        for one in yaml.safe_load_all(done.stdout)
        if one and one["kind"] == "CronJob" and one["metadata"]["name"] == f"{NAME}-backup"
    ]
    found: dict[str, Any] = job["spec"]["jobTemplate"]["spec"]["template"]["spec"]
    return found


@pytest.fixture(scope="module")
def copies(tmp_path_factory: pytest.TempPathFactory) -> Path:
    folder = tmp_path_factory.mktemp("copies")
    folder.chmod(0o777)  # each container is another user
    return folder


def postgres() -> DockerContainer:
    return (
        DockerContainer(compose_image(NAME))
        .with_env("POSTGRES_USER", "platform")
        .with_env("POSTGRES_PASSWORD", "the-password")
        .waiting_for(ExecWaitStrategy(["pg_isready", "-h", "127.0.0.1", "-U", "platform"]))
    )


def ask(database: DockerContainer, sql: str) -> list[str]:
    said = ok(database, f'psql -U platform -v ON_ERROR_STOP=1 -qAt <<"END"\n{sql}\nEND')
    return said.split()


@pytest.fixture(scope="module")
def database(network: Network) -> Iterator[DockerContainer]:
    with postgres().with_network(network).with_network_aliases(NAME) as database:
        ask(database, TABLES)
        ask(database, "INSERT INTO log_events VALUES ('2026-12-28 10:00+00', 'a-line');")
        ask(database, "INSERT INTO log_counts VALUES ('2026-12-28 10:00+00', 1);")
        ask(database, "INSERT INTO detector.training_windows VALUES ('2026-12-28 10:00+00', 7);")
        ask(database, "INSERT INTO detector.shadow_minutes VALUES ('2026-12-28 10:00+00', 2);")
        ask(database, "INSERT INTO api.users (name) VALUES ('ada'), ('bob');")
        yield database


@pytest.fixture(scope="module")
def storage(network: Network, copies: Path) -> Iterator[DockerContainer]:
    nginx = re.search(r"^FROM (nginx:\S+)$", (ROOT / "dashboard/Dockerfile").read_text(), re.M)
    assert nginx
    container = (
        DockerContainer(nginx[1])
        .with_network(network)
        .with_network_aliases("storage")
        .with_volume_mapping(str(copies), "/copies", "rw")
        .with_command(["sh", "-c", f"cat > /etc/nginx/conf.d/default.conf <<'END'\n{STORAGE}\nEND\n"
                       "exec nginx -g 'daemon off;'"])
        .waiting_for(ExecWaitStrategy(["nc", "-z", "127.0.0.1", "80"]))
    )  # fmt: skip
    with container:
        yield container


Step = Callable[..., tuple[int, str]]


@pytest.fixture
def step(pod: dict[str, Any], network: Network, tmp_path: Path) -> Step:
    """Runs one container of the pod, as Kubernetes would: how it ended, and what it said.
    `changed`: what a setting is here instead."""
    between = tmp_path / "copy"
    between.mkdir()
    between.chmod(0o777)
    secrets = {"PGPASSWORD": "the-password", "BACKUP_URL": f"http://storage{PLACE}"}

    def run_it(which: str, **changed: str) -> tuple[int, str]:
        (told,) = [one for one in pod["initContainers"] + pod["containers"] if one["name"] == which]
        container = (
            DockerContainer(told["image"])
            .with_network(network)
            .with_volume_mapping(str(between), "/copy", "rw")
            .with_tmpfs_mount("/tmp")  # noqa: S108 (in the container)
            .with_kwargs(
                user=str(pod["securityContext"]["runAsUser"]),
                read_only=True,
                cap_drop=["ALL"],
                entrypoint=told["command"],
            )
        )
        for one in told["env"]:
            name = one["name"]
            container.with_env(name, changed.get(name) or one.get("value") or secrets[name])
        with container:
            ended = container.get_wrapped_container().wait(timeout=60)
            out, err = container.get_logs()
        return int(ended["StatusCode"]), (out + err).decode()

    return run_it


def test_a_night_and_the_way_back(
    step: Step, database: DockerContainer, storage: DockerContainer, copies: Path
) -> None:
    code, said = step("dump")
    assert code == 0, said
    code, said = step("send")
    assert code == 0, said

    (file,) = copies.glob("*/*")
    assert file.parent.name == NAME
    assert re.fullmatch(r"20\d\d-\d\d-\d\dT\d{4}Z\.dump", file.name)
    assert re.fullmatch(rf"sent {NAME}/{file.name}, {file.stat().st_size} bytes\n", said)

    there = f"/copies/{NAME}/{file.name}"
    put_back = f"sh -euc {shlex.quote(server.REPLACE)} sh platform < {there}"
    with postgres().with_volume_mapping(str(copies), "/copies", "ro") as new:
        assert "dbname: platform\n" in ok(new, f"pg_restore --list < {there}")
        # A new server where the programs have not made their role yet. Nothing is lost.
        ask(new, "CREATE TABLE mine (); ")
        code, said = run(new, put_back)
        assert code != 0
        assert 'role "platform_api" does not exist' in said
        assert ask(new, "SELECT to_regclass('mine')") == ["mine"]

        # They have, and are a version ahead. One of them is at work.
        ask(new, TABLES)
        ask(new, "CREATE TABLE newer (); INSERT INTO api.users (name) VALUES ('visitor');")
        at_work = ["psql", "-U", "platform", "-c", "SELECT pg_sleep(60)"]
        new.get_wrapped_container().exec_run(at_work, detach=True)
        ok(new, put_back)
        assert ask(new, "SELECT to_regclass('newer') IS NULL") == ["t"]
        assert ask(new, "SELECT name FROM api.users ORDER BY id") == ["ada", "bob"]
        # The next one gets a number of its own, and the role still owns what is its.
        assert ask(new, "INSERT INTO api.users (name) VALUES ('eve') RETURNING id") == ["3"]
        assert ask(new, "SELECT tableowner FROM pg_tables WHERE schemaname = 'api'") == [
            "platform_api"
        ]
        # The log lines and their counts are not in it, but the tables for them are.
        assert ask(new, "SELECT count(*) FROM log_events") == ["0"]
        assert ask(new, "SELECT count(*) FROM log_counts") == ["0"]
        # New models can be trained from it, and none gets the trial of an old one (ADR 0107).
        assert ask(new, "SELECT count(*) FROM detector.training_windows") == ["1"]
        assert ask(new, "SELECT count(*) FROM detector.shadow_minutes") == ["0"]

        # What was there can be looked at, until the next time.
        before = "psql -U platform -d platform_before -Atc 'SELECT name FROM api.users'"
        assert ok(new, before).split() == ["visitor"]
        ok(new, put_back)
        assert ok(new, before).split() == ["ada", "bob", "eve"]
    assert ask(database, "SELECT count(*) FROM log_events") == ["1"]


def test_nobody_can_read_a_copy_with_the_servers_address(storage: DockerContainer) -> None:
    """So it is with Oracle's, and the rest of the test stands on it."""
    code, said = run(storage, f"wget -S -qO- http://127.0.0.1{PLACE}platform-db/ 2>&1")
    assert code != 0
    assert "403" in said


def test_a_copy_that_did_not_arrive_is_a_failure(
    step: Step, database: DockerContainer, storage: DockerContainer
) -> None:
    code, said = step("dump")
    assert code == 0, said

    code, said = step("send", BACKUP_URL="http://storage/p/another/o/")

    assert code != 0
    assert "sent" not in said
    assert "curl: (" in said
    assert "/p/" not in said  # who reads the log does not learn the address


def test_it_waits_for_a_database_that_answers_late(step: Step, network: Network) -> None:
    """In a cluster every one does: a new pod is let through some seconds after it starts."""
    with ThreadPoolExecutor() as pool:
        dump = pool.submit(step, "dump", PGHOST="late")
        time.sleep(3)
        with postgres().with_network(network).with_network_aliases("late"):
            code, said = dump.result()
    assert code == 0, said


def test_without_a_whole_copy_nothing_is_sent(step: Step, database: DockerContainer) -> None:
    code, said = step("dump", PGPASSWORD="another")
    assert code != 0
    assert "password authentication failed" in said
