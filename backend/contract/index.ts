import { z } from 'zod'

const id = z.uuid()
const instant = z.iso.datetime()
const units = z.number().int().nonnegative()
const creditBalance = z.number()
const creditQuantity = creditBalance.nonnegative()
const token = z.base64url().length(43)
export const email = z.string().trim().toLowerCase().pipe(z.email().max(254))
export const phone = z.string().trim().regex(/^(?:\+86)?1[3-9]\d{9}$/).transform((value) => value.startsWith('+86') ? value : '+86' + value)
const identityKind = z.enum(['email', 'sms', 'wechat'])
export const modelLabel = z.string().max(160).regex(/^[a-zA-Z0-9][a-zA-Z0-9_.-]*$/)
const operation = z.enum(['chat', 'embedding', 'title', 'transcription'])
const opaqueCursor = z.string().max(200)
export const requestId = z.string().min(16).max(128).regex(/^[A-Za-z0-9_-]+$/)
export const bearerHeader = z.string().regex(/^Bearer [A-Za-z0-9_-]{43}$/)

export const problems = {
  invalid_request: { status: 400, title: '请求格式无效' },
  invalid_callback: { status: 400, title: '微信授权回调无效' },
  invalid_cursor: { status: 400, title: '分页参数无效' },
  invalid_signature: { status: 400, title: '回调签名无效' },
  session_invalid: { status: 401, title: '请重新登录' },
  invalid_proof: { status: 401, title: '身份证明无效' },
  insufficient_credits: { status: 402, title: '可用积分不足' },
  reauth_required: { status: 403, title: '请重新验证身份' },
  forbidden: { status: 403, title: '当前账号无权访问' },
  registration_domain: { status: 403, title: '此邮箱域名暂不支持注册，请使用手机号或其他邮箱' },
  device_required: { status: 403, title: '无法识别设备，请更新择析或联系客服' },
  device_conflict: { status: 403, title: '这台设备已绑定其他账号，如需解绑请联系客服' },
  not_found: { status: 404, title: '找不到该记录' },
  identity_conflict: { status: 409, title: '该身份需要认领或已绑定其他账号' },
  last_identity: { status: 409, title: '账号至少需要保留一个登录身份' },
  request_already_accepted: { status: 409, title: '该请求已被接收' },
  quote_changed: { status: 409, title: '报价已变更，请重新选择' },
  idempotency_conflict: { status: 409, title: '请求标识已用于其他操作' },
  order_state_conflict: { status: 409, title: '当前状态无法关闭订单' },
  state_conflict: { status: 409, title: '操作与当前状态冲突' },
  version_conflict: { status: 409, title: '该版本或生效时间已存在' },
  merge_ineligible: { status: 409, title: '该账号不符合合并条件' },
  challenge_expired: { status: 410, title: '验证挑战已到期或已失效' },
  request_too_large: { status: 413, title: '请求超过大小或用量上限' },
  rate_limited: { status: 429, title: '操作过于频繁，请稍后再试' },
  channel_unavailable: { status: 422, title: '支付渠道暂不可用' },
  refund_ineligible: { status: 422, title: '该订单无法完整撤回，请人工核对' },
  invalid_policy: { status: 422, title: '配置与商品或模型不匹配' },
  invalid_merge_proof: { status: 422, title: '合并证明无效或已过期' },
  model_failed: { status: 502, title: '模型调用未完成' },
  billing_unavailable: { status: 502, title: 'Stripe 服务暂不可用' },
  model_unavailable: { status: 503, title: '模型暂不可用' },
  delivery_unavailable: { status: 503, title: '暂时无法发送验证码或发起授权' },
  identity_provider_unavailable: { status: 503, title: '身份服务暂不可用，请稍后重试' },
  service_unavailable: { status: 503, title: '服务暂不可用' },
} as const
export type ErrorCode = keyof typeof problems
export const problemType = (code: ErrorCode) => `tag:xenix.cn,2026-12-30:problem/${code}` as const
export const errorResponse = z.object({
  type: z.enum((Object.keys(problems) as ErrorCode[]).map(problemType)),
  title: z.string(),
  status: z.int().min(400).max(599),
  requestId,
  statusUrl: z.string().optional(),
})

