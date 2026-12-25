# Xenix Consumer Backend

消费后端负责账号、会话、商品与报价、订单、支付与退款、套餐期、积分钱包、模型准入、用量和运营审计。客户端契约以 [Zod 导出](contract/index.ts) 和 [真实 HTTP 样例](contract/examples.json) 为准。

## 本地联调

在 `backend/` 使用 Node 22.12 以上、pnpm 10.28.1。开发机已有 PostgreSQL 专用实例 `127.0.0.1:55492/xenix_credits`。下列入口连接维护库只为创建和删除随机命名的测试库，迁移及所有业务写入均在临时库进行。不要对维护库运行 `db:migrate`。

```powershell
pnpm install --frozen-lockfile
pnpm check
pnpm test
pnpm build
pnpm dev:isolated --smoke
pnpm dev:isolated
```

`pnpm dev:isolated` 默认监听 `http://127.0.0.1:8788`，可用进程变量 `XENIX_TEST_PORT` 改端口。它从空库迁移，启用三种登录 double、微信支付 double 和回环模型，经运营 API 发布一份积分包、一份定期套餐、注册赠额、对话和嵌入费率。嵌入替身提供固定的二维向量，仅用于验证调用、用量与结算。所有数值只供测试。按 Ctrl+C 正常退出会删掉本次临时库。`--smoke` 用随机端口自动验证登录、目录、下单、付款、用量、余额和退款，随后清理退出。

联调入口每次生成独立的运营令牌。需要手动调用管理接口时，在启动进程及操作脚本中设置同一随机测试值 `XENIX_TEST_ADMIN_TOKEN`，长度至少 32 字符。该令牌只用于运营请求，不传给桌面，也不用在控制面上。桌面仅使用 API 地址和用户登录会话。

邮箱或短信挑战后，通过独立测试脚本请求 `GET /__dev/auth/outbox/{challengeId}` 取码。微信登录测试流程见 [HTTP 契约](contract/README.md)。支付时让桌面正常下单并轮询，以下 PowerShell 命令从独立测试终端模拟扫码付款并投递回调，将 `$orderId` 设为本轮订单 ID。

```powershell
$origin = 'http://127.0.0.1:8788'
$data = @{action='payment'; orderId=$orderId; result='paid'; notify=$true} | ConvertTo-Json
$notice = Invoke-RestMethod -Method Post -Uri "$origin/__dev/payments/wechat" -ContentType 'application/json' -Body $data
$headers = @{}
$notice.headers.psobject.Properties | ForEach-Object { $headers[$_.Name] = $_.Value }
Invoke-RestMethod -Method Post -Uri "$origin/v1/payments/webhooks/wechat" -Headers $headers -ContentType 'application/json' -Body ([Text.Encoding]::UTF8.GetBytes($notice.body))
```

- `notify=true` 返回已签名的原始通知和请求头，须按原字节提交。原样重发可测重复通知，改正文可测验签失败。省略 `notify` 只改渠道状态，返回 204，后台查单会继续处理。支付可设 `pending`、`paid`、`closed`、`pay_on_close`。退款用 `{"action":"refund","refundId":"…","result":"succeeded","notify":true}`，结果可为 `pending`、`succeeded` 或 `failed`。仅已支付和退款终态可请求通知。
- 故障注入向同一路径提交 `{"action":"fault","operation":"createPayment","result":"lost_response"}`。操作名可选 `createPayment`、`queryPayment`、`closePayment`、`createRefund`、`queryRefund`、`bill`。`unknown` 跳过本次渠道操作，`lost_response` 执行但丢弃结果，`normal` 解除故障。故障配置和签名材料限当前进程，渠道交易与退款状态保存在测试库中。
- `pnpm test` 使用独立的本地临时库，验证旧库迁移、实际 HTTP 样例、签名和渠道竞态、账号隔离及跨进程恢复。开发机可将 `XENIX_TEST_DATABASE_URL` 显式设为指定维护库，CI 沿用原有独立服务。

## 运营与恢复

常规服务的 `ADMIN_ACTOR` 和 `ADMIN_TOKEN` 必须同时配置，不配则关闭运营访问。`/v1/admin/*` 只接受独立的 `Authorization: Bearer <ADMIN_TOKEN>`。每次写入需要随机 UUID `Idempotency-Key` 和正文中的 `reason`，同一操作重试复用原键和参数。参数及状态码见 [样例](contract/examples.json)。

