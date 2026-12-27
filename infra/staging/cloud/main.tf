terraform {
  required_version = ">= 1.7, < 2.0"
  required_providers {
    alicloud = {
      source  = "aliyun/alicloud"
      version = "= 2.8.0"
    }
  }
  backend "local" {}
}

provider "alicloud" {
  region = "cn-shenzhen"
}

variable "ssh_public_key" {
  type = string
}

locals {
  name = "xenix-staging"
  tags = { Project = "xenix", Environment = "staging" }
}

resource "alicloud_vpc" "staging" {
  vpc_name   = local.name
  cidr_block = "10.86.0.0/16"
  tags       = local.tags
}

resource "alicloud_vswitch" "app" {
  vpc_id       = alicloud_vpc.staging.id
  zone_id      = "cn-shenzhen-e"
  vswitch_name = "${local.name}-app"
  cidr_block   = "10.86.0.0/24"
  tags         = local.tags
}

resource "alicloud_vswitch" "fc" {
  for_each     = { e = "10.86.1.0/24", d = "10.86.2.0/24" }
  vpc_id       = alicloud_vpc.staging.id
  zone_id      = "cn-shenzhen-${each.key}"
  vswitch_name = "${local.name}-fc-${each.key}"
  cidr_block   = each.value
  tags         = local.tags
}

resource "alicloud_security_group" "app" {
  security_group_name = "${local.name}-app"
  vpc_id              = alicloud_vpc.staging.id
  tags                = local.tags
}

resource "alicloud_security_group" "fc" {
  security_group_name = "${local.name}-fc"
  vpc_id              = alicloud_vpc.staging.id
  tags                = local.tags
}

resource "alicloud_security_group_rule" "web" {
  for_each          = toset(["80", "443"])
  type              = "ingress"
  ip_protocol       = "tcp"
  port_range        = "${each.value}/${each.value}"
  security_group_id = alicloud_security_group.app.id
  cidr_ip           = "0.0.0.0/0"
}

resource "alicloud_security_group_rule" "ledger" {
  type                     = "ingress"
  ip_protocol              = "tcp"
  port_range               = "8789/8789"
  security_group_id        = alicloud_security_group.app.id
  source_security_group_id = alicloud_security_group.fc.id
}

resource "alicloud_ecs_key_pair" "recovery" {
  key_pair_name = "${local.name}-recovery"
  public_key    = var.ssh_public_key
  tags          = local.tags
}

resource "alicloud_instance" "app" {
  instance_name              = local.name
  host_name                  = local.name
  image_id                   = "ubuntu_24_04_x64_20G_alibase_20261123.vhd"
  instance_type              = "ecs.e-c1m1.large"
  vswitch_id                 = alicloud_vswitch.app.id
  private_ip                 = "10.86.0.10"
  security_groups            = [alicloud_security_group.app.id]
  key_name                   = alicloud_ecs_key_pair.recovery.key_pair_name
  instance_charge_type       = "PrePaid"
  period_unit                = "Month"
  period                     = 1
  renewal_status             = "Normal"
  internet_charge_type       = "PayByTraffic"
  internet_max_bandwidth_out = 5
  system_disk_category       = "cloud_essd_entry"
  system_disk_size           = 20
  http_tokens                = "required"
  tags                       = local.tags
  lifecycle {
    prevent_destroy = true
  }
}
output "instance" { value = alicloud_instance.app.id }
output "public_ip" { value = alicloud_instance.app.public_ip }
output "private_ip" { value = alicloud_instance.app.private_ip }
output "gateway_vpc" {
  value = {
    vpcId           = alicloud_vpc.staging.id
    securityGroupId = alicloud_security_group.fc.id
    vSwitchIds      = [for network in alicloud_vswitch.fc : network.id]
  }
}
