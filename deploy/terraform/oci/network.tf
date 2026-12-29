# A network with one public subnet. Who may come in is said here, and nowhere else: the
# machine's own firewall is off (machine.yaml.tftpl).

resource "oci_core_vcn" "main" {
  compartment_id = var.compartment_id
  display_name   = "log-anomaly"
  dns_label      = "loganomaly"
  cidr_blocks    = ["10.0.0.0/16"] # must not overlap with k3s' own 10.42.0.0/16 and 10.43.0.0/16
}

resource "oci_core_internet_gateway" "main" {
  compartment_id = var.compartment_id
  vcn_id         = oci_core_vcn.main.id
  display_name   = "log-anomaly"
}

resource "oci_core_route_table" "main" {
  compartment_id = var.compartment_id
  vcn_id         = oci_core_vcn.main.id
  display_name   = "log-anomaly"

  route_rules {
    destination       = "0.0.0.0/0"
    network_entity_id = oci_core_internet_gateway.main.id
  }
}

# Oracle gives every network a list that opens SSH to the whole internet. A subnet that names
# no list gets that one, so it is emptied.
resource "oci_core_default_security_list" "main" {
  manage_default_resource_id = oci_core_vcn.main.default_security_list_id
  display_name               = "Oracle's own, emptied"
}

locals {
  tcp      = "6"
  icmp     = "1"
  anywhere = "0.0.0.0/0"
}

resource "oci_core_security_list" "main" {
  compartment_id = var.compartment_id
  vcn_id         = oci_core_vcn.main.id
  display_name   = "log-anomaly"

  # Kubernetes' API (6443) is not here: kubectl goes through SSH.
  ingress_security_rules {
    description = "SSH, from one address"
    protocol    = local.tcp
    source      = var.ssh_from
    tcp_options {
      min = 22
      max = 22
    }
  }

  dynamic "ingress_security_rules" {
    for_each = { HTTP = 80, HTTPS = 443 } # HTTP: for the certificate, and to send people on
    content {
      description = ingress_security_rules.key
      protocol    = local.tcp
      source      = local.anywhere
      tcp_options {
        min = ingress_security_rules.value
        max = ingress_security_rules.value
      }
    }
  }

  # Without it, a connection over a network with smaller packets hangs.
  ingress_security_rules {
    description = "A packet was too large"
    protocol    = local.icmp
    source      = local.anywhere
    icmp_options {
      type = 3
      code = 4
    }
  }

  egress_security_rules {
    description = "Images, certificates, Discord"
    protocol    = "all"
    destination = local.anywhere
  }
}

resource "oci_core_subnet" "main" {
  compartment_id    = var.compartment_id
  vcn_id            = oci_core_vcn.main.id
  display_name      = "log-anomaly"
  dns_label         = "main"
  cidr_block        = "10.0.0.0/24"
  route_table_id    = oci_core_route_table.main.id
  security_list_ids = [oci_core_security_list.main.id]
}
