variable "region" {
  description = "The account's home region, such as ap-mumbai-1: only there are the resources free."
  type        = string
}

variable "compartment_id" {
  description = "The compartment that everything is made in."
  type        = string

  validation {
    condition     = can(regex("^ocid1\\.(compartment|tenancy)\\.", var.compartment_id))
    error_message = "An OCID that starts with ocid1.compartment. or ocid1.tenancy. is needed."
  }
}

variable "ssh_public_key" {
  description = "The public half of the key that opens the machine."
  type        = string

  validation {
    condition     = can(regex("^(ssh-ed25519|ssh-rsa|ecdsa-sha2-nistp256) ", var.ssh_public_key))
    error_message = "The content of a .pub file is needed. The other file is secret: never put it here."
  }
}

variable "ssh_from" {
  description = "The only address that may use SSH, such as 203.0.113.7/32."
  type        = string
  sensitive   = true # somebody's home

  validation {
    condition     = can(cidrhost(var.ssh_from, 0)) && try(tonumber(split("/", var.ssh_from)[1]) >= 24, false)
    error_message = "One address (203.0.113.7/32) or a small network (/24 at most) is needed: never the whole internet."
  }
}

# What is free, for all machines of the account together (checked on 2026-12-29):
# https://docs.oracle.com/en-us/iaas/Content/FreeTier/freetier_topic-Always_Free_Resources.htm
# It was twice as much until the middle of 2026, so look again before relying on it.
variable "ocpus" {
  description = "Processors of the machine."
  type        = number
  default     = 2

  validation {
    condition     = var.ocpus >= 1 && var.ocpus <= 2
    error_message = "Only 2 are free."
  }
}

variable "memory_gb" {
  description = "Memory of the machine."
  type        = number
  default     = 12

  validation {
    condition     = var.memory_gb >= 6 && var.memory_gb <= 12
    error_message = "Only 12 GB are free, and the platform needs 6."
  }
}

variable "disk_gb" {
  description = "The machine's disk. It holds the databases too."
  type        = number
  default     = 100

  validation {
    condition     = var.disk_gb >= 50 && var.disk_gb <= 200
    error_message = "Oracle gives no less than 50 GB, and only 200 are free."
  }
}

variable "availability_domain" {
  description = "Which of the region's data centres, from 1. Try another one if Oracle says \"Out of host capacity\"."
  type        = number
  default     = 1

  validation {
    condition     = contains([1, 2, 3], var.availability_domain)
    error_message = "A region has one to three."
  }
}
