# 消费版分析

[consumer.sql](consumer.sql) 由数据库所有者安装，独立于业务查询和 schema migration。报表使用主机本地 peer 认证的只读身份 `xenixbi`，无需调用消费后端或导出用户明细。视图按北京时间聚合。SLS 负责排障，财务和产品指标从 PostgreSQL 查询。

| `xenixbi` 可读视图 | 可以回答的问题 | 解读限制 |
| --- | --- | --- |
| `activation` | 每批新注册账号有多少在 24 小时内完成首个已结算对话、多少发生过首购 | 按注册日统计活跃账号，自动化账号另计入 `automated_accounts`。首购后退款仍计入曾经付费。 |
| `cashflow` | 每日各渠道实付、退款和净收多少 | 按实付日和退款完成日分别记录，单位为分。净收未扣通道费，不代表已消费收入。 |
| `response_patterns` | 不同回答被复制、继续提问、改写或展开查看的频率 | 以回答为单位，多个动作可同时发生，时延中位数不能跨组相加。 |
| `inference` | 按模型、操作、请求状态和结果统计请求、轮次、扣费积分及推理成本 | `known_inference_cost_cny` 优先取已记录供应商成本，也可能用计价快照和用量推算。`unpriced` 统计缺少计价快照或用量证据的请求。同一轮可能跨组，不能直接相加。 |
| `ai_reconciliation` | 哪些供应商账单还有未确认模型、待结请求、未定用量或扣减差异 | `not_priced` 统计已结算但缺供应商成本字段的请求，与上面的 `unpriced` 口径不同。`unresolved` 包括已释放的异常请求和估算或保留预扣的结算。`difference_cny` 为空时不能按零差异处理。 |

只有 `activation` 区分自动化账号。分类依据为所有者维护的 `xenix_bi.automation_sources`，仅匹配已核实的历史测试账号 ID 摘要。新自动化只写任务临时库。保留的实付测试交易继续计入现金流和对账。已清理的测试请求不再进入推理成本视图，历史供应商费用以供应商账单为准。业务认证与计费不读此表。

`provider_balances` 仅供运维查询。账户余额变化包含充值、赠额和其他业务的开支，不能用来计算单笔请求价格或向个人追扣。

在主机执行 `runuser -u xenixbi -- psql -X -d xenix -c 'TABLE xenix_bi.cashflow'` 即可独立查询。接入外部 BI 时沿用视图授权。视图清单和授权由[分析 SQL](consumer.sql)定义，通过[分析 CD](../.github/workflows/consumer-analytics-cd.yml)按摘要独立发布。依赖新列时先部署结构扩展，再更新视图。

变更 SQL 后用[后端测试](../backend/README.md#本地联调)在临时 PostgreSQL 执行真实查询。[对账样例](../backend/tests/governance.mjs)覆盖账期、模型范围、估算及扣费冲突，[逐轮复核样例](../backend/tests/response-analysis.mjs)覆盖多次计费、跨账号同号、乱序动作和正文过期。[权限检查](../backend/tests/privileges.mjs)分别用报表身份读取聚合视图、尝试访问业务原表。

## 用户拿到回答后做了什么

先按同一任务、模型、回答形式、前台状态看趋势，再抽取具体回答。一次分析可能多次调用模型，按账号和轮次一起关联，不能用请求数当作回答数。模型在界面上的选择与真实计价模型可能不同。[逐轮复核 SQL](response-review.sql) 保留后者、已扣积分、行为顺序和下一问。用现有数据库操作身份按需执行，普通报表不读正文。没有账本记录时费用留空。

| 观察到的行为 | 可能的解释 | 复核时看什么 |
| --- | --- | --- |
| 复制后改写原问题 | 取走一部分，也可能需要纠错 | 对比下一问是否重申了遗漏的要求、改了时间范围或换了任务 |
| 点过交互控件后追问 | 对结果感兴趣，也可能找不到入口 | 下一问是深入比较，还是要求输出已有的值 |
| 打开工作过程 | 核验依据、等待过久或不信任结果 | 结合工具数、耗时和追问，单列失败及主动停止 |
| 完成后没有操作 | 已得到结论、离开窗口、没有合适动作都有可能 | 保留为未知，按前台状态分开，不折算成差评 |
| 同一问题被多次重写 | 可能在纠正口径，也可能只是探索不同假设 | 区分修改条件与纠正错误，复现高频问题后再做回归案例 |

采用 [Pascal Akunne 对重复生成行为的分析](https://blog.logrocket.com/product-management/ai-user-behavior/)、[Aakash Gupta 与 Hamel Husain、Shreya Shankar 的产品评估访谈](https://www.aakashg.com/ai-evals-masterclass-with-hamel-shreya/) 和 [Google PAIR 的反馈设计建议](https://pair.withgoogle.com/chapter/People%20%2B%20AI%20Guidebook%20-%20Feedback%20%2B%20Control.pdf#page=3)。每次复核都混入普通样本，记录任务意图、可见证据、结果可用性和不确定点，再按具体失败原因归类。不要用单个动作给用户或模型打好坏分。人工复核的具体内容不进入公开测试、PR 或官网。

```sql
SELECT model, format, outcome, foreground, sum(responses) AS answers,
       sum(copied) AS copied, sum(revised) AS revised, sum(copied_and_revised) AS both,
       sum(interacted) AS interacted, sum(inspected) AS inspected, sum(continued) AS continued
FROM xenix_bi.response_patterns
WHERE day >= (now() AT TIME ZONE 'Asia/Shanghai')::date - 6
GROUP BY 1,2,3,4 ORDER BY answers DESC;
```

只包含消费版在本机分享开启期间新发起的轮次。首次活动指界面收到流事件，完成时记录窗口状态，耗时从提交开始计。复制只记录应用内的回答复制操作。改写指重提原问题，普通追问关联上一条已完成回答，提前排队的任务不算追问。交互回答只记录说明正文，不保存控件代码。关闭后立即丢弃待关联轮次，重新开启不补传。重启、换账号、网络失败或突然退出可能导致缺样，覆盖率应与同期有轮次标识的已结算对话轮次对照，不能推断所有人满意度。按账号数统计时避免累加分组去重人数。

体验分析数据保存在 PostgreSQL，按入库时间滚动清理 30 天前的明细，视图也只反映当前保留期。备份恢复后先执行清理再开放复核。处理用户的提前删除请求时，核实账号后按账号删除 response_events，不改账本和诊断数据。预览发布前确认告知、撤回、保留期限及备份处理符合实际，商业发布前复核[个人信息保护法第 14 至 17 条](https://www.cac.gov.cn/2021-08/20/c_1631050028355286.htm)及涉及敏感个人信息的适用要求。设置默认开启，登录和首次分析不会征询分享意愿。默认值不能作为知情同意的证据。另见[消费者权益保护法实施条例第 23 条](https://app.www.gov.cn/govdata/gov/202403/19/513111/article.html)。

[消费版定价研究](pricing.md)整理替代方案、上游成本和首批试用的观测口径。
