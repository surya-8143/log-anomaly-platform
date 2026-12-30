"""The whole platform on Kubernetes, on this machine (ADR 0094): a k3d cluster in Docker.

    task k8s:up        make or start the cluster, and install in it what is in this folder
    task k8s:open      its pages, on this machine only, until Ctrl+C
    task k8s:stop      stop it; its data stays
    task k8s:down      delete it, with its data
    task k8s:kubectl -- -n platform get pods

`up` can be run again at any time: it changes only what is different. Its passwords and tokens
are those of Compose. Task reads them from `.env`; here they are environment variables, and go
to Kubernetes through a pipe, so they are in no command and in no message.

It has a login of its own to the cluster, in .cache/k8s. So it can never touch another one, and
the settings of your own `kubectl` stay as they are.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.request
from collections.abc import Callable, Iterable, Iterator
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager

from scan import ROOT, output, program, pull, run, short

CLUSTER = "log-anomaly"
NODE = f"k3d-{CLUSTER}-server-0"  # the container that is the cluster's only machine
CONFIG = ROOT / ".cache/k8s/config"
KUBERNETES = "rancher/k3s:v1.35.5-k3s1"
# k3d would open the port of Kubernetes' API to the whole network.
ADDRESS = "127.0.0.1:6560"
MEMORY = "6g"

# Each is a chart in deploy/helm, and a namespace.
RELEASES = ("shop", "platform", "collector", "observability")
OURS = "log-anomaly-platform/"  # how the images are called that Compose builds
AT_ONCE = 4

# Each release's Secret: the key in it, and the variable in `.env`.
SECRETS = {
    "shop": {
        "orders-db-password": "ORDERS_DB_PASSWORD",
        "fault-token": "FAULT_TOKEN",
    },
    "platform": {
        "platform-db-password": "PLATFORM_DB_PASSWORD",
        "platform-api-db-password": "PLATFORM_API_DB_PASSWORD",
        "mlflow-db-password": "MLFLOW_DB_PASSWORD",
        "fault-token": "FAULT_TOKEN",
        "jwt-secret": "JWT_SECRET",
        "api-admin-password": "API_ADMIN_PASSWORD",
        "discord-webhook-url": "DISCORD_WEBHOOK_URL",
    },
}
OPTIONAL = {"API_ADMIN_PASSWORD", "DISCORD_WEBHOOK_URL"}  # nobody signs in; nobody is told

# The repository's copy of the shop's models (ADR 0044), for an MLflow that has none.
MODELS = ROOT / "services/detector/tests/fixtures/deployed"

# What `open` shows: 100 more than Compose's port, so both can run.
PAGES = (
    ("The dashboard", 8260, "platform", "dashboard", 8080),
    ("Grafana", 8280, "observability", "grafana", 3000),
    ("Prometheus", 8270, "observability", "prometheus", 9090),
    ("MLflow", 5100, "platform", "mlflow", 5000),
)


def kubectl(*args: str, sent: str | None = None) -> str:
    done = run("kubectl", "--kubeconfig", str(CONFIG), *args, sent=(sent or "").encode())
    if done.returncode != 0:
        raise SystemExit(f"kubectl {' '.join(args)} failed: {done.stderr.strip()}")
    return done.stdout


def say(text: str) -> None:
    print(f"{time.monotonic() - STARTED:4.0f} s  {text}", flush=True)


STARTED = time.monotonic()


# ---------------------------------------------------------------- settings
def secrets() -> dict[str, dict[str, str]]:
    """What is in each release's Secret. Says what is missing before anything is made."""
    missing = {
        variable
        for keys in SECRETS.values()
        for variable in keys.values()
        if not os.environ.get(variable) and variable not in OPTIONAL
    }
    if missing:
        raise SystemExit(
            f"not set in .env: {', '.join(sorted(missing))}. "
            "`task setup` makes the file, and says in it what each is for."
        )
    return {
        release: {key: os.environ[name] for key, name in keys.items() if os.environ.get(name)}
        for release, keys in SECRETS.items()
    }


