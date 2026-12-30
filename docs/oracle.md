# The free machine at Oracle

How to make the machine that runs the platform on the internet. You need an account at Oracle Cloud, and about an hour the first time. Why it is built like this: [ADR 0097](adr/0097-the-machine-at-oracle.md).

It costs nothing: the files ask only for what is [always free](https://docs.oracle.com/en-us/iaas/Content/FreeTier/freetier_topic-Always_Free_Resources.htm). Stay on the free account: as long as you do not upgrade it, Oracle [does not charge your card](https://docs.oracle.com/en-us/iaas/Content/GSG/Tasks/signingup_topic-Sign_Up_for_Free_Oracle_Cloud_Promotion.htm).

## Once: the account

1. **Sign up** at [signup.cloud.oracle.com](https://signup.cloud.oracle.com/).
   - **The card** is only checked. A small amount may be held for a few days. It has to work like a credit card: prepaid and virtual cards are refused, and so are debit cards that ask for a PIN.
   - **The home region cannot be changed later,** and only there is anything free. Choose one near your visitors. In India these are Mumbai (`ap-mumbai-1`) and Hyderabad (`ap-hyderabad-1`).
2. **Turn on two-step sign-in** for your user, if Oracle has not asked for it already.
3. **Make a key for Terraform.** In Oracle's console open Profile, User settings, API Keys, Add API Key. Download the private key, then copy the text it shows into `~/.oci/config` (on Windows `C:\Users\<you>\.oci\config`), and write the path of the key you downloaded behind `key_file`.
4. **Make a bucket** for what Terraform has to remember: Storage, Buckets, Create Bucket, with the name `terraform`. Turn on object versioning, so an older state can be brought back. It stays private.

## Once: the settings

1. **A key for SSH.** This is another one than Oracle's:

   ```sh
   ssh-keygen -t ed25519 -f ~/.ssh/log-anomaly
   ```

2. **Two files,** which git ignores. Copy each example, then fill it in:

   ```sh
   cd deploy/terraform/oci
   cp backend.hcl.example backend.hcl
   cp terraform.tfvars.example terraform.tfvars
   ```

   | Setting          | Where it is                                                                     |
   | ---------------- | ------------------------------------------------------------------------------- |
   | `namespace`      | On the page of the bucket                                                       |
   | `region`         | Your home region, in both files                                                 |
   | `compartment_id` | `tenancy` in `~/.oci/config`                                                    |
   | `ssh_public_key` | The content of `~/.ssh/log-anomaly.pub`. The file without `.pub` is your secret |
   | `ssh_from`       | Your address on the internet, with `/32` after it                               |

No secret goes into this repository, or to GitHub.

## Make the machine

```sh
task infra:plan   # shows what would be made, and changes nothing
task infra:apply  # makes exactly that
```

Read the plan first. The first one makes eleven things and deletes none. `apply` ends with the machine's address. It then takes a few minutes to install Kubernetes:

```sh
ssh -i ~/.ssh/log-anomaly ubuntu@<address> cloud-init status --wait --long
ssh -i ~/.ssh/log-anomaly ubuntu@<address> sudo k3s kubectl get nodes
```

## Give it a name

The dashboard gets a name of its own on the internet, by HTTPS. Nothing else in the cluster has one. Why it is built like this: [ADR 0098](adr/0098-the-way-in-from-the-internet.md).

1. **Get the name.** Sign in at [duckdns.org](https://www.duckdns.org/), which is free, and add one, such as `my-logs`. Behind "current ip" write the machine's address and click "update ip". Do this once: the address stays as long as the machine does. The token on that page is a password, and nothing here needs it.
2. **See that it leads to the machine,** before the next step. This has to print the machine's address:

   ```sh
   nslookup my-logs.duckdns.org
   ```

3. **Write it into the repository:** it is `host` in `deploy/argocd/values.yaml`. Commit it together with the passwords, in the next part.

The certificate comes by itself a few seconds after the dashboard is installed, and is renewed by itself. If the name does not lead to the machine yet, the entrance uses up Let's Encrypt's five tries an hour within seconds.

## Install the platform

The machine installs everything by itself from this repository, and later every merge too. It needs three things from you: a start, its passwords and the models. Why it is built like this: [ADR 0099](adr/0099-argo-cd.md), [ADR 0100](adr/0100-sealed-secrets.md) and [ADR 0101](adr/0101-only-our-images.md).

1. **Get kubeseal,** which encrypts the passwords. Download version 0.41.2 for your system from [its releases](https://github.com/bitnami/sealed-secrets/releases/tag/v0.41.2), compare it with the checksum there, and unpack it into `.cache/tools/kubeseal`.
2. **Start the installation:**

   ```sh
   task server:install
   ```

   The first time it only makes the file `.env.server`, and stops. Write the machine's address in it, and choose your password for the dashboard. `BACKUP_URL` is where the nightly backups go. This prints it, and it is a secret like the passwords:

   ```sh
   terraform -chdir=deploy/terraform/oci output -raw backup_url
   ```

   The other passwords are made up for you. **Put a copy of this file into your password manager:** nobody else has these passwords, and git ignores the file. Then run the command again. It ends when Argo CD is ready, and Kyverno, which checks every image. That takes a few minutes.

3. **Encrypt the passwords:**

   ```sh
   task server:seal
   ```

   This writes `shop.yaml` and `platform.yaml` into `deploy/sealed`. Only this machine can read them, so they may be public. Commit them with the name from the part above, open a pull request and merge it. The programs start about 25 minutes later, when the release is published.

4. **Give it the models.** They are not in the images:

   ```sh
   task server:models
   ```

5. **Look at it.** The dashboard is at your name, by HTTPS. The other pages are for you only:

   ```sh
   task server:open  # Argo CD, Grafana, Prometheus and MLflow, until Ctrl+C
   ```

   Argo CD asks for a password. The user is `admin`, and this prints the first one:

   ```sh
   ssh -i ~/.ssh/log-anomaly ubuntu@<address> "sudo k3s kubectl -n argocd get secret argocd-initial-admin-secret -o jsonpath='{.data.password}' | base64 -d"
   ```

   Choose another one on its page "User Info", then delete the first: `sudo k3s kubectl -n argocd delete secret argocd-initial-admin-secret`.

## Change a password

Change it in `.env.server`, run `task server:seal`, commit and merge. Once Argo CD shows the new release, start the programs again, because they read passwords only when they start:

```sh
ssh -i ~/.ssh/log-anomaly ubuntu@<address> sudo k3s kubectl -n platform rollout restart deployment
```

- **`FAULT_TOKEN`** is used by the shop too: do the same with `-n shop`.
- **`JWT_SECRET`:** everybody has to sign in again.
- **The databases' passwords:** leave them. A database keeps the first password it was given, and the programs could not sign in with another one.

## Backups

Every night at 2 o'clock the machine copies its two databases into the bucket `log-anomaly-backups`: the shop's orders, and the platform's accounts, incidents and scores. A copy stays for 30 days. Why it is built like this: [ADR 0102](adr/0102-nightly-backups.md).

**Look now and then whether they arrive.** In Oracle's console open Storage, Buckets, `log-anomaly-backups`. The newest file in each folder should be from last night. If a copy failed, Argo CD shows `shop` or `platform` as "Degraded". Nobody sends you a message.

**Keep one at home** from time to time. The bucket is in the same account as the machine.

**To bring one back:**

1. Download the file from the folder `platform-db` or `orders-db` in the console.
2. Only if the machine is new: do everything in "Install the platform" first, and wait until the dashboard answers.
3. Give it to the server. It says from when the copy is, and asks before it changes anything:

   ```sh
   task server:restore -- platform-db ~/Downloads/2026-12-29T2030Z.dump
   ```

The programs start again by themselves, which takes about half a minute. The dashboard then shows one incident, "orders stopping", because the shop was restarted too. What was in the database before stays in a second one, `platform_before` or `orders_before`, until you do this again.

**To make a copy right now,** for example before you try something:

```sh
ssh -i ~/.ssh/log-anomaly ubuntu@<address> sudo k3s kubectl -n platform create job --from=cronjob/platform-db-backup by-hand
```

## New models

The machine trains its models again every Sunday at 3 o'clock at night. A new one that is better in the exam watches for a day without alerting anybody, and then takes over if it was as good as the old one. The dashboard's page "Models" tells the story of each version. Why it is built like this: [ADR 0107](adr/0107-the-retraining-by-the-clock.md).

**It learns only if the shop had faults to test it with,** at least 6 in the last four weeks. Start some with the dashboard's button now and then.

**To train right now:** sign in as `admin` and press "Retrain now" on the page "Models". It begins within five minutes and takes about one. How the button works: [ADR 0108](adr/0108-retraining-on-request.md).

**What came of it** is on the same page, for every run: how each new version did in its exam, or why nothing was trained. "Too little to learn from" is an answer, not a failure. If a run failed and the page does not say enough, its log does: `sudo k3s kubectl -n platform logs -l app.kubernetes.io/name=retraining --prefix`.

## When something is wrong

- **`apply` ends with `InsufficientServicePermissions`:** Oracle has not noticed yet that its storage may delete old backups. Wait a minute, then plan and apply again.
- **A backup failed:** `sudo k3s kubectl -n platform logs -l app.kubernetes.io/name=platform-db-backup --all-containers` says why. `403` or `404` means that `BACKUP_URL` is not right.

- **Pods say `CreateContainerConfigError`:** they have no passwords yet. Either the pull request with `deploy/sealed` is not merged, or its release is not published.
- **`no key could decrypt secret`** (in `sudo k3s kubectl get sealedsecrets -A`): the files were encrypted for another machine, or were renamed. Run `task server:seal` again, commit and merge. A new machine always needs this.
- **Argo CD says `Only images that release.yml signed on main, and those named in deploy/policy`:** a chart names an image that may not run. If it is one of other people, add it with its version to `deploy/policy/images.yaml` and merge that. If it is one of ours, look at it with `task release:verify`.
- **Nothing new starts, and the message names `kyverno`:** the program that checks the images does not answer, or cannot reach the internet. What it says: `sudo k3s kubectl -n kyverno logs deployment/kyverno-admission-controller`. In an emergency this switches the check off, and with `1` on again: `sudo k3s kubectl -n kyverno scale deployment kyverno-admission-controller --replicas=0`.
- **"Out of host capacity":** Oracle has no free ARM machine at the moment. Try again some hours later, or set `availability_domain = 2` in `terraform.tfvars` if your region has more than one data centre.
- **SSH does not answer:** your address at home has probably changed. Correct `ssh_from`, then plan and apply.
- **The browser warns about the certificate** (`TRAEFIK DEFAULT CERT`): the entrance has none for this name yet. Why not is in what it says: `sudo k3s kubectl -n kube-system logs deployment/traefik`. Usually the name does not lead to the machine. Correct it, wait an hour, then let it try again: `sudo k3s kubectl -n kube-system rollout restart deployment/traefik`.
- **A plan says that the machine is replaced** (`must be replaced`): do not apply it. The databases are on that machine.
