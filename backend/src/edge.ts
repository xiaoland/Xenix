import { context, propagation } from '@opentelemetry/api'
import { enableTracing, InvocationLog, observeHttp } from './instrumentation'
import { WebSocketServer } from 'ws'
import { speechSession } from './voice'
import { providerCost, speechTariff } from './gateway-pricing'
import { agent, agentBinary, alias } from './agentgateway'
import { accessSync, constants } from 'node:fs'
import { createDecipheriv, randomUUID } from 'node:crypto'
import { request } from 'node:https'
import { serve } from '@hono/node-server'
import { Hono } from 'hono'
import { bodyLimit } from 'hono/body-limit'
import { z } from 'zod'
import { aiRequestResponse, requestId } from '../contract'
import type { Account } from './accounts'
import { proxy, type Gateway } from './gateway'
import { gatewayAccount } from './gateway-identity'
import { charge, precharge, runtimeConfig, tariff, type RuntimeConfig, type Tariff } from './gateway-pricing'
import { desktopTiming, errorInfo, gatewayEvent } from './traces'
import { body, fail, type Env } from './http'
import { loadGatewayConfig } from './config'

// Do not advertise a healthy gateway if the runtime layer is missing or not executable.
accessSync(agentBinary, constants.X_OK)
const secrets = z.object({
  LEDGER_HOST: z.ipv4(), LEDGER_TLS_NAME: z.hostname(), LEDGER_SERVICE_SECRET: z.string().min(43),
  GATEWAY_VERIFY_KEY: z.string().min(1), GATEWAY_CONFIG_KEY: z.string().min(1),
}).parse(process.env)
const issuer = 'https://' + secrets.LEDGER_TLS_NAME
const publicKey = Buffer.from(secrets.GATEWAY_VERIFY_KEY, 'base64').toString()
const configKey = Buffer.from(secrets.GATEWAY_CONFIG_KEY, 'base64')

async function internal(path: 'reserve' | 'provider-receipt' | 'settle' | 'status' | 'gateway-config', payload?: object, requestKey?: string) {
  return new Promise<{ status: number; value: unknown }>((resolve, reject) => {
    const carrier = {}
    propagation.inject(context.active(), carrier)
    const req = request({
      host: secrets.LEDGER_HOST, port: 8789, servername: secrets.LEDGER_TLS_NAME,
      path: '/' + path, method: payload ? 'POST' : 'GET', signal: AbortSignal.timeout(5000),
      headers: payload ? { ...carrier, 'Content-Type': 'application/json', 'X-Xenix-Service': secrets.LEDGER_SERVICE_SECRET,
        ...(requestKey && { 'X-Request-ID': requestKey }) } : {},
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
        catch (cause) { reject(new Error('Invalid ' + path + ' HTTP ' + response.statusCode + ' response', { cause })) }
      })
    })
    req.on('error', reject)
    req.end(payload ? JSON.stringify(payload) : undefined)
  })
}

