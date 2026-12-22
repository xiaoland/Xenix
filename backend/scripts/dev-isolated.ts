import { randomUUID } from 'node:crypto'
import { once } from 'node:events'
import { setTimeout as delay } from 'node:timers/promises'
import { createServer } from 'node:http'
import { serve } from '@hono/node-server'
import { getConnInfo } from '@hono/node-server/conninfo'
import { migrate } from 'drizzle-orm/node-postgres/migrator'
import pg from 'pg'
import {
  catalogResponse, challengeResponse, chatResponse, doubleDelivery, orderResponse, refundResponse, usageResponse,
  verifyResponse, walletResponse,
} from '../contract'
import { createApp } from '../src/app'
import { loadConfig } from '../src/config'
import { openDatabase } from '../src/db'
import { startRecovery } from '../src/recovery'

const host = '127.0.0.1'
const parent = new URL('postgres://xenix:xenix-dev-only@127.0.0.1:55492/xenix_credits')
const name = 'xenix_credits_test_' + randomUUID().replaceAll('-', '')
const admin = new pg.Client({ connectionString: parent.href })
const smoke = process.argv.includes('--smoke')
const operator = process.env.XENIX_TEST_ADMIN_TOKEN ?? randomUUID()
const shutdown = new Promise<void>((resolve) => {
  process.once('SIGINT', () => resolve())
  process.once('SIGTERM', () => resolve())
})

// Loopback fixtures return fixed values and never log or echo model input.
const model = createServer(async (req, res) => {
  let payload = ''
  for await (const chunk of req) payload += chunk
  let request: { stream?: boolean; input?: unknown }
  try {
    request = JSON.parse(payload)
  } catch {
    res.writeHead(400).end()
    return
  }
  if (req.url === '/v1/embeddings') {
    const count = Array.isArray(request?.input) ? request.input.length : 1
    const data = Array.from({ length: count }, (_, index) => ({ object: 'embedding', index, embedding: [0.1, 0.2] }))
    res.writeHead(200, { 'Content-Type': 'application/json' }).end(JSON.stringify({
      object: 'list', model: 'local-embedding', data, usage: { prompt_tokens: count, total_tokens: count },
    }))
    return
  }
  const answer = { role: 'assistant', content: '本地联调回复' }
  const shared = { id: 'chatcmpl_local', created: Math.floor(Date.now() / 1000), model: 'local' }
  const usage = { prompt_tokens: 2, completion_tokens: 2, total_tokens: 4 }
  if (request?.stream === true) {
    res.writeHead(200, { 'Content-Type': 'text/event-stream' })
    const chunk = { ...shared, object: 'chat.completion.chunk' }
    res.write('data: ' + JSON.stringify({ ...chunk, choices: [{ index: 0, delta: answer, finish_reason: 'stop' }] }) + '\n\n')
    res.write('data: ' + JSON.stringify({ ...chunk, choices: [], usage }) + '\n\n')
    res.end('data: [DONE]\n\n')
  } else {
    res.writeHead(200, { 'Content-Type': 'application/json' }).end(JSON.stringify({
      ...shared, object: 'chat.completion', choices: [{ index: 0, message: answer, finish_reason: 'stop' }], usage,
    }))
  }
})

async function seed(origin: string) {
  const effectiveAt = new Date().toISOString()
  async function write(path: string, body: object, method = 'POST') {
    const result = await fetch(origin + '/v1/admin/' + path, {
      method, redirect: 'error', headers: { Authorization: 'Bearer ' + operator,
        'Idempotency-Key': randomUUID(), 'Content-Type': 'application/json' },
      body: JSON.stringify({ ...body, reason: '本地临时库联调' }),
    })
    if (!result.ok) throw new Error(path + ' HTTP ' + result.status)
    await result.body?.cancel()
  }
  for (const kind of ['pack', 'plan']) {
    const path = 'catalog/products/' + kind
    await write(path, { kind, active: true, ...(kind === 'plan'
      ? { name: '联调套餐', family: 'test' } : { name: '联调积分包' }) }, 'PUT')
    await write(path + '/quotes', { version: 1, effectiveAt, currency: 'CNY', amount: kind === 'plan' ? 299 : 199,
      credits: 100, validDays: kind === 'plan' ? 30 : null })
  }
  await write('credit-grant-policies', { plan: 'signup', version: 1, effectiveAt, credits: 10, expiresAfterSeconds: 86400 })
  await write('model-rates', { model: 'chat', operation: 'chat', version: 1, effectiveAt,
    inputPerMillion: 100, outputPerMillion: 100 })
  await write('model-rates', { model: 'embedding', operation: 'embedding', version: 1, effectiveAt,
    inputPerMillion: 100, outputPerMillion: 0 })
  const catalog = catalogResponse.parse(await (await fetch(origin + '/v1/catalog')).json())
  if (catalog.items.length !== 2) throw new Error('Test catalog not ready')
  return catalog.items[0]!.quoteId
}

