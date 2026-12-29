"""Prometheus and Grafana (observability/, ADR 0093): that they ask for numbers which the
services have, that every alert fires when it should, and that both start with these files,
without the internet and with no more rights than Compose gives them."""

import ast
import configparser
import json
import re
import time
from collections.abc import Iterator
from typing import Any

import pytest
import yaml
from testcontainers.core.container import DockerContainer
from testcontainers.core.network import Network
from testcontainers.core.wait_strategies import ExecWaitStrategy

from deploy_testing import ROOT, ok, run

FOLDER = ROOT / "observability"
COMPOSE: dict[str, dict[str, Any]] = yaml.safe_load(
    (ROOT / "docker-compose.yml").read_text(encoding="utf-8")
)["services"]
CONFIG = yaml.safe_load((FOLDER / "prometheus/prometheus.yml").read_text(encoding="utf-8"))
RULES = [
    rule
    for group in yaml.safe_load((FOLDER / "prometheus/alerts.yml").read_text(encoding="utf-8"))[
        "groups"
    ]
    for rule in group["rules"]
]
ALERTS_TEST = ROOT / "deploy/tests/alerts_test.yml"
DASHBOARDS = {
    path.stem: json.loads(path.read_text(encoding="utf-8"))
    for path in sorted((FOLDER / "grafana/dashboards").glob("*.json"))
}
PANELS = {
    f"{name}: {panel['title']}": panel
    for name, dashboard in DASHBOARDS.items()
    for panel in dashboard["panels"]
    if panel["type"] != "row"
}


def queries() -> dict[str, str]:
    """Everything that is asked of Prometheus, by what asks."""
    found = {rule["alert"]: rule["expr"] for rule in RULES}
    for name, panel in PANELS.items():
        found |= {f"{name} ({one['refId']})": one["expr"] for one in panel["targets"]}
    for name, dashboard in DASHBOARDS.items():
        for one in dashboard["annotations"]["list"]:
            found[f"{name}: {one['name']}"] = one["expr"]
    return found


QUERIES = queries()


# ---------------------------------------------------------------- numbers that there are
REQUESTS = "http_server_request_duration_seconds"
OF_EVERY_TARGET = {"job", "instance", "part"}  # labels that Prometheus adds
OTHERS = {  # not defined in the services: Prometheus' own, and of the client libraries
    "up": set(),
    "ALERTS": {"alertname", "alertstate", "severity"},
    "process_start_time_seconds": set(),
    "process_resident_memory_bytes": set(),
    "process_cpu_seconds_total": set(),
}


def published() -> dict[str, set[str]]:
    """The numbers that the Python services define, with their labels. A histogram is three."""
    found: dict[str, set[str]] = {name: set(labels) for name, labels in OTHERS.items()}
    for path in ROOT.glob("services/*/src/**/*.py"):
        for call in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            if not (isinstance(call, ast.Call) and isinstance(call.func, ast.Name) and call.args):
                continue
            kind, first = call.func.id, call.args[0]
            if kind not in {"Counter", "Gauge", "Histogram"} or not isinstance(first, ast.Constant):
                continue
            labels = set(ast.literal_eval(call.args[2])) if len(call.args) > 2 else set()
            name = str(first.value)
            parts = {"_bucket": {"le"}, "_count": set(), "_sum": set()}
            for end, more in parts.items() if kind == "Histogram" else [("", set[str]())]:
                found[name + end] = labels | more
    return found


PUBLISHED = published()
WORDS = {"and", "or", "unless", "bool", "offset", "group_left", "group_right"}


def asked(query: str) -> tuple[dict[str, set[str]], set[str]]:
    """The numbers in a query with the labels it filters each by, and those it groups by."""
    made = set(re.findall(r'label_replace\(.*?, "(\w+)", "', query))
    text = re.sub(r'"(?:[^"\\]|\\.)*"', "", query)
    grouping = r"\b(?:by|on|ignoring|without)\s*\(([^)]*)\)"
    grouped = {one.strip() for found in re.findall(grouping, text) for one in found.split(",")}
    text = re.sub(grouping, "", text)
    names: dict[str, set[str]] = {}
    for name, matchers in re.findall(r"(\w+)\{([^}]*)\}", text):
        names.setdefault(name, set()).update(re.findall(r"(\w+)\s*[=!]", matchers))
    text = re.sub(r"\{[^}]*\}|\[[^\]]*\]", "", text)
    for name in re.findall(r"(?<![\w.$])[a-zA-Z_]\w*\b(?!\s*\()", text):
        if name not in WORDS:
            names.setdefault(name, set())
    return names, grouped - made - {""}