const loginIdentity = z.discriminatedUnion('kind', [
  z.strictObject({ kind: z.literal('email'), email }),
  z.strictObject({ kind: z.literal('sms'), phone }),
  z.strictObject({ kind: z.literal('wechat') }),
])
export const reauthScope = z.discriminatedUnion('action', [
  z.strictObject({ action: z.literal('unlink_identity'), targetId: id }),
  z.strictObject({ action: z.literal('revoke_session'), targetId: id }),
  z.strictObject({ action: z.literal('revoke_all_sessions') }),
  z.strictObject({ action: z.enum(['merge_into', 'accept_merge']), targetId: id }),
])
export const challengeRequest = z.discriminatedUnion('purpose', [
  z.strictObject({ purpose: z.literal('login'), identity: loginIdentity }),
  z.strictObject({ purpose: z.literal('bind'), identity: loginIdentity }),
  z.strictObject({ purpose: z.literal('reauth'), identityId: id, scope: reauthScope }),
])
export const challengeResponse = z.object({
  challengeId: id, expiresAt: instant, retryAt: instant,
  authorizationUrl: z.url().optional(), claimToken: token.optional(),
})
export const verifyRequest = z.union([
  z.strictObject({ code: z.string().regex(/^\d{6}$/), legacyPassword: z.string().min(12).max(256).optional() }),
  z.strictObject({ claimToken: token }),
])
export const identityResponse = z.object({ id, kind: identityKind, label: z.string(), verifiedAt: instant })
export const verifyResponse = z.discriminatedUnion('status', [
  z.object({ status: z.literal('signed_in'), accountId: id, token, expiresAt: instant }),
  z.object({ status: z.literal('bound'), identity: identityResponse }),
  z.object({ status: z.literal('verified'), proof: token, expiresAt: instant }),
  z.object({ status: z.literal('denied') }),
  z.object({ status: z.literal('cancelled') }),
])
export const pendingResponse = z.object({ status: z.literal('pending') })
export const callbackQuery = z.union([
  z.strictObject({ state: token, code: z.string().min(1).max(512) }),
  z.strictObject({ state: token, error: z.enum(['access_denied', 'cancelled']) }),
])
export const callbackResponse = z.enum([
  '<!doctype html><meta charset="utf-8"><title>Xenix</title><p>微信授权已完成，可以返回 Xenix。</p>',
  '<!doctype html><meta charset="utf-8"><title>Xenix</title><p>微信授权未完成，可以返回 Xenix。</p>',
])
export const identitiesResponse = z.object({ identities: z.array(identityResponse) })
export const sessionsResponse = z.object({ sessions: z.array(z.object({
  id, createdAt: instant, expiresAt: instant, current: z.boolean(),
})) })
export const chatModelOption = z.object({
  label: modelLabel, priceLevel: z.int().min(1).max(5), description: z.string().trim().min(1), icon: modelLabel,
})
export const meResponse = z.object({
  gatewayAccess: z.object({ jwt: z.string().min(1).max(2048), expiresAt: units }).optional(),
  id, email: z.string().nullable(), credits: creditBalance, subscription: z.string().nullable(),
  billing: z.boolean(), billingPortal: z.boolean(),
  entitlements: z.object({ byok: z.literal(false) }),
  chatModels: z.array(modelLabel).optional(),
  chatModelOptions: z.array(chatModelOption).optional(),
  chat: z.boolean(), embeddingDimensions: units.nullable(), embeddingProfile: z.string().nullable(),
  // Absent until the gateway serves realtime transcription. The desktop shows voice input only when true.
  transcription: z.boolean().optional(), title: z.boolean().optional(),
  // The chat model's context window in tokens. The desktop assumes 128,000 without one.
  chatContextWindow: z.number().int().positive().optional(),
  planPeriods: z.array(z.object({ name: z.string(), startsAt: instant, endsAt: instant })).optional(),
})
const creditBuckets = z.object({ free: creditQuantity, purchase: creditQuantity, subscription: creditQuantity, opening: creditQuantity })
export const walletResponse = z.object({
  available: creditBalance,
  buckets: creditBuckets,
  validity: z.array(z.object({ expiresAt: instant.nullable(), available: creditQuantity, buckets: creditBuckets })),
  nextExpiryAt: instant.nullable(),
})
export const pageQuery = z.strictObject({
  cursor: opaqueCursor.optional(),
  limit: z.string().regex(/^(?:[1-9]\d?|100)$/).transform(Number).optional(),
})
const page = <T extends z.ZodType>(item: T) => z.object({ items: z.array(item), nextCursor: opaqueCursor.nullable() })
export const entriesResponse = page(z.object({
  id: z.string().regex(/^[1-9]\d*$/), reference: z.string(), lotId: id.nullable(), requestId: requestId.nullable(),
  source: z.object({ type: z.string(), reference: z.string(), bucket: z.enum(['free', 'purchase', 'subscription', 'opening']) }).nullable(),
  action: z.enum(['legacy', 'opening', 'grant', 'reserve', 'settle', 'release', 'precharge', 'precharge_return', 'expire',
    'refund_freeze', 'refund_release', 'refund_revoke', 'merge_revoke']),
  reason: z.string(), amount: creditBalance, createdAt: instant,
}))
export const aiRequestResponse = z.object({
  requestId, operation, model: operation, state: z.enum(['reserved', 'settled', 'released']), charged: creditQuantity,
  inputTokens: units.nullable(), outputTokens: units.nullable(), audioSeconds: units.optional(),
  billingBasis: z.enum(['precharge', 'estimated', 'metered']).optional(),
  outcome: z.enum(['completed', 'interrupted', 'model_failed', 'missing_usage', 'invalid_usage', 'deadline']).nullable(),
  acceptedAt: instant, finishedAt: instant.nullable(),
})
export const usageResponse = page(aiRequestResponse)
export const conversationId = z.uuid()
export const conversationUsageResponse = z.object({
  charged: creditQuantity, pending: z.boolean(), since: instant.nullable(),
})

