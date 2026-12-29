# 97. The machine at Oracle

- **Status:** Accepted. Runs the charts of [ADR 0088](0088-helm-charts.md) to [ADR 0093](0093-prometheus-and-grafana.md) on another machine than [ADR 0094](0094-the-cluster-on-the-laptop.md)'s.
- **Date:** 2026-12-29

## Context

The platform should run where anyone can open it, without costing anything. Oracle's Always Free machines are the only free ones large enough. In the middle of 2026 Oracle halved what is free, from 4 processors and 24 GB to 2 and 12 ([Oracle's list](https://docs.oracle.com/en-us/iaas/Content/FreeTier/freetier_topic-Always_Free_Resources.htm)). On k3d the whole platform used 2.5 GB, so it still fits.

Terraform describes the machine. Three things can go wrong here that nothing else in this repository can do: cost money, open the machine to strangers, or delete the databases.

## Decision

`deploy/terraform/oci` makes a network, its firewall, and one ARM machine that installs k3s at its first start. The [guide](../oracle.md) says how.

**It cannot ask for more than is free.** More than 2 processors, 12 GB or 200 GB of disk is refused before Oracle is asked.

**Only the web is open to everybody:** ports 80 and 443. SSH is open to one address, and a network larger than a /24 is refused. Kubernetes' own port is closed; `kubectl` goes through SSH. Oracle gives every new network a list of rules that opens SSH to the whole internet, so that list is emptied.

**An update of the files does not replace the machine.** The newest Ubuntu is looked up every time, and by default Terraform would delete the machine and make a new one for it, with an empty disk. The same holds for a changed word in what it does at its first start. Both count only when the machine is made. If somebody does delete it, its disk stays.

**k3s is one version, compared with checksums** that are in the repository. A test compares the version with the laptop's.

**The tests need no account.** `terraform test` runs the files on an Oracle that is made up, in two seconds. CI does this with the formatter, the validator and TFLint, when these files change (`task infra:check`).

**What Terraform knows is kept in a bucket at Oracle,** by Terraform's own storage for it. The plan had the S3-compatible one, which has no lock: two runs at once could each make a machine.

**CI does not run `terraform plan`,** although the plan of this project had that. It would need a key that can delete the machine, stored at GitHub, and it would print the network into the log of a public repository. `task infra:plan` does it on the laptop, and `task infra:apply` makes exactly what was shown.

### Planted mistakes

28 mistakes were planted in the files, one at a time. The first tests missed ten, among them an open UDP port, and a changed text that replaces the machine. All are caught now.

## Consequences

- **Nothing has been made yet.** A made-up Oracle accepts what the real one may refuse, and nobody has seen the machine's first start. Both are tried once there is an account.
- **New security updates of k3s are made by hand,** with a new version and its two checksums. The machine gets Ubuntu's by itself.
- **A changed `ssh_public_key` or first start has no effect** on a machine that exists. It is changed on the machine itself.
- **When the address at home changes,** SSH is closed until `ssh_from` is changed and applied.
- **Oracle can take back a machine it calls idle.** For ours, the processor, the network and the memory would all have to stay below 20 % for a week. 2.5 of 12 GB is 21 %, which is close.
- **ARM machines can be sold out** in a region. `availability_domain` asks another data centre, if the region has one.

## Alternatives considered

- **Clicking it together on Oracle's website:** quicker once. Nobody could review it, or make it again.
- **Oracle's own Kubernetes (OKE):** its control plane is not ours to look after. But k3s is what the laptop has, and the charts were tried on it.
- **SSH through Oracle's Bastion:** no open port at all, and a new session every three hours. Worth it if the address at home changes often.
- **Two machines with one processor each:** Kubernetes could move pods between them. But the databases are on a disk of one machine, so nothing would survive its loss anyway.
- **OpenTofu:** the free fork of Terraform. It has no storage of its own for Oracle's buckets yet, only the S3-compatible one without a lock.