def test_a_query_is_understood() -> None:
    """The test below would pass on a query it reads nothing from."""
    query = 'a_total > 4e9 and on () sum by (job, le) (rate(b{x="y", z=~"5.."}[5m])) or time() - c'
    assert asked(query) == ({"a_total": set(), "b": {"x", "z"}, "c": set()}, {"job", "le"})
    assert asked('sum by (k) (label_replace(rate(a[1m]), "k", "$1", "b", "(.)"))') == (
        {"a": set()},
        set(),
    )


@pytest.mark.parametrize("who", QUERIES)
def test_it_asks_for_numbers_that_the_services_have(who: str) -> None:
    """A name that nobody publishes is no error: the panel is empty, and the alert silent."""
    names, grouped = asked(QUERIES[who])
    assert names
    assert set(names) <= set(PUBLISHED)
    for name, labels in names.items():
        assert labels <= PUBLISHED[name] | OF_EVERY_TARGET, name
    assert grouped <= OF_EVERY_TARGET.union(*(PUBLISHED[name] for name in names))


def test_every_service_that_answers_requests_counts_them_by_the_same_name() -> None:
    for service in ("shop-storefront", "shop-orders", "shop-payments", "platform-api"):
        files = [
            path
            for path in (ROOT / "services" / service).rglob("*")
            if path.suffix in {".go", ".py", ".ts"} and "node_modules" not in path.parts
        ]
        assert any(
            f'"{REQUESTS}"' in path.read_text(encoding="utf-8")
            for path in files
            if "test" not in path.name
        ), service


def test_every_service_of_ours_is_read() -> None:
    static, by_dns, _ = CONFIG["scrape_configs"]
    names = {
        target.split(":")[0]: group["labels"]["part"]
        for group in static["static_configs"]
        for target in group["targets"]
    }
    assert set(names) | {by_dns["job_name"]} == {path.name for path in ROOT.glob("services/*")}
    assert {name for name, part in names.items() if part == "shop"} == {
        name for name in names if name.startswith("shop-")
    }


def test_prometheus_keeps_no_more_than_its_disk_holds() -> None:
    """It counts what it has written, and makes room only afterwards."""
    chart = ROOT / "deploy/helm/observability/charts/prometheus/values.yaml"
    size = yaml.safe_load(chart.read_text(encoding="utf-8"))["volume"]["size"]
    (kept,) = [
        found[1]
        for one in COMPOSE["prometheus"]["command"]
        if (found := re.fullmatch(r"--storage\.tsdb\.retention\.size=(\d+)GB", one))
    ]
    assert int(kept) * 1.5 <= int(size.removesuffix("Gi"))


# ---------------------------------------------------------------- the alerts
@pytest.mark.parametrize("rule", RULES, ids=lambda rule: str(rule["alert"]))
def test_an_alert_says_how_bad_it_is_and_what_to_do(rule: dict[str, Any]) -> None:
    assert rule["labels"]["severity"] in {"critical", "warning"}
    assert set(rule["annotations"]) == {"summary", "description"}


def test_every_alert_is_seen_firing() -> None:
    tests = yaml.safe_load(ALERTS_TEST.read_text(encoding="utf-8"))["tests"]
    fired = {
        case["alertname"]
        for one in tests
        for case in one.get("alert_rule_test", [])
        if case["exp_alerts"]
    }
    assert fired == {rule["alert"] for rule in RULES}


def test_the_lines_alert_comes_before_the_disk_is_full() -> None:
    chart = ROOT / "deploy/helm/platform/charts/platform-db/values.yaml"
    size = yaml.safe_load(chart.read_text(encoding="utf-8"))["volume"]["size"]
    (rule,) = [rule for rule in RULES if rule["alert"] == "LogStorageFilling"]
    limit = float(rule["expr"].split(">")[1])
    assert 0.6 < limit / (int(size.removesuffix("Gi")) * 2**30) < 0.8
    assert steps(PANELS["platform: Stored log lines"])[-1] == limit


@pytest.mark.parametrize(
    ("alert", "panel"),
    [
        ("NewKindsOfLines", "New kinds of lines in a day"),
        ("LinesDrifted", "Drift of the lines"),
        ("ScoresDrifted", "Drift of the scores"),
    ],
)
def test_the_dashed_line_is_where_the_alert_on_drift_comes(alert: str, panel: str) -> None:
    (rule,) = [rule for rule in RULES if rule["alert"] == alert]
    limit = float(re.split(r">=?", rule["expr"])[1])
    assert steps(PANELS[f"shop: {panel}"])[-1] == limit


# ---------------------------------------------------------------- the dashboards
def steps(panel: dict[str, Any]) -> list[float | None]:
    return [one["value"] for one in panel["fieldConfig"]["defaults"]["thresholds"]["steps"]]