- `PUT /v1/admin/catalog/products/{id}` 设置商品名称与上下架。类型、套餐族固定。`POST /v1/admin/catalog/products/{id}/quotes`、`POST /v1/admin/model-rates` 和 `POST /v1/admin/credit-grant-policies` 发布不可覆盖的版本，以 UTC 生效时间选择最新版本。套餐须指定正数 `validDays`，同族从上一期末顺延。
- `POST /v1/admin/orders/{id}/refunds` 仅接受原订单完整可撤回且未过期的全额退款，套餐只能撤回同族末期。渠道未知时保持冻结。成功冲正，确认失败时按原到期时间解冻。重放原键可查原退款单的最新结果。
- `POST /v1/admin/reconciliation` 提交 `channel`、UTC 日期 `date` 和 `reason`，核对交易、退款、批次及套餐期。`GET /v1/admin/reconciliation` 分页读取差异。对已核验的账单漏处理项调用 `POST /v1/admin/reconciliation/{id}/retry`，冲突终态、外部退款或缺少证据的项目保持 `open` 等待人工复核。`GET /v1/admin/audit` 查看操作记录。
- 人工核准后调用 `POST /v1/admin/account-merges`，并出方先证明 `merge_into` 并指向保留账号，保留方证明 `accept_merge` 并指向并出账号。提交 `sourceId`、`targetId`、`sourceProof`、`targetProof`、`confirmed:true` 和 `reason`。只迁移身份，作废来源剩余免费额度并撤销双方会话。已有订单、旧 Stripe 结账或订阅、非免费批次及在途预占转人工处理。

## 常规服务

The API defaults to `127.0.0.1:8788`. Development and test mode on loopback support separate `EMAIL_PROVIDER`, `SMS_PROVIDER` and `WECHAT_LOGIN_PROVIDER` settings. Set the required `AUTH_SECRET` when using a double. The in-memory outbox and WeChat authorization controls are listed in [the HTTP contract](contract/README.md). In production, auth providers default to disabled. Connect real providers before making login available in production.

## Configure credits and models

Publish versioned rows in `credit_grant_policies` for the `signup` plan and in `model_rates` for each alias and operation. The newest effective row applies. Use integer credit units and price per million tokens. A request keeps its accepted fee version and rounds its total cost up once. Signup has zero credits until a policy is effective, and each model is unavailable until it has both upstream configuration and an effective rate.

Set `MODEL_API_URL` and `MODEL_API_KEY` with `CHAT_MODEL` and/or `EMBEDDING_MODEL`. For embeddings set both `EMBEDDING_DIMENSIONS` and `EMBEDDING_PROFILE`. Rotate the profile whenever vector semantics or dimensions change. Validate the chosen upstream's text token accounting, enforced output limit, streaming usage and embedding response against the contract before serving traffic. `AI_OUTPUT_PARAMETER` selects the upstream output-limit field. Set `CHAT_CONTEXT_WINDOW` to the chat model's context window in tokens; `/v1/me` reports it, and the desktop summarizes older history as a conversation approaches it (128,000 is assumed when unset). `AI_MAX_INPUT_TOKENS` bounds each request by its byte size, so keep it at four bytes or more per window token. `AI_MAX_OUTPUT_TOKENS` caps answers and summaries alike and must not exceed what the model accepts; every chat request reserves credits for that full output until its actual usage settles.

## Stripe compatibility

Supply both Stripe Price IDs, the API key, the webhook signing secret and the return URL. Keep the Price ID and credit mapping stable for prices that can still produce webhook deliveries. Configure the Stripe customer portal for subscription management.

Send `checkout.session.completed`, `checkout.session.async_payment_succeeded`, `invoice.paid`, `customer.subscription.updated` and `customer.subscription.deleted` to `/v1/billing/webhook`. Confirmed purchases and eligible invoice cycles create credit lots once per Checkout Session or invoice. The backend also recognizes delivery references written before migration.

## Run the built service

Apply `pnpm db:migrate` as a release operation, then run `pnpm start`. The migration revokes preexisting sessions, keeps legacy ledger entries and makes legacy accounts claimable with their verified email and old password. Inventory and back up instances that contain existing customer data before migrating. Put the deployed service behind HTTPS and ensure the reverse proxy and telemetry leave AI request and response bodies uncaptured.

`GET /healthz` 检查迁移后的订单表。进程启动及每个 `WALLET_RECOVERY_INTERVAL_MS` 周期处理通知、未完订单、退款、超期预占、积分过期和认证清理。渠道请求在订单事务提交后执行。订单创建后 30 分钟进入关单流程，渠道确认前不视为已关闭。

`WECHAT_PAY_PROVIDER` 默认 `disabled`，当前仅有隔离的 Native v3 double，未对接真实微信商户。生产配置及非回环监听拒绝 double。未开启微信支付时目录为空，Stripe 只保留兼容入口，不列为桌面购买渠道。真实渠道接入前还需验证商户身份、证书、签名、账单日界、退款、旧账迁移和运营策略。
