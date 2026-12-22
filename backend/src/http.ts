import { randomUUID } from 'node:crypto'
import type { Context } from 'hono'
import type { getConnInfo } from '@hono/node-server/conninfo'
import type { z } from 'zod'
import { errorStatuses, requestId, type ErrorCode, type errorResponse } from '../contract'
import { sessionAccount, type Account } from './accounts'
import type { Clock } from './clock'
import type { Database } from './db'

export type Env = { Variables: { account: Account } }
export type ConnectionInfo = typeof getConnInfo

/** Resolve a bearer token for private routes. Mutations recheck it under lockActiveSession. */
export function requireAccount(db: Database, clock: Clock) {
  return async (c: Context<Env>, next: () => Promise<void>) => {
    const account = await sessionAccount(db, clock(), c.req.header('Authorization'))
    if (!account) return fail(c, 'session_invalid')
    c.set('account', account)
    await next()
  }
}

export class BusinessError extends Error {
  constructor(readonly code: ErrorCode) { super(code) }
}

const messages: Record<ErrorCode, string> = {
  forbidden: '需要运营权限',
  quote_changed: '报价已变更，请重新选择',
  idempotency_conflict: '请求标识已用于其他操作',
  order_state_conflict: '当前状态无法关闭订单',
  state_conflict: '操作与当前状态冲突',
  version_conflict: '该版本或生效时间已存在',
  merge_ineligible: '该账号不符合合并条件',
  channel_unavailable: '支付渠道暂不可用',
  refund_ineligible: '该订单无法完整撤回，请人工核对',
  invalid_policy: '配置与商品或模型不匹配',
  invalid_merge_proof: '合并证明无效或已过期',
  invalid_request: '请求格式无效',
  invalid_callback: '微信授权回调无效',
  invalid_cursor: '分页参数无效',
  invalid_signature: '回调签名无效',
  session_invalid: '请重新登录',
  invalid_proof: '身份证明无效',
  insufficient_credits: '可用积分不足',
  signup_restricted: '需要有效的注册邀请码',
  reauth_required: '请重新验证身份',
  not_found: '找不到该记录',
  identity_conflict: '该身份需要认领或已绑定其他账号',
  last_identity: '账号至少需要保留一个登录身份',
  request_already_accepted: '该请求已被接收',
  challenge_expired: '验证挑战已到期或已失效',
  request_too_large: '请求超过大小或用量上限',
  rate_limited: '操作过于频繁，请稍后再试',
  model_failed: '模型调用未完成',
  billing_unavailable: 'Stripe 服务暂不可用',
  model_unavailable: '模型暂不可用',
  delivery_unavailable: '暂时无法发送验证码或发起授权',
  identity_provider_unavailable: '身份服务暂不可用，请稍后重试',
  service_unavailable: '服务暂不可用',
}

export function errorBody(code: ErrorCode, id: string, statusUrl?: string): z.output<typeof errorResponse> {
  return { error: { code, message: messages[code], requestId: id, ...(statusUrl ? { statusUrl } : {}) } }
}

export function fail(c: Context, code: ErrorCode, options?: { retryAfter?: number; statusUrl?: string }) {
  const submitted = requestId.safeParse(c.req.header('X-Request-ID'))
  const id = c.res.headers.get('X-Request-ID') ?? (submitted.success ? submitted.data : randomUUID())
  if (submitted.success) c.header('X-Request-ID', id)
  c.header('Cache-Control', 'no-store')
  if (code === 'rate_limited') c.header('Retry-After', String(options?.retryAfter ?? 1))
  return c.json(errorBody(code, id, options?.statusUrl), errorStatuses[code])
}

export async function body<T extends z.ZodType>(c: Context, schema: T) {
  return schema.safeParse(await c.req.json().catch(() => undefined))
}