async function ledger(key: string, stage: 'reserve' | 'settle' | 'provider-receipt', payload: object) {
  const start = Date.now()
  try {
    const response = await internal(stage, payload, key)
    const { status, value } = response
    const receipt = stage === 'settle' || status >= 400 || (value && typeof value === 'object' && 'error' in value)
    console.log(JSON.stringify({ ...gatewayEvent(key, stage, status, Date.now() - start),
      at: new Date().toISOString(), receipt: receipt ? value : undefined,
      decision: 'decision' in payload ? payload.decision : undefined }))
    return response
  } catch (error) {
    console.error(JSON.stringify({ ...gatewayEvent(key, stage, 0, Date.now() - start),
      at: new Date().toISOString(), error: errorInfo(error) }))
    throw error
  }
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

function edge(runtime: RuntimeConfig, operation: 'chat' | 'embedding', account: Account, requested: string, endpoint: Awaited<ReturnType<typeof agent>>): Gateway {
  let requestKey = ''
  let upstreamStart = 0
  let status = 0
  const selected = operation === 'embedding' ? runtime.embedding : requested === 'title' ? runtime.title
    : requested === 'chat' ? runtime.chat : [runtime.chat, ...runtime.alternatives ?? []].find(r => r.label === requested)
  const route = selected ?? runtime[operation]
  const rate: Tariff = { ...tariff(runtime, operation, account.id, route),
    source: new URL(route.baseUrl).hostname === 'api.deepseek.com' ? 'deepseek' : 'bailian' }
  let provider = rate.source
  const config = loadGatewayConfig({
    ...process.env, CHAT_MODEL: selected && alias(runtime, selected), EMBEDDING_MODEL: 'embedding',
    MODEL_API_URL: endpoint.url, MODEL_API_KEY: endpoint.secret,
    ...(route.limits && {
      AI_MAX_INPUT_TOKENS: String(route.limits.input),
      ...('output' in route.limits
        ? { AI_MAX_OUTPUT_TOKENS: String(route.limits.output) }
        : { EMBEDDING_BATCH_SIZE: String(route.limits.batch) }),
    }),
  })
  return {
    config, hosted: true, clock: () => new Date(),
    report(step, detail) {
      const event = { ...gatewayEvent(requestKey, 'model', typeof detail.status === 'number' ? detail.status : status, Date.now() - upstreamStart), step,
        at: new Date().toISOString(), requested, provider, model: route.model, configRevision: runtime.revision, detail }
      const keys = [endpoint.secret, route.apiKey, ...route.pool?.map(item => item.apiKey) ?? []]
      console.log(JSON.stringify(event, (_, value) => typeof value === 'string'
        ? keys.reduce((text, key) => text.replaceAll(key, '[redacted]'), value) : value))
    },
    upstreamStatus(code, source, providerRequestId) {
      status = code
      console.log(JSON.stringify({ ...gatewayEvent(requestKey, 'upstream', code, Date.now() - upstreamStart),
        at: new Date().toISOString(), requested, model: route.model, source, providerRequestId, configRevision: runtime.revision }))
      if (source === 'bailian' || source === 'deepseek') provider = source
    },
    async alreadyAccepted(_, id) {
      return (await internal('status', { accountId: account.id, requestId: id }, id)).status === 200
    },
    async admit(c, limits, estimatedInput) {
      const turn = z.uuid().optional().safeParse(c.req.header('X-Xenix-Turn-ID'))
      if (!turn.success) return { error: 'invalid_request' as const }
      const desktop = desktopTiming.safeParse({
        version: c.req.header('X-Xenix-Version'), connectMs: Number(c.req.header('X-Xenix-Connect-Ms')),
      })
      const prompt = charge(rate, { inputTokens: estimatedInput, outputTokens: 0 })
      const budget = charge(rate, { inputTokens: limits.inputLimit, outputTokens: limits.outputLimit })
      const hold = precharge(runtime, prompt, budget)
      requestKey = limits.requestId
      const res = await ledger(requestKey, 'reserve', {
        ...limits, desktop: desktop.data, turnId: turn.data, accountId: account.id, sessionId: account.sessionId, quote: { budget, hold, trustAboveCredits: runtime.trustAboveCredits, tariff: rate },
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
        provider, ...(decision.estimated ? { estimated: true } : { providerCost: providerCost(rate, decision.usage) }),
      }
      const timing = { upstreamMs: Math.max(0, Date.now() - upstreamStart), status, revision: config.XENIX_REVISION }
      // Retry only the owner-bound, idempotent ledger receipt after an ambiguous network failure.
      // Never retry the billable model request. A definitive client error is final.
      const send = () => ledger(requestKey, 'settle', { id, owner, decision: evidence, timing })
      const first = await send().catch(() => undefined)
      const result = !first || first.status >= 500 ? await send() : first
      if (result.status !== 200) return
      const receipt = terminal.parse(result.value)
      if (receipt.charged !== ('charged' in evidence ? evidence.charged : 0)) {
        this.report?.('charge_mismatch', { receipt, evidence })
        return
      }
      return receipt
    },
  }
}

enableTracing('xenix-gateway', process.env.XENIX_REVISION ?? '00000000', new InvocationLog('gateway'))
const app = new Hono<Env>()
app.use('*', observeHttp('gateway'))
app.onError((_, c) => fail(c, 'service_unavailable'))
app.notFound(c => fail(c, 'not_found'))
app.use('*', async (c, next) => {
  const start = Date.now()
  await next()
  if (!c.var.rejection) return
  const { id, code, reason } = c.var.rejection
  console.log(JSON.stringify({ ...gatewayEvent(id, 'http', c.res.status, Date.now() - start),
    at: new Date().toISOString(), path: c.req.path, method: c.req.method, code, reason, error: c.error && errorInfo(c.error) }))
})
app.get('/healthz', c => {
  c.header('X-Xenix-Revision', process.env.XENIX_REVISION ?? '00000000')
  return c.json({ status: 'ok', service: 'xenix-gateway' })
})
app.use('/v1/*', async (c, next) => {
  c.header('Cache-Control', 'no-store')
  const { account, reason } = await gatewayAccount(c.req.header('Authorization'), issuer, publicKey)
  if (!account) return fail(c, 'session_invalid', { reason })
  c.set('account', account)
  await next()
})
app.use('/v1/*', bodyLimit({ maxSize: 32 * 1024 * 1024, onError: c => fail(c, 'request_too_large') }))
app.get('/v1/ai/requests/:id', async c => {
  const id = requestId.safeParse(c.req.param('id'))
  if (!id.success) return fail(c, 'not_found')
  const result = await internal('status', { requestId: id.data, accountId: c.get('account').id }, id.data)
  if (result.status === 404) return fail(c, 'not_found')
  if (result.status !== 200) return fail(c, 'service_unavailable')
  c.header('X-Request-ID', id.data)
  return c.json(aiRequestResponse.parse(result.value))
})
app.post('/v1/chat/completions', async c => {
  const payload = await body(c, z.object({ model: z.string() }))
  if (!payload.success) return fail(c, 'invalid_request')
  const runtime = await snapshot()
  return proxy(c, edge(runtime, 'chat', c.get('account'), payload.data.model, await agent(runtime)), 'chat')
})
app.post('/v1/embeddings', async c => {
  const runtime = await snapshot()
  return proxy(c, edge(runtime, 'embedding', c.get('account'), 'embedding', await agent(runtime)), 'embedding')
})
const server = serve({ fetch: app.fetch, hostname: '0.0.0.0', port: 9000 })

// FC forwards WebSocket upgrades to the same custom runtime as ordinary HTTP.
const sockets = new WebSocketServer({ noServer: true, perMessageDeflate: false, maxPayload: 32 * 1024 })
server.on('upgrade', (req, socket, head) => {
  const started = Date.now()
  const id = requestId.safeParse(req.headers['x-request-id'])
  const voiceKey = id.success ? id.data : randomUUID()
  let apiKey: string | undefined
  function diagnose(step: string, fields: Record<string, unknown>, status = 0) {
    const event = gatewayEvent(voiceKey, 'voice', status, Date.now() - started)
    const speech = { step, ...fields }
    // Preserve provider errors, including those that quote the credential.
    console.log(JSON.stringify({ ...event, at: new Date().toISOString(), speech }, (_, value) =>
      apiKey && typeof value === 'string' ? value.replaceAll(apiKey, '[redacted]') : value))
  }
  function reject(code: number, reason: string, detail?: unknown) {
    diagnose('upgrade_rejected', { reason, detail }, code)
    socket.end('HTTP/1.1 ' + code + ' Rejected\r\nConnection: close\r\n\r\n')
  }
  socket.on('error', () => socket.destroy())
  void (async () => {
    const url = new URL(req.url ?? '', 'http://localhost')
    if (url.pathname !== '/v1/realtime' || url.searchParams.get('model') !== 'transcription') return reject(404, 'unknown_route')
    const { account, reason } = await gatewayAccount(req.headers.authorization, issuer, publicKey)
    if (!account) return reject(401, 'session_invalid', reason)
    if (!id.success) return reject(400, 'request_id_invalid')
    const runtime = await snapshot()
    if (!runtime.transcription) return reject(404, 'transcription_disabled')
    apiKey = runtime.transcription.apiKey
    let upstreamStart = started
    let handshakeStatus = 0
    const rate = speechTariff(runtime, account.id)
    const secondsLimit = Math.ceil(Number(process.env.AI_TIMEOUT_MS ?? 120000) / 1000)
    sockets.handleUpgrade(req, socket, head, ws => speechSession(ws, runtime, account.id, {
      diagnose,
      upstreamStatus(status, durationMs) {
        handshakeStatus = status
        console.log(JSON.stringify(gatewayEvent(voiceKey, 'upstream', status, durationMs)))
      },
      async admit(budget, estimate) {
        const hold = precharge(runtime, estimate, budget)
        const res = await ledger(voiceKey, 'reserve', {
          accountId: account.id, sessionId: account.sessionId, requestId: id.data,
          operation: 'transcription', inputLimit: 1, outputLimit: 0, quote: { budget, hold, trustAboveCredits: runtime.trustAboveCredits, tariff: rate },
        })
        if (res.status !== 200) return { error: 'service_unavailable' }
        const decision = admitted.parse(res.value)
        if ('request' in decision) {
          upstreamStart = Date.now()
          return decision.request
        }
        return { error: 'error' in decision ? decision.error : 'request_already_accepted' }
      },
      async bind({ id, owner }, reference) {
        return (await ledger(voiceKey, 'provider-receipt', { id, owner, reference })).status === 204
      },
      async settle({ id, owner }, seconds, interrupted, failure = 'model_failed') {
        const usage = { inputTokens: 0, cachedTokens: 0, outputTokens: 0, audioSeconds: seconds }
        const decision = seconds === undefined ? { kind: 'release', failure } : {
          kind: interrupted ? 'interrupted' : 'completed', usage, charged: charge(rate, usage), provider: 'bailian', providerCost: providerCost(rate, usage),
        }
        const timing = { upstreamMs: Math.max(0, Date.now() - upstreamStart), status: handshakeStatus,
          revision: process.env.XENIX_REVISION ?? '00000000' }
        const send = () => ledger(voiceKey, 'settle', { id, owner, decision, timing })
        let result = await send().catch(() => undefined)
        if (!result || result.status >= 500) result = await send()
        const receipt = terminal.safeParse(result.value)
        diagnose('settlement', { decision, receipt: receipt.success ? receipt.data : undefined }, result.status)
      },
    }, secondsLimit))
  })().catch(error => reject(503, 'service_unavailable', errorInfo(error)))
})