async function smokeJourney(origin: string, quoteId: string) {
  async function request(path: string, body?: object, bearer?: string, headers?: Record<string, string>) {
    const response = await fetch(origin + path, {
      method: body ? 'POST' : 'GET', redirect: 'error', signal: AbortSignal.timeout(5000),
      headers: { ...headers, ...(body ? { 'Content-Type': 'application/json' } : {}),
        ...(bearer ? { Authorization: 'Bearer ' + bearer } : {}) },
      body: body ? JSON.stringify(body) : undefined,
    })
    if (!response.ok) throw new Error(path + ' HTTP ' + response.status)
    return response.status === 204 ? null : response.json()
  }
  const challenge = challengeResponse.parse(await request('/v1/auth/challenges', {
    purpose: 'login', identity: { kind: 'email', email: 'local@example.com' },
  }))
  const { code } = doubleDelivery.parse(await request('/__dev/auth/outbox/' + challenge.challengeId))
  const login = verifyResponse.parse(await request('/v1/auth/challenges/' + challenge.challengeId + '/verify', { code }))
  if (login.status !== 'signed_in') throw new Error('Login failed')
  const { token } = login
  const order = orderResponse.parse(await request('/v1/orders', { quoteId, channel: 'wechat' }, token, { 'Idempotency-Key': randomUUID() }))
  if (!order.payment) throw new Error('Missing QR')
  const path = '/v1/orders/' + order.id
  async function waitFor(status: 'fulfilled' | 'refunded') {
    const until = Date.now() + 10000
    while (Date.now() < until) {
      if (orderResponse.parse(await request(path, undefined, token)).status === status) return
      await delay(200)
    }
    throw new Error('Order did not reach ' + status)
  }
  await request('/__dev/payments/wechat', { action: 'payment', orderId: order.id, result: 'paid' })
  await waitFor('fulfilled')
  const balance = async () => walletResponse.parse(await request('/v1/wallet', undefined, token)).available
  const paid = await balance()
  chatResponse.parse(await request('/v1/chat/completions', {
    model: 'chat', messages: [{ role: 'user', content: 'test' }], max_tokens: 10,
  }, token, { 'X-Request-ID': randomUUID() }))
  const usage = usageResponse.parse(await request('/v1/usage', undefined, token))
  const spent = await balance()
  if (usage.items[0]?.charged !== paid - spent || spent >= paid) throw new Error('Usage mismatch')
  const refund = refundResponse.parse(await request('/v1/admin/orders/' + order.id + '/refunds',
    { reason: '联调核验' }, operator, { 'Idempotency-Key': randomUUID() }))
  await request('/__dev/payments/wechat', { action: 'refund', refundId: refund.id, result: 'succeeded' })
  await waitFor('refunded')
  const returned = await balance()
  if (spent - returned !== order.quote.credits) throw new Error('Refund mismatch')
  console.log('付款、调用、退款后余额', paid, spent, returned)
}

async function run() {
  model.listen(0, host)
  await once(model, 'listening')
  const address = model.address()
  if (!address || typeof address === 'string') throw new Error('Missing loopback port')
  const database = new URL('/' + name, parent)
  const config = loadConfig({
    DATABASE_URL: database.href, NODE_ENV: 'development', HOST: host, PORT: process.env.XENIX_TEST_PORT,
    AUTH_SECRET: randomUUID(), EMAIL_PROVIDER: 'double', SMS_PROVIDER: 'double', WECHAT_LOGIN_PROVIDER: 'double',
    WECHAT_PAY_PROVIDER: 'double', ADMIN_TOKEN: operator, ADMIN_ACTOR: 'local-test', WALLET_RECOVERY_INTERVAL_MS: '500',
    EMBEDDING_MODEL: 'local-embedding', EMBEDDING_DIMENSIONS: '2', EMBEDDING_PROFILE: 'local-fixture',
    CHAT_MODEL: 'local', MODEL_API_URL: 'http://' + host + ':' + address.port + '/v1', MODEL_API_KEY: randomUUID(),
  })
  const service = openDatabase(database.href)
  try {
    await migrate(service.db, { migrationsFolder: 'drizzle' })
    const app = createApp(service.db, config, { connectionInfo: getConnInfo })
    const server = serve({ fetch: app.fetch, hostname: host, port: smoke ? 0 : config.PORT })
    if (!server.listening) await once(server, 'listening')
    const stop = startRecovery(app.commerce, config.WALLET_RECOVERY_INTERVAL_MS)
    try {
      const bound = server.address()
      if (!bound || typeof bound === 'string') throw new Error('Missing API port')
      const origin = 'http://' + host + ':' + bound.port
      const quoteId = await seed(origin)
      console.log('隔离消费 API 已就绪', origin, name)
      if (smoke) await smokeJourney(origin, quoteId)
      else await shutdown
    } finally {
      await new Promise<void>((resolve) => server.close(() => resolve()))
      await stop()
    }
  } finally {
    await service.close()
  }
}

await admin.connect()
try {
  await admin.query('CREATE DATABASE "' + name + '" TEMPLATE template0')
  try {
    await run()
  } finally {
    model.close()
    await admin.query('DROP DATABASE "' + name + '" WITH (FORCE)')
    console.log('已清理联调库', name)
  }
} finally {
  await admin.end()
}