const functionCall = z.strictObject({ name: z.string().min(1), arguments: z.string() })
const message = z.strictObject({
  role: z.enum(['system', 'developer', 'user', 'assistant', 'tool', 'function']),
  content: z.union([z.string(), z.array(z.strictObject({ type: z.literal('text'), text: z.string() }))]).nullable().optional(),
  name: z.string().optional(), tool_call_id: z.string().optional(),
  reasoning_content: z.string().nullable().optional(),
  tool_calls: z.array(z.strictObject({ id: z.string(), type: z.literal('function'), function: functionCall })).optional(),
  function_call: functionCall.optional(),
})
const tool = z.strictObject({
  type: z.literal('function'),
  function: z.strictObject({
    name: z.string().min(1), description: z.string().optional(),
    parameters: z.record(z.string(), z.unknown()).optional(), strict: z.boolean().nullable().optional(),
  }),
})
export const chatRequest = z.strictObject({
  model: modelLabel,
  reasoning_effort: z.string().optional(),
  messages: z.array(message).min(1),
  tools: z.array(tool).optional(),
  tool_choice: z.union([z.enum(['auto', 'none', 'required']), z.strictObject({
    type: z.literal('function'), function: z.strictObject({ name: z.string().min(1) }),
  })]).optional(),
  stream: z.boolean().optional(),
  stream_options: z.strictObject({ include_usage: z.boolean() }).optional(),
  temperature: z.number().min(0).max(2).optional(),
  max_tokens: z.number().int().positive().optional(),
  max_completion_tokens: z.number().int().positive().optional(),
}).refine((input) => !(input.max_tokens && input.max_completion_tokens))
// GET /v1/realtime?model=transcription upgrades to a WebSocket that carries desktop transcription events as JSON text.
// corpus.text is recognition context (names and terms), never an instruction.
export const transcriptionClientEvent = z.discriminatedUnion('type', [
  z.strictObject({
    type: z.literal('session.update'),
    session: z.strictObject({
      modalities: z.tuple([z.literal('text')]), input_audio_format: z.literal('pcm'), sample_rate: z.literal(16000),
      input_audio_transcription: z.strictObject({ corpus: z.strictObject({ text: z.string().max(4000) }).optional() }),
      // null sends a finished recording: each commit ends a segment, and the next one follows its completed event.
      turn_detection: z.strictObject({
        type: z.literal('server_vad'), threshold: z.number().min(-1).max(1), silence_duration_ms: z.number().int().min(200).max(6000),
      }).nullable(),
    }),
  }),
  z.strictObject({ type: z.literal('input_audio_buffer.append'), audio: z.string().min(1).max(16 * 1024) }),
  z.strictObject({ type: z.literal('input_audio_buffer.commit') }),
  z.strictObject({ type: z.literal('session.finish') }),
])
// Clients ignore other event types. Segments the client commits may omit item_id.
export const transcriptionServerEvent = z.discriminatedUnion('type', [
  z.object({ type: z.literal('session.created') }), z.object({ type: z.literal('session.updated') }),
  // text is confirmed. stash is a guess that later events may rewrite.
  z.object({ type: z.literal('conversation.item.input_audio_transcription.text'), item_id: z.string().optional(), text: z.string(), stash: z.string() }),
  z.object({ type: z.literal('conversation.item.input_audio_transcription.completed'), item_id: z.string().optional(), transcript: z.string() }),
  z.object({ type: z.literal('conversation.item.input_audio_transcription.failed'), item_id: z.string().optional(), error: z.object({ code: z.string() }) }),
  z.object({ type: z.literal('session.finished') }),
  z.object({ type: z.literal('error'), error: z.object({ code: z.string() }) }),
])
export const embeddingRequest = z.strictObject({
  model: z.literal('embedding'),
  input: z.union([z.string().min(1), z.array(z.string().min(1)).min(1)]),
})
export const modelUsage = z.object({
  prompt_tokens: units, completion_tokens: units, total_tokens: units,
}).refine((usage) => usage.total_tokens === usage.prompt_tokens + usage.completion_tokens)
const assistantRole = z.literal('assistant')
const finishReason = z.enum(['stop', 'length', 'tool_calls', 'content_filter', 'function_call'])
const completionToolCall = z.object({
  id: z.string(), type: z.literal('function'), function: functionCall,
})
const completionMessage = z.object({
  role: assistantRole, content: z.string().nullable().optional(), reasoning_content: z.string().nullable().optional(),
  refusal: z.string().nullable().optional(),
  tool_calls: z.array(completionToolCall).nullable().optional(), function_call: functionCall.nullable().optional(),
})
const deltaToolCall = z.object({
  index: units, id: z.string().optional(), type: z.literal('function').optional(),
  function: z.object({ name: z.string().optional(), arguments: z.string().optional() }).optional(),
})
const completionDelta = z.object({
  role: assistantRole.optional(), content: z.string().nullable().optional(),
  reasoning_content: z.string().nullable().optional(), refusal: z.string().nullable().optional(),
  tool_calls: z.array(deltaToolCall).nullable().optional(),
  function_call: z.object({ name: z.string().optional(), arguments: z.string().optional() }).nullable().optional(),
})
export const chatResponse = z.object({
  id: z.string().min(1), object: z.literal('chat.completion'), created: units, model: z.literal('chat'),
  choices: z.array(z.object({
    index: z.literal(0), finish_reason: finishReason, message: completionMessage,
  })).length(1),
  usage: modelUsage,
})
export const chatChunk = z.object({
  id: z.string().min(1), object: z.literal('chat.completion.chunk'), created: units, model: z.literal('chat'),
  choices: z.array(z.object({
    index: z.literal(0), finish_reason: finishReason.nullable(), delta: completionDelta,
  })).max(1),
  usage: modelUsage.nullable().optional(),
})
export const streamEvent = z.union([
  z.object({ data: chatChunk }), z.object({ data: z.literal('[DONE]') }),
  z.object({ event: z.literal('error'), data: errorResponse }),
])
export const embeddingUsage = z.object({
  prompt_tokens: units, total_tokens: units,
}).refine((usage) => usage.prompt_tokens === usage.total_tokens)
export const embeddingResponse = z.object({
  object: z.literal('list'), model: z.literal('embedding'),
  data: z.array(z.object({ object: z.literal('embedding'), index: units, embedding: z.array(z.number()).min(1) })).min(1),
  usage: embeddingUsage,
})
export const checkoutRequest = z.strictObject({ kind: z.enum(['topup', 'subscription']) })
export const billingUrl = z.object({ url: z.url() })
export const stripeResponse = z.object({ received: z.literal(true) })
export const doubleDelivery = z.object({ code: z.string().regex(/^\d{6}$/), expiresAt: instant })
export const doubleDeliveryConfig = z.strictObject({
  result: z.enum(['accepted', 'throttled', 'unavailable', 'rejected', 'timeout']),
})
export const doubleWechatRequest = z.discriminatedUnion('result', [
  z.strictObject({ result: z.literal('approved'), state: token, subject: z.string().min(1).max(128).regex(/^[A-Za-z0-9_-]+$/) }),
  z.strictObject({ result: z.enum(['denied', 'cancelled', 'unavailable']), state: token }),
])
export const doubleWechatResponse = z.object({ callbackUrl: z.url() })

