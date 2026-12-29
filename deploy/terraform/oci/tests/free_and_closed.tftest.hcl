# What must hold before anything is made, on an Oracle that is made up: no account, no network.
#   terraform -chdir=deploy/terraform/oci test

mock_provider "oci" {
  mock_data "oci_identity_availability_domains" {
    defaults = { availability_domains = [{ name = "one" }, { name = "two" }, { name = "three" }] }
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

run "it_is_free" {
  assert {
    condition     = oci_core_instance.main.shape == "VM.Standard.A1.Flex"
    error_message = "Another kind of machine costs money."
  }
  assert {
    condition     = one(oci_core_instance.main.shape_config).ocpus == 2 && one(oci_core_instance.main.shape_config).memory_in_gbs == 12
    error_message = "The defaults are not what is free."
  }
  assert {
    condition     = one(oci_core_instance.main.source_details).boot_volume_size_in_gbs == "100"
    error_message = "The disk is not the size that was asked for."
  }
}

run "only_the_web_is_open_to_everybody" {
  assert {
    # Each rule with its protocol and ports, or its kind of ICMP message.
    condition = toset([
      for rule in oci_core_security_list.main.ingress_security_rules : join(" ", concat(
        [rule.protocol],
        [for ports in rule.tcp_options : "${ports.min}-${ports.max}"],
        [for kind in rule.icmp_options : "${kind.type}/${kind.code}"],
      )) if rule.source == "0.0.0.0/0"
    ]) == toset(["6 80-80", "6 443-443", "1 3/4"])
    error_message = "Something else than the web is open to the whole internet."
  }
  assert {
    condition = [
      for rule in oci_core_security_list.main.ingress_security_rules : nonsensitive(rule.source)
      if rule.source != "0.0.0.0/0"
    ] == ["203.0.113.7/32"]
    error_message = "SSH is open to others."
  }
  assert {
    condition     = issensitive(oci_core_security_list.main.ingress_security_rules)
    error_message = "Somebody's address at home would be shown."
  }
  assert {
    condition     = length(oci_core_default_security_list.main.ingress_security_rules) == 0
    error_message = "Oracle's own list opens SSH to everybody."
  }
}

run "the_machine_can_be_reached_and_can_reach_others" {
  assert {
    condition     = one(oci_core_instance.main.create_vnic_details).assign_public_ip == "true"
    error_message = "It has no address."
  }
  assert {
    condition     = oci_core_subnet.main.route_table_id == oci_core_route_table.main.id
    error_message = "The subnet has no way to the internet."
  }
}

run "the_machine_is_behind_our_rules" {
  assert {
    condition     = oci_core_subnet.main.security_list_ids == toset([oci_core_security_list.main.id])
    error_message = "The subnet uses another list."
  }
  assert {
    condition     = one(oci_core_instance.main.create_vnic_details).subnet_id == oci_core_subnet.main.id
    error_message = "The machine is in another subnet."
  }
  assert {
    condition     = one(oci_core_instance.main.instance_options).are_legacy_imds_endpoints_disabled
    error_message = "Any program could ask the machine for its secrets."
  }
}

run "its_first_start_is_what_the_file_says" {
  assert {
    condition = strcontains(
      yamldecode(base64decode(oci_core_instance.main.metadata.user_data)).write_files[1].content,
      join("\n", [
        "sha256sum --check --strict <<'END'",
        "${local.kubernetes.program}  k3s",
        "${local.kubernetes.installer}  install.sh",
        "END",
      ])
    )
    error_message = "The checksums are not compared, or not as sha256sum reads them."
  }
  assert {
    condition = strcontains(
      yamldecode(base64decode(oci_core_instance.main.metadata.user_data)).write_files[1].content,
      "/releases/download/v1.35.5%2Bk3s1/k3s-arm64"
    )
    error_message = "It would fetch something else."
  }
}

run "a_mistake_does_not_delete_the_data" {
  assert {
    condition     = oci_core_instance.main.preserve_boot_volume
    error_message = "The disk would go with the machine."
  }
}

run "it_starts_with_the_newest_ubuntu" {
  assert {
    condition     = data.oci_core_images.ubuntu.sort_by == "TIMECREATED" && data.oci_core_images.ubuntu.sort_order == "DESC"
    error_message = "The first one in the list is not the newest."
  }
}

run "a_new_ubuntu_does_not_replace_the_machine" {
  override_data {
    target = data.oci_core_images.ubuntu
    values = { images = [{ id = "ocid1.image.oc1..tomorrow" }] }
  }
  assert {
    condition     = one(oci_core_instance.main.source_details).source_id == "ocid1.image.oc1..today"
    error_message = "The machine would be made again, without its data."
  }
}

run "nor_does_a_changed_text" {
  variables { ssh_public_key = "ssh-ed25519 AAAAC3Nzb another" }
  assert {
    condition     = oci_core_instance.main.metadata.ssh_authorized_keys == "ssh-ed25519 AAAAC3Nza test"
    error_message = "The machine would be made again, without its data."
  }
}

run "another_data_centre_can_be_tried" {
  command = plan
  variables { availability_domain = 2 }
  assert {
    condition     = oci_core_instance.main.availability_domain == "two"
    error_message = "It would ask the same one again."
  }
}

run "more_than_the_free_part_is_refused" {
  command = plan
  variables {
    ocpus     = 4
    memory_gb = 24
    disk_gb   = 201
  }
  expect_failures = [var.ocpus, var.memory_gb, var.disk_gb]
}

run "ssh_for_everybody_is_refused" {
  command = plan
  variables { ssh_from = "0.0.0.0/0" }
  expect_failures = [var.ssh_from]
}

run "ssh_for_a_large_network_is_refused" {
  command = plan
  variables { ssh_from = "203.0.0.0/8" }
  expect_failures = [var.ssh_from]
}

run "a_private_key_is_refused" {
  command = plan
  variables { ssh_public_key = "-----BEGIN A SECRET KEY-----" }
  expect_failures = [var.ssh_public_key]
}
