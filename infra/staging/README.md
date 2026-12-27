# 深圳消费版 staging

2026 年 12 月 27 日已上线，供合成账号和受控真实邮箱、手机号验收。尚未开放公众注册、支付或生产资源。测试数据不能进入生产。

| 入口 | 用途 |
| --- | --- |
| [业务健康检查](https://xenix-stg.hadream.ltd/healthz) | ECS 上的 Nginx、Hono、PostgreSQL 17。登录、账户、商品及用量 |
| [网关健康检查](https://xenix-stg-ai.hadream.ltd/healthz) | 深圳 FC 的独立 HTTPS 域名。桌面直接发送对话、工具请求与向量输入 |
| `infra\staging\run-consumer.cmd` | Windows 开发机从源码启动。工作区为仓库的 `.runtime\staging`，禁用遥测导出 |

Windows 的旧测试账号是 `qa@xenix.test`。若需要重新登录，在客户端申请一次验证码后，在已授权的管理 Mac 独立终端执行下列命令。合成账号仅保存最新一条加密挑战，同一时间只登录一个测试账号。取码需要云助手权限和本机私钥。打包的客户端忽略环境变量中的网关地址。

```bash
R="$HOME/.local/state/xenix/terraform/staging"
"$R/venv/bin/python" infra/staging/ops/staging_mail.py
```

真实测试邮箱直接在客户端收取并输入六位验证码，五分钟内有效。真实收件人的验证码不会写入测试信箱。发信域为 `auth-stg.xenix.cn`，仅开通 Email Sending。深圳 ECS 通过 `stg-mailer.xenix.cn` 调用 Cloudflare Worker，双方都限制到获准的单一收件人。Worker 只发固定登录模板，服务密钥与收件地址分别来自本机受限文件 `email-service`、`email-recipient`，对应 Worker secrets 为 `SERVICE_KEY`、`RECIPIENT`。两端须同步更新。不要在请求日志里记录收件人、令牌或验证码。

在 `email/` 执行 `wrangler deploy` 可更新 Worker，保留已上传秘密。首次配置用 `wrangler email sending enable auth-stg.xenix.cn`，再用 `wrangler deploy --secrets-file` 指定仓库外的受限 JSON。诊断投递时按账号在 Cloudflare 的 emailSendingAdaptive 日志核对发送域、时间和状态。delivered 表示收件服务器接收。20:00:31 已确认服务端投递，收件人确认邮件进入收件箱。

验证码接口由 Nginx 覆写单值 `X-Forwarded-For`。Hono 仅在信任本机代理时取其合法地址并记录来源摘要。发送按收件目标加锁，邮箱间隔 30 秒，真实 PNVS 间隔 60 秒，15 分钟最多 5 次。受控短信每天最多尝试 5 次，按北京时间归零。认证挑战不使用 Nginx 的共享 IP 限速。公开开放前要补通道费用熔断及异常发送检测。

## 拓扑和费用

- ECS 位于深圳 E 区，2 核 2 GB，5 Mbps 按流量。20 GiB ESSD Entry 系统盘随主机月付，合计实付 26.86 元。2027 年 1 月 28 日 00:00 北京时间到期，无自动续费。
- 12 月 27 日已将 PostgreSQL 17 迁至系统盘并释放原 20 GiB 按量盘。根盘已用约 3.2 GiB，可用约 16 GiB。每 30 天省约 10.50 元，释放前实际使用的小时仍计费。无年付、RDS、负载均衡器或 NAT 网关。出网、函数、模型、短信和 OSS 另计。系统盘随实例释放，替换主机前先做异机备份和恢复演练。
- 网关为 `xenix-staging-ai`，custom.debian12、x86-64、Node 22.22.3、0.5 核、512 MB、单实例并发 5、函数并发配额 10、最少 0 实例，无保活。Hono 与 OpenAI Node SDK 版本见 backend/pnpm-lock.yaml。上游自动重试关闭。北京百炼 staging 专用密钥可调用 deepseek-v4.1-flash-1214、qwen4-max、text-embedding-v4。保留此前的 qwen-flash 供回退。当前只启用一个百炼账号。
- 两个交换机在 D、E 区。FC 经 VPC 和 TLS 访问 ECS 8789，经服务凭据校验后才能预占、结算和查账。FC 不持有数据库或运营凭据。主机安全组不开放 SSH、数据库或管理端。业务机没有模型密钥。业务与数据库同机，主机故障时不能批准新请求。
- `host/seed.py` 经主机本地管理 API 发布商品和赠额。注册策略 v2 一次赠 100 积分，14 天有效。旧批次不变。商品 credits-100 报价 1,000 分人民币，对应 100 积分，尚未上架。重新部署不会重新赠送积分。后台每 30 秒检查待恢复账务、过期认证记录和订单，FC 不承担定时任务。

### 短信认证

已开通阿里云 PNVS 和控制台同时选择的号码认证。没有套餐，不调用一键登录。实测一条测试短信并通过阿里云校验。应用内登录复用 Xenix 原有的验证码摘要、有效期、重试限制和单次消费校验，PNVS 仅负责投递。签名使用恒创联众，登录注册模板为 100001。SDK 配置禁止回传验证码和自动更换签名重试。应用内未再实发。

主机通过 IMDSv2 取得 XenixStagingSms 角色，只有 dypns:SendSmsVerifyCode 权限。staging 限一个经授权的中国内地测试号码。受限文件 `$R/private/sms-recipient.mac` 保存以当前认证密钥计算的允许号码摘要。轮换认证密钥时须同步重算。手机号、验证码、云密钥均不得写进项目、测试记录和日志。公开注册前另行核对短信预算、限频与用户同意。

## 配置和账务边界

登录会话留在客户端和业务服务之间。业务端在 `GET /v1/me` 返回十分钟有效的专用 JWT。桌面端在到期前 30 秒按需刷新，只把 JWT 发送给独立网关。签名密钥对随部署注入，发布前检查公私钥匹配，独立于热更新配置。签名私钥由业务端持有，网关使用公钥在本地检查 RS256、签发者、受众、账户、会话和有效期。服务凭据独立于用户令牌。账本在预占事务内仍检查会话是否已撤销，避免注销和扣费并发。查询 JWT 在自身过期前仍可能读取同一账号的用量。

网关按请求快照计算预占和实扣。向私网账本提交预占金额、请求标识和公开计价字段。拿到上游用量后，网关直接算出本笔积分，提交凭据、用量和扣款金额。账本验证归属、用量上限与预占上限，保存证据并幂等扣减。断电恢复使用已记录的金额。网关与业务服务均不在账本中记录提示词和输出。注册赠额、充值和退款由账号系统处理，网关不发赠额。

### 在线调整模型和价格

默认路由为 [DeepSeek-V4.1-Flash](https://help.aliyun.com/zh/model-studio/deepseek-v4-1-flash)，另提供 [Qwen4-Max](https://help.aliyun.com/zh/model-studio/qwen4-max)。FC 对这两个路由固定发送 `reasoning_effort=high`。桌面只选择模型。旧客户端仍可发送 `chat` 走默认路由。目录文件仅含允许的展示名，账号服务通过 `GET /v1/me` 返回。先发布目录和密文，再首次启用业务服务的 `GATEWAY_CATALOG_FILE`。

- `chat` 是默认模型，`alternatives` 是其他用户可见模型。任一路由可在 `pool` 添加相同费率的等价线路，每项含 `model`、`baseUrlFile`、`apiKeyFile`。按账号 UUID 稳定分流，不重试可能已计费的请求。第二个百炼账号与 DeepSeek 直连均未配置，不能视为已有故障切换。
- `limits` 来自百炼模型文档。两款模型上下文均为 1,000,000。DeepSeek 输入最多 1,000,000，输出最多 393,216。Qwen4-Max 在思考模式下输入最多 983,616，输出最多 262,144。输入与输出合计须满足上下文窗口。[text-embedding-v4](https://help.aliyun.com/zh/model-studio/embedding) 每批最多 10 条，每条 8,192 Token。路由、价格、限制和账号接口的模型目录一起发布。
- 单次请求不指定输出长度时，网关使用该模型的输出上限。上游按真实分词判定输入长度。预占使用保守估计，实际扣费看上游回执。单账号无固定并发条数，最后一笔可能欠费的请求仍需独占。FC 自行扩缩，`reservedConcurrency` 配置值不能直接当作 QPS。业务超时 600 秒，函数超时与桌面连接读取超时 620 秒。FC 同步请求体最多 32 MiB，缓冲式 JSON 最多 32 MiB，流式按单条事件限制 1 Mi 字符，不再累计整个流的长度。长输出仍可能受连接和执行时间限制。
- DeepSeek 忙时为北京时间工作日周一至周五 09:00–12:00、14:00–18:00，周末和法定节假日按闲时计算。按自然周和 `holidays` 判断，按请求入场时间固定单价。2027 年法定节假日已列入配置，上游公布特殊定价或下一年日历后更新。北京百炼控制台 Qwen4-Max 每百万 Token 的输入、隐式缓存命中和输出单价分别为 10、0.5、30 元。
- 2026-12-27 两款模型均在深圳 FC 完成非流式、SSE、工具调用及防重复扣款验证。Windows 的消费版客户端通过系统 DNS 对两款模型分别完成一次流式会话，合计消耗 0.009792 积分。

修改 [gateway.json](gateway.json) 后在仓库根目录执行下述命令。它只发布配置，无需更新 FC 代码或重启业务端。

```bash
"$HOME/.local/state/xenix/terraform/staging/venv/bin/python" -B infra/staging/ops/runtime_config.py
```

- `chat`、`embedding` 分别指定实际模型、上游地址文件和 API 密钥文件。地址和密钥取自管理机私有目录。新增线路使用 `provider-名称-baseUrl` 和 `provider-名称-apiKey` 文件，名称使用小写字母、数字和短横线。只配经过授权的 HTTPS 接口。改变向量维度或语义还需更新向量配置标识并重新建索引。
- `input`、`cached`、`output` 以人民币元每百万 Token 计价。按上游返回的实际输入、缓存命中与输出分项定价，再乘账户分组倍率和每元 10 积分。统一舍入到百万分之一积分。倍率属于网关，`assignments` 将账号 UUID 映射到 `groups` 的组名，未匹配时用 default。默认倍率为 1.2。使用每次请求的原价格结算。缺少可验证用量则释放预占。
- 初始发布要有本地校验模块 `backend/dist/staging/gateway-pricing.mjs`。脚本先校验配置，再加密并原子替换 VPC 内的密文文件。FC 仅持解密密钥和 JWT 公钥等运行凭据，按请求刷新，最多缓存 10 秒。刷新失败会阻断新推理，避免按旧渠道或旧费率继续服务。回退时用原配置和原凭据重新发布。常规代码发布不会覆盖路由和倍率。
- 已实测同一测试账号的 6 个向量 Token 在倍率 1、2、1 下分别扣 0.000030、0.000060、0.000030 积分。函数部署时间和代码校验值均不变。旧版业务费率只用于本地单进程兼容和历史账务，不参与分离网关的新请求。

## 验收与复测

旧测试价格下的欠额演练。测试账号注册获得 100 积分，13,022 个输入 Token 和 1 个输出 Token 共结算 104.196 积分，余额 −4.196。同一请求重试返回 409，新请求返回 402，余额不变。迁移后再次恢复到同机临时库，账号、流水、已结算数、总扣费、批次余额及欠额均一致。下列首轮测量早于小数计费切换。

以下命令从仓库根目录执行。业务测试使用独立的 `qa+smoke@xenix.test`，真实调用模型，会使用测试积分并产生少量模型和云费用。禁止并行运行登录测试。恢复演练仅在无写入的短窗口执行。

```bash
R="$HOME/.local/state/xenix/terraform/staging"
py="$R/venv/bin/python"
"$py" infra/staging/ops/smoke.py
"$py" infra/staging/ops/latency.py
"$py" infra/staging/ops/remote.py < infra/staging/host/check-restore.sh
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
R="$HOME/.local/state/xenix/terraform/staging"
"$R/venv/bin/python" -B infra/staging/ops/unseal_backup.py \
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
4. 日快照只能退回快照时点。独立加密导出、密钥分开保管、WAL 连续归档和按指定时点恢复仍需在收款前验证。

## staging 发布验收

GitHub 的 Consumer Backend CI 使用 PostgreSQL 17 验证迁移、订单和生成的客户端契约，再发布 7 天有效的 `xenix-staging-services` 制品。CI 不持有云凭据。受信任的管理机在与 CI 一致的干净提交上执行下列命令。默认只校验，传入 `--deploy` 才依次更新测试主机、网关并执行真实模型验收。只允许本仓库的成功运行，核对提交、Git 树、GitHub ZIP 摘要和逐个服务的校验值。不要在未审查的拉取请求上运行有云权限的脚本。密钥和模型路由均不随制品分发。

```bash
R="$HOME/.local/state/xenix/terraform/staging"
"$R/venv/bin/python" -B infra/staging/ops/promote.py "$RUN_ID" --deploy
```

## 排障与运营

`ops/collector.py` 接受校验和匹配的 Linux AMD64 OpenTelemetry Collector 0.167.0 核心版压缩包，安装到同一 staging 主机。只接收回环地址 4318 端口的 OTLP/HTTP，日志按 8 MiB 轮转，最多 3 份历史文件，保留已轮转文件最长 7 天。当前活动文件不会自动按日期删除。云端集中查询与告警尚未接入。

桌面上报应用版本、连接耗时及随机轮次号，网关通过现有私网请求传递状态、版本与耗时。账本服务只上报允许的结构化字段。用户提供的请求编号做 SHA-256 后取前 32 个十六进制字符，在受限目录 `/var/lib/xenix-otel/traces*.jsonl` 查询 traceId。先看预占、网关和结算终态，再查独立账本，不能凭遥测判断扣款成功。采集器不可用时允许丢弃诊断数据，交易不依赖遥测结果。

[只读分析](../../analytics/README.md)使用独立的 `xenixbi` 身份。回填身份 `xenixbackfill` 仅能读取用于修正网关模型名的四列，只能更新 model。2026 年 12 月 28 日从旧费率证据分 20、20、19 条回填，重跑 0 条。日常发布不运行数据回填。

## 重发 staging

使用 Windows 开发机的独立工作目录，按 [backend/README.md](../../backend/README.md) 在临时数据库上执行 `pnpm check` 和 `pnpm test`。从 backend 运行 `node scripts/bundle.mjs`，按 SHA-256 校验并复制 server、migrate、edge 和 gateway-pricing 四个模块到管理机的 `backend/dist/staging/`。迁移文件使用与制品一致的 backend/drizzle。构建产物不入 Git。

管理机需要已登录的阿里云 CLI 和受限状态目录。首次准备 Python 依赖时执行 `uv venv "$R/venv" --python 3.12`，再执行 `uv pip install --python "$R/venv/bin/python" -r infra/staging/ops/requirements.txt`。当前管理机已准备好。

```bash
bash infra/staging/ops/release.sh check
bash infra/staging/ops/release.sh deploy
```

第一条检查环境、私网、路由、系统盘上的 PostgreSQL 目录和本地制品。第二条通过私有 OSS 发送临时加密归档，云助手在主机验证、加锁迁移、切换版本和重启服务，再更新 FC 并执行公网复测。主机采用本地 peer 认证，迁移用户为 xenixowner，运行用户为 xenix。失败时先查当前版本、迁移和账本，保护现有集群目录。仅回退与当前 schema 兼容的应用制品，数据库向前修复。脚本用于已有环境，尚未接入受保护的 CI 部署。

已用同一版本 `45dbe1b3a60b801d` 重发并通过复测。前后账号数保持 7 个，已结算请求由 18 增至 22，与复测四次调用相符。当前发布过程会短暂重启业务进程，未提供蓝绿切换。

## 状态、密钥与证书

- `cloud/` 管理 VPC、交换机、安全组、主机及系统盘、每日快照策略及绑定、恢复公钥与临时制品桶。`dns/` 仅管理 hadream.ltd 下这两条记录。FC 代码、函数运行参数和 TLS 更新由 ops 脚本执行。短信 RAM 角色和单动作策略归 cloud 管理。首次系统初始化、函数和域名创建未完全自动化。
- 管理机运行 `"$py" infra/staging/ops/plan.py` 可只读复核两组 Terraform。脚本按项目分别读取阿里云 CLI 和已有 DNS 凭据，返回码 0 表示无变化，2 表示需要复核。该检查不覆盖 FC 配置。
- 两组本地 Terraform 状态及输入位于管理机 `$R/{cloud,dns}/`。在对应目录带上云身份，使用 `terraform init -backend-config="$R/cloud/backend.hcl"`、`terraform plan -var-file="$R/cloud/inputs.tfvars.json"`。DNS 目录相应替换 cloud 为 dns。不要在没有原状态的工作区直接 apply。变更后将 `terraform output -json` 写入受限的 `$R/cloud/outputs.json`。
- `$R/private/` 只允许管理用户访问，包括服务密钥、验证码解密私钥、恢复凭据、ACME、网关运行时。主机持有归档解封私钥。禁止将秘密写进 Terraform、Git、终端日志或云助手命令。首次安装需有位于根文件系统的 PostgreSQL 17 主集群、Nginx、Node 22.22.3、Python cryptography 和主机独立 RSA 解封密钥。
- 两域名共用证书，首张有效期到 2027 年 3 月 27 日。尚未自动续期。管理机临时加载有权限的腾讯云 DNS 凭据后运行下述命令。签发后用 `ops/host.py` 与 `ops/certificate.py` 分别更新主机和 FC，并复查两域名证书。续期前确保制品与当前部署一致。

```bash
"$R/private/runtime/lego" run --account-id xenix-staging --path "$R/private/tls" \
  --dns tencentcloud --dns.propagation.wait 20s --key-type RSA2048 \
  -d xenix-stg-ai.hadream.ltd -d xenix-stg.hadream.ltd
"$py" infra/staging/ops/host.py
"$py" infra/staging/ops/certificate.py
```

### 金数据小金商户

管理机的 `$R/private/jinshuju.json` 缺省不存在，收款关闭。获准后可在受限目录放置单个配置对象，格式为 `{"merchant":"example-shop","form":"QaPack","quoteId":"<当前报价 UUID>","acceptNew":false}`。标识只允许字母、数字、下划线和连字符。随 staging 后端配置发布，不下发给 FC。首次验收前保持关闭，核对表单固定金额和报价后才允许手动开启商品及新单。暂停收款时保留商户和表单，开关设回 false，平台同时停止表单收款。按[核款说明](../../backend/README.md#金数据小金商户人工核款默认关闭)在受信进程加载服务配置，以 xenix 身份运行 `/opt/xenix/node/bin/node /opt/xenix/current/dist/review.mjs`，订单证据仅经标准输入传递。不得把真实客户支付信息写入 Git 或云助手命令历史。

上线前仍需完成真实手机注册、商业准入、实付退款、实时语音、签名更新包、故障接管、按时点恢复、遥测集中检索和自动部署保护。不要将测试邮箱或 staging 凭据带入生产。
