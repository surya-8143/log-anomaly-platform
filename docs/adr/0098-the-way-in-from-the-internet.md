# 98. The way in from the internet

- **Status:** Accepted. Follows [ADR 0097](0097-the-machine-at-oracle.md), and adds the entrance that [ADR 0094](0094-the-cluster-on-the-laptop.md) left out on the laptop. Changes who nginx believes in [ADR 0072](0072-dashboard-nginx-image.md).
- **Date:** 2026-12-29

## Context

On the laptop, a tunnel leads to the dashboard, for one person. On Oracle's machine anybody should be able to open it, by a name and by HTTPS, for free. The plan names Traefik, which comes with k3s, and cert-manager for the certificates.

Something new now stands between a visitor and the dashboard. Three things can go wrong with that:

- **The certificate.** Let's Encrypt gives five a week for the same name, and accepts five failed tries an hour ([its limits](https://letsencrypt.org/docs/rate-limits/)). A certificate that is lost at every restart is soon not replaced.
- **Who a visitor is.** The API allows ten sign-ins a minute per address ([ADR 0058](0058-rate-limits-and-cors.md)). If everybody seems to come from the entrance, one person with wrong passwords keeps everybody out. If the entrance believes what a visitor says about their address, nobody is ever stopped.
- **What else is public.** Grafana, Prometheus and MLflow ask for no password.

## Decision

**Traefik fetches and renews its certificate itself.** It can do that without cert-manager. It proves on port 443 that the name leads to it, and keeps the certificate on a disk. Its settings are in `deploy/k8s/entrance.yaml`, which k3s adds to its own.

**Only the dashboard has a way in,** and only if it has a name: `global.host` of the chart `platform`. It is empty by default, and then nothing is public. HTTP only leads to HTTPS, and browsers are told to use nothing else for a year.

**An address is believed only from whoever saw it.**

1. Kubernetes gives Traefik the visitor's own address (`externalTrafficPolicy: Local`). By default it would give the machine's.
2. Traefik throws away what a visitor claims in `X-Forwarded-For`, and writes the address it saw.
3. nginx believes that header only from the addresses in `TRUSTED_PROXY`: in the cluster those of its pods, of which the network rules let only Traefik in; in Compose nobody.

**The name is from DuckDNS,** set by hand once. The machine keeps its address, so nothing has to update it, and DuckDNS's token is stored nowhere.

**Traefik does not note who visits.** nginx already notes each request, without the visitor's address and without what they searched for.

### Tried on the laptop

In a cluster of its own with the whole platform, and [Pebble](https://github.com/letsencrypt/pebble), Let's Encrypt's own test server, in its place:

- The certificate came by itself. It was the same after a restart of Traefik (13 seconds without a website) and of the whole machine (33 seconds).
- After ten wrong passwords a visitor was refused, although every try claimed another address. Another visitor could still sign in.
- The live feed stayed open for 99 seconds, although Traefik gives a visitor only 60 to send a request.
- In Edge every page loaded, signed in as the demo, and nothing was blocked.
- From another pod, neither the dashboard nor the API nor Grafana answered.

### What the tests check

- **What Traefik is really started with.** Its chart takes a misspelt setting without a word. The first version of `entrance.yaml` said `tlsChallenge: {}`, which the chart left out: there would have been no certificate, and no error in any check. The image of k3s contains Traefik's chart, so `test_charts_on_kubernetes.py` renders that one with our settings and reads the result.
- **Whom nginx believes:** `test_dashboard_server.py`, on the nginx that the dashboard's image is built on.
- **That nothing else is public:** `test_helm.py`, over all charts.

36 mistakes were planted, one at a time, and all were noticed.

## Consequences

- **The name has to lead to the machine first.** Otherwise Traefik uses up the five tries within seconds, and again whenever something changes in the cluster. Then it is an hour's wait. The [guide](../oracle.md) says how to look.
- **Traefik can only be one.** Two would each want a certificate and write the same file. While it restarts, there is no website. With one machine that is no loss.
- **Whoever controls Traefik can claim any address,** and can read what passes through. It is k3s's, so it is updated with k3s, by hand.
- **`TRUSTED_PROXY` is k3s's default range for pods.** A cluster with another one needs another value, or all visitors share one limit.
- **For a year, a browser that was there once refuses plain HTTP** for this name.
- **Whether the real Let's Encrypt and DuckDNS do the same** shows only once there is a machine.

## Alternatives considered

- **cert-manager,** as planned: the usual choice, and needed for several copies of Traefik or many names. It is three more programs to run and to update, for one certificate.
- **A free domain from GitHub's Student Pack:** a nicer name, for a year. It can replace DuckDNS at any time: only `global.host` changes.
- **A program that keeps DuckDNS up to date:** needed at home, where the address changes. Here it would only be a token to guard.
- **Cloudflare in front:** hides the machine and stops floods. It needs a domain of one's own, and reads everything that passes.
- **Traefik's limit for requests** as well as the API's: a second one with other numbers. It can be added if somebody really floods the site.
