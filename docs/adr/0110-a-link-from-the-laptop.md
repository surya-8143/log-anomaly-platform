# 110. A link from the laptop

- **Status:** Accepted. Until there is a machine at Oracle ([ADR 0097](0097-the-machine-at-oracle.md)), whose account needs a credit card.
- **Date:** 2026-12-30

## Context

The platform runs on a laptop, and its pages are for that laptop only. To show it to somebody who is elsewhere, in an interview for example, it needs an address that anybody can open for an hour. It must cost nothing and need no card.

Three things are different once strangers can reach it:

- **Passwords can be tried.** The dashboard has an admin, who may start and stop every fault and ask for new models.
- **A stranger's program is on the way.** Whoever provides the address can read what passes through it.
- **It is easily forgotten.** A window is closed, and the address still works the next day.

## Decision

**`task share` makes a link with Cloudflare's [Quick Tunnel](https://developers.cloudflare.com/cloudflare-one/networks/connectors/cloudflare-tunnel/do-more-with-tunnels/trycloudflare/).** A program on the laptop calls out to Cloudflare, and visitors come back the same way: no account, no open port, nothing to set in the router. Ctrl+C ends it.

**Visitors have a door of their own.** The service `visitors` is a second copy of the dashboard's web server. The one on the laptop stays as it is.

- **Only the demo is open there.** With `ADMIN_SIGN_IN` at anything but `on`, nginx refuses the admin's sign-in itself, however its path is spelt, and the API never hears of it. A demo visitor may read everything and start one fault every 10 minutes, as before ([ADR 0054](0054-chaos-through-the-api.md)).
- **It is checked before it opens.** Its health check is that very refusal, and the tunnel waits for it. An image from before this decision does not refuse, so no link leads to it.
- **It closes by itself after 8 hours,** and starts again neither with Docker nor with the platform. That holds even if the window was closed. `task share:stop` ends it sooner.

**The tunnel reaches this door and nothing else.** The two share a network in which nobody else is. It has no secret, no volume and no rights.

**Each visitor counts for themselves.** Cloudflare writes the address it saw at the end of `X-Forwarded-For`. The door takes the last one, as behind the server's entrance ([ADR 0098](0098-the-way-in-from-the-internet.md)), so what a visitor claims does not count.

### Tried with a real link

From a laptop on a phone's hotspot, with the whole platform running:

- **Strangers stay out.** Each spelling of the admin's sign-in was refused. After ten tries within a minute a visitor was stopped, although every try claimed another address; the laptop's own page still answered.
- **The demo works.** In Edge every page opened, the live logs ran for 110 seconds without a break, and the browser blocked nothing.
- **It ends.** Two seconds after `task share:stop` the address was dead.
- **The name comes late.** Cloudflare gave the address at once, but made its name known only after 5 minutes, and for another tunnel after 8. Its developers [know of this](https://github.com/cloudflare/cloudflared/issues/1835) since the middle of December. So `task share` prints the link only when it works. It asks Cloudflare's name server itself, since the laptop would remember "no such name" for a while.
- **It costs little:** 16 MB of memory for the tunnel and 3 MB for the door.

## Consequences

- **The address is new each time,** and works only while the laptop is awake and online. So it is for a talk, not for a resume, and has to be made a quarter of an hour before.
- **Cloudflare calls it a tool for trying things out:** no promise that it stays up, and at most 200 requests at the same time.
- **Cloudflare can read what passes.** That is the demo of a shop that does not exist. The admin's password does not belong there: the form is still on the page, and refuses only after it was sent.
- **The visitors use the laptop.** A fault that one of them starts is real, and also tells the owner's Discord channel.
- **A network that blocks port 7844 has no link.** The first one it was tried in did, for every address. `task share` looks first, and says that a phone's hotspot helps. It asks for TCP, which fewer networks block than the tunnel's usual UDP.
- **No test opens a real link:** it would lead from the internet into the machine that runs the tests. A new version of `cloudflared` is tried by hand.

## Alternatives considered

- **ngrok:** the same address each time, which is nicer. It needs an account and a token on the laptop, shows visitors a page of warnings first, and ends at 1 GB a month.
- **Tailscale Funnel:** also a fixed address. It needs an account and a program installed on Windows itself, where this one is a container.
- **The dashboard as it is, behind the tunnel:** nothing to build. But then anybody can try passwords, ten a minute from each address.
- **An own switch in the API for "no admin":** it would also close the owner's way in on the laptop.
- **A port opened in the router:** shows the address of the owner's home, has no HTTPS, and stays open when it is forgotten.
