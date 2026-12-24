# 87. Our containers can change nothing but their data

- **Status:** Accepted. Extends to every service what [ADR 0072](0072-dashboard-nginx-image.md) did for the dashboard.
- **Date:** 2026-12-24

## Context

Task 10.1 asks for hardened images before Kubernetes runs them: multi-stage, slim, not as root, with a read-only file system where possible.

Most of that was done as each service was built. Nine of the 10 images are built in stages, all have a small base, and none runs as root. Two things were missing:

- **Nine images name their user**, such as `USER detector`. Told to run nothing as root (`runAsNonRoot`), Kubernetes refuses such an image, because a name does not say whether it is root.
- **Only the dashboard had a read-only file system** and none of root's rights. In the others, whoever breaks in could change the program, or leave something behind that runs until the container is replaced.

## Decision

**Every image ends with a numbered user:** 10001 for the Python services and MLflow, 101 for nginx, 1000 for Node, 65534 for the payments service.

**Every service in Compose that runs one of our images has the same four settings** (`x-hardened`):

| Setting                  | Effect                                                                        |
| ------------------------ | ----------------------------------------------------------------------------- |
| `read_only: true`        | The image's files cannot be changed                                           |
| `tmpfs: [/tmp]`          | Temporary files are in memory, count towards its limit, and go with it        |
| `cap_drop: [ALL]`        | None of the special rights that Linux splits root's power into                |
| `no-new-privileges:true` | No program inside can gain rights, not even one that is marked to run as root |

What a service has to keep is in a volume, as before: MLflow's files and the detector's copies of the models.

These are in Compose and not only in the Helm charts of task 10.2, which will say the same in Kubernetes' words. So the end-to-end test runs the platform under them for every pull request that can break it. `deploy/tests/test_containers.py` fails if a service or an image is without them.

## What was checked

- The shop ran under the settings and answered. Writing to `/app`, `/home` and `/etc` was refused, and `/tmp` worked.
- MLflow stored a file of 3 MB, registered it as a model with an alias, and gave it back. The end-to-end test does not run MLflow.
- The detector could write to its models' volume, and the chaos controller could still ask Docker.
- 13 mistakes were planted, one at a time, such as a service without the settings or an image that ends as root. The tests caught all of them.

## Consequences

- **A service that starts to write a file fails at once** with "Read-only file system". The file goes to `/tmp`, or to a volume if it must be kept.
- **The chaos controller is still the exception that matters.** It can reach Docker, and with that every container on the machine. In Kubernetes it gets the right to delete the shop's pods and nothing else (task 10.4).
- **Images made by others are left as they are** (Postgres, Redpanda, Toxiproxy, the Collector, k6). Task 10.3 decides for those that run in Kubernetes.

## Alternatives considered

- **MLflow's image in stages too:** nothing is compiled in it, so there is nothing to leave behind but pip, which is in the base image anyway.
- **Images without a shell** (distroless): see [ADR 0084](0084-security-scans.md).
- **The settings only in the Helm charts:** the first run on Kubernetes would then have to find every file that a service writes, together with everything else that is new there.
