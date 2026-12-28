# The live metric stream uses Function* dimensions, including an empty serviceName on FC 3.
locals {
  alerts = try(local.target.alerts, null)
  fc_metrics = toset([
    "FunctionHTTPStatus5xx", "FunctionFunctionErrors", "FunctionServerErrors", "FunctionConcurrencyThrottles",
  ])
}

resource "alicloud_cms_alarm" "availability" {
  for_each = local.alerts == null ? toset([]) : setunion(local.fc_metrics, ["StatusCheck"])

  name           = "${local.name}-${each.key}"
  project        = each.key == "StatusCheck" ? "acs_ecs_dashboard" : "acs_fc"
  metric         = each.key
  period         = 60
  contact_groups = local.alerts.contactGroups
  silence_time   = local.alerts.silenceSeconds
  enabled        = true
  metric_dimensions = each.key == "StatusCheck" ? jsonencode([{
    instanceId = alicloud_instance.app.id
    }]) : jsonencode([{
    functionName = local.target.function
    region       = local.target.region
    serviceName  = ""
  }])

  escalations_info {
    statistics          = "Value"
    comparison_operator = ">"
    threshold           = 0
    times               = 1
  }
}
