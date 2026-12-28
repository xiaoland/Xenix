# 深圳消费版 staging

2026 年 12 月 27 日部署。当前供合成账号和受控真实邮箱、手机号使用，预发布商城已开启真实微信收款。尚未开放公众注册，尚未创建生产环境。预发布数据不迁入生产。参见[上线前需要验证的业务后果](../../docs/40-deployment/consumer-readiness.md)。

| 入口 | 用途 |
| --- | --- |
| [业务健康检查](https://xenix-stg.hadream.ltd/healthz) | ECS 上的 Nginx、Hono、PostgreSQL 17。登录、账户、商品及用量 |
| [网关健康检查](https://xenix-stg-ai.hadream.ltd/healthz) | 深圳 FC 的独立 HTTPS 域名。桌面直接发送对话、工具请求、命名、实时语音与向量输入 |
| `infra\consumer\run-consumer.cmd` | 先指定 XENIX_TARGET，再从 Windows 开发机源码启动。工作区为仓库的 `.runtime\staging`，禁用遥测导出 |

Windows 的旧测试账号是 `qa@xenix.test`。若需要重新登录，在客户端申请一次验证码后，在已授权的管理 Mac 独立终端执行下列命令。合成账号仅保存最新一条加密挑战，同一时间只登录一个测试账号。取码需要云助手权限和本机私钥。打包的客户端忽略环境变量中的网关地址。

```bash
. infra/consumer/ops/env.sh
"$py" infra/consumer/ops/test_mail.py
```

真实测试邮箱直接在客户端收取并输入六位验证码，五分钟内有效。真实收件人的验证码不会写入测试信箱。发信域为 `auth-stg.xenix.cn`，仅开通 Email Sending。深圳 ECS 通过 `stg-mailer.xenix.cn` 调用 Cloudflare Worker，双方都限制到获准的单一收件人。Worker 只发固定登录模板，服务密钥与收件地址分别来自本机受限文件 `email-service`、`email-recipient`，对应 Worker secrets 为 `SERVICE_KEY`、`RECIPIENT`。两端须同步更新。不要在请求日志里记录收件人、令牌或验证码。

[邮件流水线](../../.github/workflows/consumer-mail.yml) 在 develop 的邮件或目标配置变更后更新已存在的预演 Worker。先在目标清单配置 `mail` 与 `mailWorker`，核实发信域名，首次开通时从仓库外写入密钥。工作流从清单生成 Wrangler 配置，验证已存在的密钥名称和收件范围，部署后验证匿名请求被拒绝，不发送真实验证码。生产发信域和发件人需要独立配置。诊断投递时按账号在 Cloudflare 的 emailSendingAdaptive 日志核对发送域、时间和状态。delivered 表示收件服务器接收。20:00:31 已确认服务端投递，收件人确认邮件进入收件箱。

验证码接口由 Nginx 覆写单值 `X-Forwarded-For`。Hono 仅在信任本机代理时取其合法地址并记录来源摘要。发送按收件目标加锁，邮箱间隔 30 秒，真实 PNVS 间隔 60 秒，15 分钟最多 5 次。受控短信每天最多尝试 5 次，按北京时间归零。认证挑战不使用 Nginx 的共享 IP 限速。公开开放前要补通道费用熔断及异常发送检测。

## 拓扑和费用

- ECS 位于深圳 E 区，2 核 2 GB，5 Mbps 按流量。20 GiB ESSD Entry 系统盘随主机月付，合计实付 26.86 元。2027 年 1 月 28 日 00:00 北京时间到期，无自动续费。
- 12 月 27 日已将 PostgreSQL 17 迁至系统盘并释放原 20 GiB 按量盘。根盘已用约 3.2 GiB，可用约 16 GiB。每 30 天省约 10.50 元，释放前实际使用的小时仍计费。无年付、RDS、负载均衡器或 NAT 网关。出网、函数、模型、短信和 OSS 另计。系统盘随实例释放，替换主机前先做异机备份和恢复演练。
- 深圳按需 FC `xenix-staging-ai` 使用 custom.debian12、x86-64、Node 22.22.3、0.5 核、512 MB、单实例并发 5、函数并发配额 10、最少 0 实例。每个实例按需启动 [Agentgateway 1.8.1](https://github.com/agentgateway/agentgateway/releases/tag/v1.8.1) 官方二进制，部署前核对 SHA-256，仅监听本机。Agentgateway 执行文本模型和向量模型路由、协议转发与故障切换。Xenix 的 Hono 入口处理桌面协议、JWT、准入、计价和账本回执，语音单独适配百炼 WebSocket。
- 两个交换机在 D、E 区。FC 经 VPC 和 TLS 访问 ECS 8789，经服务凭据校验后才能预扣、结算和查账。FC 不持有数据库或运营凭据。主机安全组不开放 SSH、数据库或管理端。业务端持有用于余额查询的 DeepSeek staging 密钥，以及用于筛选账单的百炼密钥 ID。业务与数据库同机，主机故障时不能批准新请求。
- `host/seed.py` 经主机本地管理 API 发布商品和赠额。注册策略 v2 一次赠 100 积分，14 天有效。旧批次不变。初始种子只含未上架的基础包，后续通过管理 API 发布的三档报价见[预发布商城](jinshuju/README.md)。重新部署不会重新赠送积分。后台每 30 秒检查待恢复账务、过期认证记录和订单。同一后端进程定时采集模型成本与余额。

### 短信认证

已开通阿里云 PNVS 和控制台同时选择的号码认证。没有套餐，不调用一键登录。实测一条测试短信并通过阿里云校验。应用内登录复用 Xenix 原有的验证码摘要、有效期、重试限制和单次消费校验，PNVS 仅负责投递。签名使用恒创联众，登录注册模板为 100001。SDK 配置禁止回传验证码和自动更换签名重试。应用内未再实发。

主机通过 IMDSv2 取得 XenixStagingSms 角色，只授予 `dypns:SendSmsVerifyCode` 与 `modelstudio:GetBillingOverview`。staging 限一个经授权的中国内地测试号码。受限文件 `$R/private/sms-recipient.mac` 保存以当前认证密钥计算的允许号码摘要。轮换认证密钥时须同步重算。手机号、验证码、云密钥均不得写进项目、测试记录和日志。公开注册前另行核对短信预算、限频与用户同意。

## 配置和账务边界

登录会话留在客户端和业务服务之间。业务端在 `GET /v1/me` 返回 30 分钟有效的专用 JWT。桌面端在到期前 30 秒按需刷新，只把 JWT 发送给独立网关。签名密钥对随部署注入，发布前检查公私钥匹配，独立于热更新配置。签名私钥由业务端持有，网关使用公钥在本地检查 RS256、签发者、受众、账户、会话和有效期。服务凭据独立于用户令牌。账本在预占事务内仍检查会话是否已撤销，避免注销和扣费并发。查询 JWT 在自身过期前仍可能读取同一账号的用量。

网关按请求快照计算预扣和实扣。向私网账本提交预扣金额、请求标识和公开计价字段。拿到上游用量后，网关直接算出本笔积分，提交凭据、用量和扣款金额。账本验证归属、用量上限与预算上限，保存证据并幂等扣减。断电恢复使用已记录的金额。网关与业务服务均不在账本中记录提示词和输出。注册赠额、充值和退款由账号系统处理，网关不发赠额。

### 在线调整模型和价格

默认路由为 [DeepSeek-V4.1-Flash](https://help.aliyun.com/zh/model-studio/deepseek-v4-1-flash)，另提供 [Qwen4-Max](https://help.aliyun.com/zh/model-studio/qwen4-max)。桌面对普通对话发送 `reasoning_effort=high`，不显示调节控件。网关不强制覆写该值。旧客户端仍可发送 `chat` 走默认路由。目录文件仅含允许的展示名，账号服务通过 `GET /v1/me` 返回。先发布目录和密文，再首次启用业务服务的 `GATEWAY_CATALOG_FILE`。

- `chat` 为默认路由，`alternatives` 为其他可见模型。模型目录由运行时配置下发，桌面只允许选已公布的名称。兼容新名称的客户端须先更新。DeepSeek 主线路为北京百炼，备用线路为 DeepSeek 官方。相同费率的等价线路按 `pool` 顺序切换。主线路明确返回 429 时可重试一次，暂停该线路 8 秒。连接中断或响应丢失不会重发模型请求。
- `title` 使用 Qwen Flash，非流式，关闭思考，独立计费用量，不在对话模型列表中显示。输入超过 128,000 和 256,000 Token 时按各自价格档位计算。语音 `transcription` 使用 qwen-audio-3.0-asr-flash-streaming，按服务端返回的累计时长计算，每秒 0.00033 元，默认倍率下每秒 0.003960 积分。明确结束却无可用秒数时退回预扣。
- `limits` 来自百炼模型文档。两款模型上下文均为 1,000,000。DeepSeek 输入最多 1,000,000，输出最多 393,216。Qwen4-Max 在思考模式下输入最多 983,616，输出最多 262,144。输入与输出合计须满足上下文窗口。[text-embedding-v4](https://help.aliyun.com/zh/model-studio/embedding) 每批最多 10 条，每条 8,192 Token。路由、价格、限制和账号接口的模型目录一起发布。
- 单次请求不指定输出长度时，网关不添加输出长度参数。上游按真实分词判定输入长度。网关使用本地 o200k_base 估算文字输入或按一秒语音发起预扣。按可用余额并发准入。模型最大预算仅作回执校验。FC 自行扩缩，`reservedConcurrency` 配置值不能直接当作 QPS。业务超时 600 秒，函数超时与桌面连接读取超时 620 秒。FC 同步请求体最多 32 MiB，缓冲式 JSON 最多 32 MiB，流式按单条事件限制 1 Mi 字符，不再累计整个流的长度。长输出仍可能受连接和执行时间限制。
- DeepSeek 忙时为北京时间工作日周一至周五 09:00–12:00、14:00–18:00，周末和法定节假日按闲时计算。按自然周和 `holidays` 判断，按请求入场时间固定单价。2027 年法定节假日已列入配置，上游公布特殊定价或下一年日历后更新。北京百炼控制台 Qwen4-Max 每百万 Token 的输入、隐式缓存命中和输出单价分别为 10、0.5、30 元。
- 2026-12-27 两款模型均在深圳 FC 完成非流式、SSE、工具调用及防重复扣款验证。Windows 的消费版客户端通过系统 DNS 对两款模型分别完成一次流式会话，合计消耗 0.009792 积分。

修改 [gateway.json](gateway.json) 后在仓库根目录执行下述命令。它只发布配置，无需更新 FC 代码或重启业务端。

```bash
. infra/consumer/ops/env.sh
"$py" -B infra/consumer/ops/runtime_config.py
```

- 模型、上游地址文件和 API 密钥文件通过各自路由配置。普通地址和密钥引用 `$R/private/` 下的文件，新增线路用 `provider-名称-baseUrl` 和 `provider-名称-apiKey`。DeepSeek 密钥引用 `~/.local/state/xenix/providers/deepseek/xenix-staging`。更换供应商密钥后通过 `host.py` 更新后端查询凭据，更新路由和价格无需重发网关。改变向量维度或语义还需更新向量配置标识并重新建索引。
- `input`、`cached`、`output` 以人民币元每百万 Token 计价。按上游返回的实际输入、缓存命中与输出分项定价，再乘账户分组倍率和每元 10 积分。统一舍入到百万分之一积分。倍率属于网关，`assignments` 将账号 UUID 映射到 `groups` 的组名，未匹配时用 default。默认倍率为 1.2。使用每次请求的原价格结算。有有效文本或向量输出但缺少用量时单列估算结算。明确失败退回预扣。网关异常退出且没有结算决定时只保留原预扣额。
- `prechargeMultiplier` 只影响预扣，默认 1，和默认商业倍率 1.2 独立。`trustAboveCredits` 按积分配置，0 表示关闭免预扣。大于 0 时，可用余额超过门槛且能覆盖预扣的账号免预扣，正常完成仍按用量计费。相关规则见[钱包与账本](../../docs/20-prd-tdd/consumer-wallet-ledger.md)。
- 初始发布要有本地校验模块 `backend/dist/services/gateway-pricing.mjs`。脚本先校验配置，再加密并原子替换 VPC 内的密文文件。FC 仅持解密密钥和 JWT 公钥等运行凭据，按请求刷新，最多缓存 10 秒。刷新失败会阻断新推理，避免按旧渠道或旧费率继续服务。回退时用原配置和原凭据重新发布。更新配置后，新请求切换到新进程，在途请求保留原快照。日常 CI 部署不重发配置。只有显式执行灾难恢复时才会重发仓库中的配置，恢复前需核对运行中的配置版本。
- 已实测同一测试账号的 6 个向量 Token 在倍率 1、2、1 下分别扣 0.000030、0.000060、0.000030 积分。函数部署时间和代码校验值均不变。旧版业务费率只用于本地单进程兼容和历史账务，不参与分离网关的新请求。

### 成本与余额核对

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

以下命令从仓库根目录执行。业务测试使用独立的 `qa+smoke@xenix.test`，真实调用模型，会使用测试积分并产生少量模型和云费用。禁止并行运行登录测试。恢复演练仅在无写入的短窗口执行。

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

迁移前在主机内存盘用 `pg_dump -Fc` 导出数据库，另导出无密码角色。打包后用 AES-256-GCM 加密，临时密钥由管理机 RSA 公钥封装，经私有 OSS 中转至管理 Mac 后删除中转对象。密钥与备份分目录保存，仍在同一台管理机。下列命令只在新目录解密，需在受限环境中运行，验收后清理明文。只在独立数据库上使用 pg_restore。角色文件不含密码。这份独立逻辑备份保留在管理机，尚未定时导出或启用 WAL 归档。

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
4. 日快照只能退回快照时点。应评估如何恢复快照之后的收款记录及账号映射。WAL 连续归档是可选方案，当前未启用。

## 自动发布到 staging

[Consumer Backend CI](../../.github/workflows/consumer-backend-ci.yml) 在 `develop` 收到后端、分析 SQL、部署目录或该工作流的变更时运行。普通 PR 只执行检查。构建任务用 PostgreSQL 17 验证正向迁移、订单、积分和客户端契约，生成保存 7 天的 `xenix-services`。生产发布保持关闭，只有显式启用后，主线版本变更才会触发相应组件。

仓库变量 `CONSUMER_REHEARSAL_TARGET`、`CONSUMER_RELEASE_TARGET` 分别保存对应清单的 `jq -c '{name,githubEnvironment}'` 输出。前者用于日常构建和预演，后者只用于已启用的正式发布。设置目标与启用生产发布是两个独立操作。

1. GitHub 的 `staging` 环境仅允许 `develop` 分支。串行部署任务用 OIDC 换取 30 分钟的阿里云身份。环境变量 `DEPLOY_PROVIDER`、`DEPLOY_ROLE`、`DEPLOY_BUCKET`、`DEPLOY_COMMAND`、`DEPLOY_INSTANCE` 取自 [Terraform](cloud/deploy.tf) 的 `deployment` 输出。更换云助手命令后需同步命令 ID。
2. [部署程序](ops/deploy_ci.py) 校验同一次运行的制品 ID、提交、Git 树、压缩包和逐文件摘要。通过私有 OSS 临时交付代码，云助手在现有 ECS 上运行迁移、切换应用和已安装的查单程序，随后更新现有 FC 的代码。业务进程会短暂重启。不会替换登录状态、密钥、模型配置、FC 规格或执行数据回填。
3. 通过两个公网入口检查健康状态、响应头 `X-Xenix-Revision` 与提交前 16 位一致、匿名请求返回 401。主机安装失败会尝试本地回退。若更新后探测失败，流水线尝试恢复已切换的应用和网关。数据库只做正向迁移，迁移需要兼容上一版应用。

需要重试时，从 GitHub Actions 重跑失败的任务。已有新提交时对最新 `develop` 运行整个工作流。若主机回执丢失，先比对公网版本和云助手执行结果。不要根据超时推断主机没有切换。不要在日志或工单里粘贴签名 URL 或访问凭据。

## 排障与运营

`ops/collector.py` 接受校验和匹配的 Linux AMD64 OpenTelemetry Collector 0.167.0 核心版压缩包，安装到同一 staging 主机。只接收回环地址 4318 端口的 OTLP/HTTP，日志按 8 MiB 轮转，最多 3 份历史文件，保留已轮转文件最长 7 天。当前活动文件不会自动按日期删除。云端集中查询与告警尚未接入。

桌面上报应用版本、连接耗时及随机轮次号，网关通过现有私网请求传递状态、版本与耗时。账本服务只上报允许的结构化字段。用户提供的请求编号做 SHA-256 后取前 32 个十六进制字符，在受限目录 `/var/lib/xenix-otel/traces*.jsonl` 查询 traceId。先看预占、网关和结算终态，再查独立账本，不能凭遥测判断扣款成功。采集器不可用时允许丢弃诊断数据，交易不依赖遥测结果。

[只读分析](../../analytics/README.md)使用独立的 `xenixbi` 身份。回填身份 `xenixbackfill` 仅能读取用于修正网关模型名的四列，只能更新 model。2026 年 12 月 28 日从旧费率证据分 20、20、19 条回填，重跑 0 条。日常发布不运行数据回填。

## 灾难恢复与配置重建

日常发布无需管理机。重建已有 staging 环境中的服务、凭据和路由时，先核对 Terraform 输出、运行配置、数据库备份及已验证的 `develop` 提交。使用该提交的干净检出和成功运行 ID。

在仓库根目录先用 `export XENIX_TARGET=staging` 指定本次操作的目标，再执行 `. infra/consumer/ops/env.sh`。私钥、证书、备份和 Terraform 状态保存在 `XENIX_DEPLOY_STATE`，默认位于用户主目录的 `.local/state/xenix/terraform/staging`。Node、lego、虚拟环境、uv 缓存和构建临时文件在 `XENIX_DEPLOY_TOOLS`。macOS 外置工作盘默认共用该卷下的 `.dev-cache/xenix/staging`，其他环境需显式指定工具路径。管理机需要已登录的阿里云 CLI。首次准备 Python 依赖时执行 `uv venv "$tools/venv" --python 3.12`，再执行 `uv pip install --python "$py" -r infra/consumer/ops/requirements.txt`。当前管理机已准备好。

```bash
"$py" -B infra/consumer/ops/promote.py "$RUN_ID"
```

默认仅校验制品、私网、路由、系统盘上的 PostgreSQL 和本地恢复材料。确认需要恢复时才追加 `--provision`，会重新安装应用、FC、密钥与运行配置并调用真实模型复查。该命令不还原数据库和支付浏览器登录态。主机采用本地 peer 认证，迁移用户为 xenixowner，运行用户为 xenix。

## 状态、密钥与证书

- `cloud/` 管理 VPC、交换机、安全组、主机及系统盘、每日快照策略及绑定、恢复公钥与临时制品桶。`dns/` 仅管理 hadream.ltd 下这两条记录。FC 代码、函数运行参数和 TLS 更新由 ops 脚本执行。ECS 实例角色及短信、百炼账单策略归 cloud 管理。首次系统初始化、函数和域名创建未完全自动化。
- 管理机运行 `"$py" infra/consumer/ops/plan.py` 可只读复核两组 Terraform。脚本按项目分别读取阿里云 CLI 和已有 DNS 凭据，返回码 0 表示无变化，2 表示需要复核。该检查不覆盖 FC 配置。
- 两组本地 Terraform 状态及输入位于管理机 `$R/{cloud,dns}/`。在对应目录带上云身份，使用 `terraform init -backend-config="$R/cloud/backend.hcl"`、`terraform plan -var-file="$R/cloud/inputs.tfvars.json"`。DNS 目录相应替换 cloud 为 dns。不要在没有原状态的工作区直接 apply。变更后将 `terraform output -json` 写入受限的 `$R/cloud/outputs.json`。
- `$R/private/` 只允许管理用户访问，包括服务密钥、验证码解密私钥、恢复凭据、ACME。网关运行时和 lego 存在 `$tools/runtime/`。主机持有归档解封私钥。禁止将秘密写进 Terraform、Git、终端日志或云助手命令。首次安装需有位于根文件系统的 PostgreSQL 17 主集群、Nginx、Node 22.22.3、Python cryptography 和主机独立 RSA 解封密钥。
- 两域名共用证书，首张有效期到 2027 年 3 月 27 日。尚未自动续期。管理机临时加载有权限的腾讯云 DNS 凭据后运行下述命令。签发后用 `ops/host.py` 与 `ops/certificate.py` 分别更新主机和 FC，并复查两域名证书。续期前确保制品与当前部署一致。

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
