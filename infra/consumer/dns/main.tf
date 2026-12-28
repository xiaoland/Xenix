terraform {
  required_version = ">= 1.7, < 2.0"
  required_providers {
    tencentcloud = {
      source  = "tencentcloudstack/tencentcloud"
      version = "= 1.83.7"
    }
  }
  backend "local" {}
}

provider "tencentcloud" {
  region = "ap-guangzhou"
}

variable "fc_endpoint" {
  type = string
  validation {
    condition     = can(regex("^[0-9]+\\.[a-z0-9-]+\\.fc\\.aliyuncs\\.com\\.$", var.fc_endpoint))
    error_message = "只允许所选地域的 FC 公网入口。"
  }
}

variable "api_ipv4" {
  type    = string
  default = null
}

resource "tencentcloud_dnspod_record" "ai" {
  domain      = local.target.zone
  sub_domain  = local.target.gateway
  record_type = "CNAME"
  record_line = "默认"
  lifecycle {
    precondition {
      condition     = endswith(var.fc_endpoint, ".${local.target.region}.fc.aliyuncs.com.")
      error_message = "FC endpoint does not match the deployment region."
    }
  }
  value  = var.fc_endpoint
  ttl    = 600
  remark = "Xenix ${local.target.name} - FC gateway"
}

resource "tencentcloud_dnspod_record" "api" {
  count       = var.api_ipv4 == null ? 0 : 1
  domain      = local.target.zone
  sub_domain  = local.target.api
  record_type = "A"
  record_line = "默认"
  value       = var.api_ipv4
  ttl         = 600
  remark      = "Xenix ${local.target.name} - consumer API"
}