const dbUnits = units.max(2_147_483_647)
const positiveUnits = dbUnits.min(1)
const configuredCredits = creditQuantity.max(2_147_483_647).multipleOf(0.000001)
const productId = z.string().regex(/^[a-z0-9][a-z0-9_-]{0,63}$/)
const productName = z.string().trim().min(1).max(100)
const reason = z.string().trim().min(1).max(500)
const validDays = z.number().int().min(1).max(3650)
const currency = z.literal('CNY')
const checkoutChannel = z.enum(['wechat', 'mbd', 'jinshuju'])
export const quoteResponse = z.object({
  quoteId: id, productId, name: productName, kind: z.enum(['pack', 'plan']),
  amount: positiveUnits, currency, credits: creditQuantity.positive(), validDays: validDays.nullable(),
  channels: z.array(checkoutChannel).min(1),
})
export const catalogResponse = z.object({ items: z.array(quoteResponse) })
export const orderStatus = z.enum([
  'pending_payment', 'closing', 'closed', 'paid', 'fulfilled', 'refund_pending', 'refunded',
])
export const orderResponse = z.object({
  id, status: orderStatus, quote: quoteResponse, createdAt: instant, expiresAt: instant,
  payment: z.object({ type: z.literal('qr'), codeUrl: z.url() }).nullable(),
})
export const ordersResponse = page(orderResponse)
export const idempotencyKey = id
export const orderRequest = z.strictObject({ quoteId: id, channel: checkoutChannel })
export const productRequest = z.discriminatedUnion('kind', [
  z.strictObject({ kind: z.literal('pack'), name: productName, active: z.boolean(), reason }),
  z.strictObject({ kind: z.literal('plan'), name: productName, active: z.boolean(), family: productId, reason }),
])
export const quoteRequest = z.strictObject({
  version: positiveUnits, amount: positiveUnits, currency, credits: configuredCredits.positive(),
  validDays: validDays.nullable(), effectiveAt: instant, reason,
})
export const modelRateRequest = z.strictObject({
  model: operation, operation, version: positiveUnits, effectiveAt: instant,
  inputPerMillion: dbUnits, outputPerMillion: dbUnits, reason,
})
export const grantPolicyRequest = z.strictObject({
  plan: z.literal('signup'), version: positiveUnits, effectiveAt: instant,
  credits: configuredCredits, expiresAfterSeconds: positiveUnits.nullable(), reason,
})
export const refundRequest = z.strictObject({ reason })
export const refundResponse = z.object({
  id, orderId: id, status: z.enum(['pending', 'succeeded', 'failed']), amount: positiveUnits, currency, createdAt: instant,
})
export const accountMergeRequest = z.strictObject({
  sourceId: id, targetId: id, sourceProof: token, targetProof: token, confirmed: z.literal(true), reason,
})
export const accountMergeResponse = z.object({ accountId: id, revokedSessions: units, auditId: id })
export const versionResponse = z.object({ id, auditId: id })
export const productResponse = z.object({ id: productId, auditId: id })
export const reconciliationRequest = z.strictObject({ channel: z.enum(['wechat', 'mbd', 'stripe']), date: z.iso.date(), reason })
export const reconciliationItem = z.object({
  id, channel: z.enum(['wechat', 'mbd', 'jinshuju', 'stripe']), kind: z.string(), reference: z.string(),
  status: z.enum(['open', 'resolved']), createdAt: instant,
})
export const reconciliationScan = z.object({ checked: units, auditId: id })
export const auditResponse = page(z.object({
  id, actor: z.string(), action: z.string(), reference: z.string(), reason: z.string(), createdAt: instant,
  before: z.unknown(), after: z.unknown(),
}))
export const doublePaymentControl = z.discriminatedUnion('action', [
  z.strictObject({
    action: z.literal('payment'), orderId: id, result: z.enum(['pending', 'paid', 'closed', 'pay_on_close']),
    notify: z.boolean().default(false),
  }),
  z.strictObject({
    action: z.literal('refund'), refundId: id, result: z.enum(['pending', 'succeeded', 'failed']),
    notify: z.boolean().default(false),
  }),
  z.strictObject({
    action: z.literal('fault'), operation: z.enum(['createPayment', 'queryPayment', 'closePayment', 'createRefund', 'queryRefund', 'bill']),
    result: z.enum(['normal', 'unknown', 'lost_response']),
  }),
])
const wechatNotificationHeaders = z.object({
  'wechatpay-timestamp': z.string(), 'wechatpay-nonce': z.string(), 'wechatpay-signature': z.string(), 'wechatpay-serial': z.string(),
})
export const doubleNotification = z.object({ headers: wechatNotificationHeaders, body: z.string() })

