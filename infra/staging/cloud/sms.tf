# Credentials are delivered through IMDSv2. No RAM access key in application settings.
resource "alicloud_ram_role" "sms" {
  role_name = "XenixStagingSms"
  assume_role_policy_document = jsonencode({
    Version = "1"
    Statement = [{
      Action    = "sts:AssumeRole"
      Effect    = "Allow"
      Principal = { Service = ["ecs.aliyuncs.com"] }
    }]
  })
  tags = local.tags
}

resource "alicloud_ram_policy" "sms" {
  policy_name = "XenixStagingSendVerification"
  policy_document = jsonencode({
    Version = "1"
    Statement = [{
      Effect   = "Allow"
      Action   = ["dypns:SendSmsVerifyCode"]
      Resource = ["*"]
    }]
  })
  tags = local.tags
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
