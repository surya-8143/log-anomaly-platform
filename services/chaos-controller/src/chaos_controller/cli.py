"""The command line.

Server side (environment variables as in config.py):
  chaos-controller migrate     create or update the chaos schema in platform-db
  chaos-controller serve       answer HTTP requests on HOST:PORT

Client side, for people (CHAOS_URL, default http://127.0.0.1:8120, and FAULT_TOKEN):
  chaos-controller scenarios
  chaos-controller inject SCENARIO [--duration S] [--wait]
  chaos-controller faults [--limit N]
  chaos-controller stop [FAULT_ID]
  chaos-controller campaign [--count N] [--gap-min S] [--gap-max S] [--scenarios A,B]
                            [--duration S] [--seed N] [--wait]
  chaos-controller campaigns [--limit N]
  chaos-controller stop-campaign [CAMPAIGN_ID]
"""

import argparse
import logging
import socket
import sys
import time
from datetime import datetime
from typing import Any

import httpx
import uvicorn
from alembic import command
from alembic.config import Config as AlembicConfig
from alembic.script import ScriptDirectory
from fastapi import FastAPI
from pydantic import Field, SecretStr, ValidationError
from pydantic_settings import BaseSettings, SettingsConfigDict
from sqlalchemy import exc as sa_exc

from chaos_controller.app import create_app
from chaos_controller.config import SERVICE, Settings
from py_common.logs import configure_logging, get_logger

logger = get_logger()

SERVER_COMMANDS = ("serve", "migrate")


class ClientSettings(BaseSettings):
    model_config = SettingsConfigDict(frozen=True, extra="ignore")

    chaos_url: str = "http://127.0.0.1:8120"
    fault_token: SecretStr = Field(min_length=16, max_length=256)


def main(argv: list[str] | None = None, transport: httpx.BaseTransport | None = None) -> int:
    """`transport` replaces the network for the client commands (tests)."""
    parser = argparse.ArgumentParser(
        prog="chaos-controller",
        description="Named faults in the demo shop, and their ground truth.",
    )
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("serve", help="answer HTTP requests on HOST:PORT")
    commands.add_parser("migrate", help="create or update the chaos schema in platform-db")
    commands.add_parser("scenarios", help="list the named faults")
    inject = commands.add_parser("inject", help="start a fault")
    inject.add_argument("scenario")
    inject.add_argument("--duration", type=int, help="seconds (default: the scenario's)")
    inject.add_argument("--wait", action="store_true", help="wait until it has ended")
    faults = commands.add_parser("faults", help="the latest faults, newest first")
    faults.add_argument("--limit", type=int, default=10)
    stop = commands.add_parser("stop", help="heal a fault now (default: the running one)")
    stop.add_argument("fault_id", nargs="?", type=int)
    campaign = commands.add_parser("campaign", help="start random faults with quiet gaps")
    campaign.add_argument("--count", type=int, help="how many faults (default 6)")
    campaign.add_argument("--gap-min", type=int, help="shortest gap, seconds (default 300)")
    campaign.add_argument("--gap-max", type=int, help="longest gap, seconds (default 600)")
    campaign.add_argument("--scenarios", help="names to draw from, comma-separated (default: all)")
    campaign.add_argument("--duration", type=int, help="every fault's length (default: its own)")
    campaign.add_argument("--seed", type=int, help="the same seed gives the same campaign")
    campaign.add_argument("--wait", action="store_true", help="follow it until it has ended")
    campaigns = commands.add_parser("campaigns", help="the latest campaigns, newest first")
    campaigns.add_argument("--limit", type=int, default=10)
    stop_campaign = commands.add_parser(
        "stop-campaign", help="end a campaign now (default: the running one)"
    )
    stop_campaign.add_argument("campaign_id", nargs="?", type=int)
    args = parser.parse_args(argv)

    if args.command in SERVER_COMMANDS:
        return _server(args.command)
    try:
        client = Client(ClientSettings(), transport)  # type: ignore[call-arg]  # read from the environment
    except ValidationError:
        print("FAULT_TOKEN is not set (16 to 256 characters; see .env.example)", file=sys.stderr)
        return 2
    try:
        with client:
            return _client(client, args)
    except ClientError as exc:
        print(exc, file=sys.stderr)
        return 1


# ------------------------------------------------------------------ server side