const empty = z.null()
const auth = z.object({ authorization: bearerHeader })
const admin = z.object({ authorization: z.string().regex(/^Bearer \S+$/) })
const adminCommand = admin.extend({ 'idempotency-key': idempotencyKey })
const orderCommand = auth.extend({ 'idempotency-key': idempotencyKey })
const optionalAuth = auth.partial()
const proof = auth.extend({ 'x-reauth-proof': token })
const aiHeaders = auth.extend({ 'x-request-id': requestId })
const pathId = z.object({ id })
const challengePath = z.object({ id })
const stateQuery = z.strictObject({ state: token })
const senderPath = z.object({ kind: z.enum(['email', 'sms']) })
const ok = <T extends z.ZodType>(schema: T) => ({ 200: schema })
const noContent = { 204: empty }
const modelErrors = [
  'invalid_request', 'session_invalid', 'insufficient_credits', 'request_already_accepted',
  'request_too_large', 'rate_limited', 'model_failed', 'model_unavailable',
] as const

function endpoint<const K extends Record<string, unknown>, const E extends readonly ErrorCode[]>(
  spec: K, ...errors: E
) {
  return { ...spec, errors: [...errors, 'service_unavailable'] as const }
}

export const responseEventRequest = z.strictObject({
  eventId: z.uuid(), turnId: z.uuid(), elapsedMs: z.int().nonnegative(),
  action: z.enum(['completed', 'stopped', 'failed', 'copied', 'follow_up', 'revised', 'interacted', 'opened_work']),
  notice: z.string().max(32),
  response: z.strictObject({
    prompt: z.string(), answer: z.string(), model: z.string(), previousTurnId: z.uuid().optional(),
    format: z.enum(['text', 'table', 'interactive', 'none']),
    tools: z.int().nonnegative(), attachments: z.int().nonnegative(),
    visible: z.boolean(), firstActivityMs: z.int().nonnegative().nullable(),
  }).optional(),
})

