"""The machine at Oracle (deploy/terraform/oci): what Terraform's own tests, which are beside
it, cannot see, since it is in other files."""

import re

import yaml

from deploy_testing import ROOT

FOLDER = ROOT / "deploy/terraform/oci"


def test_it_runs_the_same_kubernetes_as_the_laptop() -> None:
    script = (ROOT / "scripts/k8s.py").read_text(encoding="utf-8")
    laptop = re.search(r'^KUBERNETES = "rancher/k3s:(.+)"$', script, re.M)
    machine = re.search(r'version += "(.+)"', (FOLDER / "kubernetes.tf").read_text("utf-8"))

    assert laptop
    assert machine
    assert machine[1].replace("+", "-") == laptop[1]  # an image's tag may have no +


def test_what_it_does_at_its_first_start_can_be_read() -> None:
    """A mistake in this file shows on the machine only, as nothing happening."""
    text = (FOLDER / "machine.yaml.tftpl").read_text(encoding="utf-8")
    assert text.startswith("#cloud-config\n")  # otherwise it is not read at all

    told = yaml.safe_load(re.sub(r"\$\{.+?\}", "x", text))

    files = {file["path"]: file for file in told["write_files"]}
    (installer,) = (step for step in told["runcmd"] if step[0] in files)
    assert files[installer[0]]["permissions"] == "0755"
    script = files[installer[0]]["content"]
    assert script.startswith("#!/bin/bash\n")
    # Nothing that was downloaded runs before its checksum was compared.
    assert script.index("sha256sum --check --strict") < script.index("sh install.sh")
    assert "set -euo pipefail" in script
