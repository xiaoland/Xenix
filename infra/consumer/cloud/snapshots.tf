# ECS schedules snapshots in UTC+8. Keep seven days in Shenzhen.
resource "alicloud_ecs_auto_snapshot_policy" "system" {
  resource_group_id         = local.consumer_group
  auto_snapshot_policy_name = "${local.name}-system-daily"
  repeat_weekdays           = ["1", "2", "3", "4", "5", "6", "7"]
  time_points               = ["4"]
  retention_days            = 7
  enable_cross_region_copy  = false
  tags                      = merge(local.tags, { Component = "backup" })
}

resource "alicloud_ecs_auto_snapshot_policy_attachment" "system" {
  auto_snapshot_policy_id = alicloud_ecs_auto_snapshot_policy.system.id
  disk_id                 = alicloud_instance.app.system_disk_id
}
