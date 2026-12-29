output "address" {
  description = "Where the machine is: what the free domain name has to point to."
  value       = oci_core_instance.main.public_ip
}
