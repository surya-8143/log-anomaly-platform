# The same version as the cluster on the laptop (KUBERNETES in scripts/k8s.py). The checksums
# are those of the files at https://github.com/k3s-io/k3s/releases, for ARM.
locals {
  kubernetes = {
    version   = "v1.35.5+k3s1"
    program   = "aced90bea6a4e025abef4cf6db7d8cc316a7d20a2b963f809852a37f2b9dbc03"
    installer = "8598e002e61d658fed7b7542fc6d2c66d8da6eae69e088830105d2ee1ffb6d91"
  }
}
