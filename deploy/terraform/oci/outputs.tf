output "address" {
  description = "Where the machine is: what the free domain name has to point to."
  value       = oci_core_instance.main.public_ip
}

output "backup_url" {
  description = "Where the server sends its backups: BACKUP_URL in .env.server."
  value       = oci_objectstorage_preauthrequest.server.full_path
  sensitive   = true
}