export const endpoints = {
  'POST /v1/response-events': endpoint({ headers: auth, body: responseEventRequest, responses: noContent },
    'session_invalid', 'invalid_request'),
  'GET /healthz': endpoint({ responses: ok(z.object({ status: z.literal('ok') })) }),
  'POST /v1/auth/challenges': endpoint({ headers: optionalAuth, body: challengeRequest, responses: { 201: challengeResponse } },
    'invalid_request', 'session_invalid', 'not_found', 'forbidden', 'registration_domain', 'device_required', 'rate_limited', 'delivery_unavailable', 'request_too_large'),
  'POST /v1/auth/challenges/{id}/verify': endpoint({
    params: challengePath, headers: optionalAuth, body: verifyRequest, responses: { 200: verifyResponse, 202: pendingResponse },
  }, 'invalid_request', 'session_invalid', 'forbidden', 'invalid_proof', 'identity_conflict',
  'registration_domain', 'device_required', 'device_conflict',
  'challenge_expired', 'rate_limited', 'identity_provider_unavailable', 'request_too_large'),
  'GET /v1/auth/wechat/callback': endpoint({ query: callbackQuery, responses: ok(callbackResponse) },
    'invalid_callback', 'challenge_expired', 'identity_provider_unavailable'),
  'GET /v1/me': endpoint({ headers: auth, responses: ok(meResponse) }, 'session_invalid'),
  'GET /v1/me/identities': endpoint({ headers: auth, responses: ok(identitiesResponse) }, 'session_invalid'),
  'DELETE /v1/me/identities/{id}': endpoint({ params: pathId, headers: proof, responses: noContent },
    'session_invalid', 'reauth_required', 'not_found', 'last_identity'),
  'GET /v1/auth/sessions': endpoint({ headers: auth, responses: ok(sessionsResponse) }, 'session_invalid'),
  'DELETE /v1/auth/session': endpoint({ headers: auth, responses: noContent }, 'session_invalid'),
  'DELETE /v1/auth/sessions/{id}': endpoint({ params: pathId, headers: auth.extend({ 'x-reauth-proof': token.optional() }), responses: noContent },
    'session_invalid', 'reauth_required', 'not_found'),
  'DELETE /v1/auth/sessions': endpoint({ headers: proof, responses: noContent }, 'session_invalid', 'reauth_required'),
  'GET /v1/wallet': endpoint({ headers: auth, responses: ok(walletResponse) }, 'session_invalid'),
  'GET /v1/wallet/entries': endpoint({ query: pageQuery, headers: auth, responses: ok(entriesResponse) }, 'session_invalid', 'invalid_cursor'),
  'GET /v1/usage/conversations/{id}': endpoint({
    params: z.object({ id: conversationId }), headers: auth, responses: ok(conversationUsageResponse),
  }, 'session_invalid', 'invalid_request'),
  'GET /v1/usage': endpoint({ query: pageQuery, headers: auth, responses: ok(usageResponse) }, 'session_invalid', 'invalid_cursor'),
  'POST /v1/chat/completions': endpoint({
    body: chatRequest, headers: aiHeaders.extend({ 'x-xenix-conversation-id': conversationId.optional() }),
    responses: ok(z.union([chatResponse, z.array(streamEvent)])),
  }, ...modelErrors),
  'POST /v1/embeddings': endpoint({ body: embeddingRequest, headers: aiHeaders, responses: ok(embeddingResponse) }, ...modelErrors),
  'GET /v1/ai/requests/{requestId}': endpoint({ params: z.object({ requestId }), headers: auth, responses: ok(aiRequestResponse) },
    'session_invalid', 'not_found'),
  'POST /v1/billing/checkout': endpoint({ headers: auth, body: checkoutRequest, responses: ok(billingUrl) },
    'invalid_request', 'session_invalid', 'billing_unavailable', 'request_too_large'),
  'POST /v1/billing/portal': endpoint({ headers: auth, responses: ok(billingUrl) },
    'session_invalid', 'billing_unavailable', 'not_found'),
  'POST /v1/billing/webhook': endpoint({
    headers: z.object({ 'stripe-signature': z.string() }), body: z.string(), responses: ok(stripeResponse),
  }, 'invalid_signature', 'request_too_large'),
  'GET /__dev/auth/outbox/{id}': endpoint({ params: pathId, responses: ok(doubleDelivery) }, 'not_found'),
  'POST /__dev/auth/delivery/{kind}': endpoint({
    params: senderPath, body: doubleDeliveryConfig, responses: noContent,
  }, 'invalid_request', 'not_found', 'request_too_large'),
  'GET /__dev/auth/wechat/authorize': endpoint({ query: stateQuery, responses: ok(stateQuery) }, 'invalid_request', 'not_found'),
  'POST /__dev/auth/wechat/authorize': endpoint({
    body: doubleWechatRequest, responses: ok(doubleWechatResponse),
  }, 'invalid_request', 'not_found', 'request_too_large'),
  'GET /v1/catalog': endpoint({ responses: ok(catalogResponse) }),
  'POST /v1/orders': endpoint({ headers: orderCommand, body: orderRequest, responses: ok(orderResponse) },
    'invalid_request', 'session_invalid', 'quote_changed', 'idempotency_conflict', 'channel_unavailable', 'request_too_large'),
  'GET /v1/orders': endpoint({ headers: auth, query: pageQuery, responses: ok(ordersResponse) }, 'session_invalid', 'invalid_cursor'),
  'GET /v1/orders/{id}': endpoint({ headers: auth, params: pathId, responses: ok(orderResponse) }, 'session_invalid', 'not_found'),
  'POST /v1/orders/{id}/close': endpoint({ headers: auth, params: pathId, responses: ok(orderResponse) },
    'session_invalid', 'not_found', 'order_state_conflict'),
  'POST /v1/payments/webhooks/wechat': endpoint({ headers: wechatNotificationHeaders, body: z.string(), responses: noContent },
    'invalid_signature', 'request_too_large', 'not_found'),
  'POST /v1/payments/webhooks/stripe': endpoint({
    headers: z.object({ 'stripe-signature': z.string() }), body: z.string(), responses: ok(stripeResponse),
  }, 'invalid_signature', 'request_too_large', 'not_found'),
  'PUT /v1/admin/catalog/products/{id}': endpoint({
    headers: adminCommand, params: z.object({ id: productId }), body: productRequest, responses: ok(productResponse),
  }, 'forbidden', 'invalid_request', 'idempotency_conflict', 'state_conflict', 'request_too_large'),
  'POST /v1/admin/catalog/products/{id}/quotes': endpoint({
    headers: adminCommand, params: z.object({ id: productId }), body: quoteRequest, responses: ok(versionResponse),
  }, 'forbidden', 'invalid_request', 'not_found', 'idempotency_conflict', 'version_conflict', 'invalid_policy', 'request_too_large'),
  'POST /v1/admin/model-rates': endpoint({ headers: adminCommand, body: modelRateRequest, responses: ok(versionResponse) },
    'forbidden', 'invalid_request', 'idempotency_conflict', 'version_conflict', 'invalid_policy', 'request_too_large'),
  'POST /v1/admin/credit-grant-policies': endpoint({ headers: adminCommand, body: grantPolicyRequest, responses: ok(versionResponse) },
    'forbidden', 'invalid_request', 'idempotency_conflict', 'version_conflict', 'request_too_large'),
  'POST /v1/admin/orders/{id}/refunds': endpoint({
    headers: adminCommand, params: pathId, body: refundRequest, responses: ok(refundResponse),
  }, 'forbidden', 'invalid_request', 'not_found', 'idempotency_conflict', 'state_conflict', 'refund_ineligible', 'request_too_large'),
  'POST /v1/admin/account-merges': endpoint({ headers: adminCommand, body: accountMergeRequest, responses: ok(accountMergeResponse) },
    'forbidden', 'invalid_request', 'idempotency_conflict', 'merge_ineligible', 'invalid_merge_proof', 'request_too_large'),
  'GET /v1/admin/reconciliation': endpoint({ headers: admin, query: pageQuery, responses: ok(page(reconciliationItem)) },
    'forbidden', 'invalid_cursor'),
  'POST /v1/admin/reconciliation': endpoint({ headers: adminCommand, body: reconciliationRequest, responses: ok(reconciliationScan) },
    'forbidden', 'invalid_request', 'channel_unavailable', 'idempotency_conflict', 'request_too_large'),
  'POST /v1/admin/reconciliation/{id}/retry': endpoint({
    headers: adminCommand, params: pathId, body: refundRequest, responses: ok(reconciliationItem),
  }, 'forbidden', 'invalid_request', 'idempotency_conflict', 'not_found', 'request_too_large'),
  'GET /v1/admin/audit': endpoint({ headers: admin, query: pageQuery, responses: ok(auditResponse) }, 'forbidden', 'invalid_cursor'),
  'POST /__dev/payments/wechat': endpoint({
    body: doublePaymentControl, responses: { 200: doubleNotification, 204: empty },
  }, 'invalid_request', 'not_found', 'state_conflict', 'request_too_large'),
} as const
