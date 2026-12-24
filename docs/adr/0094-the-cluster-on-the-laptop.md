# 94. One command puts everything on Kubernetes

- **Status:** Accepted. Follows [ADR 0088](0088-helm-charts.md) to [ADR 0093](0093-prometheus-and-grafana.md), whose charts it installs.
- **Date:** 2026-12-25

## Context

The charts were finished, and to try them I used scripts that nobody else could have run. Each trial also taught something that a chart cannot say: the cluster must have no swap, a new MLflow has no models, and an image that is only called `local` never looks new to Kubernetes.

Somebody who clones the repository should get the whole platform with one command, and the same command should bring a changed service into it.

## Decision

`task k8s:up` makes a k3d cluster (Kubernetes in a Docker container), loads the images into it, installs the four releases and waits until all of it is ready. Run again, it changes only what is different. The work is in `scripts/k8s.py`.

| Command                                    | What it does                                                               |
| ------------------------------------------ | -------------------------------------------------------------------------- |
| `task k8s:up`                              | Make or start the cluster, then install or update everything               |
| `task k8s:open`                            | The dashboard, Grafana, Prometheus and MLflow on `127.0.0.1`, until Ctrl+C |
| `task k8s:stop`                            | Stop it, which frees its memory. The data stays                            |
| `task k8s:down`                            | Delete it, with its data                                                   |
| `task k8s:kubectl -- -n platform get pods` | `kubectl` on this cluster and no other                                     |

### It keeps to itself

- **Its login is a file of its own,** `.cache/k8s/config`. By default k3d writes into the owner's settings, and their next `kubectl delete` goes to another cluster than they think. The other way round, these commands can never reach any other cluster.
- **Kubernetes' API listens on `127.0.0.1` only.** k3d would open it to the whole network.
- **Nothing else is published.** `k8s:open` makes tunnels, which end with the command. A public way in belongs to the server of Phase 11.

### The passwords are Compose's

They come from `.env` through Task, as for Compose, and go to Kubernetes through a pipe. So they appear in no command, which other programs on the machine could read, and in no message. What is missing is said before anything is made. When one has changed, the services of that release are restarted, since a pod reads it only when it starts.

### An image is named by what is in it

Kubernetes compares names. If the image is always called `detector:local`, an update changes nothing. So the script names each of our images after its content, `detector:25c4b14b1cc9`, and Helm replaces exactly the services whose name changed.

Docker's own ID will not do: it is new after every build, even when no file changed. Neither do the image's labels count. Compose builds some images for two services, the program and its migration, and writes the one that finished last into a label. In the second trial, that replaced two pods for nothing.

### A new MLflow gets the repository's models

Without a model the detector cannot start. The repository has a copy of the shop's models for the tests ([ADR 0044](0044-model-behaviour-tests.md)), and `up` registers it if MLflow has no champion. A model that was trained later is left alone.

For this, MLflow now answers on any port of `127.0.0.1`, also in Compose. It still refuses every other name. That check protects against web pages which make their own name point to this machine, and such a page cannot choose an IP address as its name.

### 6 GB, and no swap

The cluster may use 6 GB of Docker's 8. Its limit with swap is the same number, so there is none: a service at its memory limit would otherwise hang for minutes and not be restarted ([ADR 0092](0092-the-chaos-controller-on-kubernetes.md)).

## What was checked

On the laptop, beside the running Compose stack:

| What                          | Time  | What happened                                                                   |
| ----------------------------- | ----- | ------------------------------------------------------------------------------- |
| The first `up`                | 345 s | Everything was ready. Loading the 17 images took 216 s                          |
| Again, with nothing changed   | 24 s  | No pod was replaced                                                             |
| After a change to one service | 57 s  | Only its pod was replaced                                                       |
| After a new fault token       | 44 s  | The services of both releases were restarted, and the shop accepted the new one |
| After `stop`                  | 70 s  | The data was there                                                              |

A run that was cut off half way was completed by the next one. The cluster used 2.5 GB, 2.1 of them for the programs.

63 mistakes were planted in the script, one at a time. Seven were missed at first, most of them in the order of the steps, and have a test now. One more makes no difference.

**The browser's chaos test** ([ADR 0073](0073-playwright-end-to-end.md)) ran against the cluster. The database outage was detected 32 s after its start. The last step failed: the incident did not end within 15 minutes, because the storefront kept raising alarms.

The cause is the model, not the cluster. In the cluster half of the storefront's answers take 0.70 ms, in Compose 0.46. The model has learned 0.46 so exactly that it called 77 % of the minutes unusual. The same minutes, scored again with only this one number replaced, were all normal. Every other machine would have this problem, the server of Phase 11 as well.

## Consequences

- **The window model has to be corrected before Phase 11.** A quarter of a millisecond is nothing that anybody should be woken for.
- **The first run takes minutes,** because Docker hands out a single image at 14 MB a second, and there are about 2 GB. Afterwards only what changed is sent.
- **The database passwords cannot be changed for a cluster that has data,** as in Compose: the databases keep the first one. `task k8s:down` starts afresh.
- **With a Discord webhook in `.env`, the cluster reports its incidents there too,** beside those of the Compose stack.
- **A release that is updated together with MLflow restarts the detector once or twice,** until MLflow answers.
- **Old images stay in the cluster** until it is deleted.

## Alternatives considered

- **A registry in the cluster** (`k3d registry`): only changed layers would travel. It is another image to download and another program to run, for the half minute it saves after a change.
- **`k3d image import`:** it asks Docker for the image for every processor. Docker often has only this machine's. Then the import fails, and k3d still says "Successfully imported".
- **An Ingress,** as on a server: it would need k3s's Traefik, 120 MB more, to do what a tunnel does. It comes in Phase 11 with a real name and a certificate.
- **Skaffold or Tilt:** made for exactly this, and good at it. One more tool to install and one more file that lists every service, while the images, the passwords and the models would still need this script.
- **Copying the models from Compose's MLflow:** only for whoever has trained them. The copy in the repository is the same, and everybody has it.
