terraform {
  required_version = ">= 1.6.0"
  required_providers {
    cloudflare = {
      source  = "cloudflare/cloudflare"
      version = "~> 5.0"
    }
  }
  backend "local" {}
}

variable "zone_id" {
  type = string
}

data "cloudflare_zone" "existing" {
  zone_id = var.zone_id
}

resource "cloudflare_zone" "xenix" {
  name    = "xenix.cn"
  account = { id = data.cloudflare_zone.existing.account.id }
  type    = "full"
  paused  = false

  lifecycle {
    prevent_destroy = true
    precondition {
      condition     = data.cloudflare_zone.existing.name == "xenix.cn"
      error_message = "The configured zone must be xenix.cn."
    }
  }
}