# ---------------------------------------------------------------- the cluster
def running() -> bool | None:
    """Whether it runs; None if there is no such cluster."""
    for cluster in json.loads(output("k3d", "cluster", "list", "--output", "json")):
        if cluster["name"] == CLUSTER:
            return bool(cluster["serversRunning"])
    return None


def start_cluster() -> None:
    now = running()
    if now is None:
        say("making the cluster")
        output(
            "k3d", "cluster", "create", CLUSTER, "--image", KUBERNETES,
            "--api-port", ADDRESS, "--no-lb", "--timeout", "180s",
            # k3s's way in from outside: nobody comes from outside here.
            "--k3s-arg", "--disable=traefik@server:0", "--k3s-arg", "--disable=servicelb@server:0",
            "--kubeconfig-update-default=false", "--kubeconfig-switch-context=false",
        )  # fmt: skip
    elif not now:
        say("starting the cluster")
        output("k3d", "cluster", "start", CLUSTER, "--timeout", "180s")
    # As much memory with swap as without: none. A service at its limit would otherwise hang
    # for minutes and not be restarted (ADR 0092).
    output("docker", "update", "--memory", MEMORY, "--memory-swap", MEMORY, NODE)
    CONFIG.parent.mkdir(parents=True, exist_ok=True)
    CONFIG.write_text(output("k3d", "kubeconfig", "get", CLUSTER), encoding="utf-8", newline="\n")


# ---------------------------------------------------------------- the images
def chart(release: str) -> list[str]:
    """What Helm needs to know of it: where it is, its namespace and this machine's settings."""
    folder = ROOT / "deploy/helm" / release
    local = folder / "values-local.yaml"
    return [
        release, str(folder), "--namespace", release,
        *(["--values", str(local)] if local.exists() else []),
    ]  # fmt: skip


def images(release: str) -> set[str]:
    """Those that its pods run."""
    output("helm", "dependency", "build", str(ROOT / "deploy/helm" / release))
    rendered = output("helm", "template", *chart(release))
    return set(re.findall(r'^[ -]*image: "?([^"\s]+)"?$', rendered, flags=re.MULTILINE))


def version(image: str) -> str:
    """A name for what is in it. Docker's own changes whenever it is built, also when nothing
    in it did, and then every service would be restarted. The labels do not count: Compose
    builds some images twice, for the service and its migration, and the last one's name wins."""
    about = json.loads(output("docker", "image", "inspect", image))[0]
    what = json.dumps([about["RootFS"], about["Config"] | {"Labels": None}], sort_keys=True)
    return hashlib.sha256(what.encode()).hexdigest()[:12]


def whole(image: str) -> str:
    """As Kubernetes calls it: postgres:17-alpine is docker.io/library/postgres:17-alpine."""
    first, _, rest = image.partition("/")
    if not rest:
        return f"docker.io/library/{image}"
    return image if "." in first or ":" in first else f"docker.io/{image}"


def in_cluster(*args: str) -> str:
    """The containerd in the node, which has the pods' images."""
    return output("docker", "exec", NODE, "ctr", "--namespace", "k8s.io", "images", *args)


def load(together: list[str], processor: str) -> None:
    """From Docker into the cluster. What they have in common is sent once."""
    platform = ("--platform", f"linux/{processor}")
    with subprocess.Popen(  # noqa: S603 (a fixed program; arguments made here)
        [program("docker"), "save", *platform, *together], stdout=subprocess.PIPE
    ) as saved:
        done = run(
            "docker", "exec", "--interactive", NODE,
            "ctr", "--namespace", "k8s.io", "images", "import", *platform, "-",
            sent=saved.stdout or b"",
        )  # fmt: skip
    if done.returncode != 0 or saved.returncode != 0:
        raise SystemExit(f"could not load {', '.join(together)}: {done.stderr.strip()}")