def _server(name: str) -> int:
    try:
        settings = Settings()  # type: ignore[call-arg]  # read from the environment
    except ValidationError as exc:
        configure_logging(SERVICE)
        problems = "; ".join(
            f"{'.'.join(map(str, error['loc'])).upper()}: {error['msg']}" for error in exc.errors()
        )
        logger.critical("invalid settings", detail=problems)
        return 2
    configure_logging(SERVICE, settings.log_level)
    if name == "migrate":
        try:
            revision = migrate(settings.database_url)
        except sa_exc.OperationalError as exc:
            logger.critical(
                "database migration failed", database=settings.database_for_logs, err=exc
            )
            return 1
        logger.info("database migrated", revision=revision, database=settings.database_for_logs)
        return 0
    return serve(settings)


def alembic_config(database_url: str) -> AlembicConfig:
    """Alembic's settings for this service, without an alembic.ini file."""
    config = AlembicConfig()
    config.set_main_option("script_location", "chaos_controller:migrations")
    config.attributes["database_url"] = database_url
    return config


def migrate(database_url: str) -> str:
    """Apply every migration not applied yet; returns the database's revision."""
    config = alembic_config(database_url)
    logging.getLogger("alembic").setLevel(logging.WARNING)  # values inside the text
    command.upgrade(config, "head")
    return ScriptDirectory.from_config(config).get_current_head() or "none"


def serve(settings: Settings) -> int:
    logger.info("controller starting", port=settings.port, project=settings.compose_project)
    try:
        listener = bind(settings.host, settings.port)
    except OSError as exc:
        logger.critical("controller failed to start", err=exc)
        return 1
    build_server(settings).run(sockets=[listener])  # until SIGTERM or Ctrl+C
    return 0


def bind(host: str, port: int) -> socket.socket:
    """The listening socket, opened before the server starts (as in shop-orders)."""
    family = socket.AF_INET6 if ":" in host else socket.AF_INET
    return socket.create_server((host, port), family=family)


def build_server(settings: Settings, app: FastAPI | None = None) -> uvicorn.Server:
    """The HTTP server as `serve` runs it. Tests pass their own `app`."""
    # uvicorn's and httpx's own lines put values inside the text: warnings only.
    logging.getLogger("uvicorn.error").setLevel(logging.WARNING)
    logging.getLogger("httpx").setLevel(logging.WARNING)
    return uvicorn.Server(
        uvicorn.Config(
            app or create_app(settings),
            host=settings.host,
            port=settings.port,
            log_config=None,  # keep the logging set up by configure_logging
            access_log=False,
            server_header=False,
        )
    )


# ------------------------------------------------------------------ client side


class ClientError(RuntimeError):
    """The controller could not be reached, or answered an error."""


class Client:
    def __init__(self, settings: ClientSettings, transport: httpx.BaseTransport | None) -> None:
        self._http = httpx.Client(
            base_url=settings.chaos_url,
            headers={"Authorization": f"Bearer {settings.fault_token.get_secret_value()}"},
            timeout=30,
            transport=transport,
            trust_env=False,
        )
        self.url = settings.chaos_url

    def __enter__(self) -> "Client":
        return self

    def __exit__(self, *_: object) -> None:
        self._http.close()

    def call(self, method: str, path: str, **kwargs: Any) -> Any:
        try:
            response = self._http.request(method, path, **kwargs)
        except httpx.HTTPError as exc:
            raise ClientError(
                f"chaos-controller is not answering on {self.url} ({exc!r}); "
                "is it running? task up PROFILES=shop,pipeline,chaos"
            ) from exc
        if response.is_success:
            return response.json()
        try:
            body = response.json()
            problem = f"{body['error']}: {body['message']}"
        except (ValueError, KeyError, TypeError):
            problem = response.text
        raise ClientError(f"{method} {path}: {response.status_code} {problem}")


