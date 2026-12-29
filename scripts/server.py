"""The server at Oracle (docs/oracle.md), from the owner's laptop and through SSH.

    task server:install   what a new server needs to install everything by itself (ADR 0099)
    task server:seal      its passwords, encrypted for the repository (ADR 0100)
    task server:models    the repository's models, for an MLflow that has none
    task server:open      its pages that are not public, on this machine only, until Ctrl+C

Its address and its passwords are in `.env.server`, which git ignores. The first command makes
that file, with passwords that nobody has to think of. They are other ones than Compose's.
They go to `kubeseal` through a pipe, so they are in no command and in no message.
"""

from __future__ import annotations

import argparse
import json
import secrets
import shlex
import shutil
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request
from collections.abc import Iterator, Sequence
from contextlib import contextmanager
from pathlib import Path

import k8s
from scan import ROOT, program, run

SETTINGS = ROOT / ".env.server"
SEALED = ROOT / "deploy/sealed"
KEY = Path.home() / ".ssh/log-anomaly"
KUBECTL = "sudo k3s kubectl"  # on the server, so its login never leaves it
# The public half of the key that opens the encrypted passwords; the other half stays there.
CERTIFICATE = (
    "/api/v1/namespaces/sealed-secrets/services/http:sealed-secrets:8080/proxy/v1/cert.pem"
)
PASSWORD_MIN = 12  # as platform-api wants it (ADR 0048)

# 200 more than Compose's ports: all three can run (k8s.py has 100 more).
PAGES = (
    ("Argo CD", 8390, "argocd", "argocd-server", 80),
    ("Grafana", 8380, "observability", "grafana", 3000),
    ("Prometheus", 8370, "observability", "prometheus", 9090),
    ("MLflow", 5200, "platform", "mlflow", 5000),
)

NEW = """\
# The server's own settings (docs/oracle.md). git ignores this file. Whoever has it can read and
# change everything on the server: keep a copy in your password manager.

# Its address: what `task infra:apply` printed at the end.
SERVER=

# Your password for the dashboard. Choose it yourself: at least 12 characters, and not one that
# you use anywhere else. Empty: visitors can only try the demo.
API_ADMIN_PASSWORD=
# Optional: a channel's webhook, for incidents (.env.example says how to make one).
DISCORD_WEBHOOK_URL=

# Made up for you. Leave them as they are: a database keeps the first password it was given.
"""


# ---------------------------------------------------------------- settings
def settings() -> dict[str, str]:
    """From the file only: Task has read `.env` too, and those are the laptop's passwords."""
    if not SETTINGS.exists():
        chosen = {name for keys in k8s.SECRETS.values() for name in keys.values()} - k8s.OPTIONAL
        made = "".join(f"{name}={secrets.token_urlsafe(36)}\n" for name in sorted(chosen))
        SETTINGS.touch(mode=0o600)
        SETTINGS.write_text(NEW + made, encoding="utf-8", newline="\n")
        raise SystemExit(
            f"made {SETTINGS.name}. Write the server's address in it, and choose your password "
            "for the dashboard. Then run this again."
        )
    lines = SETTINGS.read_text(encoding="utf-8").splitlines()
    pairs = (line.partition("=") for line in lines if line.strip() and not line.startswith("#"))
    return {name.strip(): value.strip() for name, _, value in pairs}


def passwords(found: dict[str, str]) -> dict[str, dict[str, str]]:
    """What is in each release's Secret. Says what is wrong before anything is encrypted."""
    wanted = {name for keys in k8s.SECRETS.values() for name in keys.values()}
    if missing := sorted(name for name in wanted - k8s.OPTIONAL if not found.get(name)):
        raise SystemExit(f"not set in {SETTINGS.name}: {', '.join(missing)}")
    if 0 < len(found.get("API_ADMIN_PASSWORD", "")) < PASSWORD_MIN:
        raise SystemExit(f"API_ADMIN_PASSWORD: at least {PASSWORD_MIN} characters")
    return {
        release: {key: found[name] for key, name in keys.items() if found.get(name)}
        for release, keys in k8s.SECRETS.items()
    }


# ---------------------------------------------------------------- the server
def ssh(*options: str) -> list[str]:
    address = settings().get("SERVER")
    if not address:
        raise SystemExit(f"SERVER is not set in {SETTINGS.name}: the server's address")
    return ["ssh", "-i", str(KEY), "-o", "IdentitiesOnly=yes", *options, f"ubuntu@{address}"]


def ask(*args: str, sent: str = "") -> subprocess.CompletedProcess[str]:
    """`kubectl` on the server. SSH hands one line to a shell there, so each word is quoted."""
    return run(*ssh(), f"{KUBECTL} {shlex.join(args)}", sent=sent.encode())


def kubectl(*args: str, sent: str = "") -> str:
    done = ask(*args, sent=sent)
    if done.returncode != 0:
        raise SystemExit(f"on the server, kubectl {' '.join(args)} failed: {done.stderr.strip()}")
    return done.stdout


