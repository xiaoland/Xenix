# Versioned compute settings travel with the code. The account quota is function-scoped.
resource "alicloud_fcv3_concurrency_config" "gateway" {
  function_name        = local.target.function
  reserved_concurrency = local.target.fc.reservedConcurrency
}

resource "alicloud_log_project" "gateway" {
  resource_group_id = local.consumer_group
  project_name      = local.target.fc.logProject
  tags              = merge(local.tags, { Component = "observability" })
}

resource "alicloud_log_store" "gateway" {
  project_name     = alicloud_log_project.gateway.project_name
  logstore_name    = local.target.fc.logStore
  metering_mode    = "ChargeByDataIngest"
  retention_period = local.target.fc.retentionDays
  shard_count      = 1
  auto_split       = false
}

resource "alicloud_log_store_index" "gateway" {
  project  = alicloud_log_project.gateway.project_name
  logstore = alicloud_log_store.gateway.logstore_name
  dynamic "field_search" {
    for_each = toset(["message"])
    content {
      name             = field_search.value
      type             = "text"
      enable_analytics = true
    }
  }
  full_text {
    case_sensitive = false
    token          = " ,:'\"{}[]\n\r\t"
  }
}

resource "alicloud_ram_role" "gateway_logs" {
  role_name = local.target.fc.logRole
  assume_role_policy_document = jsonencode({
    Version = "1"
    Statement = [{
      Effect    = "Allow"
      Action    = "sts:AssumeRole"
      Principal = { Service = ["fc.aliyuncs.com"] }
    }]
  })
  tags = merge(local.tags, { Component = "observability" })
}

resource "alicloud_ram_policy" "gateway_logs" {
  policy_name = local.target.fc.logRole
  policy_document = jsonencode({
    Version = "1"
    Statement = [{
      Effect   = "Allow"
      Action   = ["log:PostLogStoreLogs"]
      Resource = ["acs:log:${local.target.region}:${data.alicloud_account.deploy.id}:project/${alicloud_log_project.gateway.project_name}/logstore/${alicloud_log_store.gateway.logstore_name}"]
    }]
  })
  tags = merge(local.tags, { Component = "observability" })
}

resource "alicloud_ram_role_policy_attachment" "gateway_logs" {
  role_name   = alicloud_ram_role.gateway_logs.role_name
  policy_name = alicloud_ram_policy.gateway_logs.policy_name
  policy_type = "Custom"
}
