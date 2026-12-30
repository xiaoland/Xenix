locals {
  # FC can combine several JSON records in a single SLS message.
  fc_events       = <<-SQL
    FROM log CROSS JOIN unnest(split(message, chr(10))) AS t(line)
    WHERE line LIKE '%"event":"xenix.gateway"%'
  SQL
  server_requests = "FROM log WHERE origin='backend' AND stage='http.server'"
  durations       = "count(*) AS samples, round(approx_percentile(durationMs, 0.95), 1) AS p95_ms, round(approx_percentile(durationMs, 0.99), 1) AS p99_ms"
  dashboards = {
    services = {
      title = "服务运行"
      panels = [
        {
          title  = "业务请求，每五分钟"
          series = ["requests", "errors_5xx"]
          sql    = "SELECT __time__ - __time__ % 300 AS time, count(*) AS requests, count_if(httpStatus >= 500) AS errors_5xx ${local.server_requests} AND route <> '/healthz' GROUP BY 1 ORDER BY 1 LIMIT 1000"
        },
        {
          title = "后端与账本，按版本与路由"
          sql   = "SELECT surface, revision, method, route, count_if(httpStatus >= 400 AND httpStatus < 500) AS rejected_4xx, count_if(httpStatus >= 500) AS errors_5xx, ${local.durations} ${local.server_requests} GROUP BY 1,2,3,4 ORDER BY samples DESC LIMIT 60"
        },
        {
          title   = "网关 HTTP，按状态和路由"
          gateway = true
          sql     = <<-SQL
            SELECT revision, route, status, ${local.durations} FROM (
              SELECT json_extract_scalar(line, '$.revision') revision, json_extract_scalar(line, '$.route') route,
                json_extract_scalar(line, '$.status') status, try_cast(json_extract_scalar(line, '$.durationMs') AS double) durationMs
              ${local.fc_events} AND line LIKE '%"stage":"http.server"%'
            ) GROUP BY 1,2,3 ORDER BY samples DESC LIMIT 60
          SQL
        },
        {
          title = "最近异常，使用 traceId 查找上下文"
          sql   = "SELECT from_unixtime(__time__) AS at_time, route, httpStatus, result, traceId, revision ${local.server_requests} AND httpStatus >= 400 ORDER BY __time__ DESC LIMIT 40"
        }
      ]
    }
    inference = {
      title = "推理与语音"
      panels = [
        {
          title = "上游调用，按模型与结果"
          sql   = "SELECT operation, model, provider, result, ${local.durations}, sum(cost) AS provider_cost, sum(inputTokens) AS input_tokens, sum(outputTokens) AS output_tokens, sum(audioSeconds) AS audio_seconds FROM log WHERE origin='backend' AND stage='gateway.upstream' GROUP BY 1,2,3,4 ORDER BY samples DESC LIMIT 50"
        },
        {
          title   = "首段输出与语音阶段，从上游请求开始或语音连接升级起算"
          gateway = true
          sql     = <<-SQL
            SELECT revision, phase, ${local.durations} FROM (
              SELECT json_extract_scalar(line, '$.revision') revision,
                coalesce(json_extract_scalar(line, '$.speech.step'), json_extract_scalar(line, '$.step')) phase,
                try_cast(json_extract_scalar(line, '$.durationMs') AS double) durationMs
              ${local.fc_events} AND (line LIKE '%"stage":"voice"%' OR line LIKE '%"step":"first_output"%')
            ) GROUP BY 1,2 ORDER BY samples DESC LIMIT 50
          SQL
        },
        {
          title = "最慢的上游请求"
          sql   = "SELECT from_unixtime(__time__) AS at_time, operation, model, result, durationMs, traceId, revision FROM log WHERE origin='backend' AND stage='gateway.upstream' ORDER BY durationMs DESC LIMIT 30"
        }
      ]
    }
    commerce = {
      title = "登录、支付与积分"
      panels = [
        {
          title = "验证码、订单与回执处理"
          sql   = "SELECT stage, result, ${local.durations} FROM log WHERE origin='backend' AND stage IN ('auth.challenge','commerce.order','commerce.receipt','commerce.reader') GROUP BY 1,2 ORDER BY samples DESC LIMIT 40"
        },
        {
          title = "付款至积分到账，不含历史复核"
          sql   = "SELECT count(fulfillmentMs) AS samples, approx_percentile(fulfillmentMs, 0.5) AS median_ms, approx_percentile(fulfillmentMs, 0.95) AS p95_ms, max(fulfillmentMs) AS max_ms FROM log WHERE origin='backend' AND stage='commerce.receipt' AND result='fulfilled'"
        },
        {
          title = "预占与结算调用，积分以账本为准"
          sql   = "SELECT stage, result, ${local.durations}, sum(credits) AS reported_credits FROM log WHERE origin='backend' AND stage IN ('ledger.reserve','ledger.settle') GROUP BY 1,2 ORDER BY samples DESC LIMIT 40"
        }
      ]
    }
    desktop = {
      title = "桌面体验"
      panels = [
        {
          title = "启动事件，按平台与版本"
          sql   = "SELECT platform, revision, result, ${local.durations} FROM log WHERE origin='desktop' AND signal='log' AND stage='desktop.startup' GROUP BY 1,2,3 ORDER BY samples DESC LIMIT 50"
        },
        {
          title = "桌面操作耗时"
          sql   = "SELECT platform, revision, stage, result, ${local.durations} FROM log WHERE origin='desktop' AND signal='trace' GROUP BY 1,2,3,4 ORDER BY samples DESC LIMIT 50"
        },
        {
          title = "最近的客户端请求失败"
          sql   = "SELECT from_unixtime(__time__) AS received, platform, revision, result, httpStatus, durationMs, traceId FROM log WHERE origin='desktop' AND stage='desktop.http.failed' ORDER BY __time__ DESC LIMIT 30"
        },
        {
          title = "指标最近入库时间"
          sql   = "SELECT platform, revision, metric, from_unixtime(max(__time__)) AS last_seen FROM log WHERE origin='desktop' AND signal='metric' GROUP BY 1,2,3 ORDER BY last_seen DESC LIMIT 50"
        }
      ]
    }
  }
}

resource "alicloud_log_dashboard" "consumer" {
  for_each       = local.dashboards
  project_name   = alicloud_log_project.gateway.project_name
  dashboard_name = "${local.name}-${each.key}"
  display_name   = "Xenix ${local.target.name}，${each.value.title}"
  attribute      = jsonencode({ type = "grid" })
  char_list = jsonencode([for i, panel in each.value.panels : {
    action = {}
    title  = "${each.key}-${i}"
    type   = can(panel.series) ? "line" : "table"
    search = {
      logstore = try(panel.gateway, false) ? alicloud_log_store.gateway.logstore_name : alicloud_log_store.backend.logstore_name
      topic    = ""
      query    = "* | ${trimspace(panel.sql)}"
      start    = "-86400s"
      end      = "now"
    }
    display = {
      xAxis       = can(panel.series) ? ["time"] : []
      yAxis       = try(panel.series, [])
      xPos        = 0
      yPos        = i * 7
      width       = 24
      height      = 7
      displayName = panel.title
    }
  }])
}
