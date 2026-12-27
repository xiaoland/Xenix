import { createDecipheriv } from 'node:crypto'
import { request } from 'node:https'
import { serve } from '@hono/node-server'
import { Hono } from 'hono'
import { bodyLimit } from 'hono/body-limit'
import { z } from 'zod'
import { aiRequestResponse, requestId } from '../contract'
import type { Account } from './accounts'
import { proxy, type Gateway } from './gateway'
import { gatewayAccount } from './gateway-identity'
import { charge, runtimeConfig, selectRoute, tariff, type RuntimeConfig } from './gateway-pricing'
import { desktopTiming } from './traces'
import { fail, type Env } from './http'
import { loadGatewayConfig } from './config'
import type { Operation } from './wallet'

const secrets = z.object({
  LEDGER_HOST: z.ipv4(), LEDGER_TLS_NAME: z.hostname(), LEDGER_SERVICE_SECRET: z.string().min(43),
  GATEWAY_VERIFY_KEY: z.string().min(1), GATEWAY_CONFIG_KEY: z.string().min(1),
}).parse(process.env)
const issuer = 'https://' + secrets.LEDGER_TLS_NAME
const publicKey = Buffer.from(secrets.GATEWAY_VERIFY_KEY, 'base64').toString()
const configKey = Buffer.from(secrets.GATEWAY_CONFIG_KEY, 'base64')

async function internal(path: 'reserve' | 'settle' | 'status' | 'gateway-config', payload?: object) {
  return new Promise<{ status: number; value: unknown }>((resolve, reject) => {
    const req = request({
      host: secrets.LEDGER_HOST, port: 8789, servername: secrets.LEDGER_TLS_NAME,
      path: '/' + path, method: payload ? 'POST' : 'GET', signal: AbortSignal.timeout(5000),
      headers: payload ? { 'Content-Type': 'application/json', 'X-Xenix-Service': secrets.LEDGER_SERVICE_SECRET } : {},
    }, response => {
      let text = ''
      response.on('error', reject)
      response.setEncoding('utf8')
      response.on('data', chunk => {
        text += chunk
        if (text.length > 65536) response.destroy(new Error('internal response too large'))
      })
      response.on('end', () => {
        try { resolve({ status: response.statusCode!, value: text ? JSON.parse(text) : null }) }
        catch { reject(new Error('invalid internal response')) }
      })
    })
    req.on('error', reject)
    req.end(payload ? JSON.stringify(payload) : undefined)
  })
}

async function readConfig() {
  const res = await internal('gateway-config')
  if (res.status !== 200 || typeof res.value !== 'string') throw new Error('No gateway configuration')
  const data = Buffer.from(res.value, 'base64')
  const cipher = createDecipheriv('aes-256-gcm', configKey, data.subarray(0, 12))
  cipher.setAuthTag(data.subarray(-16))
  const clear = Buffer.concat([cipher.update(data.subarray(12, -16)), cipher.final()])
  return runtimeConfig.parse(JSON.parse(clear.toString()))
}

// Coalesce refreshes per instance. In-flight requests keep the same snapshot for settlement.
let cached: { config: RuntimeConfig; until: number } | undefined
let loading: Promise<RuntimeConfig> | undefined
async function snapshot() {
  if (cached && Date.now() < cached.until) return cached.config
  loading ??= readConfig().then(config => {
    cached = { config, until: Date.now() + 10_000 }
    return config
  }).finally(() => { loading = undefined })
  return loading
}

const grant = z.object({
  id: z.uuid(), owner: z.uuid(), accountId: z.uuid(), deadline: z.coerce.date(), budget: z.number().nonnegative(),
})
const rejected = z.enum(['session_invalid', 'invalid_request', 'model_unavailable', 'insufficient_credits', 'rate_limited'])
const admitted = z.union([
  z.object({ request: grant }), z.object({ error: rejected }),
  z.object({ replay: z.object({ id: z.uuid(), requestId, state: z.enum(['reserved','settled','released']), charged: z.number().nullable() }), conflict: z.boolean() }),
])
const terminal = z.object({
  state: z.enum(['released', 'settled']), charged: z.number().nonnegative(),
  outcome: z.enum(['completed','interrupted','model_failed','missing_usage','invalid_usage','deadline']),
})

