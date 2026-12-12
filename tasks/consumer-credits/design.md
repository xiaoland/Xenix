# 消费版账号、积分与商品实施设计

本文给出当前文档阶段的实施草案。产品承诺归 [PRD](../../docs/10-prd/README.md#消费版规则与范围)，托管授权归 [ADR 0010](../../docs/20-prd-tdd/adr/0010-hosted-consumer-commerce-and-gateway.md)，跨单元语义归 [Product TDD](../../docs/20-prd-tdd/README.md#contract-routes)。以下表、字段和 HTTP 绑定用于后端与客户端并行，实施后由后端 Schema、迁移、响应验证和契约测试持有机械细节，运行环境归 [部署文档](../../docs/40-deployment/product-editions.md#consumer-service-rollout)。未定策略见 [待决问题](open-questions.md)。

## 数据模型草案

托管业务 ID 使用不透明标识，并与本地 SQLite ID 分域。金额用货币最小面额整数，积分用固定最小单位整数，时间以 UTC 瞬间保存。下列逻辑表可以适度合并，需保留每个唯一性约束、原子边界和查询形状。

| 表或投影 | 关键列 | 约束与索引 |
| --- | --- | --- |
| `accounts`、`identities` | 账号 ID、状态、合并去向，身份类型、命名空间、规范化主体、账号 ID、验证时间。 | 活跃身份 `(kind, namespace, subject)` 唯一，按账号查身份。合并来源保留且禁止登录，审计同时引用源和目标账号。 |
| `auth_challenges`、`sessions` | 挑战 ID、用途、主体、发起账号或会话、摘要、过期时间、尝试次数、消费时间。会话 ID、账号 ID、令牌摘要、创建、过期与撤销时间。 | `state` 和令牌摘要各自唯一，按摘要或挑战定位，按账号和有效期列会话，按过期时间清理。挑战消费、绑定与签发走事务，微信授权码及验证码原文无落库。 |
| `wallets`、`credit_lots` | 账号 ID、批次 ID、来源类型与引用、发放量、生效/到期时间、可处置量、占用量、退款冻结量。 | 一个账号一个钱包。按账号加锁，涉及多个账号时按稳定 ID 顺序锁定。来源及授予项唯一。余额量非负，按账号、生效状态及到期顺序检索可用批次，按到期时间扫描。 |
| `wallet_commands`、`credit_ledger` | 命令范围、引用、语义参数与结果关联。条目 ID、命令引用、账务动作、账号 ID、批次 ID、数量、关联订单/请求/退款及入账时间。 | 只追加，按操作范围和引用注册唯一命令，再按命令、动作与批次约束分录唯一。按账号和顺序分页，按来源可回溯。 |
| `model_rates`、`credit_grant_policies` | 模型协议别名、操作、版本、有效起日、输入/输出费率。免费计划代码、版本、额度、有效期。 | 版本不可覆盖，同一计价范围同一时刻只有一个生效版本。按范围和生效时间查当前配置。 |
| `ai_requests`、`ai_reservation_allocations` | 账号 ID、请求 ID、操作、费率版本、预算、状态、处理所有权和截止时间、可结算用量证据与终结时间。分配引用批次及顺位。 | `(account_id, request_id)` 唯一，同一请求只终结一次。按状态与截止时间扫描，分配按请求及批次唯一。账号+终结时间索引用于查询用量，记录限于结构化元数据。 |
| `products`、`product_quotes` | 稳定商品 ID、类型、套餐族，版本、价格币种、金额、积分与有效期、权益、可用时间。 | 商品版本唯一，报价版本发布后不可改，按上下架状态和有效期列表。 |
| `orders`、`payments` | 账号 ID、下单键、商户单号、状态、报价及条款快照、支付截止时间、履约时间。支付渠道、商户范围、渠道交易号及有效期内的付款动作。 | `(account_id, checkout_key)`、商户范围内单号、商户范围内渠道交易号分别唯一。按账号和创建时间分页，按状态及下一处理时间补查。 |
| `payment_events`、`refunds` | 验证后的事件 ID、规范化证据、接纳时间、处理状态。订单 ID、请求键、商户退款单号、渠道退款 ID、金额、状态及失败原因。 | 渠道商户范围内事件与渠道退款 ID 唯一，商户退款单号唯一，同一订单最多一笔进行中或成功的首发全额退款。按状态及下一处理时间补查、对账。 |
| `plan_periods`、`entitlement_grants` | 账号、套餐族、订单、服务期、状态。权益键、来源、生效、撤销。 | 一个订单只履约一次。同账号同套餐族的未撤回服务期不可重叠，用同一账号事务锁确定排期。按账号、能力和有效期查权益。 |
| `operations_audit`、`reconciliation_items` | 操作者、动作引用、对象、前后状态、原因、时间；渠道、账单日期、差异类型、支付或退款引用、处理状态。 | 合并、配置发布、退款与人工冲正可追溯。按差异引用去重，按时间和待办状态定位。 |

## HTTP API 草案

除适配器回调外，业务响应均为 JSON 或约定的 SSE，空成功用 204。个人响应设 `Cache-Control: no-store`。错误采用 `error.code`、安全的 `message` 与请求关联 ID，限流返回 `Retry-After`。路径中的账务和订单对象按所有者确认，越权查询按不存在处理。后端裁决会话和订单权限。

| 方法与路径 | 鉴权 | 请求与响应要点 | 需区分的业务错误 |
| --- | --- | --- | --- |
| `GET /healthz` | 部署探测 | 返回进程及迁移后数据库是否就绪，外部能力通过各自的响应检测。 | `503 service_unavailable` |
| `POST /v1/auth/challenges` | 登录公开，绑定/重新验证须有效会话 | 类型、用途、邮箱或手机，按需提供邀请信息。重新验证指定已绑定身份以及解绑、撤销或合并的作用对象。返回挑战 ID、截止时间、重发时间。微信另返回授权入口和发起端短期领取凭据。 | `400 invalid_request`、`401 session_invalid`、`429 rate_limited`、`503 delivery_unavailable` |
| `POST /v1/auth/challenges/{id}/verify` | 登录用挑战与验证码或微信领取凭据，绑定等操作另用原会话 | 邮箱/短信提交验证码，微信轮询。未完成返回 202，完成登录返回令牌和有效期，绑定返回身份结果，重新验证返回单次用途凭据。 | `401 invalid_proof`、`403 signup_restricted`、`409 identity_conflict`、`410 challenge_expired`、`429 rate_limited`、`503 identity_provider_unavailable` |
| `GET /v1/auth/wechat/callback` | 一次性 `state` 与授权码，由服务端向微信验证 | 更新发起的挑战结果，浏览器得到简短安全结束页，无会话令牌。 | `400 invalid_callback`、`410 challenge_expired`、`503 identity_provider_unavailable` |
| `GET /v1/me`、`GET /v1/me/identities` | 用户会话 | 前者返回账号摘要、权益与网关能力，后者列出身份类型、遮罩标识和稳定身份 ID。 | `401 session_invalid` |
| `DELETE /v1/me/identities/{id}` | 用户会话及近期证明 | 确认目标身份，完成解绑后返回 204。 | `401 session_invalid`、`403 reauth_required`、`404 not_found`、`409 last_identity` |
| `GET /v1/auth/sessions`、`DELETE /v1/auth/session`、`DELETE /v1/auth/sessions/{id}`、`DELETE /v1/auth/sessions` | 用户会话，撤销其他/全部会话需近期证明 | 列出设备会话及有效期，或分别撤销当前、指定或全部会话。撤销返回 204。 | `401 session_invalid`、`403 reauth_required`、`404 not_found` |
| `GET /v1/wallet`、`GET /v1/wallet/entries`、`GET /v1/usage` | 用户会话 | 返回可用余额、分桶及最近到期，或以游标分页的积分流水和模型用量。用量只提供操作、时间、别名、token 数、扣减、状态与请求 ID。 | `400 invalid_cursor`、`401 session_invalid` |
| `GET /v1/catalog` | 公开 | 返回当前可购买的商品、报价标识、价格、积分、有效期、权益和可用支付渠道。 | `503 catalog_unavailable` |
| `POST /v1/orders` | 用户会话 | 提交报价 ID、支付渠道和 `Idempotency-Key`，返回订单 ID、状态、条款和支付动作。渠道结果暂未知时返回已创建订单及处理中状态。 | `401 session_invalid`、`409 quote_changed`、`409 idempotency_conflict`、`422 channel_unavailable` |
| `GET /v1/orders`、`GET /v1/orders/{id}` | 用户会话 | 游标列表或详情，返回付款动作可用性、订单、履约、退款进度。 | `401 session_invalid`、`404 not_found` |
| `POST /v1/orders/{id}/close` | 用户会话 | 请求取消待付订单，返回当前或 `closing` 状态。后端在支付竞态中保留资金事实。 | `401 session_invalid`、`404 not_found`、`409 order_state_conflict` |
| `POST /v1/payments/webhooks/{provider}` | 渠道签名 | 原始请求体及签名头，按渠道协议确认已耐久接纳事件。 | 渠道协议失败应答，应用诊断映射 `invalid_signature` 或 `event_store_unavailable`。 |
| `POST /v1/chat/completions`、`POST /v1/embeddings` | 用户会话 | 兼容请求与固定模型别名，`X-Request-ID` 关联同一次尝试，返回兼容 JSON、SSE 或向量。 | `400 invalid_request`、`401 session_invalid`、`402 insufficient_credits`、`409 request_already_accepted`、`413 request_too_large`、`429 rate_limited`、`502 model_failed`、`503 model_unavailable` |
| `GET /v1/ai/requests/{requestId}` | 用户会话 | 返回 `reserved`、`settled` 或 `released`，最小账务状态及实际扣费。 | `401 session_invalid`、`404 not_found` |
| `PUT /v1/admin/catalog/products/{id}`、`POST /v1/admin/catalog/products/{id}/quotes`、`POST /v1/admin/model-rates`、`POST /v1/admin/credit-grant-policies` | 独立运营权限 | 保存商品发布状态或创建价格、费率和额度的新版本，带生效时间、审计引用与重复请求保护。 | `403 forbidden`、`409 version_conflict`、`422 invalid_policy` |
| `POST /v1/admin/orders/{id}/refunds`、`GET /v1/admin/reconciliation`、`POST /v1/admin/reconciliation/{id}/retry` | 独立运营权限 | 退款以 `Idempotency-Key` 和理由发起，返回退款单与处理状态。差异可列表和重试原操作，保留审计。 | `403 forbidden`、`404 not_found`、`409 state_conflict`、`422 refund_ineligible` |
| `POST /v1/admin/account-merges` | 独立运营权限，双方近期单次证明 | 提交源与目标账号、双方用途绑定的证明、确认与审计原因。返回保留账号和已撤销会话结果。 | `403 forbidden`、`409 merge_ineligible`、`422 invalid_proof` |

身份解绑以 `DELETE` 作为实际写入。解绑与合并的 `verify` 返回绑定用途和目标的单次证明，签发证明本身不修改账号。订单和网关重查一般返回 200。网关已经发出 SSE 响应头后，错误用稳定的流内错误或中断表示，HTTP 状态无法回改。测试 double 的控制接口为隔离测试夹具，客户端业务路径不依赖该接口。

## 改造前的差距

| 当前行为与证据 | 对目标契约的差距 |
| --- | --- |
| 邮箱、密码摘要和整数余额内嵌账号。注册按邀请码配置控制，密码登录签发固定时长的摘要会话，退出删除当前会话。 [账号逻辑](../../backend/src/accounts.ts) [初始迁移](../../backend/drizzle/0000_modern_the_hand.sql) | 邮箱未通过一次性验证码验证。缺少多身份、证明、绑定合并、独立设备撤销和会话列表。 |
| 注册和 Stripe 发放用引用去重，余额更新和流水同事务。模型调用在余额充足时立即扣 1 分，转发前期失败追加退款。 [账务逻辑](../../backend/src/accounts.ts) [网关入口](../../backend/src/app.ts) | 已有事务与去重可复用。缺少积分批次、有效期、费率快照、真实暂扣、终结状态、可查询用量与进程崩溃恢复。 |
| 上游地址、凭据与模型由后端配置。成功 HTTP 响应体直接透传，调用引用由后端随机生成。 [网关入口](../../backend/src/app.ts) [现有配置](../../backend/src/config.ts) | 对话及嵌入路由可延用。缺少客户端请求 ID、公开状态查询、最终用量核验及流断后结算。当前未发现网关逻辑把对话写入数据库，部署层仍需验证代理和跟踪配置。 |
| Stripe 按环境的 Price ID 和发放额度配置创建 Checkout，回调直接发放积分或同步订阅。 [现有 Stripe 实现](../../backend/src/billing.ts) [现有 Schema](../../backend/src/schema.ts) | 缺少商品与报价快照、Xenix 订单和退款状态、Native 渠道、统一适配器、对账与运营配置 API。Stripe 历史状态需要先盘点，不能假定已有订单快照可用。 |
| 桌面以邮箱密码和邀请表单登录，内存保存会话，显示 Xenix 名称并打开 Stripe 地址。消费设置隐藏 AI 和会话标签及嵌入卡，仍装配编辑器、手动 OCR 和 ML Workers。 [桌面账号](../../src/xenix/ui/consumer_account.py) [托管配置](../../src/xenix/consumer.py) [设置装配](../../src/xenix/ui/settings/dialog.py) | 要接入三种登录、交易和用量，按消费入口阻断非消费设置，改用自动 OCR 与独立的任务中心进度。 |
| 官网 Worker 验证并保存下载联系人，按版本返回下载配置。 [官网 Worker](../../website/src/worker/index.ts) | 这是下载采集流程。官网维持下载流程，下载联系人不可作为身份、订单、权益或额度的依据。 |
| 基线服务测试覆盖邀请码、扣一分、响应前失败返还、并发余额保护和当前会话撤销。 [后端测试](../../backend/tests/consumer.test.mjs) | 新的边界需覆盖时序、恢复和重复通知，原用例不能作为真实渠道或最终计量的验收证据。 |

## 迁移与切换

- 实施先盘点预览和生产是否存在需保留的账号、可用余额、未结订单或活跃 Stripe 订阅。纯隔离开发实例可以通过新迁移从空库验收。需保留的实例先备份，盘点后再确定切换窗口和兼容范围。
- 保留已使用的账号主键、历史流水及外部交易引用。旧邮箱密码记录不构成已验证邮箱，旧账号认领需要新邮箱证明并结合旧凭据或经核准的支持核验。新方案上线时使不符合新要求的会话重新验证。
- 旧余额按已审核的切换规则产生带来源引用的期初批次，校验每账号迁移前后的可用额度及账本总量。旧扣减没有批次信息，禁止重造历史分配或自行设到期日。旧 Stripe 交付先补查尚可到达的事件与有效权益。若有历史交易，保留相应渠道对账与回调入口直到完成迁移验收并可解释每笔差异。
- 待新端点稳定后切换桌面客户端，并明确旧客户端最低兼容版本。若已有外部用户，先决定并验证过渡协议再删除密码入点与 Stripe 结账入口，避免旧会话继续绕过新准入。兼容和数据库恢复策略按 [部署](../../docs/40-deployment/product-editions.md#consumer-service-rollout) 演练。

## 工作拆分与汇合

| 阶段 | 所有者与写入边界 | 结果及依赖 |
| --- | --- | --- |
| 1 文档与契约 | 本任务的 PRD、ADR、Product TDD、部署和任务文件。 | 完成契约评审。后端和桌面以共同状态名、响应语义和固定错误码为起点，未决策略通过配置或受控测试样例留出。 |
| 2 后端 | 后端线独占 `backend/` 的接口、Schema、迁移与测试，负责运营 API、边界 fixture 和契约版本。 | 先接身份及会话与兼容的模型协议，再接钱包、商品履约、渠道和网关终结。提供含成功、过期、余额不足、关闭、退款和错误 SSE 的小型接口样例。WSL PostgreSQL 仅使用专用环境。 |
| 3 桌面 | 桌面线负责 `src/xenix/` 消费版装配和测试，可按阶段 1 契约对 mock HTTP 开工。 | 登录与绑定、凭据处理、订单二维码和钱包投影、设置精简、离线与自动 OCR 各走本机入口。共享组件的变更由桌面线保持原有发行行为，避免与后端共改。 |
| 4 接口集成 | 后端导出桌面公开契约，生成客户端请求与响应类型。 | 在 CI 校验可重现性，用 HTTP 样例和隔离服务复核客户端行为。 |
| 5 联调与验收 | 后端线维护接口样例和部署，桌面维护消费旅程。 | 用隔离后端验证桌面登录、购买、到账、扣费及重新登录后的投影，再验证异常和恢复。真实渠道具备资质后补做各渠道测试，发布前核对迁移和隐私。 |

接口字段的同步变更由后端提供一份可执行约束和最小样例，桌面从同一版本生成接口。需要改变业务含义时先回到对应 Product TDD，避免从任一客户端的 mock 倒推出共享规则。

## 实现验收标准

- 同一个已验证身份在不同客户端会话登录，看到相同账号 ID、余额、订单及权益。复用证明、身份冲突和并发注册只有预期效果。撤销后新网关请求被拒绝，离线仍可打开原工作区。
- 支付 double 扫码后，以已验证通知或主动查询推进到可见的 `fulfilled`，同一款项只增一次积分。覆盖回调验签失败、创建超时、关单与付款竞态、重复回调、退款冻结、进程重启、平台账单及 Xenix 履约三方可核对。
- 费率版本切换和最早到期并发预占按同一批次规则收敛。模拟正常流、主动停止、上游截断、最终使用量缺失和结算提交后断连，查账能确定最多一次终态。用合成标记确认请求内容只出现在临时传输和本机工作区，持久记录仅含允许的元数据。
- 首次 OCR 导入在任务中心出现准备与进度，多任务共享同一准备结果，断网及完整性错误可重试，已验证组件离线可用。验收消费版安装和更新入口，同时观察自部署版及 Headless 的基线入口。
