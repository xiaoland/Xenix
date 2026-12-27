resource "alicloud_oss_bucket" "delivery" {
  bucket        = "xenix-staging-delivery-sz-e54c80"
  storage_class = "Standard"
  tags          = local.tags
  lifecycle { prevent_destroy = true }
}

resource "alicloud_oss_bucket_public_access_block" "delivery" {
  bucket              = alicloud_oss_bucket.delivery.id
  block_public_access = true
}
output "delivery" { value = alicloud_oss_bucket.delivery.id }
