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
  region = local.target.region
}

variable "ssh_public_key" {
  type = string
}

# This group is shared by deployment states. Its lifetime is independent of any one deployment.
data "alicloud_resource_manager_resource_groups" "consumer" {
  status = "OK"
}

locals {
  costs          = jsondecode(file("${path.module}/../costs.json"))
  consumer_group = [for group in data.alicloud_resource_manager_resource_groups.consumer.groups : group.id if group.name == local.costs.group][0]
  name           = "xenix-${local.target.name}"
  tags           = { Project = local.costs.project, Environment = local.target.name }
}

resource "alicloud_vpc" "network" {
  resource_group_id = local.consumer_group
  vpc_name          = local.name
  cidr_block        = "${local.target.network}.0.0/16"
  tags              = merge(local.tags, { Component = "network" })
}

resource "alicloud_vswitch" "app" {
  vpc_id       = alicloud_vpc.network.id
  zone_id      = "${local.target.region}-e"
  vswitch_name = "${local.name}-app"
  cidr_block   = "${local.target.network}.0.0/24"
  tags         = merge(local.tags, { Component = "backend" })
}

resource "alicloud_vswitch" "fc" {
  for_each     = { e = "${local.target.network}.1.0/24", d = "${local.target.network}.2.0/24" }
  vpc_id       = alicloud_vpc.network.id
  zone_id      = "${local.target.region}-${each.key}"
  vswitch_name = "${local.name}-fc-${each.key}"
  cidr_block   = each.value
  tags         = merge(local.tags, { Component = "gateway" })
}

resource "alicloud_security_group" "app" {
  resource_group_id   = local.consumer_group
  security_group_name = "${local.name}-app"
  vpc_id              = alicloud_vpc.network.id
  tags                = merge(local.tags, { Component = "backend" })
}

resource "alicloud_security_group" "fc" {
  resource_group_id   = local.consumer_group
  security_group_name = "${local.name}-fc"
  vpc_id              = alicloud_vpc.network.id
  tags                = merge(local.tags, { Component = "gateway" })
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
  resource_group_id = local.consumer_group
  key_pair_name     = "${local.name}-recovery"
  public_key        = var.ssh_public_key
  tags              = merge(local.tags, { Component = "backend" })
}

resource "alicloud_instance" "app" {
  resource_group_id          = local.consumer_group
  instance_name              = local.name
  host_name                  = local.name
  image_id                   = "ubuntu_24_04_x64_20G_alibase_20261123.vhd"
  instance_type              = "ecs.e-c1m1.large"
  vswitch_id                 = alicloud_vswitch.app.id
  private_ip                 = "${local.target.network}.0.10"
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
  tags                       = merge(local.tags, { Component = "backend" })
  volume_tags                = merge(local.tags, { Component = "backend" })
  lifecycle {
    prevent_destroy = true
  }
}
output "instance" { value = alicloud_instance.app.id }
output "public_ip" { value = alicloud_instance.app.public_ip }
output "private_ip" { value = alicloud_instance.app.private_ip }
output "gateway_vpc" {
  value = {
    vpcId           = alicloud_vpc.network.id
    securityGroupId = alicloud_security_group.fc.id
    vSwitchIds      = [for network in alicloud_vswitch.fc : network.id]
  }
}

moved {
  from = alicloud_vpc.staging
  to   = alicloud_vpc.network
}
