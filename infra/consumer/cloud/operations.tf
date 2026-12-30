resource "alicloud_log_store" "backend" {
  project_name     = alicloud_log_project.gateway.project_name
  logstore_name    = local.target.operations.logStore
  metering_mode    = "ChargeByDataIngest"
  retention_period = local.target.fc.retentionDays
  shard_count      = 1
  auto_split       = false
}

resource "alicloud_log_store_index" "backend" {
  project  = alicloud_log_project.gateway.project_name
  logstore = alicloud_log_store.backend.logstore_name
  dynamic "field_search" {
    for_each = toset(["stage", "surface", "result", "route", "method", "traceId", "revision", "model", "signal", "origin", "operation", "provider", "metric", "platform"])
    content {
      name             = field_search.value
      type             = "text"
      enable_analytics = true
    }
  }
  dynamic "field_search" {
    for_each = toset(["durationMs", "httpStatus", "fulfillmentMs", "credits", "value", "cost", "inputTokens", "outputTokens", "audioSeconds"])
    content {
      name             = field_search.value
      type             = "double"
      enable_analytics = true
    }
  }
  full_text {
    case_sensitive = false
    token          = " ,:'\"{}[]\n\r\t"
  }
}

resource "alicloud_ram_policy" "operations" {
  policy_name = "${local.target.rolePrefix}Operations"
  policy_document = jsonencode({
    Version = "1"
    Statement = [
      {
        Effect   = "Allow"
        Action   = ["log:PostLogStoreLogs"]
        Resource = ["acs:log:${local.target.region}:${data.alicloud_account.deploy.id}:project/${alicloud_log_project.gateway.project_name}/logstore/${alicloud_log_store.backend.logstore_name}"]
      },
      {
        Effect   = "Allow"
        Action   = ["oss:PutObject", "oss:GetObject"]
        Resource = ["acs:oss:*:${data.alicloud_account.deploy.id}:${alicloud_oss_bucket.delivery.id}/recovery/*"]
      },
      {
        Effect   = "Allow"
        Action   = ["cms:PutCustomMetric"]
        Resource = ["*"]
      }
    ]
  })
  tags = merge(local.tags, { Component = "observability" })
}

resource "alicloud_ram_role_policy_attachment" "operations" {
  policy_name = alicloud_ram_policy.operations.policy_name
  policy_type = "Custom"
  role_name   = alicloud_ram_role.sms.role_name
}
