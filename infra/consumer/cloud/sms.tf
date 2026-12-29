# Preserve the existing ECS role and policy names. IMDSv2 supplies temporary credentials.
# The backend reads Model Studio billing only. No access to BSS or inference logs.
resource "alicloud_ram_role" "sms" {
  role_name = "${local.target.rolePrefix}Sms"
  assume_role_policy_document = jsonencode({
    Version = "1"
    Statement = [{
      Action    = "sts:AssumeRole"
      Effect    = "Allow"
      Principal = { Service = ["ecs.aliyuncs.com"] }
    }]
  })
  tags = merge(local.tags, { Component = "backend" })
}

resource "alicloud_ram_policy" "sms" {
  policy_name = "${local.target.rolePrefix}SendVerification"
  policy_document = jsonencode({
    Version = "1"
    Statement = [{
      Effect   = "Allow"
      Action   = ["dypns:SendSmsVerifyCode", "modelstudio:GetBillingOverview"]
      Resource = ["*"]
    }]
  })
  tags = merge(local.tags, { Component = "backend" })
}

resource "alicloud_ram_role_policy_attachment" "sms" {
  policy_name = alicloud_ram_policy.sms.policy_name
  policy_type = "Custom"
  role_name   = alicloud_ram_role.sms.role_name
}

resource "alicloud_ecs_ram_role_attachment" "sms" {
  instance_id   = alicloud_instance.app.id
  ram_role_name = alicloud_ram_role.sms.role_name
}
