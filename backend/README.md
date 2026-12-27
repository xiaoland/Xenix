# Xenix Consumer Backend

消费后端负责账号、会话、商品与报价、订单、支付与退款、套餐期、积分钱包、模型准入、用量和运营审计。客户端契约以 [Zod 导出](contract/index.ts) 和 [真实 HTTP 样例](contract/examples.json) 为准。

深圳测试环境使用独立的业务与 AI 地址。见[部署与验收手册](../infra/staging/README.md)。设置 `LEDGER_SERVICE_SECRET` 后，业务进程关闭模型转发并在回环地址提供私有账务接口。只有网关进程需要上游模型密钥。本地单进程联调沿用默认设置。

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

注册赠额由账号后台单独配置。未配置赠额时发放零积分。分离部署时由 AI 网关独立管理上游线路、价格与分组倍率，并向账本提交已计算的预占和实扣积分。业务服务不再查价或重算，详见[运行时配置](../infra/staging/README.md)。本地单进程兼容模式继续使用原有费率表。积分精确到百万分之一，按整数微单位计算，金额保持整数分。标准充值为 1 人民币元对应 10 积分。商品报价与模型费率分开管理。

可用余额为当前可用批次之和扣除欠额。预占上限超过正余额时锁定全部可用积分，只允许这一笔超出余额。任何扣款都受已核定用量上限约束。缺少有效用量则释放预占。有证据时按实际用量结算，超出预占的部分在同一事务记入欠额及流水。欠额、零可用余额均不能继续发起收费调用。新到账和释放的可用积分先抵欠，抵欠不会产生第二笔消费。仍有欠额时不得合并到其他账号规避还款。

验证码按收件目标限制，跨登录、绑定和二次验证共享 30 秒重发间隔与 15 分钟 5 次的额度。短信与邮箱不按出口 IP 共享发送额度。默认只取 TCP 对端。仅当后端只监听本机且唯一受控的前置代理把 `X-Forwarded-For` 覆写成单个连接地址时，才设置 `TRUST_LOCAL_PROXY=true`。伪造、多值及无效地址不能覆盖真实来源。来源在数据库中保留 HMAC 摘要。真实开放前另设短信通道的总预算、告警和熔断。

本地单进程配置 `MODEL_API_URL`、`MODEL_API_KEY` 以及所需的 `CHAT_MODEL`、`EMBEDDING_MODEL`。向量需给出维数 `EMBEDDING_DIMENSIONS` 和向量空间标识 `EMBEDDING_PROFILE`，向量语义或维度改变时更换标识。`AI_OUTPUT_PARAMETER` 指定上游参数名。`CHAT_CONTEXT_WINDOW` 由账号接口告知桌面端，未给出时桌面端按 128,000 处理。分离网关从每条模型路由读取真实上限，桌面显示各线路共用的最小上下文窗口。请求字节数只用于保守预占，分词由上游完成，最终按实际用量结算。可选的 `AI_MAX_CONCURRENT` 限制单账号同时预占数，默认关闭。余额不足以覆盖预占时，仍然只允许最后一笔可能透支的请求在途。

## Stripe compatibility

Supply both Stripe Price IDs, the API key, the webhook signing secret and the return URL. Keep the Price ID and credit mapping stable for prices that can still produce webhook deliveries. Configure the Stripe customer portal for subscription management.

Send `checkout.session.completed`, `checkout.session.async_payment_succeeded`, `invoice.paid`, `customer.subscription.updated` and `customer.subscription.deleted` to `/v1/billing/webhook`. Confirmed purchases and eligible invoice cycles create credit lots once per Checkout Session or invoice. The backend also recognizes delivery references written before migration.

## Run the built service

Apply `pnpm db:migrate` as a release operation, then run `pnpm start`. The migration revokes preexisting sessions, keeps legacy ledger entries and makes legacy accounts claimable with their verified email and old password. Inventory and back up instances that contain existing customer data before migrating. Put the deployed service behind HTTPS and ensure the reverse proxy and telemetry leave AI request and response bodies uncaptured.

