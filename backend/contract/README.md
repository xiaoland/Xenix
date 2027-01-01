# 消费后端 HTTP 契约

[index.ts](index.ts) 导出每个端点的路径、查询、请求头、请求体、成功响应 Zod schema 和业务错误码。`problems` 集中定义各错误的 HTTP 状态和标题。`pnpm build` 同时输出可从 Node.js 导入的 `dist/contract.js`。

对外 HTTP 错误按 [RFC 9457](https://www.rfc-editor.org/rfc/rfc9457.html) 返回 `application/problem+json`。客户端用 `type` 区分问题，使用 `requestId` 关联日志，`title` 只供阅读。例如 `tag:xenix.cn,2026-12-30:problem/device_conflict` 是永久标识，日期不随部署更新。HTTP 状态与 `status` 一致，429 另带 `Retry-After`。流开始后无法改 HTTP 状态，SSE 的 `error` 事件以同一结构说明失败。语音 WebSocket 帧使用独立协议。

登录挑战、验证和已登录的账号请求均由桌面传输层加上 `X-Xenix-Device`，服务端按实时策略判断绑定。模型推理使用独立的短期网关 JWT。

[examples.json](examples.json) 按 `HTTP 方法 路径模板` 和场景名索引。`request` 提供路径参数、查询、请求头或请求体，`status`、`contentType` 和 `body` 是实际服务的样例。空响应体使用 `null`。SSE 样例的 `body` 是按发送顺序排列的事件数组，每项对应一个 SSE 事件。回调成功返回 HTML 字符串，Stripe webhook 请求体是未解析的字符串。

集成测试通过真实 HTTP 校验全部样例和 schema，并检查请求 ID 回显、限流头和 SSE 事件。样例中的凭据和流水 ID 来自已销毁的测试运行，可作为 mock 数据。修改接口及对应测试后，可在专用测试数据库环境里设置 `XENIX_RECORD_CONTRACT_EXAMPLES=1` 并运行 `pnpm test`，重新输出样例。

## 客户端调用

[OpenAPI 导出](../scripts/export-openapi.mjs) 按桌面所需接口生成 OpenAPI 3.1，保留 SSE 事件、错误状态与鉴权声明。[Python 客户端生成和校验](../../CONTRIBUTING.md#consumer-desktop-api) 使用同一份定义和上述真实样例。

- 创建登录或绑定挑战后，邮箱和短信提交 `code`，微信打开 `authorizationUrl` 并在发起端保留 `claimToken`。轮询返回 202 时继续等待。认领 0000 账号需要在验证码提交中附上 `legacyPassword`。
- 删除身份、撤销其他设备或全端退出前，创建 `reauth` 挑战，并指定已绑定的 `identityId` 和操作 `scope`。验证后在目标 DELETE 请求的 `X-Reauth-Proof` 头提交一次性凭据。
- 从 `GET /v1/me` 的 `chatModels` 选择模型，首项为默认模型。`chatModelOptions` 按该账号常用顺序返回，`label` 与 `chatModels` 中的标识对应，`priceLevel` 为 1 至 5 档的相对价格，`icon` 是图标名，`description` 为用途说明。展示顺序和价格档位不参与路由和结算。列表为空时使用 `chat`，该别名始终代表网关默认路由。普通对话由桌面发送 `reasoning_effort=high`。当 `title` 开启时，自动命名使用单独的 `title` 路由、关闭思考并使用非流式响应。语音结算在用量中返回 `audioSeconds`。响应保留 `chat` 兼容标识。
- 每次模型调用生成随机 `X-Request-ID`。收到 409 后按 `statusUrl` 查询。流内错误使用 `event: error`，正常成功以 `data: [DONE]` 结束。
- 钱包流水的 `amount` 表示对应动作的积分量。托管请求的 `precharge` 立即扣减，`precharge_return` 退回差额，`settle` 只列补扣。用量中的 `charged` 是整笔金额，不能和预扣叠加。可选的 `billingBasis` 区分上游用量 `metered`、估算 `estimated`、仅保留预扣 `precharge`。历史请求可能没有该字段。余额以 `GET /v1/wallet` 为准。`validity` 按实际到期时刻升序返回可用积分及各来源的剩余数量，同一时刻合并，长期有效项的 `expiresAt` 为空且排在最后。没有可用积分时列表为空，欠额仍体现在 `available`。命令同一批次中的预占、结算、释放和到期分录描述各自的动作。迁移批次标为 `opening`，原流水标为 `legacy`。
- `GET /v1/catalog` 返回当前可买报价。收银台列出报价的 `channels`，用户确认后才向 `POST /v1/orders` 提交报价 ID 与选中的 `channel`。同一报价的不同渠道分别使用随机 UUID 作 `Idempotency-Key`。订单的报价只保留成交渠道。微信联调为 `wechat`，面包多普通作品为 `mbd`，金数据托管表单为 `jinshuju`。金数据付款入口只接受 `https://jinshuju.net/f/<form>?x_field_1=<订单号去掉连字符>`，服务端主动查到实付或收到专用已支付通知后自动发放，客户端只读订单状态。传输结果未知时重用原键和原参数，收到 `quote_changed` 时重新展示报价并在确认后换键。金额为分，积分与钱包同单位，套餐按天手动续购。
- 下单、订单详情及关单响应均为订单对象。只有未过期的待付订单可能带有 `payment.codeUrl`。客户端本地渲染二维码，轮询只读详情。创建结果未知时仍有订单 ID，`payment` 为空。列表和详情按会话账号隔离。已付款尚未履约时等待 `fulfilled`，不要据此自行更新余额。
- `GET /v1/me` 的 `planPeriods` 列出未结束且未冻结或撤回的服务期，含将来生效的续购。积分可用性以钱包投影为准。退款期间隐藏被冻结的服务期。阶段内始终返回 `entitlements.byok=false`。

## 隔离测试控制

- `GET /__dev/auth/outbox/{id}` 读取验证码，`POST /__dev/auth/delivery/{kind}` 设置指定邮箱或短信 double 的送达结果。
- 微信 double 的授权地址提供 `state`。将 `state` 和结果提交到 `POST /__dev/auth/wechat/authorize`，再访问返回的 `callbackUrl`，让授权结果经过正式的回调路径。登录令牌只能从发起端的 verify 调用领取。
- 微信支付控制、运营授权与隔离库启动见 [本地联调](../README.md#本地联调)。桌面不持有运营凭据，不请求支付控制面。
