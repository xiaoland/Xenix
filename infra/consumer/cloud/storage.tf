resource "alicloud_oss_bucket" "delivery" {
  bucket        = local.target.bucket
  storage_class = "Standard"
  tags          = local.tags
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