def load_images(wanted: Iterable[str]) -> dict[str, str]:
    """Those that the cluster does not have yet. Ours by their new name, by service."""
    ours = {image: f"{image.split(':')[0]}:{version(image)}" for image in wanted if is_ours(image)}
    # Each line begins with the name and ends with whether it is unpacked, which comes last.
    checked = [line.split() for line in in_cluster("check").splitlines()]
    there = {name for name, *_, unpacked in checked if unpacked == "true"}
    others = [image for image in wanted if not is_ours(image) and whole(image) not in there]
    changed = [image for image, named in ours.items() if whole(named) not in there]
    if others or changed:
        say(f"loading images: {len(others) + len(changed)}")
        processor = output("docker", "version", "--format", "{{.Server.Arch}}").strip()
        for image in others:
            pull(image)
        streams = [[image] for image in others] + ([changed] if changed else [])
        for_each(lambda together: load(together, processor), streams)
        for image in changed:
            in_cluster("tag", "--force", whole(image), whole(ours[image]))
    return {short(image): named for image, named in ours.items()}


def is_ours(image: str) -> bool:
    return image.startswith(OURS)


def for_each[T, U](do: Callable[[T], U], these: Iterable[T]) -> list[U]:
    with ThreadPoolExecutor(AT_ONCE) as pool:
        return list(pool.map(do, these))


# ---------------------------------------------------------------- what runs in it
def write_secret(release: str, values: dict[str, str]) -> bool:
    """Whether it was another one before. The pods read it only when they start."""
    asked = ("get", "secret", release, "--namespace", release, "--ignore-not-found")
    which = "--output=jsonpath={.metadata.resourceVersion}"
    before = kubectl(*asked, which)
    secret = {
        "apiVersion": "v1",
        "kind": "Secret",
        "metadata": {"name": release, "namespace": release},
        "stringData": values,
    }
    # On the server's side: otherwise it would keep a second copy, in an annotation.
    kubectl("apply", "--server-side", "--filename", "-", sent=json.dumps(secret))
    after = kubectl(*asked, which)
    return before not in ("", after)


def install(release: str, ours: dict[str, str]) -> None:
    """`ours`: the images by service, whichever release it is in: a chart takes its own."""
    chosen = [f"--set-string=global.images.{name}={image}" for name, image in ours.items()]
    output("helm", "upgrade", "--install", "--kubeconfig", str(CONFIG), *chart(release), *chosen)


@contextmanager
def forwarded(namespace: str, service: str, port: int) -> Iterator[str]:
    """A port of this machine that leads to the service, whatever its network rules say."""
    with subprocess.Popen(  # noqa: S603 (a fixed program; arguments made here)
        [
            program("kubectl"), "--kubeconfig", str(CONFIG), "--namespace", namespace,
            "port-forward", "--address", "127.0.0.1", f"service/{service}", f":{port}",
        ],
        # It complains whenever a program closes its connection.
        stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True,
    ) as tunnel:  # fmt: skip
        try:
            line = tunnel.stdout.readline() if tunnel.stdout else ""
            found = re.search(r"127\.0\.0\.1:\d+", line)
            if found is None:
                raise SystemExit(f"could not reach {service}")
            yield f"http://{found[0]}"
        finally:
            tunnel.terminate()


def has_champion(mlflow: str, model: str) -> bool:
    asked = f"{mlflow}/api/2.0/mlflow/registered-models/alias?name={model}&alias=champion"
    try:
        with urllib.request.urlopen(asked, timeout=30):  # noqa: S310 (our own MLflow)
            return True
    except urllib.error.HTTPError as error:
        if error.code == 404:
            return False
        raise


def give_models() -> bool:
    rolled_out("platform", "statefulset/mlflow")
    with forwarded("platform", "mlflow", 5000) as mlflow:
        return fill(mlflow)


def fill(mlflow: str) -> bool:
    """An MLflow without models, with those in the repository. Whether it needed one: a model
    that was trained later stays."""
    os.environ["MLFLOW_TRACKING_URI"] = mlflow
    given = False
    for kind in ("windows", "traces"):
        if not has_champion(mlflow, f"shop_{kind}"):
            say(f"giving MLflow the model shop_{kind}")
            folder = str(MODELS / f"shop_{kind}")
            output(sys.executable, "-m", "logad", f"register-shop-{kind}", "--model-dir", folder)
            given = True
    return given