function edge(runtime: RuntimeConfig, operation: Operation, account: Account, requested: string): Gateway {
  let upstreamStart = 0
  let status = 0
  const selected = selectRoute(runtime, requested, account.id)
  const route = selected ?? runtime[operation]
  const rate = tariff(runtime, operation, account.id, route)
  const config = loadGatewayConfig({
    ...process.env, CHAT_MODEL: operation === 'chat' ? selected?.model : runtime.chat.model, EMBEDDING_MODEL: runtime.embedding.model,
    MODEL_API_URL: route.baseUrl, MODEL_API_KEY: route.apiKey,
    ...(route.limits && {
      AI_MAX_INPUT_TOKENS: String(route.limits.input),
      ...('output' in route.limits
        ? { AI_MAX_OUTPUT_TOKENS: String(route.limits.output) }
        : { EMBEDDING_BATCH_SIZE: String(route.limits.batch) }),
    }),
  })
  return {
    config, highReasoning: Boolean(selected?.label), clock: () => new Date(),
    upstreamStatus(code) { status = code },
    async alreadyAccepted(_, id) {
      return (await internal('status', { accountId: account.id, requestId: id })).status === 200
    },
    async admit(c, limits) {
      const turn = z.uuid().optional().safeParse(c.req.header('X-Xenix-Turn-ID'))
      if (!turn.success) return { error: 'invalid_request' as const }
      const desktop = desktopTiming.safeParse({
        version: c.req.header('X-Xenix-Version'), connectMs: Number(c.req.header('X-Xenix-Connect-Ms')),
      })
      const budget = charge(rate, { inputTokens: limits.inputLimit, outputTokens: limits.outputLimit })
      const res = await internal('reserve', {
        ...limits, desktop: desktop.data, turnId: turn.data, accountId: account.id, sessionId: account.sessionId, quote: { budget, tariff: rate },
      })
      if (res.status !== 200) throw new Error('admission unavailable')
      const result = admitted.parse(res.value)
      if (!('request' in result)) return result
      if (result.request.deadline.getTime() <= Date.now() + 5000 || result.request.accountId !== account.id
        || result.request.budget !== budget) throw new Error('invalid reservation')
      upstreamStart = Date.now()
      return { request: { ...result.request, ...limits } }
    },
    async settle({ id, owner }, decision) {
      const evidence = decision.kind === 'release' ? decision : {
        kind: decision.kind, usage: decision.usage, charged: charge(rate, decision.usage),
      }
      const timing = { upstreamMs: Math.max(0, Date.now() - upstreamStart), status, revision: config.XENIX_REVISION }
      // Retry only the owner-bound, idempotent ledger receipt after an ambiguous network failure.
      // Never retry the billable model request. A definitive client error is final.
      const send = () => internal('settle', { id, owner, decision: evidence, timing })
      const first = await send().catch(() => undefined)
      const result = !first || first.status >= 500 ? await send() : first
      if (result.status !== 200) return
      const receipt = terminal.parse(result.value)
      if (receipt.charged !== ('charged' in evidence ? evidence.charged : 0)) return
      return receipt
    },
  }
}

const app = new Hono<Env>()
app.onError((_, c) => fail(c, 'service_unavailable'))
app.get('/healthz', c => c.json({ status: 'ok', service: 'xenix-gateway' }))
app.use('/v1/*', async (c, next) => {
  c.header('Cache-Control', 'no-store')
  const account = await gatewayAccount(c.req.header('Authorization'), issuer, publicKey)
  if (!account) return fail(c, 'session_invalid')
  c.set('account', account)
  await next()
})
app.use('/v1/*', bodyLimit({ maxSize: 32 * 1024 * 1024, onError: c => fail(c, 'request_too_large') }))
app.get('/v1/ai/requests/:id', async c => {
  const id = requestId.safeParse(c.req.param('id'))
  if (!id.success) return fail(c, 'not_found')
  const result = await internal('status', { requestId: id.data, accountId: c.get('account').id })
  if (result.status === 404) return fail(c, 'not_found')
  if (result.status !== 200) return fail(c, 'service_unavailable')
  c.header('X-Request-ID', id.data)
  return c.json(aiRequestResponse.parse(result.value))
})
app.post('/v1/chat/completions', async c => {
  const payload = await c.req.json<{ model?: unknown }>().catch(() => null)
  if (typeof payload?.model !== 'string') return fail(c, 'invalid_request')
  return proxy(c, edge(await snapshot(), 'chat', c.get('account'), payload.model), 'chat')
})
app.post('/v1/embeddings', async c => proxy(c, edge(await snapshot(), 'embedding', c.get('account'), 'embedding'), 'embedding'))
serve({ fetch: app.fetch, hostname: '0.0.0.0', port: 9000 })