def _client(client: Client, args: argparse.Namespace) -> int:
    if args.command in ("campaign", "campaigns", "stop-campaign"):
        return _campaigns(client, args)
    if args.command == "scenarios":
        for scenario in client.call("GET", "/scenarios"):
            print(
                f"{scenario['name']:<15} {scenario['target']:<16} "
                f"{scenario['duration_s']:>4} s  {scenario['description']}"
            )
        return 0
    if args.command == "inject":
        body: dict[str, Any] = {"scenario": args.scenario}
        if args.duration is not None:
            body["duration_s"] = args.duration
        fault = client.call("POST", "/faults", json=body)
        print(f"started  {_describe(fault)}")
        if args.wait:
            while fault["status"] in ("starting", "running"):
                time.sleep(1.0)
                fault = client.call("GET", f"/faults/{fault['id']}")
            print(f"{fault['status']:<8} {_describe(fault)}")
        return 0
    if args.command == "faults":
        for fault in client.call("GET", "/faults", params={"limit": args.limit}):
            print(f"{fault['status']:<8} {_describe(fault)}")
        return 0
    # stop
    fault_id = args.fault_id
    if fault_id is None:
        latest = client.call("GET", "/faults", params={"limit": 1})
        if not latest or latest[0]["status"] != "running":
            print("no fault is running")
            return 0
        fault_id = latest[0]["id"]
    print(f"stopped  {_describe(client.call('POST', f'/faults/{fault_id}/stop'))}")
    return 0


def _campaigns(client: Client, args: argparse.Namespace) -> int:
    if args.command == "campaign":
        options = {
            "count": args.count,
            "gap_min_s": args.gap_min,
            "gap_max_s": args.gap_max,
            "duration_s": args.duration,
            "seed": args.seed,
        }
        body: dict[str, Any] = {name: value for name, value in options.items() if value is not None}
        if args.scenarios:
            body["scenarios"] = [name.strip() for name in args.scenarios.split(",") if name.strip()]
        campaign = client.call("POST", "/campaigns", json=body)
        print(f"started  {_describe_campaign(campaign)}")
        for number, step in enumerate(campaign["plan"]["steps"], 1):
            print(
                f"  {number:>2}. after {step['gap_before_s']:>6.1f} s quiet: "
                f"{step['scenario']} for {step['duration_s']:g} s"
            )
        print(f"      then {campaign['plan']['final_gap_s']:>6.1f} s quiet", flush=True)
        if args.wait:
            _follow(client, campaign["id"])
        return 0
    if args.command == "campaigns":
        for campaign in client.call("GET", "/campaigns", params={"limit": args.limit}):
            print(f"{campaign['status']:<8} {_describe_campaign(campaign)}")
        return 0
    # stop-campaign
    campaign_id = args.campaign_id
    if campaign_id is None:
        latest = client.call("GET", "/campaigns", params={"limit": 1})
        if not latest or latest[0]["status"] != "running":
            print("no campaign is running")
            return 0
        campaign_id = latest[0]["id"]
    stopped = client.call("POST", f"/campaigns/{campaign_id}/stop")
    print(f"stopped  {_describe_campaign(stopped)}")
    return 0


def _follow(client: Client, campaign_id: int) -> None:
    """Prints each of the campaign's faults as it starts and ends, then how it ended."""
    shown: set[tuple[int, str]] = set()
    while True:
        campaign = client.call("GET", f"/campaigns/{campaign_id}")
        for fault in campaign["faults"]:
            events = ["started"] if fault["started_at"] else []
            if fault["status"] not in ("starting", "running"):
                events.append(fault["status"])
            for event in events:
                if (fault["id"], event) not in shown:
                    shown.add((fault["id"], event))
                    print(f"{event:<8} {_describe(fault)}", flush=True)  # also into a file
        if campaign["status"] != "running":
            print(f"{campaign['status']:<8} {_describe_campaign(campaign)}")
            return
        time.sleep(2.0)


def _clock(value: str | None) -> str:
    return "-" if value is None else f"{datetime.fromisoformat(value):%H:%M:%S}"


def _describe(fault: dict[str, Any]) -> str:
    window = f"{_clock(fault['started_at'])} to {_clock(fault['ended_at'] or fault['planned_end'])}"
    text = f"fault {fault['id']}: {fault['scenario']} on {fault['target']}, {window} UTC"
    if fault.get("campaign_id"):
        text += f", campaign {fault['campaign_id']}"
    return f"{text} ({fault['error']})" if fault["error"] else text


def _describe_campaign(campaign: dict[str, Any]) -> str:
    end = (
        _clock(campaign["ended_at"])
        if campaign["ended_at"]
        else f"about {_clock(campaign['planned_end'])}"
    )
    count = len(campaign["plan"]["steps"])
    text = (
        f"campaign {campaign['id']}: {count} fault{'s' if count != 1 else ''}, "
        f"seed {campaign['seed']}, {_clock(campaign['started_at'])} to {end} UTC"
    )
    return f"{text} ({campaign['error']})" if campaign["error"] else text
