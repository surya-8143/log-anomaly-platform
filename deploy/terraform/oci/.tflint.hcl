# Every rule that TFLint has for Terraform itself; it has none for Oracle.
plugin "terraform" {
  enabled = true
  preset  = "all"
}

# It wants a main.tf. Here a file is named after what is in it.
rule "terraform_standard_module_structure" {
  enabled = false
}
