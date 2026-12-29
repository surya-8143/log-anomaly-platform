"""The dashboard's web server (dashboard/nginx.conf, ADR 0072), run by the nginx it is built
on: whom it takes a visitor for, alone on the laptop and behind the entrance of a cluster
(ADR 0098). The API counts sign-ins by that address."""

import re
from collections.abc import Iterator

import pytest
from testcontainers.core.container import DockerContainer
from testcontainers.core.wait_strategies import ExecWaitStrategy

from deploy_testing import ROOT, run

# In place of the API: it answers with what it was told about the visitor.
API = r"""
pid /tmp/api.pid;
events {}
http {
  client_body_temp_path /tmp/a; proxy_temp_path /tmp/b; fastcgi_temp_path /tmp/c;
  uwsgi_temp_path /tmp/d; scgi_temp_path /tmp/e;
  server {
    listen 127.0.0.1:9000;
    location / { return 200 "$http_x_forwarded_for|$http_x_forwarded_proto"; }
  }
}
"""


DOCKERFILE = (ROOT / "dashboard/Dockerfile").read_text(encoding="utf-8")


def told_in_dockerfile(pattern: str) -> str:
    (found,) = re.findall(pattern, DOCKERFILE, re.M)
    return str(found)


def serve(**settings: str) -> Iterator[DockerContainer]:
    dashboard = ROOT / "dashboard"
    container = (
        DockerContainer(told_in_dockerfile(r"^FROM (nginx:\S+)$"))
        .with_kwargs(user="101")
        .with_env("API_URL", "http://127.0.0.1:9000")
        .with_env("NGINX_ENVSUBST_OUTPUT_DIR", "/tmp")  # noqa: S108 (in the container)
        .with_env("NGINX_ENTRYPOINT_LOCAL_RESOLVERS", "1")
        .with_volume_mapping(str(dashboard / "nginx.conf"), "/etc/nginx/nginx.conf")
        .with_volume_mapping(
            str(dashboard / "api.conf.template"), "/etc/nginx/templates/api.conf.template"
        )
        .waiting_for(ExecWaitStrategy(["wget", "-qO-", "http://127.0.0.1:8080/healthz"]))
    )
    for name, value in settings.items():
        container = container.with_env(name, value)
    with container:
        code, told = run(container, f"cat > /tmp/stand-in.conf <<'END'\n{API}\nEND")
        assert code == 0, told
        code, told = run(container, "nginx -c /tmp/stand-in.conf")
        assert code == 0, told
        yield container


@pytest.fixture(scope="module")
def alone(docker: None) -> Iterator[DockerContainer]:
    yield from serve(TRUSTED_PROXY=told_in_dockerfile(r"TRUSTED_PROXY=(\S+)$"))


@pytest.fixture(scope="module")
def behind(docker: None) -> Iterator[DockerContainer]:
    """Whoever calls from inside the container is the proxy here."""
    yield from serve(TRUSTED_PROXY="127.0.0.0/8")


def ask(container: DockerContainer, *headers: str) -> tuple[str, str]:
    """What the API is told, and the headers of the answer."""
    sent = " ".join(f"--header '{header}'" for header in headers)
    code, told = run(container, f"wget -S -qO- {sent} http://127.0.0.1:8080/api/x 2>&1")
    assert code == 0, told
    return told.splitlines()[-1], told


def test_a_visitor_cannot_claim_another_address(alone: DockerContainer) -> None:
    """Otherwise each try to sign in could come from a new one, without a limit."""
    assert ask(alone, "X-Forwarded-For: 203.0.113.9")[0] == "127.0.0.1|http"


def test_behind_the_entrance_each_visitor_has_an_address(behind: DockerContainer) -> None:
    """Otherwise all of them have the entrance's, and ten wrong passwords keep everybody out."""
    asked = ask(behind, "X-Forwarded-For: 203.0.113.9", "X-Forwarded-Proto: https")
    assert asked[0] == "203.0.113.9|https"


def test_behind_the_entrance_only_its_own_word_counts(behind: DockerContainer) -> None:
    """The last address is the one that the entrance saw; a visitor can write any before it."""
    assert ask(behind, "X-Forwarded-For: 198.51.100.1, 203.0.113.9")[0] == "203.0.113.9|http"


def test_a_browser_that_came_by_https_is_told_to_stay(behind: DockerContainer) -> None:
    name = "Strict-Transport-Security: max-age=31536000"
    assert name in ask(behind, "X-Forwarded-Proto: https")[1]
    assert "Strict-Transport-Security" not in ask(behind)[1]
