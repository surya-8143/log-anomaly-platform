data "oci_identity_availability_domains" "all" {
  compartment_id = var.compartment_id
}

# The newest Ubuntu for this processor.
data "oci_core_images" "ubuntu" {
  compartment_id           = var.compartment_id
  operating_system         = "Canonical Ubuntu"
  operating_system_version = "24.04"
  shape                    = local.shape
  sort_by                  = "TIMECREATED"
  sort_order               = "DESC"
}

locals {
  shape = "VM.Standard.A1.Flex" # ARM, and the only free one that is large enough
}

resource "oci_core_instance" "main" {
  compartment_id      = var.compartment_id
  display_name        = "log-anomaly"
  availability_domain = data.oci_identity_availability_domains.all.availability_domains[var.availability_domain - 1].name
  shape               = local.shape

  shape_config {
    ocpus         = var.ocpus
    memory_in_gbs = var.memory_gb
  }

  source_details {
    source_type             = "image"
    source_id               = data.oci_core_images.ubuntu.images[0].id
    boot_volume_size_in_gbs = var.disk_gb
  }

  create_vnic_details {
    subnet_id        = oci_core_subnet.main.id
    assign_public_ip = true
    hostname_label   = "main"
  }

  # The older way to ask the machine about itself gives any program its secrets.
  instance_options {
    are_legacy_imds_endpoints_disabled = true
  }

  metadata = {
    ssh_authorized_keys = var.ssh_public_key
    user_data = base64encode(templatefile("${path.module}/machine.yaml.tftpl", {
      kubernetes = local.kubernetes
    }))
  }

  # If the machine is deleted by mistake, its disk with the databases stays.
  preserve_boot_volume = true

  lifecycle {
    # Both are read only when the machine is made. Without this, a new version of Ubuntu, or a
    # word in the file, would replace the machine at the next `apply`, with all its data.
    ignore_changes = [source_details[0].source_id, metadata]
  }
}
