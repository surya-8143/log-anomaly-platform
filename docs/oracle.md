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

Read the plan first. The first one makes seven things and deletes none. `apply` ends with the machine's address. It then takes a few minutes to install Kubernetes:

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

3. **Tell the entrance and the dashboard.** The entrance is `deploy/k8s/entrance.yaml`, and the name is the setting `global.host` of the chart `platform`. Installing them on this machine is the next step of the [plan](PLAN.md) (11.3).

The certificate comes by itself a few seconds later, and is renewed by itself. If the name does not lead to the machine yet, the entrance uses up Let's Encrypt's five tries an hour within seconds.

## When something is wrong

- **"Out of host capacity":** Oracle has no free ARM machine at the moment. Try again some hours later, or set `availability_domain = 2` in `terraform.tfvars` if your region has more than one data centre.
- **SSH does not answer:** your address at home has probably changed. Correct `ssh_from`, then plan and apply.
- **The browser warns about the certificate** (`TRAEFIK DEFAULT CERT`): the entrance has none for this name yet. Why not is in what it says: `sudo k3s kubectl -n kube-system logs deployment/traefik`. Usually the name does not lead to the machine. Correct it, wait an hour, then let it try again: `sudo k3s kubectl -n kube-system rollout restart deployment/traefik`.
- **A plan says that the machine is replaced** (`must be replaced`): do not apply it. The databases are on that machine.
