"""A link to the dashboard for others, while it runs (ADR 0110).

    task share         make the link and keep it, until Ctrl+C
    task share:stop    end it, if that window was closed

Whoever has the link comes through a door of its own, the service `visitors` in
docker-compose.yml: a second copy of the dashboard, where only the demo is open. `tunnel` leads
there from Cloudflare, which needs no account and makes a new address each time. The door
closes by itself after 8 hours, whatever became of this program.

The platform has to run already. This starts and ends nothing but those two containers.
"""

from __future__ import annotations

import argparse
import json
import re
import socket
import sys
import time
import urllib.request

from scan import output, run

HOURS = 8  # the time limit of `visitors`
BOTH = ("visitors", "tunnel")
READY = "http://127.0.0.1:8150/readyz"  # the API on this machine
# Not api.trycloudflare.com, which the tunnel's error messages name.
LINK = re.compile(r"https://(?!api\.)[a-z0-9-]+\.trycloudflare\.com")
CONNECTED = "Registered tunnel connection"
CLOUDFLARE = ("region1.v2.argotunnel.com", 7844)  # where the tunnel leads; it knows no other port
LOOK_EVERY_S = 15.0
# Cloudflare's name server, asked by HTTPS. This machine's own would keep a "no such name".
NAMES = "https://cloudflare-dns.com/dns-query?type=A&name="
PATIENCE_S = 20 * 60.0


def compose(*args: str) -> str:
    return output("docker", "compose", "--profile", "share", *args)


def ask(address: str, **headers: str) -> bytes | None:
    """The page there. None: refused, no such name, too slow, or an error."""
    asked = urllib.request.Request(address, headers={"User-Agent": "share.py", **headers})  # noqa: S310
    try:
        with urllib.request.urlopen(asked, timeout=5) as answer:  # noqa: S310 (http or https)
            return bytes(answer.read()) if answer.status == 200 else None
    except OSError:
        return None


def known(address: str) -> bool:
    """Whether the name leads somewhere yet."""
    told = ask(NAMES + address.removeprefix("https://"), Accept="application/dns-json")
    return told is not None and json.loads(told)["Status"] == 0


def way_out() -> bool:
    """Whether this network lets anybody call Cloudflare's port."""
    try:
        with socket.create_connection(CLOUDFLARE, timeout=5):
            return True
    except OSError:
        return False


def open_now() -> bool:
    """Whether both run: the door may have closed, or the tunnel ended."""
    running = compose("ps", "--services", "--status", "running").split()
    return set(BOTH) <= set(running)


def end() -> None:
    compose("rm", "--stop", "--force", *BOTH)


def start() -> None:
    """A link that is there already stays the same."""
    if open_now():
        return
    end()  # what is left of an older one, with its address
    print("Opening the door for visitors ...", flush=True)
    # Compose reads what the others need too, or it refuses: hence every profile.
    output("docker", "compose", "--profile", "*", "build", "dashboard")
    compose("up", "--detach", "--no-build", "--wait", *BOTH[:1])
    compose("up", "--detach", "--no-build", BOTH[1])


def said() -> str:
    """What the tunnel wrote."""
    told = run("docker", "compose", "--profile", "share", "logs", "--no-log-prefix", BOTH[1])
    return told.stdout + told.stderr


def link(within_s: float = 60) -> str:
    """The address that Cloudflare gave, once the tunnel is connected to it."""
    until = time.monotonic() + within_s
    while True:
        text = said()
        found = LINK.search(text)
        if found and CONNECTED in text:
            return found[0]
        if time.monotonic() > until:
            last = "\n".join(text.strip().splitlines()[-3:])
            raise SystemExit(f"No link: Cloudflare did not give one. The tunnel said last:\n{last}")
        time.sleep(1)


def wait_for_name(address: str) -> None:
    """Seconds as a rule; in December 2026 it was up to a quarter of an hour (cloudflared's
    issue 1835). A new link would only start the wait again."""
    began = time.monotonic()
    said_so = False
    while not known(address):
        waited = time.monotonic() - began
        if waited > PATIENCE_S:
            raise SystemExit("No link: Cloudflare did not make its name known. Try again later.")
        if waited > 10 and not said_so:
            said_so = True
            print(
                "Cloudflare is making the new name known. This can take 15 minutes ...", flush=True
            )
        time.sleep(5)


def opens(address: str) -> bool:
    """Even with its name known, the way there may need some seconds more."""
    for _ in range(12):
        if ask(f"{address}/healthz") is not None:
            return True
        time.sleep(5)
    return False


def share() -> None:
    if ask(READY) is None:
        raise SystemExit(
            "The platform does not run, so there is nothing to show. Start it first:\n"
            "  task up PROFILES=shop,pipeline,chaos,ml,detector,api"
        )
    if not way_out():
        raise SystemExit(
            "No link: this network does not let the tunnel out (port 7844), as in some offices, "
            "hotels and homes.\nConnect this machine to your phone's hotspot, and try again."
        )
    try:
        start()
        address = link()
        wait_for_name(address)
        if not opens(address):
            print("This machine cannot open the link yet. Try it in a minute, or on a phone.")
        print(
            f"\n  {address}\n\n"
            "Whoever has this link can look at everything and start a fault, as the demo.\n"
            "Nobody can sign in as the admin there, so do not type your password there either.\n"
            f"It works while this machine is awake and online, for {HOURS} hours at most.\n"
            "Ctrl+C ends it.",
            flush=True,
        )
        while open_now():
            time.sleep(LOOK_EVERY_S)
        print("The link has ended.")
    except KeyboardInterrupt:
        print("Ending the link ...", flush=True)
    finally:
        end()


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=(__doc__ or "").split("\n")[0])
    parser.add_argument("--stop", action="store_true", help="end the link")
    if parser.parse_args(argv).stop:
        end()
        print("No link is open.")
    else:
        share()
    return 0


if __name__ == "__main__":
    sys.exit(main())
