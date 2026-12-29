# What must hold for the backups (ADR 0102), on an Oracle that is made up.

mock_provider "oci" {
  mock_data "oci_identity_availability_domains" {
    defaults = { availability_domains = [{ name = "one" }] }
  }
  mock_data "oci_core_images" {
    defaults = { images = [{ id = "ocid1.image.oc1..today" }] }
  }
}

variables {
  region         = "ap-mumbai-1"
  compartment_id = "ocid1.tenancy.oc1..test"
  ssh_public_key = "ssh-ed25519 AAAAC3Nza test"
  ssh_from       = "203.0.113.7/32"
}

run "nobody_can_read_or_lose_them" {
  assert {
    condition     = oci_objectstorage_bucket.backups.access_type == "NoPublicAccess"
    error_message = "The whole internet could read the accounts of the dashboard."
  }
  assert {
    condition     = oci_objectstorage_bucket.backups.versioning == "Enabled"
    error_message = "Whoever has the server's address could overwrite all backups."
  }
}

run "the_server_can_only_add_to_them" {
  assert {
    condition     = oci_objectstorage_preauthrequest.server.access_type == "AnyObjectWrite"
    error_message = "Somebody on the server could read old backups."
  }
  assert {
    condition     = oci_objectstorage_preauthrequest.server.bucket == oci_objectstorage_bucket.backups.name
    error_message = "It leads to another bucket, such as the one with Terraform's state."
  }
  assert {
    condition     = timecmp(oci_objectstorage_preauthrequest.server.time_expires, timeadd(plantimestamp(), "17520h")) > 0
    error_message = "In less than two years the backups end, and nobody would think of it."
  }
  assert {
    condition     = issensitive(output.backup_url) && nonsensitive(output.backup_url) == oci_objectstorage_preauthrequest.server.full_path
    error_message = "The address would be shown at every apply, or is another one."
  }
}

run "old_ones_go_after_a_month_and_a_month_later_for_good" {
  assert {
    condition = toset([
      for rule in oci_objectstorage_object_lifecycle_policy.backups.rules :
      "${rule.action} ${rule.target} ${rule.time_amount} ${rule.time_unit} ${rule.is_enabled}"
    ]) == toset(["DELETE objects 30 DAYS true", "DELETE previous-object-versions 30 DAYS true"])
    error_message = "They would pile up beyond the free 20 GB, or go too early."
  }
  assert {
    condition     = oci_objectstorage_object_lifecycle_policy.backups.bucket == oci_objectstorage_bucket.backups.name
    error_message = "Something else would be deleted."
  }
  assert {
    condition     = startswith(one(oci_identity_policy.backups.statements), "Allow service objectstorage-ap-mumbai-1 to manage object-family in tenancy where any {request.permission='BUCKET_INSPECT', ")
    error_message = "Oracle's storage may not delete anything, in this region or here."
  }
}

run "in_a_compartment_of_its_own_too" {
  command = plan
  variables { compartment_id = "ocid1.compartment.oc1..mine" }
  assert {
    condition     = strcontains(one(oci_identity_policy.backups.statements), " in compartment id ocid1.compartment.oc1..mine where ")
    error_message = "Oracle's storage may not delete anything there."
  }
}