def rolled_out(namespace: str, what: str) -> None:
    if what.startswith("job"):
        kubectl("--namespace", namespace, "wait", what, "--for=condition=complete", PATIENCE)
    else:
        kubectl("--namespace", namespace, "rollout", "status", what, PATIENCE)


PATIENCE = "--timeout=300s"


def wait() -> None:
    """Until all of it is ready. What runs at certain times is none of it (ADR 0107): such a run
    may be at work just now, or have failed last night."""
    kinds = "deployments,statefulsets,daemonsets,jobs"
    asked = ("get", kinds, "--selector=!timed", "--output=name")
    started = [
        (release, what)
        for release in RELEASES
        for what in kubectl("--namespace", release, *asked).split()
    ]
    try:
        for_each(lambda one: rolled_out(*one), started)
    except SystemExit as problem:
        pods = kubectl("get", "pods", "--all-namespaces")
        raise SystemExit(
            f"{problem}\n\n{pods}\nA pod's own words: "
            "task k8s:kubectl -- -n <namespace> logs <name>, or describe pod <name>"
        ) from None


# ---------------------------------------------------------------- commands
def up() -> None:
    values = secrets()
    say("building the images")
    output("docker", "compose", "--profile", "*", "build")
    start_cluster()
    kubectl("apply", "--filename", str(ROOT / "deploy/k8s/namespaces.yaml"))
    changed = [release for release, value in values.items() if write_secret(release, value)]
    ours = load_images(sorted(set().union(*for_each(images, RELEASES))))
    say("installing")
    for_each(lambda release: install(release, ours), RELEASES)
    for release in changed:
        kubectl("--namespace", release, "rollout", "restart", "deployment")
    if give_models() and "platform" not in changed:
        # It gave up without them, and Kubernetes waits longer each time it does.
        kubectl("--namespace", "platform", "rollout", "restart", "deployment/detector")
    say("waiting until everything is ready")
    wait()
    say("ready. Its pages: task k8s:open")


def open_pages() -> None:
    """A tunnel ends with the pod it leads to. Then the next one is opened."""
    ended = threading.Event()
    tunnels: dict[str, subprocess.Popen[bytes]] = {}

    def keep(namespace: str, service: str, ours: int, port: int) -> None:
        while not ended.is_set():
            tunnels[service] = subprocess.Popen(  # noqa: S603 (as above)
                [
                    program("kubectl"), "--kubeconfig", str(CONFIG), "--namespace", namespace,
                    "port-forward", "--address", "127.0.0.1", f"service/{service}",
                    f"{ours}:{port}",
                ],
                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
            )  # fmt: skip
            tunnels[service].wait()
            ended.wait(1)

    if not running():
        raise SystemExit("the cluster does not run: task k8s:up")
    for title, ours, namespace, service, port in PAGES:
        threading.Thread(target=keep, args=(namespace, service, ours, port), daemon=True).start()
        # Not localhost, where Compose's dashboard is: a browser keeps one sign-in for each name.
        print(f"{title:14} http://127.0.0.1:{ours}")
    print("Until Ctrl+C.", flush=True)
    try:
        while True:
            time.sleep(1)
    except KeyboardInterrupt:
        pass
    finally:
        ended.set()
        for tunnel in tunnels.values():
            tunnel.terminate()


def stop() -> None:
    output("k3d", "cluster", "stop", CLUSTER)
    print("Stopped. Its data stays: task k8s:up starts it again.")


def down() -> None:
    output("k3d", "cluster", "delete", CLUSTER)
    CONFIG.unlink(missing_ok=True)
    print("Deleted, with its data.")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=(__doc__ or "").split("\n")[0])
    commands = {"up": up, "open": open_pages, "stop": stop, "down": down}
    parser.add_argument("command", choices=[*commands, "kubectl"])
    parser.add_argument("args", nargs=argparse.REMAINDER, help="for kubectl")
    chosen = parser.parse_args(argv)
    if chosen.command == "kubectl":
        asked = [program("kubectl"), "--kubeconfig", str(CONFIG), *chosen.args]
        return subprocess.run(asked, check=False).returncode  # noqa: S603 (what was typed)
    commands[chosen.command]()
    return 0


if __name__ == "__main__":
    sys.exit(main())