`GET /healthz` 检查迁移后的订单表。进程启动及每个 `WALLET_RECOVERY_INTERVAL_MS` 周期处理通知、未完订单、退款、超期预占、积分过期和认证清理。渠道请求在订单事务提交后执行。订单创建后 30 分钟进入关单流程，渠道确认前不视为已关闭。

`WECHAT_PAY_PROVIDER` 默认 `disabled`，当前仅有隔离的 Native v3 double，未对接真实微信商户。生产配置及非回环监听拒绝 double。未开启微信支付时目录为空，Stripe 只保留兼容入口，不列为桌面购买渠道。真实渠道接入前还需验证商户身份、证书、签名、账单日界、退款、旧账迁移和运营策略。

### 面包多普通作品查单（默认关闭）

此适配器使用[普通作品独立订单号](https://mbd.pub/open_doc/#/out_order_id)和[创作者查询接口](https://mbd.pub/open_doc/#/通过订单号获取订单信息)。[面包多 Pay](https://doc.mbd.pub/fu-wu-kai-tong)和[购买回调](https://mbd.pub/open_doc/#/set_call_back_url)需要闪电结算。普通模式不配置回调。没有创建作品、配置真实商品或进行真实交易。

- 运营需确认作品允许售卖 Xenix AI 服务额度、同一买家可重复购买、结算费率和退款方式。打通一笔真实小额订单，核对金额单位、独立订单号、到账、复购和退款之后方可开放。普通作品的购买链接无法远程撤销，须核对超时后付款与退款的人工处理流程。
- 在受限服务环境同时配置 `MBD_TOKEN`、`MBD_CREATOR`、`MBD_WORK` 和 `MBD_QUOTE_ID`。分别指创作者开发者密钥、创作者标识、单品 urlkey 和后端已生效的积分包报价 UUID。不得使用 Pay 的 app key。商户密钥不随客户端下发。当前 staging 未注入这组配置。
- 桌面扫码或打开面包多作品页，面包多负责实际支付方式。用户返回后客户端只查 Xenix 订单。服务端通过 HTTPS 查询 `out_order_id`，核验创作者、作品、金额、成功状态及交易号，沿用幂等账本。每笔待付订单的查询间隔至少 30 秒，插件[普通额度](https://mbd.pub/open_doc/#/limit)每天一万次，监控总量。网络失败、状态不明均不发货。
- 普通作品没有自动退款或全量对账。新报价需要更新映射。迟付和整单人工退款通过受限管理命令核对，已消费、抵欠和部分退款需独立复核，禁止直接修改余额。

在受信环境中运行 `node dist/review.js`（打包制品 `review.mjs`），从标准输入读取 JSON。必须持有运营和商户配置以及数据库权限。禁止向公网开放此入口。每次操作必须包含 action、原 orderId、幂等 UUID key、reason、平台 transactionId、分为单位的 amount 和 CNY currency。重试时原样提交。凭据保存在受限环境，避免向云助手的命令历史粘贴客户信息。

1. `check-payment` 向面包多查询订单，仅在外部证据与原订单相符时恢复晚付款。不同订单不可复用交易号。
2. `freeze-refund` 在操作平台退款前冻结未使用的完整购买批次，保留返回的 refundId。此命令本身不向平台发起退款。
3. 在平台核实实际退款终态后，调用 `confirm-refund`，另外提供 refundId、平台 providerRefundId 及 result（succeeded 或 failed）。未确认时保持冻结。核对操作审计、退款和账本。

### 金数据小金商户（人工核款，默认关闭）

- 只接一个固定总价、单件、无优惠的积分包和一个独立的收款表单。确认商户和商品准入后，在商家端核实付款时能从[交易订单](https://help.jinshuju.net/next/articles/Transaction/)跳到这一笔表单数据并看见[扩展属性](https://help.jinshuju.net/next/articles/track-date-source)。无法确认关联时停止核款。不要把付款截图、用户报出的单号、表单提交成功或二维码当作付款凭据。
- 后端配置 `JINSHUJU_FORM`（官方链接 `https://jinshuju.net/f/<form>` 的表单标识）、`JINSHUJU_MERCHANT`（稳定的商户标识）、`JINSHUJU_QUOTE_ID`（该积分包的报价 UUID）及独立运营身份。设置 `JINSHUJU_ACCEPT_NEW=true` 且报价在售才接收新订单。不得同时开通另一收银入口。停单时改回 `false` 并保留绑定，用于处理在途交易和退款。旧链接仍可能在金数据收款，需要在平台另行关闭表单。
- 下单时生成随机订单号。提交给金数据的链接只传去掉连字符的订单号 `x_field_1`。该值可编辑，只用于匹配。核对商户、表单、关联码、订单、买家实付人民币和交易状态。实付用分，不能扣除渠道手续费。以同一种金数据单号为唯一交易号，不要交替录入微信交易号或其他订单号。只接收已支付且无退款的整单。
- 受信运营端运行 `node dist/review.js`，仅从标准输入读取一笔 JSON。用以下合成数据说明字段。时间须带时区，重试保持原请求与原幂等键。操作员对渠道事实负责，命令无法联网证明所填交易存在。订单可从已关闭状态补发，商户内同一交易号不能发给两笔订单。

```json
{
  "action": "confirm-jinshuju-payment",
  "key": "<本次操作的新 UUID，重试时沿用>",
  "reason": "已核对交易中心及关联表单，实付一致，无退款",
  "orderId": "27c7377d-1e76-44e3-807c-96b127102db1",
  "x_field_1": "27c7377d1e7644e3807c96b127102db1",
  "merchant": "example-shop",
  "form": "QaPack",
  "transactionId": "JSJ-EXAMPLE-001",
  "amount": 1000,
  "currency": "CNY",
  "status": "paid",
  "paidAt": "2026-12-28T12:00:00+08:00"
}
```

退款复用上面的 `freeze-refund` 和 `confirm-refund`。只传两种操作的公共字段和各自要求的退款字段，分别使用新幂等键。先确认原单整批未使用、未预占，冻结成功后在金数据原路全额退款，确认渠道终态后再冲正或解冻。未知、部分退款、重复实付或异常订单须保留外部证据人工处理。命令不会划转资金。

## 发布前数据变更

只追加新迁移。CI 对比 PR 基准中的 SQL、快照和 journal，`pnpm db:migrate` 先在独立连接获取会话锁，再逐条核对目标库的顺序、时间和 SHA-256。碰到冲突先停止，查明环境和发布制品版本。不要重写历史或修改目标库记录以跳过校验。

结构变更先扩展，部署兼容读写，再用独立身份设置 `BACKFILL_DATABASE_URL`。执行 `pnpm db:backfill gateway-model 100` 只回填一批历史网关模型名，依据是该笔交易已经记录的计价快照。不修改原始费率或扣款。每批独立提交，重启可续跑，跳过正在写入的行。用量不再变化时复查遗漏和账本总额，再通过新迁移收缩结构。退款、支付和运营任务不进入结构迁移。

## 验证码与渠道预算

测试环境只允许受控手机号，`staging-pnvs` 保持收件人摘要校验。开放手机号模式 `pnvs` 需要独立的 `PNVS_ROLE`、HTTPS 业务域名、鉴权密钥和明确的 `SMS_DAILY_LIMIT`，不兼容测试邮箱和邀请注册。真实 PNVS 重发间隔与上游一致为 60 秒。短信、面包多查单以北京时间按天在数据库原子抢占，超时也计入。将对应额度设为 0 可停发或暂停查单。普通面包多额度需给其他业务留余量，查单不可用时保留订单，不推断已付款或退款。