def test_a_dashboards_file_has_its_name() -> None:
    assert {name: one["uid"] for name, one in DASHBOARDS.items()} == {
        name: name for name in DASHBOARDS
    }
    home = (FOLDER / "grafana/grafana.ini").read_text(encoding="utf-8")
    assert "default_home_dashboard_path = /etc/dashboards/platform.json" in home


def test_an_edited_dashboard_arrives_while_grafana_runs() -> None:
    """Up to 10 it waits for the file system's events, which Docker on Windows does not pass on."""
    text = (FOLDER / "grafana/provisioning/dashboards/files.yaml").read_text(encoding="utf-8")
    (provider,) = yaml.safe_load(text)["providers"]
    assert provider["updateIntervalSeconds"] > 10


def test_settings_that_a_running_grafana_does_not_show() -> None:
    """Statistics would go out once a day. A password is ignored either way while there is no
    account, so this is the second lock."""
    settings = configparser.ConfigParser()
    settings.read(FOLDER / "grafana/grafana.ini", encoding="utf-8")
    assert settings.getboolean("analytics", "reporting_enabled") is False
    assert settings.getboolean("auth.basic", "enabled") is False


@pytest.mark.parametrize("name", PANELS)
def test_a_panel_can_be_read(name: str) -> None:
    panel = PANELS[name]
    assert panel["description"]
    assert panel["datasource"] == {"type": "prometheus", "uid": "prometheus"}
    assert all(one["datasource"] == panel["datasource"] for one in panel["targets"])
    if panel["type"] == "timeseries":
        defaults = panel["fieldConfig"]["defaults"]
        assert defaults["unit"]
        # A scale in steps of ten has no 0.
        logarithmic = defaults["custom"].get("scaleDistribution", {}).get("type") == "log"
        assert defaults["min"] > 0 if logarithmic else defaults["min"] == 0
        assert panel["options"]["legend"]["showLegend"] is True
    if panel["type"] == "state-timeline":  # with thresholds it shows "1+" and not the words
        defaults = panel["fieldConfig"]["defaults"]
        assert defaults["color"]["mode"] != "thresholds"
        assert all(one["text"] for one in defaults["mappings"][0]["options"].values())
    # Never two scales in one panel.
    assert "axisPlacement" not in json.dumps(panel)


def test_a_service_has_the_same_color_everywhere() -> None:
    colors: dict[str, set[str]] = {}
    for panel in PANELS.values():
        for one in panel["fieldConfig"]["overrides"]:
            for change in one["properties"]:
                if change["id"] == "color":
                    colors.setdefault(one["matcher"]["options"], set()).add(
                        change["value"]["fixedColor"]
                    )
    services = {path.name for path in ROOT.glob("services/*")}
    assert services <= set(colors)
    assert all(len(colors[name]) == 1 for name in services)
    assert len({color for name in services for color in colors[name]}) == len(services)


# ---------------------------------------------------------------- the programs themselves
def as_in_compose(name: str, network: Network) -> DockerContainer:
    """With its files, its settings and no more rights. Its disk is a new one: Docker makes it,
    since the image declares the folder a volume."""
    service = COMPOSE[name]
    container = (
        DockerContainer(service["image"])
        .with_network(network)
        .with_network_aliases(name)
        .with_command(service.get("command", []))
        .with_kwargs(
            read_only=service["read_only"],
            cap_drop=service["cap_drop"],
            security_opt=service["security_opt"],
            mem_limit=service["mem_limit"],
        )
        .waiting_for(ExecWaitStrategy(service["healthcheck"]["test"][1:]).with_startup_timeout(60))
    )
    for folder in service["tmpfs"]:
        container.with_tmpfs_mount(folder)
    for one in service["volumes"]:
        if one.startswith("./"):
            here, there, mode = one.split(":")
            container.with_volume_mapping(ROOT / here, there, mode)
    if name == "prometheus":
        container.with_volume_mapping(ALERTS_TEST, "/tests/alerts_test.yml", "ro")
    return container


@pytest.fixture(scope="module")
def alone(docker: None) -> Iterator[Network]:
    """A network that leads nowhere else."""
    with Network(docker_network_kw={"internal": True}) as network:
        yield network


@pytest.fixture(scope="module")
def prometheus(alone: Network) -> Iterator[DockerContainer]:
    with as_in_compose("prometheus", alone) as container:
        yield container


@pytest.fixture(scope="module")
def grafana(alone: Network, prometheus: DockerContainer) -> Iterator[DockerContainer]:
    with as_in_compose("grafana", alone) as container:
        yield container


