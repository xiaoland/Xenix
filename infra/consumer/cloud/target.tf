variable "deployment" {
  type = string
  validation {
    condition     = can(regex("^[a-z][a-z0-9-]*$", var.deployment))
    error_message = "Choose a target inventory."
  }
}

locals {
  target   = jsondecode(file("${path.module}/../targets/${var.deployment}.json"))
  api_host = "${local.target.api}.${local.target.zone}"
}
