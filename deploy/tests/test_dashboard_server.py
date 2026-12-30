"""The dashboard's web server (dashboard/nginx.conf, ADR 0072), run by the nginx it is built
on: whom it takes a visitor for, alone on the laptop and behind the entrance of a cluster
(ADR 0098), since the API counts sign-ins by that address; and what it keeps from those who
have a link (ADR 0110)."""

import json
import re
from collections.abc import Iterator
from typing import Any

import pytest
import yaml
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
    location /api/auth { return 200 "the API got $request_uri"; }
    location /api/admins { return 403 "the API's own word"; }
  }
}
"""


DOCKERFILE = (ROOT / "dashboard/Dockerfile").read_text(encoding="utf-8")
VISITORS: dict[str, Any] = yaml.safe_load(
    (ROOT / "docker-compose.yml").read_text(encoding="utf-8")
)["services"]["visitors"]


def told_in_dockerfile(pattern: str) -> str:
    (found,) = re.findall(pattern, DOCKERFILE, re.M)
    return str(found)


def web_server(**settings: str) -> DockerContainer:
    """With the image's settings, or others."""
    dashboard = ROOT / "dashboard"
    settings = {
        "TRUSTED_PROXY": told_in_dockerfile(r"TRUSTED_PROXY=(\S+)"),
        "ADMIN_SIGN_IN": told_in_dockerfile(r"ADMIN_SIGN_IN=(\S+)$"),
        **settings,
        "API_URL": "http://127.0.0.1:9000",
    }
    container = (
        DockerContainer(told_in_dockerfile(r"^FROM (nginx:\S+)$"))
        .with_kwargs(user="101")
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
    return container


def serve(**settings: str) -> Iterator[DockerContainer]:
    with web_server(**settings) as container:
        code, told = run(container, f"cat > /tmp/stand-in.conf <<'END'\n{API}\nEND")
        assert code == 0, told
        code, told = run(container, "nginx -c /tmp/stand-in.conf")
        assert code == 0, told
        yield container


@pytest.fixture(scope="module")
def alone(docker: None) -> Iterator[DockerContainer]:
    yield from serve()


@pytest.fixture(scope="module")
def behind(docker: None) -> Iterator[DockerContainer]:
    """Whoever calls from inside the container is the proxy here."""
    yield from serve(TRUSTED_PROXY="127.0.0.0/8")


@pytest.fixture(scope="module")
def for_visitors(docker: None) -> Iterator[DockerContainer]:
    """The copy that the link leads to, with Compose's settings."""
    yield from serve(**VISITORS["environment"])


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


# ---------------------------------------------------------------- those who have a link (ADR 0110)
SIGN_IN = "/api/auth/login"


def post(container: DockerContainer, path: str) -> str:
    """The answer to a POST, with its first line and headers."""
    return run(container, f"wget -S -O- --post-data=x 'http://127.0.0.1:8080{path}' 2>&1")[1]


def answer(container: DockerContainer, path: str) -> tuple[int, str]:
    """Its status, and all of it: wget keeps the body of a refusal to itself, nc does not."""
    asked = f"POST {path} HTTP/1.0\\r\\nHost: x\\r\\nContent-Length: 0\\r\\n\\r\\n"
    told = run(container, f"(printf '{asked}'; sleep 0.5) | nc 127.0.0.1 8080")[1]
    return int(told.split()[1]), told


@pytest.mark.parametrize(
    "path",
    [
        SIGN_IN,
        f"{SIGN_IN}?a=b",
        f"/{SIGN_IN}",
        "/api/auth/%6cogin",
        "/api/./auth/login",
        "/api/health/../auth/login",
        "/api%2Fauth%2Flogin",
    ],
)
def test_with_a_link_nobody_can_sign_in_as_the_admin(
    for_visitors: DockerContainer, path: str
) -> None:
    status, told = answer(for_visitors, path.replace("%", "%%"))  # for printf
    assert status == 403
    assert "Content-Type: application/problem+json" in told
    problem = json.loads(told.splitlines()[-1])
    assert problem["status"] == 403
    assert problem["detail"] == "Here you can only try the demo."


@pytest.mark.parametrize("path", ["/api/auth/demo", "/api/auth/refresh", "/api/auth/logout"])
def test_with_a_link_the_demo_is_open(for_visitors: DockerContainer, path: str) -> None:
    assert f"the API got {path}" in post(for_visitors, path)


def test_with_a_link_each_visitor_has_an_address(for_visitors: DockerContainer) -> None:
    """The last one is what the tunnel's service saw; before it is what the visitor claims."""
    asked = ask(for_visitors, "X-Forwarded-For: 198.51.100.1, 203.0.113.9")
    assert asked[0] == "203.0.113.9|http"


def test_without_a_link_the_admin_signs_in_as_ever(
    alone: DockerContainer, behind: DockerContainer
) -> None:
    for container in (alone, behind):
        assert f"the API got {SIGN_IN}" in post(container, SIGN_IN)


def test_the_apis_own_refusals_stay_its_own(for_visitors: DockerContainer) -> None:
    status, told = answer(for_visitors, "/api/admins")
    assert (status, told.splitlines()[-1]) == (403, "the API's own word")


@pytest.mark.usefixtures("docker")
@pytest.mark.parametrize("setting", ["", "onn", "true"])
def test_a_misspelt_setting_closes(setting: str) -> None:
    for container in serve(ADMIN_SIGN_IN=setting):
        assert answer(container, SIGN_IN)[0] == 403


def test_a_password_is_taken_in_one_place_only() -> None:
    """Another one would have to be closed as well (nginx.conf)."""
    api = json.loads((ROOT / "contracts/openapi.json").read_text(encoding="utf-8"))
    secret = {
        f"#/components/schemas/{name}"
        for name, schema in api["components"]["schemas"].items()
        if any("password" in field.lower() for field in schema.get("properties", {}))
    }
    assert secret
    taking = {
        path
        for path, methods in api["paths"].items()
        for method in methods.values()
        if any(name in json.dumps(method.get("requestBody", {})) for name in secret)
    }
    assert taking == {SIGN_IN}


@pytest.mark.usefixtures("docker")
def test_the_door_opens_only_if_it_keeps_the_admin_out(for_visitors: DockerContainer) -> None:
    """Compose's check, which the tunnel waits for. An image from before does not pass it."""
    (kind, check) = VISITORS["healthcheck"]["test"]
    assert kind == "CMD-SHELL"
    assert run(for_visitors, check)[0] == 0
    for older in serve(ADMIN_SIGN_IN="on"):
        assert run(older, check)[0] != 0


@pytest.mark.usefixtures("docker")
def test_the_door_closes_by_itself() -> None:
    """Whatever became of `task share`. (After 4 seconds here.)"""
    timeout, limit, start = VISITORS["entrypoint"]
    assert int(limit) == 8 * 3600
    container = web_server(**VISITORS["environment"]).with_kwargs(
        user="101", entrypoint=[timeout, "4", start]
    )
    with container.with_command(VISITORS["command"]):
        wrapped = container.get_wrapped_container()
        assert wrapped.wait(timeout=30)["StatusCode"] in {0, 143}
