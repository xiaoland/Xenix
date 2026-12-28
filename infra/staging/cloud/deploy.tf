data "alicloud_account" "deploy" {}

# This GitHub environment permits deployments only from the develop branch.
resource "alicloud_ims_oidc_provider" "github" {
  oidc_provider_name = "XenixStagingGitHub"
  issuer_url         = "https://token.actions.githubusercontent.com"
  client_ids         = ["sts.aliyuncs.com"]
  fingerprints = [
    "ab9d0263244dd0326eb67015705a667e79cfe998",
    "cbcfd09ce3cd22d99d94e58f92e9898fbee51a5e",
  ]
}

resource "alicloud_ram_role" "deploy" {
  role_name            = "XenixStagingDeploy"
  max_session_duration = 3600
  assume_role_policy_document = jsonencode({
    Version = "1"
    Statement = [{
      Effect    = "Allow"
      Action    = "sts:AssumeRoleWithOIDC"
      Principal = { Federated = [alicloud_ims_oidc_provider.github.arn] }
      Condition = {
        StringEquals = {
          "oidc:iss" = alicloud_ims_oidc_provider.github.issuer_url
          "oidc:aud" = "sts.aliyuncs.com"
          "oidc:sub" = "repo:xiaoland/Xenix:environment:staging"
        }
      }
    }]
  })
  tags = local.tags
}

resource "alicloud_ecs_command" "deploy" {
  name             = "xenix-staging-deploy"
  type             = "RunShellScript"
  command_content  = filebase64("${path.module}/../host/receive.sh")
  enable_parameter = true
  working_dir      = "/root/xenix"
  timeout          = 300
  lifecycle { create_before_destroy = true }
}

resource "alicloud_ram_policy" "deploy" {
  policy_name = "XenixStagingDelivery"
  policy_document = jsonencode({
    Version = "1"
    Statement = [
      {
        Effect   = "Allow"
        Action   = ["oss:PutObject", "oss:GetObject", "oss:DeleteObject"]
        Resource = ["acs:oss:*:${data.alicloud_account.deploy.id}:${alicloud_oss_bucket.delivery.id}/actions/*"]
      },
      {
        Effect = "Allow"
        Action = ["ecs:InvokeCommand"]
        Resource = [
          "acs:ecs:cn-shenzhen:${data.alicloud_account.deploy.id}:instance/${alicloud_instance.app.id}",
          "acs:ecs:cn-shenzhen:${data.alicloud_account.deploy.id}:command/${alicloud_ecs_command.deploy.id}",
        ]
      },
      {
        Effect   = "Allow"
        Action   = ["fc:GetFunctionCode", "fc:UpdateFunction"]
        Resource = ["acs:fc:cn-shenzhen:${data.alicloud_account.deploy.id}:functions/xenix-staging-ai"]
      },
    ]
  })
  tags = local.tags
}

resource "alicloud_ram_role_policy_attachment" "deploy" {
  role_name   = alicloud_ram_role.deploy.role_name
  policy_name = alicloud_ram_policy.deploy.policy_name
  policy_type = "Custom"
}

output "staging_deployment" {
  value = {
    provider = alicloud_ims_oidc_provider.github.arn
    role     = alicloud_ram_role.deploy.arn
    command  = alicloud_ecs_command.deploy.id
    instance = alicloud_instance.app.id
    bucket   = alicloud_oss_bucket.delivery.id
  }
}
