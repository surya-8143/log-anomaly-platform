terraform {
  required_version = ">= 1.12" # the first with the backend "oci"

  # After a change here, for the laptop and for CI:
  #   terraform providers lock -platform=windows_amd64 -platform=linux_amd64
  required_providers {
    oci = {
      source  = "oracle/oci"
      version = "~> 10.1"
    }
  }

  # What exists is remembered in a bucket, with a lock. Its name, namespace and region are the
  # account's own: they are in backend.hcl, which git ignores (backend.hcl.example).
  backend "oci" {}
}

# The key and the user are in ~/.oci/config, never here.
provider "oci" {
  region = var.region
}