def test_the_files_are_right(prometheus: DockerContainer) -> None:
    ok(prometheus, "promtool check config --lint=all --lint-fatal /etc/prometheus/prometheus.yml")


def test_the_alerts_fire_when_they_should(prometheus: DockerContainer) -> None:
    ok(prometheus, "promtool test rules /tests/alerts_test.yml")


@pytest.mark.parametrize("who", [name for name in QUERIES if ":" in name])
def test_prometheus_understands_what_the_dashboards_ask(
    who: str, prometheus: DockerContainer
) -> None:
    query = QUERIES[who].replace("$__rate_interval", "1m").replace("'", "'\\''")
    ok(prometheus, f"promtool query instant http://127.0.0.1:9090 '{query}'")


def test_prometheus_looks_for_every_service(prometheus: DockerContainer) -> None:
    """None is there: each is known all the same, and the rules are checked."""
    deadline = time.monotonic() + 45
    down: set[str] = set()
    while time.monotonic() < deadline and len(down) < 7:
        time.sleep(1)
        found = ok(prometheus, "promtool query instant http://127.0.0.1:9090 'up == 0'")
        down = set(re.findall(r'job="([\w-]+)"', found))
    assert down == {path.name for path in ROOT.glob("services/*")} - {"platform-api"}


def asks(grafana: DockerContainer, path: str, *more: str) -> tuple[int, Any]:
    """The status and the answer, for somebody who has not signed in."""
    code, output = run(
        grafana,
        f"curl -s -w '\\n%{{http_code}}' {' '.join(more)} 'http://127.0.0.1:3000{path}'",
    )
    assert code == 0, output
    body, status = output.rsplit("\n", 1)
    return int(status), json.loads(body) if body.startswith(("{", "[")) else body


def test_grafana_has_the_dashboards_and_opens_with_the_first(grafana: DockerContainer) -> None:
    _, found = asks(grafana, "/api/search?type=dash-db")
    assert {one["uid"] for one in found} == set(DASHBOARDS)
    for name, dashboard in DASHBOARDS.items():
        _, shown = asks(grafana, f"/api/dashboards/uid/{name}")
        assert shown["meta"]["provisioned"] is True
        assert [one["title"] for one in shown["dashboard"]["panels"]] == [
            one["title"] for one in dashboard["panels"]
        ]
    _, home = asks(grafana, "/api/dashboards/home")
    assert home["redirectUri"].endswith("/platform-health")


def test_grafana_reads_prometheus(grafana: DockerContainer) -> None:
    query = {
        "from": "now-5m",
        "to": "now",
        "queries": [
            {
                "refId": "A",
                "datasource": {"type": "prometheus", "uid": "prometheus"},
                "expr": 'up{job="prometheus"}',
                "instant": True,
            }
        ],
    }
    deadline = time.monotonic() + 45
    values: list[Any] = []
    while time.monotonic() < deadline and not values:
        time.sleep(1)
        status, answer = asks(
            grafana,
            "/api/ds/query",
            AS_JSON,
            f"-d '{json.dumps(query)}'",
        )
        assert status == 200, answer
        frames = answer["results"]["A"]["frames"]
        values = frames[0]["data"]["values"] if frames else []
    assert values[-1] == [1]


AS_JSON = "-H 'Content-Type: application/json'"


@pytest.mark.parametrize(
    ("path", "more"),
    [
        ("/api/admin/settings", ()),
        ("/api/org/users", ()),
        ("/api/admin/settings", ("-u admin:admin",)),  # its usual first password
        ("/api/dashboards/db", (AS_JSON, "-d '{\"dashboard\": {}}'")),
        ("/api/datasources", (AS_JSON, '-d \'{"name": "x", "type": "graphite"}\'')),
    ],
)
def test_who_only_looks_may_change_nothing(
    path: str, more: tuple[str, ...], grafana: DockerContainer
) -> None:
    status, _ = asks(grafana, path, *more)
    assert status == 403


def test_grafana_has_no_way_to_sign_in(grafana: DockerContainer) -> None:
    status, answer = asks(
        grafana, "/login", AS_JSON, '-d \'{"user": "admin", "password": "admin"}\''
    )
    assert (status, answer["messageId"]) == (400, "auth.client.notConfigured")
    out, err = grafana.get_logs()
    assert b"Created default admin" not in out + err


def test_neither_tries_to_call_the_internet(
    grafana: DockerContainer, prometheus: DockerContainer
) -> None:
    """There is none here, so a try would be an error in the log."""
    for container in (grafana, prometheus):
        out, err = container.get_logs()
        text = (out + err).decode()
        assert not re.search(r"grafana\.(com|org)|gravatar|raintank", text)
