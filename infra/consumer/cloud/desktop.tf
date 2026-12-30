locals {
  preview = try(local.target.previewDownloads, null)
  preview_roles = local.preview == null ? {} : {
    desktop = { role = "PublishDesktop", policy = "DesktopDelivery" }
  }
}

# A rehearsal installer must never replace the stable release or its update feed.
resource "alicloud_ram_policy" "desktop" {
  for_each        = local.preview_roles
  policy_name     = "${local.target.rolePrefix}${each.value.policy}"
  rotate_strategy = "DeleteOldestNonDefaultVersionWhenLimitExceeded"
  policy_document = jsonencode({
    Version = "1"
    Statement = [{
      Effect   = "Allow"
      Action   = ["oss:GetObject", "oss:PutObject", "oss:AbortMultipartUpload", "oss:ListParts"]
      Resource = ["acs:oss:*:${data.alicloud_account.deploy.id}:${local.preview.bucket}/published/${local.preview.prefix}/*"]
    }]
  })
  tags = merge(local.tags, { Component = "delivery" })
}

resource "alicloud_ram_role_policy_attachment" "desktop" {
  for_each    = local.preview_roles
  role_name   = alicloud_ram_role.deploy[each.key].role_name
  policy_name = alicloud_ram_policy.desktop[each.key].policy_name
  policy_type = "Custom"
}

output "desktop_preview_role" {
  value = try(alicloud_ram_role.deploy["desktop"].arn, null)
}
