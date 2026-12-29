# 消费版分析

[consumer.sql](consumer.sql) 由数据库所有者安装，独立于业务查询和 schema migration。报表使用主机本地 peer 认证的只读身份 `xenixbi`，无需调用消费后端或导出用户明细。视图按北京时间聚合。SLS 负责排障，财务和产品指标从 PostgreSQL 查询。

| `xenixbi` 可读视图 | 可以回答的问题 | 解读限制 |
| --- | --- | --- |
| `activation` | 每批新注册账号有多少在 24 小时内完成首个已结算对话、多少发生过首购 | 按注册日统计活跃账号，自动化账号另计入 `automated_accounts`。首购后退款仍计入曾经付费。 |
| `cashflow` | 每日各渠道实付、退款和净收多少 | 按实付日和退款完成日分别记录，单位为分。净收未扣通道费，不代表已消费收入。 |
| `inference` | 按模型、操作、请求状态和结果统计请求、轮次、扣费积分及推理成本 | `known_inference_cost_cny` 优先取已记录供应商成本，也可能用计价快照和用量推算。`unpriced` 统计缺少计价快照或用量证据的请求。同一轮可能跨组，不能直接相加。 |
| `ai_reconciliation` | 哪些供应商账单还有未确认模型、待结请求、未定用量或扣减差异 | `not_priced` 统计已结算但缺供应商成本字段的请求，与上面的 `unpriced` 口径不同。`unresolved` 包括已释放的异常请求和估算或保留预扣的结算。`difference_cny` 为空时不能按零差异处理。 |

只有 `activation` 区分自动化账号。分类依据为所有者维护的 `xenix_bi.automation_sources`，匹配已登记的收件箱及 32 位十六进制别名，或已核实的历史测试账号 ID。表中仅存摘要。环境名、是否付款和邮箱域名都不单独作为分类依据。现金流、推理成本及对账包含真实发生的测试费用。业务认证与计费不读此表。

`provider_balances` 仅供运维查询。账户余额变化包含充值、赠额和其他业务的开支，不能用来计算单笔请求价格或向个人追扣。

在主机执行 `runuser -u xenixbi -- psql -X -d xenix -c 'TABLE xenix_bi.cashflow'` 即可独立查询。接入外部 BI 时沿用视图授权。视图清单和授权由[分析 SQL](consumer.sql)定义，通过[分析 CD](../.github/workflows/consumer-analytics-cd.yml)按摘要独立发布。依赖新列时先部署结构扩展，再更新视图。
