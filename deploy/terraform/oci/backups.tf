# Where the server's nightly backups go (ADR 0102). In a year they are a few of the 20 GB that
# are free.

data "oci_objectstorage_namespace" "main" {
  compartment_id = var.compartment_id
}

resource "oci_objectstorage_bucket" "backups" {
  compartment_id = var.compartment_id
  namespace      = data.oci_objectstorage_namespace.main.namespace
  name           = "log-anomaly-backups"
  access_type    = "NoPublicAccess"
  # Whoever overwrites a backup only adds one: the older one stays.
  versioning = "Enabled"

  lifecycle {
    prevent_destroy = true
  }
}

# An address for the server that takes files and does nothing else: nobody can read, list or
# delete a backup with it. It is a secret all the same. If somebody has seen it:
#   terraform apply -replace=oci_objectstorage_preauthrequest.server
resource "oci_objectstorage_preauthrequest" "server" {
  namespace    = oci_objectstorage_bucket.backups.namespace
  bucket       = oci_objectstorage_bucket.backups.name
  name         = "the server"
  access_type  = "AnyObjectWrite"
  time_expires = "2036-12-31T00:00:00Z" # Oracle wants a date: far away, or backups end one night
}

locals {
  keep_days = 30
  # As in https://docs.oracle.com/en-us/iaas/Content/Object/Tasks/usinglifecyclepolicies.htm
  to_delete = join(", ", [for right in [
    "BUCKET_INSPECT", "BUCKET_READ", "OBJECT_INSPECT", "OBJECT_UPDATE_TIER", "OBJECT_DELETE", "OBJECT_VERSION_DELETE",
  ] : "request.permission='${right}'"])
  here = startswith(var.compartment_id, "ocid1.tenancy.") ? "tenancy" : "compartment id ${var.compartment_id}"
}

# Oracle's storage deletes nothing by itself until it is allowed to.
resource "oci_identity_policy" "backups" {
  compartment_id = var.compartment_id
  name           = "log-anomaly-backups"
  description    = "Object Storage may delete backups that are too old"
  statements     = ["Allow service objectstorage-${var.region} to manage object-family in ${local.here} where any {${local.to_delete}}"]
}

resource "oci_objectstorage_object_lifecycle_policy" "backups" {
  namespace = oci_objectstorage_bucket.backups.namespace
  bucket    = oci_objectstorage_bucket.backups.name

  # The first rule only hides a backup. The second one deletes it, as long again after that.
  dynamic "rules" {
    for_each = { "hide the old" = "objects", "delete the hidden" = "previous-object-versions" }
    content {
      name        = rules.key
      target      = rules.value
      action      = "DELETE"
      time_amount = local.keep_days
      time_unit   = "DAYS"
      is_enabled  = true
    }
  }

  depends_on = [oci_identity_policy.backups]
}