@contextmanager
def tunnels(pages: Sequence[tuple[int, str, str, int]]) -> Iterator[subprocess.Popen[bytes]]:
    """Ports of this machine that lead to services in the cluster, through SSH."""
    ways = []
    for ours, namespace, service, port in pages:
        which = ("get", "service", service, "--namespace", namespace)
        address = kubectl(*which, "--output=jsonpath={.spec.clusterIP}")
        ways += ["-L", f"127.0.0.1:{ours}:{address}:{port}"]
    command = ssh("-N", "-o", "ExitOnForwardFailure=yes", "-o", "ServerAliveInterval=30", *ways)
    with (
        subprocess.Popen(  # noqa: S603 (a fixed program; arguments made here)
            [program(command[0]), *command[1:]], stdin=subprocess.DEVNULL
        ) as tunnel
    ):
        try:
            yield tunnel
        finally:
            tunnel.terminate()


# ---------------------------------------------------------------- commands
PATIENCE = 600  # a new server fetches everything first
PARTS = (
    # A root that comes before them waits minutes for the next try.
    ("argocd", "deployment/argocd-repo-server"),
    ("argocd", "statefulset/argocd-application-controller"),
    ("kyverno", "deployment/kyverno-admission-controller"),
)
POLICY = "imagevalidatingpolicy/images"


def install() -> None:
    """Can be run again at any time."""

    def apply(*files: Path) -> None:
        everything = "\n---\n".join(file.read_text(encoding="utf-8") for file in files)
        how = ("--server-side", "--force-conflicts", "--filename", "-")
        kubectl("apply", *how, sent=everything)

    apply(*sorted((ROOT / "deploy/k8s").glob("*.yaml")))
    k8s.say("waiting until Argo CD and Kyverno are ready")
    until = time.monotonic() + PATIENCE
    for namespace, part in PARTS:
        status = ("--namespace", namespace, "rollout", "status", part, "--timeout=60s")
        while (done := ask(*status)).returncode != 0:
            if time.monotonic() > until:
                raise SystemExit(f"{part} does not start: {done.stderr.strip()}")
            time.sleep(5)
    # First what may run, then what runs. Argo CD looks after both from then on.
    apply(*sorted((ROOT / "deploy/policy").glob("*.yaml")))
    ready = "--for=jsonpath={.status.conditionStatus.ready}=true"
    kubectl("wait", ready, POLICY, "--timeout=60s")
    apply(ROOT / "deploy/argocd/root.yaml")
    k8s.say("ready. It installs what was published last. Next: task server:seal")


def kubeseal() -> str:
    """Installed, or unpacked into .cache/tools/kubeseal."""
    here = ROOT / ".cache/tools/kubeseal"
    found = shutil.which("kubeseal") or shutil.which("kubeseal", path=str(here))
    if found is None:
        raise SystemExit("this needs kubeseal (docs/oracle.md)")
    return found


def seal() -> None:
    values = passwords(settings())
    seals = kubeseal()
    certificate = kubectl("get", "--raw", CERTIFICATE)
    sealed = {}
    with tempfile.TemporaryDirectory() as folder:
        file = Path(folder) / "certificate.pem"
        file.write_text(certificate, encoding="utf-8")
        for release, value in values.items():
            secret = {
                "apiVersion": "v1",
                "kind": "Secret",
                "metadata": {"name": release, "namespace": release},
                "stringData": value,
            }
            # Only for this name in this namespace: a copy elsewhere cannot be opened.
            command = (seals, "--cert", str(file), "--scope", "strict", "--format", "yaml")
            done = run(*command, sent=json.dumps(secret).encode())
            if done.returncode != 0:
                raise SystemExit(f"kubeseal failed: {done.stderr.strip()}")
            sealed[release] = done.stdout
    for release, text in sealed.items():
        (SEALED / f"{release}.yaml").write_text(text, encoding="utf-8", newline="\n")
        print(f"wrote deploy/sealed/{release}.yaml")
    print("Only the server can read them. Commit them, and merge: Argo CD does the rest.")


def answers(url: str) -> bool:
    try:
        with urllib.request.urlopen(url, timeout=10):  # noqa: S310 (our own tunnel)
            return True
    except (urllib.error.URLError, OSError):
        return False


def models() -> None:
    port = PAGES[-1][1]
    with tunnels([PAGES[-1][1:]]) as tunnel:
        mlflow = f"http://127.0.0.1:{port}"
        k8s.say("waiting for MLflow, which starts once it has its passwords")
        while not answers(f"{mlflow}/health"):
            if tunnel.poll() is not None:
                raise SystemExit("no connection to the server")
            time.sleep(0.5)
        given = k8s.fill(mlflow)
    if given:
        # It gave up without them, and Kubernetes waits longer each time it does.
        kubectl("--namespace", "platform", "rollout", "restart", "deployment/detector")
    print("MLflow has its models now." if given else "MLflow has models already.")


def open_pages() -> None:
    with tunnels([page[1:] for page in PAGES]) as tunnel:
        for title, ours, *_ in PAGES:
            print(f"{title:11} http://127.0.0.1:{ours}")
        print("Until Ctrl+C.", flush=True)
        try:
            tunnel.wait()
        except KeyboardInterrupt:
            return
    raise SystemExit("the connection to the server ended")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=(__doc__ or "").split("\n")[0])
    commands = {"install": install, "seal": seal, "models": models, "open": open_pages}
    parser.add_argument("command", choices=commands)
    commands[parser.parse_args(argv).command]()
    return 0


if __name__ == "__main__":
    sys.exit(main())
