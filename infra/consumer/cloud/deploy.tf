data "alicloud_account" "deploy" {}

locals {
  delivery_components = {
    api       = { role = "Deploy", policy = "Delivery" }
    gateway   = { role = "PublishGateway", policy = "GatewayDelivery" }
    analytics = { role = "PublishViews", policy = "ViewDelivery" }
  }
}

moved {
  from = alicloud_ram_role.deploy
  to   = alicloud_ram_role.deploy["api"]
}

moved {
  from = alicloud_ram_policy.deploy
  to   = alicloud_ram_policy.deploy["api"]
}

moved {
  from = alicloud_ram_role_policy_attachment.deploy
  to   = alicloud_ram_role_policy_attachment.deploy["api"]
}

# Trust the protected GitHub environment configured for this deployment.
resource "alicloud_ims_oidc_provider" "github" {
  oidc_provider_name = "${local.target.rolePrefix}GitHub"
  issuer_url         = "https://token.actions.githubusercontent.com"
  client_ids         = ["sts.aliyuncs.com"]
  fingerprints = [
    "ab9d0263244dd0326eb67015705a667e79cfe998",
    "cbcfd09ce3cd22d99d94e58f92e9898fbee51a5e",
  ]
}

resource "alicloud_ram_role" "deploy" {
  for_each             = merge(local.delivery_components, local.preview_roles)
  role_name            = "${local.target.rolePrefix}${each.value.role}"
  max_session_duration = 3600
  assume_role_policy_document = jsonencode({
    Version = "1"
    Statement = [{
      Effect    = "Allow"
      Action    = "sts:AssumeRole"
      Principal = { Federated = [alicloud_ims_oidc_provider.github.arn] }
      Condition = {
        StringEquals = {
          "oidc:iss" = alicloud_ims_oidc_provider.github.issuer_url
          "oidc:aud" = "sts.aliyuncs.com"
          "oidc:sub" = "repo:xiaoland/Xenix:environment:${local.target.githubEnvironment}"
        }
      }
    }]
  })
  tags = merge(local.tags, { Component = "delivery" })
}

resource "alicloud_ecs_command" "deploy" {
  name = "${local.name}-deploy"
  type = "RunShellScript"
  command_content = base64encode(replace(replace(replace(
    file("${path.module}/../host/receive.sh"), "@@NAME@@", local.target.name),
  "@@API_DOMAIN@@", local.api_host), "@@REGION@@", local.target.region))
  enable_parameter = true
  working_dir      = "/root/xenix"
  timeout          = 300
  lifecycle { create_before_destroy = true }
}

locals {
  fc_base         = "acs:fc:${local.target.region}:${data.alicloud_account.deploy.id}"
  gateway_arn     = "${local.fc_base}:functions/${local.target.function}"
  gateway_runtime = jsondecode(file("${path.module}/../gateway-runtime.json"))
  gateway_layers = [
    for binary in keys(local.gateway_runtime.binaries) :
    "${local.fc_base}:layers/${local.target.function}-${binary}"
  ]
}

resource "alicloud_ram_policy" "deploy" {
  rotate_strategy = "DeleteOldestNonDefaultVersionWhenLimitExceeded"
  for_each        = local.delivery_components
  policy_name     = "${local.target.rolePrefix}${each.value.policy}"
  policy_document = jsonencode({
    Version = "1"
    Statement = concat([
      {
        Effect   = "Allow"
        Action   = ["oss:PutObject", "oss:GetObject", "oss:DeleteObject", "oss:AbortMultipartUpload"]
        Resource = ["acs:oss:*:${data.alicloud_account.deploy.id}:${alicloud_oss_bucket.delivery.id}/actions/${each.key}/*"]
      }
      ], each.key != "gateway" ? [
      {
        Effect = "Allow"
        Action = ["ecs:InvokeCommand"]
        Resource = [
          "acs:ecs:${local.target.region}:${data.alicloud_account.deploy.id}:instance/${alicloud_instance.app.id}",
          "acs:ecs:${local.target.region}:${data.alicloud_account.deploy.id}:command/${each.key == "analytics" ? alicloud_ecs_command.views.id : alicloud_ecs_command.deploy.id}",
        ]
      }
      ] : [], each.key == "gateway" ? [
      {
        Effect   = "Allow"
        Action   = ["fc:GetCustomDomain"]
        Resource = ["${local.fc_base}:custom-domains/${local.target.gateway}.${local.target.zone}"]
      },
      {
        Effect   = "Allow"
        Action   = ["ram:PassRole"]
        Resource = [alicloud_ram_role.gateway_logs.arn]
      },
      {
        Effect   = "Allow"
        Action   = ["fc:UpdateFunction"]
        Resource = [local.gateway_arn]
      },
      {
        Effect   = "Allow"
        Action   = ["fc:PublishFunctionVersion"]
        Resource = ["${local.gateway_arn}/versions/*"]
      },
      {
        Effect   = "Allow"
        Action   = ["fc:GetAlias", "fc:UpdateAlias"]
        Resource = [local.gateway_arn, "${local.gateway_arn}/aliases/${local.gateway_runtime.alias}"]
      },
      {
        Effect   = "Allow"
        Action   = ["fc:ListLayerVersions", "fc:CreateLayerVersion", "fc:GetLayerVersion"]
        Resource = concat(local.gateway_layers, [for layer in local.gateway_layers : "${layer}/versions/*"])
      },
    ] : [])
  })
  tags = merge(local.tags, { Component = "delivery" })
}

resource "alicloud_ram_role_policy_attachment" "deploy" {
  for_each    = local.delivery_components
  role_name   = alicloud_ram_role.deploy[each.key].role_name
  policy_name = alicloud_ram_policy.deploy[each.key].policy_name
  policy_type = "Custom"
}

output "deployment" {
  value = {
    provider          = alicloud_ims_oidc_provider.github.arn
    role              = alicloud_ram_role.deploy["api"].arn
    gateway_role      = alicloud_ram_role.deploy["gateway"].arn
    analytics_role    = alicloud_ram_role.deploy["analytics"].arn
    analytics_command = alicloud_ecs_command.views.id
    command           = alicloud_ecs_command.deploy.id
    instance          = alicloud_instance.app.id
    bucket            = alicloud_oss_bucket.delivery.id
  }
}


resource "alicloud_ecs_command" "views" {
  name = "${local.name}-views"
  type = "RunShellScript"
  command_content = base64encode(replace(
  file("${path.module}/../analytics/receive.sh"), "@@REGION@@", local.target.region))
  enable_parameter = true
  working_dir      = "/var/tmp"
  timeout          = 180
  lifecycle { create_before_destroy = true }
}
