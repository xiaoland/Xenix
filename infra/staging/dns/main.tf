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
    condition     = can(regex("^[0-9]+\\.cn-shenzhen\\.fc\\.aliyuncs\\.com\\.$", var.fc_endpoint))
    error_message = "只允许 staging 所在地域的 FC 公网入口。"
  }
}

variable "api_ipv4" {
  type    = string
  default = null
}

resource "tencentcloud_dnspod_record" "ai" {
  domain      = "hadream.ltd"
  sub_domain  = "xenix-stg-ai"
  record_type = "CNAME"
  record_line = "默认"
  value       = var.fc_endpoint
  ttl         = 600
  remark      = "Xenix staging - FC gateway"
}

resource "tencentcloud_dnspod_record" "api" {
  count       = var.api_ipv4 == null ? 0 : 1
  domain      = "hadream.ltd"
  sub_domain  = "xenix-stg"
  record_type = "A"
  record_line = "默认"
  value       = var.api_ipv4
  ttl         = 600
  remark      = "Xenix staging - consumer API"
}
