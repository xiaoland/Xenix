resource "alicloud_oss_bucket" "delivery" {
  resource_group_id = local.consumer_group
  bucket            = local.target.bucket
  storage_class     = "Standard"
  tags              = merge(local.tags, { Component = "storage" })
  lifecycle_rule {
    id      = "postgres-recovery"
    prefix  = "recovery/"
    enabled = true
    expiration { days = local.target.operations.backupDays }
  }
  lifecycle { prevent_destroy = true }
}

resource "alicloud_oss_bucket_public_access_block" "delivery" {
  bucket              = alicloud_oss_bucket.delivery.id
  block_public_access = true
}
output "delivery" { value = alicloud_oss_bucket.delivery.id }
