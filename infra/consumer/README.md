# 消费版部署与恢复

2026 年 12 月 27 日部署。预演可用真实邮箱和手机号注册，预发布商城已开启真实微信收款。尚未创建生产环境。预发布账号和购买权益不会自动迁入生产。参见[上线前需要验证的业务后果](../../docs/40-deployment/consumer-readiness.md)。

| 入口 | 用途 |
| --- | --- |
| [业务健康检查](https://xenix-stg.hadream.ltd/healthz) | ECS 上的 Nginx、Hono、PostgreSQL 17。登录、账户、商品及用量 |
| [网关健康检查](https://xenix-stg-ai.hadream.ltd/healthz) | 深圳 FC 的独立 HTTPS 域名。桌面直接发送对话、工具请求、命名、实时语音与向量输入 |
| `infra\consumer\run-consumer.cmd` | 先指定 XENIX_TARGET，再从 Windows 开发机源码启动。工作区为仓库的 `.runtime\<目标名>`，默认经目标 API 的 `/telemetry` 导出运行信号 |

## 按变更选择入口

| 需要改变什么 | 操作入口 | 另外核对 |
| --- | --- | --- |
| 新建环境 | [基础资源与私有状态](#状态密钥与证书)，[首次初始化](#首次初始化) | 每个目标单独准备身份、域名、报价和渠道，初始数据不随 CD 重放 |
| 修改程序、数据库结构或 FC 规格 | [服务自动发布](#消费版服务自动发布)，[在服版本](#核对实际在服版本) | 应用、别名、分析视图分别确认，回填与迁移分开 |
| 改模型、密钥、路由或费率 | [在线调整](#在线调整模型和价格) | 当前配置版本与历史请求计价快照 |
| 改注册政策、赠额或商品 | [新注册策略](#新注册策略)，[业务管理](../../backend/README.md#运营与恢复)，[查单](jinshuju/README.md) | 新报价和表单对应，原订单按原快照履约 |
| 处理告警与账差 | [故障通知](#连续归档与业务故障通知)，[排障](#排障与运营)，[分析口径](../../analytics/README.md) | 查请求、订单和账本，整账号余额不能定责到单笔 |
| 更换主机或重建服务 | [备份](#单盘迁移与备份)，[恢复](#灾难恢复与配置重建) | 数据、密钥、在线配置、查单会话和监控分别恢复 |

管理命令在仓库根目录执行。每次换目标用新终端，先导出 `XENIX_TARGET`，再执行 `. infra/consumer/ops/env.sh`。已经导出的 `XENIX_DEPLOY_STATE` 和 `XENIX_DEPLOY_TOOLS` 会覆盖按目标推导的路径。执行写操作前核对 `$R`、`$tools` 与目标域名。

### 桌面自动化

[晋级检查](../../.github/workflows/native-ci.yml) 从 develop → main PR 按候选提交启动[桌面流程](../../.github/workflows/consumer-backend-ci.yml)。单独复跑可在 Consumer Backend CI 中选择 develop 并启用 `journey_only`。每次由同一个 Linux 任务编译并启动候选后端、网关和 Agentgateway，对空白 PostgreSQL 17 执行迁移，通过管理接口写入[测试商品](../../tests/fixtures/consumer/catalog.json)。签名、账务服务凭据和数据库随任务销毁。桌面使用 Qt 无屏模式，业务和网关请求只发至本机。任务结束前在临时库核对两次登录及订单的条款展示版本。

- 仓库变量 `CONSUMER_JOURNEY_ENVIRONMENT` 指定存放凭据的 GitHub 环境，当前为 `consumer-e2e`。环境变量有 `CONSUMER_IMAP_ADDRESS`、`CONSUMER_IMAP_HOST`、`EMAIL_WORKER_URL`、`EMAIL_SENDER`、`BAILIAN_BASE_URL`。三个密钥分别是专用收件箱的 `CONSUMER_IMAP_PASSWORD`、测试发信服务的 `EMAIL_WORKER_SECRET` 和百炼的 `BAILIAN_API_KEY`。测试没有部署权限，也不读取预演业务配置。
- [测试发信 Worker](automation/wrangler.json) 和预演共用已验证的发信域，发件人、Worker 和密钥各自独立。首次部署或更新时，从仓库根目录用官网锁定的 Wrangler 和 `--config infra/consumer/automation/wrangler.json` 发布。轮换时同步替换 Worker 的 `SERVICE_KEY` 和测试环境的 `EMAIL_WORKER_SECRET`。收件箱按每次运行的唯一地址和新邮件 UID 取码。日志不得包含邮件正文、验证码或密钥。
- 真实邮件、合成音频转写和百炼主线路推理会发生供应商用量，费用仍归对应云账号。未覆盖备用线路、已部署的 FC 与 ECS 网络或平台安装包。自动下单只验证生成二维码和请求关单，表单标识随机生成，不连接商户。真实短信与付款需要另行安排有人操作的场次。
- 发布验证检查服务健康和版本。需要在部署环境实测模型时使用下方现有会话的命令。仅选择部署目标不会创建账号。

### 预演邮件与验证码

[邮件流水线](../../.github/workflows/consumer-mail.yml) 由预演交付调度，更新已存在的预演 Worker。先在目标清单配置 `mail` 与 `mailWorker`，核实发信域名，首次开通时从仓库外写入密钥。工作流从清单生成 Wrangler 配置，验证已存在的服务密钥名称，部署后验证匿名请求被拒绝，不发送真实验证码。生产发信域和发件人需要独立配置。诊断投递时按账号在 Cloudflare 的 emailSendingAdaptive 日志核对发送域、时间和状态。delivered 表示收件服务器接收。

验证码接口由 Nginx 覆写单值 `X-Forwarded-For`。Hono 仅在信任本机代理时取其合法地址并记录来源摘要。发送按收件目标加锁，邮箱间隔 30 秒，真实 PNVS 间隔 60 秒，15 分钟最多 5 次。Nginx 不按共享出口 IP 对整站限流。正式开放前要确认通道费用告警及异常发送处理。

## 拓扑和费用

- ECS 位于深圳 E 区，2 核 2 GB，5 Mbps 按流量。20 GiB ESSD Entry 系统盘随主机月付，合计实付 26.86 元。2027 年 1 月 28 日 00:00 北京时间到期，无自动续费。
- 12 月 27 日已将 PostgreSQL 17 迁至系统盘并释放原 20 GiB 按量盘。根盘已用约 3.2 GiB，可用约 16 GiB。每 30 天省约 10.50 元，释放前实际使用的小时仍计费。无年付、RDS、负载均衡器或 NAT 网关。出网、函数、模型、短信和 OSS 另计。系统盘随实例释放，替换主机前先做异机备份和恢复演练。
- 深圳按需 FC `xenix-staging-ai` 使用 custom.debian12、x86-64、Node 22.22.3、0.5 核、512 MB、单实例并发 5、函数并发配额 10、最少 0 实例。每个实例按需启动 [Agentgateway 1.8.1](https://github.com/agentgateway/agentgateway/releases/tag/v1.8.1) 官方二进制，部署前核对 SHA-256，仅监听本机。Agentgateway 执行文本模型和向量模型路由、协议转发与故障切换。Xenix 的 Hono 入口处理桌面协议、JWT、准入、计价和账本回执，语音单独适配百炼 WebSocket。
- 两个交换机在 D、E 区。FC 经 VPC 和 TLS 访问 ECS 8789，经服务凭据校验后才能预扣、结算和查账。FC 不持有数据库或运营凭据。主机安全组不开放 SSH、数据库或管理端。业务端持有用于余额查询的 DeepSeek staging 密钥，以及用于筛选账单的百炼密钥 ID。业务与数据库同机，主机故障时不能批准新请求。
- 仅在新环境执行[首次初始化](#首次初始化)。后续报价通过管理 API 发布，现有三档见[预演商城](jinshuju/README.md)。后台每 30 秒检查待恢复账务、过期认证记录和订单。同一后端进程定时采集模型成本与余额。

### 短信认证

已开通阿里云 PNVS 和控制台同时选择的号码认证。没有套餐，不调用一键登录。实测一条测试短信并通过阿里云校验。应用内登录复用 Xenix 原有的验证码摘要、有效期、重试限制和单次消费校验，PNVS 仅负责投递。签名使用恒创联众，登录注册模板为 100001。SDK 配置禁止回传验证码和自动更换签名重试。桌面端已验证真实短信注册。

主机通过 IMDSv2 使用部署目标的 RAM 角色。消费版支持手机号和邮箱直接注册，不校验指定收件人。保留按收件人的验证码限频与尝试次数校验。按需在部署清单 `delivery.SMS_DAILY_LIMIT` 设置每日预算，未设置时不额外限制全站短信总量。手机号、验证码和云密钥不得写进项目、测试记录和日志。自动化使用的专用收件箱只在测试程序中读取。

## 配置和账务边界

登录会话留在客户端和业务服务之间。业务端在 `GET /v1/me` 返回 30 分钟有效的专用 JWT。桌面端在到期前 30 秒按需刷新，只把 JWT 发送给独立网关。签名密钥对随部署注入，发布前检查公私钥匹配，独立于热更新配置。签名私钥由业务端持有，网关使用公钥在本地检查 RS256、签发者、受众、账户、会话和有效期。服务凭据独立于用户令牌。账本在预占事务内仍检查会话是否已撤销，避免注销和扣费并发。查询 JWT 在自身过期前仍可能读取同一账号的用量。

网关按请求快照计算预扣和实扣。向私网账本提交预扣金额、请求标识和公开计价字段。拿到上游用量后，网关直接算出本笔积分，提交凭据、用量和扣款金额。账本验证归属、用量上限与预算上限，保存证据并幂等扣减。断电恢复使用已记录的金额。网关与业务服务均不在账本中记录提示词和输出。注册赠额、充值和退款由账号系统处理，网关不发赠额。

### 在线调整模型和价格

默认路由为 [DeepSeek-V4.1-Flash](https://help.aliyun.com/zh/model-studio/deepseek-v4-1-flash)，另提供 [Qwen4-Max](https://help.aliyun.com/zh/model-studio/qwen4-max)。桌面对普通对话发送 `reasoning_effort=high`，不显示调节控件。网关不强制覆写该值。旧客户端仍可发送 `chat` 走默认路由。目录文件包含展示信息和用于关联账本的模型标识。账号服务通过 `GET /v1/me` 返回排序后的展示信息，内部标识不下发。先发布目录和密文，再首次启用业务服务的 `GATEWAY_CATALOG_FILE`。

- `chat` 为默认路由，`alternatives` 为其他可见模型。模型目录由运行时配置下发，桌面只允许选已公布的名称。兼容新名称的客户端须先更新。DeepSeek 主线路为北京百炼，备用线路为 DeepSeek 官方。相同费率的等价线路按 `pool` 顺序切换。主线路明确返回 429 时可重试一次，暂停该线路 8 秒。连接中断或响应丢失不会重发模型请求。
- `title` 使用 Qwen Flash，非流式，关闭思考，独立计费用量，不在对话模型列表中显示。输入超过 128,000 和 256,000 Token 时按各自价格档位计算。语音 `transcription` 使用 qwen-audio-3.0-asr-flash-streaming，按服务端返回的累计时长计算，每秒 0.00033 元，默认倍率下每秒 0.003960 积分。明确结束却无可用秒数时退回预扣。
- 目录推荐顺序是 `chat` 后接 `alternatives` 的配置顺序。每条可选路由的 `display` 配置用途 `description`、客户端图标名 `icon` 和相对价位 `priceLevel`（整数 1 至 5）。新增品牌可在 `src/xenix/resources/models` 增加 SVG 并注册图标，未识别的图标使用通用图形。调价时复核相对价位，实际扣费仅使用网关费率。排名按账号和计费模型归并，旧记录没有轮次标识时按请求计数。
- `limits` 来自百炼模型文档。两款模型上下文均为 1,000,000。DeepSeek 输入最多 1,000,000，输出最多 393,216。Qwen4-Max 在思考模式下输入最多 983,616，输出最多 262,144。输入与输出合计须满足上下文窗口。[text-embedding-v4](https://help.aliyun.com/zh/model-studio/embedding) 每批最多 10 条，每条 8,192 Token。路由、价格、限制和账号接口的模型目录一起发布。
- 单次请求不指定输出长度时，网关不添加输出长度参数。上游按真实分词判定输入长度。网关使用本地 o200k_base 估算文字输入或按一秒语音发起预扣。按可用余额并发准入。模型最大预算仅作回执校验。FC 自行扩缩，`reservedConcurrency` 配置值不能直接当作 QPS。业务超时 600 秒，函数超时与桌面连接读取超时 620 秒。FC 同步请求体最多 32 MiB，缓冲式 JSON 最多 32 MiB，流式按单条事件限制 1 Mi 字符，不再累计整个流的长度。长输出仍可能受连接和执行时间限制。
- DeepSeek 忙时为北京时间工作日周一至周五 09:00–12:00、14:00–18:00，周末和法定节假日按闲时计算。按自然周和 `holidays` 判断，按请求入场时间固定单价。2027 年法定节假日已列入配置，上游公布特殊定价或下一年日历后更新。北京百炼控制台 Qwen4-Max 每百万 Token 的输入、隐式缓存命中和输出单价分别为 10、0.5、30 元。
- 2026-12-27 两款模型均在深圳 FC 完成非流式、SSE、工具调用及防重复扣款验证。Windows 的消费版客户端通过系统 DNS 对两款模型分别完成一次流式会话，合计消耗 0.009792 积分。

修改 [gateway.json](gateway.json) 后在仓库根目录执行下述命令。它只发布配置，无需更新 FC 代码或重启业务端。

```bash
. infra/consumer/ops/env.sh
"$py" -B infra/consumer/ops/runtime_config.py
```

- 模型、上游地址文件和 API 密钥文件通过各自路由配置。普通地址和密钥引用 `$R/private/` 下的文件，新增线路用 `provider-名称-baseUrl` 和 `provider-名称-apiKey`。DeepSeek 密钥引用 `~/.local/state/xenix/providers/deepseek/<目标的 providerKey>`。更换供应商密钥后通过 `host.py` 更新后端查询凭据，更新路由和价格无需重发网关。改变向量维度或语义还需更新向量配置标识并重新建索引。
- `input`、`cached`、`output` 以人民币元每百万 Token 计价。按上游返回的实际输入、缓存命中与输出分项定价，再乘账户分组倍率和每元 10 积分。统一舍入到百万分之一积分。倍率属于网关，`assignments` 将账号 UUID 映射到 `groups` 的组名，未匹配时用 default。默认倍率为 1.2。使用每次请求的原价格结算。有有效文本或向量输出但缺少用量时单列估算结算。明确失败退回预扣。网关异常退出且没有结算决定时只保留原预扣额。
- `prechargeMultiplier` 只影响预扣，默认 1，和默认商业倍率 1.2 独立。`trustAboveCredits` 按积分配置，0 表示关闭免预扣。大于 0 时，可用余额超过门槛且能覆盖预扣的账号免预扣，正常完成仍按用量计费。相关规则见[钱包与账本](../../docs/20-prd-tdd/consumer-wallet-ledger.md)。
- 初始发布要有本地校验模块 `backend/dist/services/gateway-pricing.mjs`。脚本先校验配置，再加密并原子替换 VPC 内的密文文件。FC 仅持解密密钥和 JWT 公钥等运行凭据，按请求刷新，最多缓存 10 秒。刷新失败会阻断新推理，避免按旧渠道或旧费率继续服务。回退时用原配置和原凭据重新发布。更新配置后，新请求切换到新进程，在途请求保留原快照。日常 CD 不重发配置。
- `gateway.sealed` 与 `chat-models.json` 依次替换，每个文件分别原子更新。若中途失败，桌面目录和网关可能不一致。保存每次发布使用的配置输入、凭据版本和返回的 revision，特别是用 `--config` 指定的文件。恢复时重发完整配置，等待缓存刷新，再核对 `/v1/me` 的目录、一次新请求的实际线路与扣费。重发会生成新 revision。
- 已实测同一测试账号的 6 个向量 Token 在倍率 1、2、1 下分别扣 0.000030、0.000060、0.000030 积分。函数部署时间和代码校验值均不变。旧版业务费率只用于本地单进程兼容和历史账务，不参与分离网关的新请求。

### 阿里云资源与权限

[项目清单](costs.json) 指定跨环境共用的资源组与发行桶。组由账号所有者维护，生命周期独立于任何环境。首次使用或转组前，先核对资源组成员及附加策略，尤其是历史发布身份。新资源加入组后会受组级授权影响。

- Terraform 管理各环境的网络、实例和系统盘、快照策略、日志项目、私有桶与 RAM 角色标签。以 `Project=xenix` 归集项目，再按 `Environment` 和 `Component` 分析。共用网络、域名和发行桶标为 `shared`，不能按某一个环境全额归因。
- 从项目根目录选好 `XENIX_TARGET` 后，运行 `source infra/consumer/ops/env.sh` 和 `"$py" infra/consumer/ops/resource_costs.py`。工具只比较 FC、主网卡、当前系统盘快照、Terraform 记录的部署命令和发行桶。复核后加 `--apply` 补齐，最后不带参数复查。重建命令、首次部署及新增快照后重新比较。不会启用全账号自动跟随转组。
- 后端、网关、分析视图、桌面预览分别用 GitHub OIDC 临时角色。发布目录、实例、云助手命令和 FC 函数按角色授权。既有 `xenix` 用户只有组内的 `XenixReleaseObjects` [发布策略](../../docs/40-deployment/aliyun-ram-policy.example.json)，替换桶名后与线上策略一致。无需授予整组 OSS 或 FC 管理权限。私有备份与公开发行不共用桶。
- [费用中心](https://billing-cost.console.aliyun.com/finance/tags)的成本标签与资源标签分别生效。12 月 30 日已在新版费用中心确认 `Project`、`Environment`、`Component` 均为已启用、已绑定。名称区分大小写，现有小写标签保留。新账单需按实例 ID 抽查，旧账不因转组自动改写。短信和模型等共享服务按发送记录、密钥账单及用量单独归集。不能用整账号余额差额计算项目成本。

### 成本与余额核对

[定价研究](../../analytics/pricing.md)中的试用额度、倍率和盈亏情景用于评估方案。核查实际成本时，从运营策略取赠额和商品报价，从已结算请求取历史计价快照，从供应商账单取实际支出。启动清单仅表示首次写入的计划。

现有消费后端进程启动时采集一次，后续在每小时第 7 分钟由原后台循环触发。查询与钱包、订单恢复并行。无需另发制品、增加端口或部署额外的服务。管理机无需在线。

- 通过实例角色与 IMDSv2 调用百炼 `GetBillingOverview`，按配置的 staging 密钥 ID 查询北京时间今天和前两天的费用及模型分组。使用 DeepSeek staging 密钥调用 `/user/balance`。不读取审计、推理日志或账户资金流水。阿里云总余额仅保留迁移前的历史快照，现有实例角色没有 BSS 查询权限。
- 后端直接写入 `ai_cost_snapshots`，同币种、同来源、同范围、同时间段的重复采集覆盖原快照。通过 `journalctl -u xenix -g 'Provider cost'` 检查查询是否成功。核实数据库时按 `provider` 和 `scope` 查看最新的 `observedAt`。缺少账单时不填入零元。
- [分析 SQL](../../analytics/consumer.sql) 中的 `xenix_bi.ai_reconciliation` 逐笔比对网关扣费、账本终态和实际流水，再按北京时间与供应商汇总。原价成本按请求用量和费率估算，不含 Xenix 加价。历史记录缺报价、用量待确认、账单缺模型、当天尚未结束或实扣不一致时不计算差额。`unconfirmed_models` 是当日账单分组中尚未匹配的模型。供应商账单可能延迟、享受抵扣或使用不同的模型名，差异不自动向用户追扣。
- `xenix_bi.provider_balances` 仅供受权运维人员查询，普通 BI 角色无权读取。账户余额变化还会包含其他项目、充值与赠额，不能作为某一条请求的成本。

## 验收与复测

2026-12-28 18:22 部署预扣版本。8 笔合成请求经真实供应商结算，预扣合计 0.007439，补扣 0.044631，实扣 0.052070 积分。同 ID 重放未重复扣款。中断保留预扣和免预扣分支由隔离 PostgreSQL 回归覆盖。未对线上网关注入故障。

2026-12-28，Windows 客户端使用合成语音触发转写、对话和自动标题，结算 0.011880、0.021288、0.000259 积分，余额差 0.033427。4 秒合成静音没有用量回执，预占立即释放。并发 6 次命名均独立结算。新版发布检查覆盖向量、标题和两款对话模型的非流式、流式、工具调用与请求去重。另在隔离的 Linux 环境对部署所用的 Agentgateway 和路由配置注入模拟 429。第一笔切换至备用，下一笔绕过主线路，命名上游实际收到 `enable_thinking=false` 与 `stream=false`。云上未人为制造故障。

迁移前，17:07 云端自行采集两份新余额及百炼分组。账单当时包含语音、标题与向量，尚未覆盖两款对话模型，不能用返回的 0.00 元证明没有费用。当天 42 笔历史结算缺少原价字段，保留缺失标记，未按现价倒推。一次获准的 Windows 麦克风测试采集 4.168 秒，返回空文本且无计费秒数。修复前的冻结已由云端自动恢复，未扣费。

17:49，ECS 上的消费后端完成首次百炼费用及 DeepSeek 余额采集。随后移除独立函数及其 RAM 角色与策略。深圳 staging 仅保留 AI 网关 FC。


旧测试价格下的欠额演练。测试账号注册获得 100 积分，13,022 个输入 Token 和 1 个输出 Token 共结算 104.196 积分，余额 −4.196。同一请求重试返回 409，新请求返回 402，余额不变。迁移后再次恢复到同机临时库，账号、流水、已结算数、总扣费、批次余额及欠额均一致。下列首轮测量早于小数计费切换。

从仓库根目录选择目标。模型检查读取已登录账号的 `XENIX_SESSION_TOKEN`，会实际消耗该账号积分和供应商用量。通过私密环境注入令牌，用完后清除。恢复演练独立执行，无需用户令牌，在无写入的短窗口进行。

```bash
. infra/consumer/ops/env.sh
"$py" infra/consumer/ops/smoke.py
"$py" infra/consumer/ops/latency.py
"$py" infra/consumer/ops/remote.py < infra/consumer/host/check-restore.sh
```

- 测试过 1024 维向量、非流式、SSE、工具调用、跨域查账一致性、重复提交返回 409、跨账号查账返回 404、注销后返回 401。
- 12 月 27 日调整后，一个合成账号 4 路并行 SSE 请求均以 4,097 的输出上限完成并各结算一次。两款模型各一次不传输出参数，账本分别记录上限 393,216 和 262,144，六次短回答实扣合计 0.013476 积分。超过各自模型上限一单位返回 413。这组请求验证参数和扣账，未生成数十万 Token。
- 首次并发实验用五个账号同时发起十路真实流式对话，十路都完成并结算，观察到两个活跃实例。短请求完整耗时 1.445–2.182 秒。另一次同一请求 ID 并发十次，只有一次成功并扣费。样本不用于估计 p95 或承诺可用性。
- `latency.py` 测三次首个非空文本和结束标记到达时间，分别记录发送前观察到的活跃实例。测冷启动前应保持网关空闲，避免健康探测提前唤醒。
- 12 月 27 日从管理机向已有活跃实例连续请求三次，首段文本分别在 1.365、2.084、0.934 秒到达，结束标记分别在 1.933、2.855、1.537 秒到达。另在 Windows 用消费版适配器实测流式、普通对话和 1024 维向量，三次共扣 3 积分。
- 19:32 观察到深圳 FC 自然缩至 0。首个流式请求首段文本 1.950 秒、结束 2.660 秒。随后两次在有活跃实例时首段文本 1.056、1.094 秒，结束 1.630、1.653 秒。每次扣 3 积分。耗时包含管理机网络、鉴权、模型生成和网关转发。
- 恢复演练通过管道将逻辑备份还原到同机随机临时库，比对账号、流水、已结算请求、扣费和余额五项汇总，退出时删除临时库。首次核对值依次为 7、59、18、19、34,981。迁移时还核对了欠额与订单数。

### 单盘迁移与备份

停止写入并正常关闭 PostgreSQL，再保留权限复制集群。切换前逐文件比对，删除旧盘的 fstab 挂载项并重新加载 systemd。新集群数据目录仍是 `/var/lib/postgresql/17/main`，位于根文件系统。迁移时核对 9 个账号、224 条流水、73 笔已结算请求、150.778212 积分实扣、35053.417788 积分可用、4.196 积分欠额和 0 个订单。系统盘恢复演练与管理 Mac 独立 PostgreSQL 17 恢复均通过。旧盘已从阿里云和 Terraform 状态移除。

迁移前在主机内存盘用 `pg_dump -Fc` 导出数据库，另导出无密码角色。打包后用 AES-256-GCM 加密，临时密钥由管理机 RSA 公钥封装，经私有 OSS 中转至管理 Mac 后删除中转对象。密钥与备份分目录保存，仍在同一台管理机。下列命令只在新目录解密，需在受限环境中运行，验收后清理明文。只在独立数据库上使用 pg_restore。角色文件不含密码。这份独立逻辑备份保留在管理机，该手动逻辑备份不参与下方的自动恢复。

```bash
. infra/consumer/ops/env.sh
"$py" -B infra/consumer/ops/unseal_backup.py \
  "$R/backups/xenix-staging-20261227T220539.sealed" "$R/private/pg-recovery.pem" "$R/restore-test"
pg_restore --list "$R/restore-test/xenix.dump"
```

### 系统盘快照与恢复演练

[Terraform 策略](cloud/snapshots.tf) 已绑定深圳 staging 唯一的系统盘。北京时间每天 04:00 生成标准快照，保留 7 天，不跨区复制，不随原盘释放而提前删除。2026 年 12 月 27 日首次部署后 Terraform 复查无差异。策略状态 Normal，绑定盘数 1。12 月 28 日 04:00 后检查首个自动任务，确认最新自动快照状态为 accomplished、Available 为 true，并核对来源盘与保留天数。缺失或失败时通过云盘和策略事件查因，记录最后可用恢复点。

首份手动快照 `xenix-staging-initial-20261227` 已完成并可用，保留 7 天。查询时深圳标准快照容量为 5,916,065,792 字节，按当日 BSS 约 0.12 元/GB/30 天的价格估算，若容量保持不变，30 天约 0.66 元。[实际费用](https://help.aliyun.com/zh/ecs/snapshots-1/)按各时段保留的数据块累计。系统盘与快照的云盘加密标志均为 false。将快照视为含有全部服务凭据和数据的敏感副本，严格限制读取、共享、复制、回滚和挂载权限。

同日已完成以下演练。正式环境须在隔离恢复主机执行，按最后恢复点复核渠道侧订单，禁止通过整盘回滚直接覆盖正在收款的账本。

1. 从首份快照创建同区临时盘，核对来源快照、磁盘 ID 与设备序列号。原盘保持运行，临时盘不设为引导盘，不写入 fstab。同机演练时磁盘 UUID 可能重复，实验盘挂载期间不要重启主机。
2. 将副本的根分区只读挂载，复制 PostgreSQL 17 的完整数据目录（含 pg_wal）至私有临时目录，随即卸载分区。仅在副本清理旧进程标记，使用独立套接字、独立端口和本地 peer 认证，不监听 TCP，不启动业务、推送或交易任务。
3. 隔离实例完成恢复和整库逻辑导出。11 个账号、292 条流水、95 笔已结算请求、152.287178 积分实扣、35,251.908822 积分可用、4.196 积分欠额与 0 笔订单，七项汇总与源库一致。已关闭临时实例，清除临时副本、卸载并释放临时盘。云端复核只剩 1 块系统盘。
4. 日快照只能退回快照时点。应评估如何恢复快照之后的收款记录及账号映射。当前使用下方的独立基础备份和 WAL 归档。

### 连续归档与业务故障通知

基建初始化或相关配置变更时先应用目标 Terraform，再运行 `"$py" infra/consumer/ops/install_operations.py`，依赖为 Ubuntu 24.04 x86_64 与 PostgreSQL 17。
首次启用归档会在无在途订单及推理时重启数据库，单独安排窗口。
每日北京时间 03:00 执行 pg_basebackup，压缩的基础备份和 WAL 通过实例角色、内网 HTTPS 写入私有交付桶的 recovery/，启用服务端加密，保留期及切段间隔由 operations 配置。
从 OSS 列出 recovery/base/ 中的 UTC 时间戳，在健康主机空闲时用 postgres 身份运行 `bash /opt/xenix/ops/verify-restore.sh <时间戳>`，[演练脚本](host/operations/verify-restore.sh)在源库先取五表摘要，再创建还原点并请求切换 WAL，只在临时数据库回放，核对摘要和履约关联数量后删除副本。两步之间有写入会造成摘要差异，先核对写入窗口与归档完成时间。它依赖可用的源库，不能用于源机丢失后的直接恢复。
实际灾难恢复在替代主机上解包已完成的基础备份，使用相同的 restore_command 回放可用 WAL，按最后恢复时点对照外部交易后再开放写入。禁止用演练脚本覆盖在线实例。
五分钟是有写入时的切段目标，上传失败或延迟会扩大窗口。归档失败要及时恢复写入并检查 pg_wal 空间，不删除待上传文件。
每分钟将本地 OTLP 摘要送往同项目的后端 SLS 库，检查查单授权、异常扣费、归档、日志投递、费用和余额。短信按北京时间累计发送尝试，独立于验证码过期清理及是否配置发送上限。余额只统计最近三小时的账户采样。监控脚本随 API CD 更新和回退。
`Reader` 告警表示最近一次查单失败、没有完成记录、已满 6 分钟没有完成新一轮检查、需要重新登录或有表单处于退避。先看 `journalctl -u xenix-monitor` 中的任务状态、距上次结束的秒数、登录或重试原因，再用 `ops/jsj_health.sh` 对照订单。查单和备份都是 systemd 单次任务，用 `InactiveEnterTimestampMonotonic` 判断最近完成时间。任务启动时 `ExecMainExitTimestampMonotonic` 会清零。

`Delivery` 检查 SLS 投递、本机 Collector 指标端口、API 健康和服务端追踪文件。每分钟探测 API，因此空闲时也应有追踪，文件五分钟没有更新即告警。若监控进程本身停报，云监控按五分钟周期检查 `XenixHeartbeat`，缺数据策略为 `INSUFFICIENT_DATA`。先检查 `xenix-monitor.timer`、任务日志和云监控写入情况，再查看 `xenix-otel` 与应用。
用 `monitor_rules.py` 更新已有联系人组的规则，云监控收录首批指标后才可建规则。
首次恢复演练从 12 月 29 日 23:18 基础备份回放至 23:24 指定恢复点，包含备份后创建的真实邮件账号和未付款订单，46 个账号、19 笔订单、50 个积分批次、1118 条流水、453 次 AI 请求整表摘要一致，4 笔已付订单均关联正确。

## 消费版服务自动发布

[消费后端 CI](../../.github/workflows/consumer-backend-ci.yml) 负责检查源代码、迁移历史、实际 PostgreSQL 权限、契约和交付脚本。[预演交付](../../.github/workflows/staging.yml) 等待同一晋级 PR 提交的后端与官网 CI。各 CD 工作流，由各自的检出目录构建和交付，CI 不提供发布包。

| 变更 | 入口及执行范围 | 失败时的恢复边界 |
| --- | --- | --- |
| 消费 API、账本、迁移、主机配置与查单程序 | [API CD](../../.github/workflows/consumer-backend-cd.yml) 用 [deploy.py](ops/deploy.py) 将带摘要的包推送到私有 OSS，再通过云助手通知 ECS 取包。主机在安装锁内迁移和授权，再切换应用并重启服务。 | 恢复主机应用与配置。保留已提交的数据库变更，回填另行执行。 |
| 模型转发、实时语音、FC 规格与运行时层 | [网关 CD](../../.github/workflows/consumer-gateway-cd.yml) 用 [deploy_gateway.py](ops/deploy_gateway.py) 发布新版本，校验路由和别名后切换。 | 只恢复本次变更涉及的 FC 别名。 |
| 聚合视图和 BI 授权 | [分析 CD](../../.github/workflows/consumer-analytics-cd.yml) 用 [deploy_analytics.py](ops/deploy_analytics.py) 核对 SQL 摘要，独立云助手命令与 API 安装共用主机文件锁。 | SQL 事务失败时不写确认摘要。通过新提交更正视图，不重启服务。 |

预演按候选提交调度，正式发布由版本 PR 合并触发。API 和网关各自比较线上响应头 `X-Xenix-Revision` 指向的源码与目标提交，不要求两端构建号相同。变更范围见[发布输入](ops/service_inputs.py)和[运行时依赖清单](../../backend/services.json)。共用契约可能影响两端。CI 按打包后的实际依赖检测遗漏。分析视图单独使用 SQL 摘要。需要新列的视图先发布兼容的结构扩展，再更新视图。预演编排等待 API 交付成功才调度分析 CD。单独执行时，由操作人核对前置迁移。主机文件锁只能排除并发写入。

仓库变量 `CONSUMER_REHEARSAL_TARGET`、`CONSUMER_RELEASE_TARGET` 分别保存对应清单的 `jq -c '{name,githubEnvironment}'` 输出。预演来自 develop → main PR。服务正式发布要求启用 `CONSUMER_PRODUCTION_READY` 并合并更新后端版本的 Version PR。只修改清单不会开启正式发布。

GitHub Environment 限定目标分支。每个 CD 在构建完成后通过 OIDC 换取 30 分钟的临时凭据。三个角色共享该环境的信任条件，权限按职责拆分。只有 API 和分析流程使用实例 ID，分别指定自己的命令 ID。变更 [Terraform](cloud/deploy.tf) 后同步对应环境的角色、命令、身份提供方和交付桶变量。不要将长期密钥写入 GitHub 工作流。

[FC 规格和日志配置](ops/fc_release.py)从选定的 `targets/<name>.json` 的 `fc` 字段读取。CPU、内存、单实例并发、超时、日志目标和写入角色随候选版本固化。函数级 `reservedConcurrency` 独立于版本，由 [Terraform](cloud/gateway.tf) 接管，不创建常驻实例。既有配额首次用函数名导入，先检查 plan。修改配额、日志库、角色或[告警](cloud/alerts.tf)时先应用对应目标的 Terraform，再发依赖这些配置的版本。普通 CD 不能替代这一步。切回旧版本不会撤销配额或恢复账本。恢复工具的 `--settings-only` 只提交环境变量，若草稿代码、层或受管规格与现网不同会停止。

[发布记录](ops/release_journal.py)按组件分别写入私有交付桶的 `actions/<component>/` 前缀。API 和网关各有自己的 `pending.json`，确认后写入 `confirmed`。业务包和签名 URL 只用于当次传送。

| 情况 | 处理 |
| --- | --- |
| 主机回执超时 | 移除当次交付包，再通过原云助手命令核验活动目录、完成标志和构建号。若新应用已生效且探测成功，直接确认。 |
| 作业被取消 | 下次发布先处理该组件的挂起记录。确认候选已经健康上线，或只恢复该组件的上一版本。 |
| 别名被第三方修改 | 保留记录并停止。核对域名、别名与版本后再恢复。不要手工删除记录解锁。 |
| 迁移已提交 | 已运行的结构迁移保持不变。先核对旧应用与新结构的兼容性，通过追加迁移修复。 |

重跑同一提交时先检查挂起记录和失败组件。已有更新提交时，使用新候选的晋级流程，避免把旧组件部署到新候选上。不要在日志或工单里粘贴签名 URL 或访问凭据。

### 核对实际在服版本

在包含部署历史的检出中加载上面的目标环境，比较当前提交和两个实际入口。下列命令只读线上健康响应和 Git 历史。

```bash
git rev-parse HEAD
PYTHONPATH=infra/consumer/ops "$py" -B - <<'PY'
from service_inputs import changed, revision
from target import api, gateway, name
for service, origin in (("api", api), ("gateway", gateway)):
    live = revision(origin)
    print(service, origin, live, "需核对部署差异" if changed(service, live, name=name) else "发布输入一致")
PY
```

常规 CD 返回提交号前 16 位。首次安装可能返回包摘要，本地缺少对应提交时也会提示差异。发布输入一致仍要另查在线价格、授权、分析 SQL 和客户端渠道。FC 还需区分函数版本、域名绑定的别名和请求使用的路由配置版本。

### FC 运行时与版本

[版本清单](gateway-runtime.json) 固定 Node、AgentGateway 的下载来源、二进制 SHA-256、运行时及公网别名。每个函数使用自己的两个私有层。常规 CD 从本次检出构建 `edge.mjs`，把仅含该文件的压缩包暂存至私有 OSS。FC 更新请求只携带对象位置和层版本，发布完成后清理临时文件。云端配置仍走独立的运行时配置接口。

- 升级二进制时同步修改清单中的版本、来源、压缩包成员路径和摘要。CD 按目标函数、层名、摘要与运行环境查找已有版本。缺失时校验原始二进制并以可执行权限发布，未变的层直接复用。函数同时绑定两个具体版本，启动命令为 `/opt/bin/node /code/edge.mjs`，AgentGateway 位于 Node 同目录。
- 首次把已有网关从 LATEST 迁到版本管理时，以运维身份在选定目标上运行 `"$py" -B infra/consumer/ops/bootstrap_alias.py`。它先保存原函数快照，核对代码与运行配置，再把原域名的单条路由绑定到别名。已迁移时只读取当前别名。证书更新、并发观测与恢复均使用同一别名。
- [网关发布流程](ops/deploy_gateway.py) 读取发布接口返回的版本号。切换前后核验域名与别名，检查健康状态、运行版本和匿名拒绝。失败时只在别名仍指向本轮候选时切回原版本。
- 普通 CD 无需读取函数代码或环境变量。部署角色不授予删除层、删除版本、创建别名或更新域名的权限。清理旧版本前需先核实别名、触发器和回退引用。不要把云 SDK 响应、下载链接、远端函数配置或密钥打印到日志。

2026-12-29 深圳预演记录见 [CD 第 2 次执行](https://github.com/xiaoland/Xenix/actions/runs/52337598302/attempts/2)。网关业务包从 82,750,147 字节降到 1,377,462 字节，复用了两个 v1 私有层。计时口径为成功的部署作业，不含等待 CI、首次建层和失败重试。旧作业耗时 35 分 14 秒，这次耗时 2 分 37 秒。传输速度有波动。
实测将网关别名从版本 3 切回版本 2，4.1 秒后公网返回旧版本号。切回版本 3 后 2.7 秒确认新版本号。两次均未重新传包，本次未回退业务主机。RAM 发布权限限定到目标函数的 `versions/*`，更新别名不需要修改域名配置。

## 排障与运营

[SLS 仪表盘](cloud/dashboards.tf)随目标 Terraform 管理。在目标日志项目按环境名查找，默认看最近 24 小时。新字段从索引生效后开始统计，历史没有样本时先核对时间范围与版本。

| 仪表盘 | 先看 | 继续定位 |
| --- | --- | --- |
| 服务运行 | API 和私网账本请求、4xx 与 5xx、各路由 P95 和 P99，FC 状态和耗时 | 趋势排除健康探测。HTTP 一次请求只数 `http.server`，流式响应另看首段和上游结束。 |
| 推理与语音 | 上游模型、结果、用量、成本、网关首段、语音阶段 | 首段从上游调用起算，包括推理和工具输出。语音从连接升级起算。未送达账本的请求先查 FC。 |
| 登录、支付与积分 | 验证码投递、订单、预占、结算和付款至到账耗时 | 到账耗时取订单的履约时间减支付时间，排除历史复核。计费和金额汇总以 PostgreSQL 为准。 |
| 桌面体验 | 平台、版本、启动、各操作耗时、失败与最后一次指标到达时间 | 客户端按接收时间入库，原时间见 `observedAt`。指标保留累积方式和直方图区间，不能把多次累计值直接相加。 |

Hono 路由使用 `@hono/otel`，OpenTelemetry SDK 传播 W3C 上下文。API 的追踪与增量 HTTP 直方图写入主机 Collector。FC 在请求结束时直接输出结构化事件。用 `traceId` 关联同一请求的跨进程阶段，用 `otelTraceId` 和父子 span 还原调用关系。订单号、登录挑战号和请求编号各自计算摘要。

消费版分发包按目标 API 地址配置 OTLP/HTTP protobuf。Windows 源码启动脚本允许显式指定导出目标。桌面发送追踪、指标和 `xenix.telemetry` 的运行事件，通用日志保留在本机。客户端经 Nginx 的 `/telemetry/v1/{traces,metrics,logs}` 写入回环端口 4319，服务端使用 4318。Collector 在本机分别写入 `desktop.jsonl` 和 `traces.jsonl`，每个文件按 8 MiB 轮转，最多保留 3 份历史文件，已轮转文件最长保留 7 天。上传时按入口标记 `origin`，统计业务数据只用 `backend`。每分钟发送至后端 SLS 库，出现部分重试时按来源与 span 去重。桌面离线期间未送达的事件仍需检查本机日志。

[FC 日志库](cloud/gateway.tf)按写入量计费，保留期由目标清单的 `retentionDays` 决定。网关按追踪编号关联请求阶段、构建号、状态和耗时。语音的 `upstream` 记录 WebSocket 握手。101 表示已升级协议，其他 HTTP 状态可用来定位拒绝原因。状态 0 表示没有收到 HTTP 状态，不能据此推断账本失败。FC 的平台请求指标另含客户端 IP、请求 URI、函数版本及延迟等字段，禁止在 URL 里传密钥、验证码、正文和音频。LLM 指标关闭。函数角色仅获目标日志库的写权限。

[云监控规则](cloud/alerts.tf)仅对清单指定的接收组启用，分别观察 HTTP 5xx、函数错误、平台错误、并发限流和 ECS 状态检查失败。按一分钟统计，数值大于零即触发 Info 通知，持续异常按目标静默时长抑制重复消息。使用已核实有实际采样的函数维度。主机状态正常仍可能出现应用、网络、查单或结算异常。零流量期间这组阈值不会主动发起探测。

从仓库根目录选择目标并加载 `infra/consumer/ops/env.sh` 后，运行 `"$py" -B infra/consumer/ops/diagnose.py`，按提示输入请求编号、订单主键或登录挑战编号。也可传 `--trace-id` 及 32 位摘要。默认查询最近 24 小时的 FC 日志，使用 `--hours` 调整。网关与后端均通过 SLS 查询，后端发送到独立日志库。排障脚本在本机计算摘要，用摘要直接查询 SLS。任一来源出错会单独标记，另一端仍会进行查询。订单与登录事件只在业务后端，订单创建追踪不能证明已经履约。

语音故障先按同一追踪编号查看 `voice` 事件的 `speech.step`。握手返回 101 后，`ready` 表明上游已接受任务。若未进入此阶段，查看 `http_rejected` 的 HTTP 状态、请求编号和响应原文（保留前 16,384 个字符并标记截断），或 `connection_error` 的系统错误码。`task_failed` 保留供应商错误包。对照任务号、模型、接收帧数、字节数、转写句数和服务端计费秒数，最后检查 `settlement` 中网关报送的用量、金额及账本回执。中途没有收到回执时按请求号查账。

独立桌面流程从同一分支上次成功的 `journey-metrics` 报告读取基线，比较接口、验证码、首段、预占及结算耗时和账本消耗。首次运行或历史报告过期时只列当次测量。报告由 CI 读取，CD 从源码独立构建。模型输出会变化，单次均值不作为性能判定。自动化作业的 Summary 汇总桌面操作、测试输入和实际回答、合成音频转写、后端与网关事件、私网账本代理状态、Agentgateway 警告及临时账本扣款。可按请求编号比对客户端的余额变化、服务端计费明细和上游回执。作业开启 `XENIX_TRACE_STDOUT=true`，临时库读取异常时仍保留作业日志里的服务事件。未进入账本的失败请求也会列出。语音样本在 `tests/fixtures/consumer/sales.wav`。复现时先比对提交、模型、供应商请求编号和错误原文。只有合成样本测试为网关启用 `NODE_DEBUG=xenix-voice` 输出识别文本。

桌面上报应用版本、连接耗时及随机轮次号，网关通过现有私网请求传递状态、版本与耗时。桌面日志 `xenix.log` 的 `request=` 对应服务端的请求编号。查找单次故障时先看客户端所在阶段、版本、网络原因与校验失败字段，再按编号查询。采集器不可用或积压时，服务把事件和导出失败原因写入本机 journal。按请求编号的 SHA-256 前 32 个十六进制字符查 traceId，可对照主机 `/var/lib/xenix-otel/traces*.jsonl`。最终扣款以账本为准。

排障从失败的一侧保留原始原因。对外返回业务错误码时同时留下请求编号、阶段、上游回执和异常链。测试要验证收到的诊断信息能区分失败原因，即使请求尚未进入账本或遥测导出失败。不要记录认证凭据、签名查询串或数据库绑定参数。

- API 和私网账本可查 `http.request`、`ledger.http` 的方法、路径、状态和异常。登录失败先看 `reason`，区分未带凭据、会话过期、已撤销和账号状态。网关使用 JWT 异常类型区分签名、时效等问题。入参错误看 `error` 里的 JSON 解析位置或字段路径。未到应用时，从主机 `/var/log/nginx/xenix-access.log` 按请求编号对照代理状态和耗时。
- 发码失败用桌面请求编号找 `auth.challenge`。已投递的邮件和短信可按登录挑战编号查询 Cloudflare Ray、邮件编号或 PNVS 回执。投递受理不代表已收件。
- 转发故障查 `model`、`upstream` 和 `settle`，分别比较路由配置版本、模型、上游拒绝原因、出错帧、用量和账本回执。Agentgateway 进程的启动与退出信息在同一 FC 日志库，按时间和配置版本关联。
- 用订单编号查 `commerce.receipt` 的凭证冲突与履约结果，表单级异常查 `commerce.reader` 和查看器的 journal。恢复任务及成本查询异常分别查 `recovery.job` 与 `billing.collect`。部署失败先查作业中的服务错误码、请求号及调用位置，主机安装可按云助手调用编号追查。

[只读分析](../../analytics/README.md)使用独立的 `xenixbi` 身份。回填身份 `xenixbackfill` 仅能读取用于修正网关模型名的四列，只能更新 model。2026 年 12 月 28 日从旧费率证据分 20、20、19 条回填，重跑 0 条。日常发布不运行数据回填。

## 灾难恢复与配置重建

日常发布无需管理机。先区分故障范围。仅代码或别名异常按[组件发布记录](#消费版服务自动发布)恢复。仅费率或上游错误按[在线调整](#在线调整模型和价格)重发。以下流程用于重建**已有基础设施**上的服务。

1. 有数据损失时，先暂停新写入与新收款，记录最后成功的归档、订单与外部收款时间，保留故障现场。按[连续归档](#连续归档与业务故障通知)在独立目录恢复基础备份并连续回放 WAL。核对账号、订单、积分批次、流水和 AI 请求，逐笔复核恢复点之后的外部付款，避免漏发或重发。恢复到旧时间点也会带回已清理的记录，复核历史清理和正文保留期后再开放查询。
2. 核对 Terraform 输出、主机解封密钥、凭据、备份和最后一次在线配置。确认私网、系统盘 PostgreSQL 17、FC 函数、域名和别名已恢复。缺失基础设施先按[首次初始化](#首次初始化)准备依赖，已有业务库不重做首发种子。
3. `RUN_ID` 取本仓库 [Consumer Backend CI](../../.github/workflows/consumer-backend-ci.yml) 的成功运行。要求目标清单 `branch`、运行的 `head_sha` 和对应的干净检出匹配，且 `Consumer backend checks` 作业成功。仅跑桌面旅程的运行不适用。

在仓库根目录先用 `export XENIX_TARGET=staging` 指定本次操作的目标，再执行 `. infra/consumer/ops/env.sh`。私钥、证书、备份和 Terraform 状态保存在 `XENIX_DEPLOY_STATE`，默认位于用户主目录的 `.local/state/xenix/terraform/<目标名>`。Node、lego、虚拟环境、uv 缓存和构建临时文件在 `XENIX_DEPLOY_TOOLS`。macOS 外置工作盘默认使用该卷下的 `.dev-cache/xenix/<目标名>`，其他位置需显式指定工具路径。管理机需要已登录的阿里云 CLI。首次准备 Python 依赖时执行 `uv venv "$tools/venv" --python 3.12`，再执行 `uv pip install --python "$py" -r infra/consumer/ops/requirements.txt`。当前管理机已准备好。

```bash
"$py" -B infra/consumer/ops/recover.py "$RUN_ID"
```

[recover.py](ops/recover.py) 默认从提交导出源码并本地重建，检查构建结果、私网、路由、系统盘上的 PostgreSQL 和本地恢复材料。主机采用本地 peer 认证，迁移用户为 xenixowner，运行用户为 xenix。

**追加 `--provision` 会改写在线配置。** 它按顺序执行主机准备、`runtime_config.py`、`host.py` 和 `gateway.py`。使用该提交的默认 `gateway.json` 和当前私有凭据，无法自动恢复另行发布的 `--config`。若线上另有配置，在恢复流量前重发对应版本。主机安装还会执行迁移并重启服务。

恢复命令不还原数据库或商户登录。恢复流量前分别核对在服版本、分析视图和授权、[常驻查单](jinshuju/README.md#交付与恢复)、归档、遥测与告警心跳。复查一次完整请求的路由、用量和账本。`/healthz` 正常只能说明相应入口通过健康检查。

## 状态、密钥与证书

- `cloud/` 管理 VPC、交换机、安全组、主机及系统盘、每日快照策略及绑定、恢复公钥与临时制品桶。`dns/` 仅管理 hadream.ltd 下这两条记录。FC 代码、函数运行参数和 TLS 更新由 ops 脚本执行。ECS 实例角色及短信、百炼账单策略归 cloud 管理。首次系统初始化、函数和域名创建未完全自动化。
- 管理机运行 `"$py" infra/consumer/ops/plan.py` 可只读复核两组 Terraform。脚本按项目分别读取阿里云 CLI 和已有 DNS 凭据，返回码 0 表示无变化，2 表示需要复核。该检查不覆盖 FC 配置。
- 两组本地 Terraform 状态及输入位于管理机 `$R/{cloud,dns}/`。在对应目录带上云身份，使用 `terraform init -backend-config="$R/cloud/backend.hcl"`、`terraform plan -var-file="$R/cloud/inputs.tfvars.json"`。DNS 目录相应替换 cloud 为 dns。不要在没有原状态的工作区直接 apply。变更后将 `terraform output -json` 写入受限的 `$R/cloud/outputs.json`。
- `$R/private/` 只允许管理用户访问，包括服务密钥、验证码解密私钥、恢复凭据、ACME。本机恢复工具存放在 `$tools/runtime/`，网关二进制由私有层提供。主机持有归档解封私钥。禁止将秘密写进 Terraform、Git、终端日志或云助手命令。首次安装需有位于根文件系统的 PostgreSQL 17 主集群、Nginx、Node 22.22.3、Python cryptography 和主机独立 RSA 解封密钥。
- 两域名共用证书，首张有效期到 2027 年 3 月 27 日。尚未自动续期。管理机临时加载有权限的腾讯云 DNS 凭据后运行下述命令。签发后用 `ops/host.py` 与 `ops/certificate.py` 分别更新主机和 FC，并复查两域名证书。`host.py` 会连同后端包、环境和迁移一起安装，`certificate.py` 会写 FC 域名配置。续期前确保制品与当前部署一致，续期后复核路由仍指向预期别名。

```bash
"$tools/runtime/lego" run --account-id xenix-staging --path "$R/private/tls" \
  --dns tencentcloud --dns.propagation.wait 20s --key-type RSA2048 \
  -d xenix-stg-ai.hadream.ltd -d xenix-stg.hadream.ltd
"$py" infra/consumer/ops/host.py
"$py" infra/consumer/ops/certificate.py
```

### 金数据小金商户

深圳已部署[主动查单](jinshuju/README.md)。按商户和表单读取所有关联账号的订单，按各自下单时的报价核对交易。预发布商城已开放三档真实微信收款。预发布积分只记入该环境，生产环境尚未创建。

管理机 `$R/private/jinshuju.json` 缺省不存在。获准后配置 `{"merchant":"example-shop","offers":[{"quoteId":"<报价 UUID>","form":"<表单标识>"}],"acceptNew":false}`。各档分别绑定。未放置 `jinshuju-paid-key` 时使用主动查单，先安装并启动对应商户和表单的定时任务，再允许新单。若改用专用通知，按[自动到账说明](../../backend/README.md#金数据小金商户仅自动到账默认关闭)核对来源、推送语义、金额和去重。停止收款还需要关闭外部表单，旧单继续对账。真实退款须在原渠道操作。

2026-12-28 Windows 实付记录。通过真实短信注册，赠送 100 积分。基础包支付 1 元，自动入账 100 积分一次。分析、自动命名和语音共扣 0.059363 积分，余额 199.940637。三档金数据表单的主题色与桌面主操作色一致，按钮文字为白色。现场付款时间与自动到账时间不能用两列同源的入账时间估算。

上线前的剩余工作按[交付顺序](../../docs/40-deployment/consumer-readiness.md)推进。不要将测试邮箱或预演凭据带入生产。

### 账号访问范围

整账号访问名单 `AUTH_ALLOWLIST` 默认关闭，与新注册策略相互独立。要启用时，在目标的私密配置目录放置 `auth-allowlist.txt`，每行一个完整邮箱或内地手机号，按规范化后的标识精确匹配。通过主机配置同步后重启后端生效，移除文件再同步可恢复开放。名单不进仓库。启用后只开放符合规则的手机与邮箱，旧验证码和既有会话也受检查。已开始的计费与付款可继续结算。

### 新注册策略

`registration_policy` 只有一行，写入目标库后下一次请求生效。邮箱域名填小写完整域名，不带 @，不自动匹配子域。NULL 取消域名限制，空数组暂停邮箱新注册，两者均不影响已有账号登录。按需修改单列，避免覆盖另一项设置。变更前后读回原值和新值。独立自动化在临时库配置自己的收件域。

```sql
SELECT "emailDomains", "singleAccountPerDevice" FROM registration_policy;
-- 在 psql 中将 domains 设为完整的逗号分隔清单
UPDATE registration_policy SET "emailDomains" = string_to_array(:'domains', ',') WHERE id;
```

开启 `"singleAccountPerDevice"` 后，之前未记录设备的会话需重新登录。设备冲突返回 `device_conflict`，缺少设备编号返回 `device_required`，新邮箱域名不匹配返回 `registration_domain`。在 SLS 按请求编号查 `http.request`，用 `auth.signup` 核对注册时赠额是否实际发放。注册规则和首赠限制见[身份与认证会话](../../docs/20-prd-tdd/consumer-identity-sessions.md#注册与设备)。

### 客服解绑

通过登录或账号页的客服链接获取设备编号前 16 位。核对账号归属和设备，订单问题用完整订单号查账。选择对应的 `XENIX_TARGET` 后，在仓库根目录加载 `source infra/consumer/ops/env.sh`，通过 `"$py" infra/consumer/ops/remote.py` 从标准输入执行主机命令。云助手会记录命令和结果，避免在命令里写入凭据。用目标库查询绑定，前缀只用于定位。

```sql
SELECT "accountId", device, "boundAt" FROM login_devices WHERE left(device, 16) = :'prefix';
```

确认是对应工单的绑定后，在主机用应用身份执行以下操作，替换账号、设备摘要、工单号、原因和操作 UUID。同一工单同一次操作重试时复用完全相同的输入，记录返回的 `auditId`。

```sh
systemd-run --quiet --pipe --wait --collect --uid=xenix \
  -p WorkingDirectory=/opt/xenix/current -p EnvironmentFile=/etc/xenix/backend.env \
  /opt/xenix/node/bin/node dist/review.mjs <<'JSON'
{"action":"unbind-device","accountId":"<账号 UUID>","device":"<完整设备摘要>","ticket":"<工单号>","reason":"<原因>","key":"<操作 UUID>"}
JSON
```

解绑只撤销该账号在该设备上的会话，保留其他设备、历史账务和首赠领取记录。下一次成功登录会重新绑定。

## 首次初始化

以下操作由运维人员在新环境单独执行。日常 CD 只运行迁移和应用更新，不运行这些脚本，也不改写运营策略。

**开通前置条件**。Terraform 的覆盖范围见[状态、密钥与证书](#状态密钥与证书)。新环境仍需准备 FC 函数、私网、HTTPS 域名与版本路由。[bootstrap_alias.py](ops/bootstrap_alias.py) 只接管已有函数的单条 `LATEST` 路由或检查已用的目标别名。准备邮件域名、Worker 和 `SERVICE_KEY`，核实短信权限和预算。按目标配置 GitHub 环境和部署身份，准备 JWT 密钥对、网关配置加解密和账本服务凭据。构建时在 `backend/` 执行 `pnpm install --frozen-lockfile` 和 `node scripts/bundle.mjs`，然后回到仓库根目录。

1. 核对 `XENIX_TARGET`，从仓库根目录加载 `. infra/consumer/ops/env.sh`。先准备证书、密钥、Nginx、Node、系统盘上的 PostgreSQL 17 和后端构建。运行 `"$py" infra/consumer/ops/remote.py < infra/consumer/host/prepare.sh`，创建系统用户、数据库与角色。此时已有模型目录所需的 xenix 用户组。再运行 `"$py" infra/consumer/ops/runtime_config.py` 下发路由、上游凭据和价格快照。
2. 执行 `"$py" infra/consumer/ops/host.py`，用加密包首次安装证书、配置与服务。主机健康后再初始化业务。
3. 执行 `"$py" infra/consumer/ops/initialize.py` 预览域名名单、每设备单账号、首赠 100 积分与三档报价。价格来自目标清单的 `pricesFen`，有效期来自[每个商品](initial-products.json)。仅在首次开通时加 `--apply`。注册策略只插入缺失行。管理 API 按目标、项目、版本生成幂等键，相同输入可重试。调整存量策略和商品使用运行时管理流程。
4. 对照输出的三个报价 ID，按 `quoteId` 与 `form` 逐一绑定私有配置 `private/jinshuju.json` 的 `offers`。用主机配置流程下发绑定，核对表单金额和有效期，保持 `acceptNew=false`。不要复制其他环境的报价 ID。
5. 用 `ops/gateway.py` 核对并发布首个网关版本，检查 HTTPS 别名路由。按[查单手册](jinshuju/README.md#交付与恢复)安装读单程序、核对表单权限和常驻会话，再通过主机配置开启 `acceptNew`。
6. 主机初始化还要安装 [Collector](ops/collector.py)（传入脚本固定摘要对应的归档）、[归档与监控任务](ops/install_operations.py)和[云监控规则](ops/monitor_rules.py)。安排数据库重启窗口。迁移后单独发布分析视图和授权。按[上线清单](../../docs/40-deployment/consumer-readiness.md)验证业务、观测与恢复。
