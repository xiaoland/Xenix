import assert from 'node:assert/strict'
import { spawn } from 'node:child_process'
import { createHash, randomUUID, scryptSync } from 'node:crypto'
import { once } from 'node:events'
import { readFile, writeFile } from 'node:fs/promises'
import { createServer } from 'node:http'
import { setTimeout as delay } from 'node:timers/promises'
import { test } from 'node:test'
import { serve } from '@hono/node-server'
import { getConnInfo } from '@hono/node-server/conninfo'
import { eq } from 'drizzle-orm'
import { migrate } from 'drizzle-orm/node-postgres/migrator'
import pg from 'pg'
import Stripe from 'stripe'
import {
  createApp, loadConfig, openDatabase, aiRequests, finish, grantCredits, recordUsage, recoverWallets, reserve,
} from '../dist/test-support.js'
import { endpoints, errorResponse, errorStatuses, streamEvent } from '../dist/contract.js'
import { commerceTests } from './commerce.mjs'

const adminUrl = new URL(process.env.XENIX_TEST_DATABASE_URL ?? process.env.DATABASE_URL
  ?? 'postgres://xenix:xenix-dev-only@127.0.0.1:55492/xenix_credits')
const devHost = adminUrl.hostname === '127.0.0.1' && adminUrl.port === '55492' && adminUrl.pathname === '/xenix_credits'
const ciHost = process.env.GITHUB_ACTIONS === 'true' && adminUrl.hostname === '127.0.0.1'
  && adminUrl.port === '55482' && adminUrl.pathname === '/xenix_consumer'
assert.ok((devHost || ciHost) && !adminUrl.search && adminUrl.protocol === 'postgres:',
  'Tests require the designated local PostgreSQL instance')

const examplePath = new URL('../contract/examples.json', import.meta.url)
const recordExamples = process.env.XENIX_RECORD_CONTRACT_EXAMPLES === '1'
const examples = recordExamples ? {} : JSON.parse(await readFile(examplePath, 'utf8'))
const checked = new Map()
const uuidFixture = '00000000-0000-4000-8000-000000000001'
const tokenFixture = 'a'.repeat(42) + 'Y'
const markedText = 'CONTENT_MUST_NOT_PERSIST_182D'
const localSecret = 'whsec_test_fixture'
const emailInput = (email, purpose = 'login', inviteCode) => ({
  purpose, identity: { kind: 'email', email }, ...(inviteCode ? { inviteCode } : {}),
})
const invite = 'test-invitation'
const chat = { model: 'chat', max_tokens: 4, messages: [{ role: 'user', content: markedText }] }
const embed = { model: 'embedding', input: markedText }
const stripeCheckout = 'https://checkout.stripe.com/test-fixture'
const stripePortal = 'https://billing.stripe.com/test-fixture'
const names = {
  health: 'GET /healthz', me: 'GET /v1/me', challenge: 'POST /v1/auth/challenges',
  verify: 'POST /v1/auth/challenges/{id}/verify', callback: 'GET /v1/auth/wechat/callback',
  identityList: 'GET /v1/me/identities', unlink: 'DELETE /v1/me/identities/{id}',
  sessions: 'GET /v1/auth/sessions', signout: 'DELETE /v1/auth/session',
  otherSession: 'DELETE /v1/auth/sessions/{id}', allSessions: 'DELETE /v1/auth/sessions',
  wallet: 'GET /v1/wallet', entries: 'GET /v1/wallet/entries', usage: 'GET /v1/usage',
  chat: 'POST /v1/chat/completions', embeddings: 'POST /v1/embeddings', request: 'GET /v1/ai/requests/{requestId}',
  checkout: 'POST /v1/billing/checkout', portal: 'POST /v1/billing/portal', webhook: 'POST /v1/billing/webhook',
  outbox: 'GET /__dev/auth/outbox/{id}', delivery: 'POST /__dev/auth/delivery/{kind}',
  wechatGet: 'GET /__dev/auth/wechat/authorize', wechatPost: 'POST /__dev/auth/wechat/authorize',
}
const sample = (endpoint, label) => ({ sample: [names[endpoint], label] })

function comparable(value, key = '') {
  if (Array.isArray(value)) return value.map((item) => comparable(item))
  if (value && typeof value === 'object') {
    return Object.fromEntries(Object.entries(value).map(([field, entry]) => [field, comparable(entry, field)]))
  }
  if (typeof value !== 'string') return value
  if (['sourceProof', 'targetProof'].includes(key)) return tokenFixture
  if (key === 'codeUrl' && value.startsWith('weixin://wxpay/bizpayurl?pr=TEST')) return '<test-qr>'
  if (key.startsWith('wechatpay-') && key !== 'wechatpay-serial') return '<' + key + '>'
  if (key === 'body' && value.includes('"resource_type":"encrypt-resource"')) return '<encrypted-notice>'
  if (key === 'date' && /^\d{4}-\d\d-\d\d$/.test(value)) return '<bill-date>'
  if (['cursor', 'nextCursor'].includes(key)) return '<cursor>'
  if (key === 'stripe-signature' && value.startsWith('t=')) return '<test-signature>'
  if (/^[\da-f]{8}-(?:[\da-f]{4}-){3}[\da-f]{12}$/.test(value)) return uuidFixture
  if (/^\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d\.\d{3}Z$/.test(value)) return '<time>'
  if (/^[\w-]{43}$/.test(value) && ['token', 'claimToken', 'proof', 'state', 'code'].includes(key)) return tokenFixture
  if (/^\d{6}$/.test(value) && key === 'code') return '123456'
  if (key === 'id' && /^\d+$/.test(value)) return '<ledger-entry>'
  if (key === 'reference' && value.startsWith('opening:0001:')) return 'opening:0001:' + uuidFixture
  if (value.startsWith('http://127.0.0.1:') && ['callbackUrl', 'authorizationUrl'].includes(key)) {
    const url = new URL(value)
    for (const key of ['state', 'code']) if (url.searchParams.has(key)) url.searchParams.set(key, tokenFixture)
    url.port = '8788'
    return url.href
  }
  if (value.startsWith('/v1/ai/requests/')) return '/v1/ai/requests/' + uuidFixture
  return value
}

function validateExample(endpoint, example) {
  if (example.status >= 400) {
    assert.deepEqual(errorResponse.parse(example.body), example.body)
    assert.ok(endpoint.errors.includes(example.body.error.code), example.body.error.code)
    assert.equal(example.status, errorStatuses[example.body.error.code])
    return
  }
  const schema = endpoint.responses[example.status]
  assert.ok(schema, String(example.status))
  assert.deepEqual(schema.parse(example.body), example.body)
  for (const section of ['headers', 'params', 'query', 'body']) {
    if (endpoint[section]) assert.equal(endpoint[section].safeParse(example.request[section] ?? {}).success, true, section)
  }
}

function verifyExample(name, label, actual) {
  const endpoint = endpoints[name]
  assert.ok(endpoint, name)
  validateExample(endpoint, actual)
  if (recordExamples) (examples[name] ??= {})[label] = actual
  const expected = examples[name]?.[label]
  assert.ok(expected, name + ' / ' + label)
  validateExample(endpoint, expected)
  assert.equal(actual.status, expected.status)
  assert.deepEqual(comparable(actual.request), comparable(expected.request), name + ' / ' + label + ' request')
  assert.deepEqual(comparable(actual.body), comparable(expected.body), name + ' / ' + label)
  assert.equal(actual.contentType, expected.contentType)
  assert.equal(actual.retryAfter, expected.retryAfter)
  assert.equal(actual.echoedRequestId !== undefined, expected.echoedRequestId !== undefined)
  if (actual.echoedRequestId) {
    assert.equal(actual.echoedRequestId, actual.request.headers?.['x-request-id'] ?? actual.request.params?.requestId)
    if (actual.status >= 400) assert.equal(actual.body.error.requestId, actual.echoedRequestId)
  }
  if (!checked.has(name)) checked.set(name, new Set())
  checked.get(name).add(label)
}

function parseEvents(text) {
  return text.trim().split(/\r?\n\r?\n/).filter(Boolean).map((frame) => {
    const lines = frame.split(/\r?\n/)
    const event = lines.find((line) => line.startsWith('event: '))?.slice(7)
    const data = lines.filter((line) => line.startsWith('data: ')).map((line) => line.slice(6)).join('\n')
    const obj = { ...(event ? { event } : {}), data: data === '[DONE]' ? data : JSON.parse(data) }
    assert.deepEqual(streamEvent.parse(obj), obj)
    return obj
  })
}

async function disposableDatabase(t) {
  const parent = new pg.Client({ connectionString: adminUrl.href })
  await parent.connect()
  const dbName = 'xenix_credits_test_' + randomUUID().replaceAll('-', '')
  const databaseUrl = new URL(adminUrl)
  databaseUrl.pathname = '/' + dbName
  let created = false
  let pgClient
  let service
  const listeners = []
  t.after(async () => {
    for (const listener of listeners) {
      const closed = new Promise((resolve) => listener.close(resolve))
      listener.closeAllConnections()
      await closed
    }
    try {
      await service?.close()
      await pgClient?.end()
    } finally {
      try {
        if (created) await parent.query('DROP DATABASE "' + dbName + '" WITH (FORCE)')
      } finally {
        await parent.end()
      }
    }
  })
  await parent.query('CREATE DATABASE "' + dbName + '" TEMPLATE template0')
  created = true
  pgClient = new pg.Client({ connectionString: databaseUrl.href })
  await pgClient.connect()
  service = openDatabase(databaseUrl.href)
  return { databaseUrl: databaseUrl.href, sql: (text, params) => pgClient.query(text, params), db: service.db, listeners }
}

async function installLegacy(sql) {
  const initial = await readFile(new URL('../drizzle/0000_modern_the_hand.sql', import.meta.url), 'utf8')
  const journal = JSON.parse(await readFile(new URL('../drizzle/meta/_journal.json', import.meta.url), 'utf8'))
  await sql(initial)
  await sql('create schema drizzle; create table drizzle.__drizzle_migrations (id serial primary key, hash text not null, created_at bigint)')
  await sql('insert into drizzle.__drizzle_migrations (hash, created_at) values ($1, $2)',
    [createHash('sha256').update(initial).digest('hex'), journal.entries[0].when])
  const accountId = '10000000-0000-4000-8000-000000000001'
  const email = 'legacy@example.com'
  const password = 'legacy-password-only-test'
  const salt = 'legacy-salt-test'
  const token = 'b'.repeat(42) + 'Y'
  await sql('insert into accounts (id, email, "passwordHash", credits) values ($1, $2, $3, 17)',
    [accountId, email, salt + ':' + scryptSync(password, salt, 32).toString('hex')])
  await sql(`insert into credit_ledger (reference, "accountId", amount, reason, "createdAt") values
    ('stripe:checkout:cs_old', $1, 20, 'topup', '2026-01-01'),
    ('model:legacy-request', $1, -3, 'model', '2026-01-02')`, [accountId])
  await sql(`insert into sessions values ($1, $2, '2090-01-01')`,
    [createHash('sha256').update(token).digest('hex'), accountId])
  await sql(`insert into subscriptions values ('sub_old', $1, 'cus_old', 'active')`, [accountId])
  return { accountId, email, password, token }
}

function fakeModelAndBilling() {
  const upstreamTraffic = []
  const subscribed = new Map()
  const stripeTraffic = []
  const stripeSessions = new Map()
  const stripeRefunds = new Map()
  let mode = 'normal'
  const chunk = (choice, usage) => JSON.stringify({
    id: 'chatcmpl_test', object: 'chat.completion.chunk', created: 100,
    model: 'private-upstream-chat', choices: choice ? [{ index: 0, ...choice }] : [],
    ...(usage ? { usage } : {}),
  })
  const usage = { prompt_tokens: 2, completion_tokens: 2, total_tokens: 4 }
  const server = createServer(async (req, res) => {
    const url = req.url
    let payload = ''
    for await (const data of req) payload += data
    const send = (value) => res.writeHead(200, { 'Content-Type': 'application/json' }).end(JSON.stringify(value))
    if (url?.startsWith('/v1/checkout/') || url?.startsWith('/v1/refunds') ||
        url?.startsWith('/v1/billing_portal/') || url?.startsWith('/v1/subscriptions/')) {
      stripeTraffic.push({ url, form: payload, key: req.headers['idempotency-key'] })
      const form = new URLSearchParams(payload)
      const orderId = form.get('metadata[xenixOrderId]')
      const list = (collection) => send({ object: 'list', data: [...collection.values()], has_more: false })
      if (url.startsWith('/v1/checkout/sessions?')) return list(stripeSessions)
      if (url.startsWith('/v1/refunds?')) return list(stripeRefunds)
      if (url === '/v1/checkout/sessions' && orderId) {
        const id = 'cs_' + orderId
        const session = { id, metadata: { xenixOrderId: orderId }, mode: form.get('mode'), payment_status: 'unpaid',
          client_reference_id: form.get('client_reference_id'), currency: form.get('line_items[0][price_data][currency]'),
          amount_total: Number(form.get('line_items[0][price_data][unit_amount]')), url: stripeCheckout }
        stripeSessions.set(id, session)
        return send(session)
      }
      if (url.startsWith('/v1/checkout/sessions/cs_') && !url.includes('/line_items')) {
        const session = stripeSessions.get(url.split('/')[4])
        if (url.endsWith('/expire')) session.status = 'expired'
        return send(session)
      }
      if (url === '/v1/refunds' && orderId) {
        const xenixRefundId = form.get('metadata[xenixRefundId]')
        const row = { id: 're_' + xenixRefundId, metadata: { xenixOrderId: orderId, xenixRefundId },
          amount: Number(form.get('amount')), currency: 'cny', payment_intent: form.get('payment_intent'), status: 'pending' }
        stripeRefunds.set(row.id, row)
        return send(row)
      }
      if (url.startsWith('/v1/refunds/re_')) return send(stripeRefunds.get(url.split('/').at(-1)))
      if (url.includes('/line_items')) return send({ object: 'list', data: [{ price: { id: 'price_topup' }, quantity: 1 }] })
      if (url === '/v1/checkout/sessions') return send({ url: stripeCheckout })
      if (url === '/v1/billing_portal/sessions') return send({ url: stripePortal })
      const sub = subscribed.get(url.split('/').at(-1))
      if (sub) return send(sub)
      return res.writeHead(404).end()
    }
    const body = JSON.parse(payload)
    upstreamTraffic.push({ url, body, auth: req.headers.authorization })
    if (mode === 'unavailable') return res.writeHead(503).end(markedText + '_UPSTREAM_ERROR')
    if (url === '/v1/embeddings') {
      const input = Array.isArray(body.input) ? body.input : [body.input]
      return send({
        object: 'list', model: body.model,
        data: input.map((_, index) => ({ object: 'embedding', index, embedding: mode === 'bad-dimensions' ? [0.2] : [0.1, 0.2] })),
        usage: { prompt_tokens: 2, total_tokens: 2 },
      })
    }
    if (!body.stream) return send({
      id: 'chatcmpl_test', object: 'chat.completion', model: body.model, created: 100,
      choices: [{ index: 0, message: { role: 'assistant', content: 'model response' }, finish_reason: 'stop' }],
      ...(mode === 'missing' ? {} : { usage }),
    })
    res.writeHead(200, { 'Content-Type': 'text/event-stream' })
    if (mode === 'empty') return res.end('data: ' + chunk(null, usage) + '\r\n\r\n')
    res.write(': fake upstream\r\n\r\ndata: ' + chunk({
      delta: { tool_calls: [{ index: 0, id: 'call_fixture', type: 'function', function: { name: 'inspect', arguments: '{}' } }] },
      finish_reason: null,
    }) + '\r\n\r\n')
    if (mode === 'hang') return
    if (mode === 'slow' || mode === 'slow-missing') await delay(150)
    if (mode === 'truncated') {
      await delay(30)
      res.destroy()
      return
    }
    res.write('data: ' + chunk({ delta: {}, finish_reason: 'stop' }) + '\n\n')
    if (mode !== 'missing' && mode !== 'slow-missing') {
      const payload = mode === 'over-budget' ? { prompt_tokens: 2, completion_tokens: 500, total_tokens: 502 } : usage
      res.write('data: ' + chunk(null, payload) + '\n\n')
    }
    if (mode === 'usage-then-truncated') {
      await delay(30)
      res.destroy()
      return
    }
    res.end('data: [DONE]\n\n')
  }).listen(0, '127.0.0.1')
  return { server, subscribed, upstreamTraffic, stripeTraffic, stripeSessions, stripeRefunds, mode: (value) => { mode = value } }
}
test('消费后端通过隔离 PostgreSQL、真实 HTTP 与本地上游验收', { timeout: 150_000 }, async (t) => {
  const logs = []
  t.mock.method(console, 'error', (...args) => logs.push(args))
  const { databaseUrl, sql, db, listeners } = await disposableDatabase(t)
  const legacy = await installLegacy(sql)
  const fake = fakeModelAndBilling()
  listeners.push(fake.server)
  if (!fake.server.listening) await once(fake.server, 'listening')
  const host = '127.0.0.1'
  const upstreamPort = fake.server.address().port
  const env = {
    DATABASE_URL: databaseUrl, NODE_ENV: 'test', HOST: host,
    SIGNUP_INVITE_CODE: invite, AUTH_SECRET: 'local-fixture-key-do-not-deploy-123456789',
    EMAIL_PROVIDER: 'double', SMS_PROVIDER: 'double', WECHAT_LOGIN_PROVIDER: 'double',
    WECHAT_PAY_PROVIDER: 'double', ADMIN_TOKEN: 'test-admin-' + randomUUID(), ADMIN_ACTOR: 'test-operator',
    MODEL_API_URL: 'http://' + host + ':' + upstreamPort + '/v1', MODEL_API_KEY: 'private-upstream-test-secret',
    CHAT_MODEL: 'private-upstream-chat', EMBEDDING_MODEL: 'private-upstream-embedding',
    EMBEDDING_DIMENSIONS: '2', EMBEDDING_PROFILE: 'fixture-vectors-v1',
    AI_MAX_OUTPUT_TOKENS: '64', AI_TIMEOUT_MS: '1500', AI_DISCONNECT_GRACE_MS: '500',
    STRIPE_SECRET_KEY: 'sk_test_fixture', STRIPE_WEBHOOK_SECRET: localSecret,
    STRIPE_TOPUP_PRICE: 'price_topup', STRIPE_TOPUP_CREDITS: '20',
    STRIPE_SUBSCRIPTION_PRICE: 'price_subscription', STRIPE_SUBSCRIPTION_CREDITS: '50',
    BILLING_RETURN_URL: 'https://example.com/account',
  }
  const stripe = new Stripe(env.STRIPE_SECRET_KEY, { host, port: upstreamPort, protocol: 'http', maxNetworkRetries: 0 })
  const config = loadConfig(env)
  let ms = Date.now() + 10_000
  const clock = () => new Date(ms)
  const advance = (delta) => { ms += delta }
  const application = createApp(db, config, { clock, stripe, connectionInfo: getConnInfo })
  const api = serve({ fetch: application.fetch, hostname: host, port: 0 })
  listeners.push(api)
  if (!api.listening) await once(api, 'listening')
  const origin = 'http://' + host + ':' + api.address().port

  async function fetchApi(path, options = {}) {
    const { method = 'GET', body, token, id, proof, headers, signal } = options
    return fetch(origin + path, {
      method, signal, headers: {
        ...(body !== undefined ? { 'Content-Type': 'application/json' } : {}),
        ...(token ? { Authorization: 'Bearer ' + token } : {}),
        ...(id ? { 'X-Request-ID': id } : {}),
        ...(proof ? { 'X-Reauth-Proof': proof } : {}),
        ...headers,
      },
      ...(body !== undefined ? { body: typeof body === 'string' ? body : JSON.stringify(body) } : {}),
    })
  }

  async function call(path, { status = 200, code, sample, ...options } = {}) {
    const res = await fetchApi(path, options)
    const type = res.headers.get('content-type')?.split(';')[0] ?? null
    const body = res.status === 204 ? null : type === 'text/event-stream'
      ? parseEvents(await res.text()) : type === 'application/json' ? await res.json() : await res.text()
    assert.equal(res.status, status, path + ' ' + JSON.stringify(body))
    assert.equal(res.headers.get('cache-control'), 'no-store')
    if (code) assert.equal(body.error.code, code, path)
    if (res.status >= 400) assert.deepEqual(errorResponse.parse(body), body)
    const retry = res.headers.get('retry-after')
    if (res.status === 429) assert.ok(/^\d+$/.test(retry))
    {
      const url = new URL(path, origin)
      const name = Object.keys(endpoints).find((key) => {
        const [method, route] = key.split(' ')
        return method === (options.method ?? 'GET') && new RegExp('^' + route.replace(/\{\w+\}/g, '[^/]+') + '$').test(url.pathname)
      })
      assert.ok(name, path)
      if (sample) assert.equal(sample[0], name)
      const template = name.split(' ')[1].split('/')
      const fields = url.pathname.split('/')
      const params = Object.fromEntries(template.map((key, index) => [key, fields[index]])
        .filter(([key]) => key.startsWith('{')).map(([key, value]) => [key.slice(1, -1), value]))
      const headers = {
        ...(options.token ? { authorization: 'Bearer ' + tokenFixture } : {}),
        ...(options.id ? { 'x-request-id': options.id } : {}),
        ...(options.proof ? { 'x-reauth-proof': tokenFixture } : {}),
        ...options.headers,
      }
      const request = {
        ...(Object.keys(params).length ? { params } : {}),
        ...(url.search ? { query: Object.fromEntries(url.searchParams) } : {}),
        ...(Object.keys(headers).length ? { headers } : {}),
        ...(options.body !== undefined ? { body: options.body } : {}),
      }
      const exchange = {
        request, status, contentType: type, body, ...(retry ? { retryAfter: Number(retry) } : {}),
        ...(res.headers.has('x-request-id') ? { echoedRequestId: res.headers.get('x-request-id') } : {}),
      }
      if (sample) verifyExample(name, sample[1], exchange)
      else validateExample(endpoints[name], exchange)
    }
    return body
  }

  const challenge = (input, options = {}) => call('/v1/auth/challenges', { method: 'POST', body: input, status: 201, ...options })
  const verify = (id, body, options = {}) => call('/v1/auth/challenges/' + id + '/verify', { method: 'POST', body, ...options })
  const outbox = (id, options = {}) => call('/__dev/auth/outbox/' + id, options)
  const wallet = (token) => call('/v1/wallet', { token })
  async function login(email, extra = {}) {
    const { challengeId } = await challenge(emailInput(email, 'login', invite))
    return verify(challengeId, { code: (await outbox(challengeId)).code, ...extra })
  }
  async function prove(token, identityId, scope) {
    const { challengeId } = await challenge({ purpose: 'reauth', identityId, scope }, { token })
    return (await verify(challengeId, { code: (await outbox(challengeId)).code }, { token })).proof
  }
  let signedIn
  let wechatSession
  let legacySession

  await t.test('0000 迁移保留历史、吊销旧会话，认领须双重证明', async () => {
    await call('/healthz', { status: 503, code: 'service_unavailable', ...sample('health', 'unavailable') })
    await call('/v1/catalog', { status: 503, code: 'service_unavailable', sample: ['GET /v1/catalog', 'unavailable'] })
    await migrate(db, { migrationsFolder: 'drizzle' })
    await migrate(db, { migrationsFolder: 'drizzle' })
    await call('/healthz', sample('health', 'ok'))
    assert.equal((await sql('select status from accounts where id = $1', [legacy.accountId])).rows[0].status, 'legacy_pending')
    assert.equal((await sql('select count(*)::int as count from identities')).rows[0].count, 0)
    assert.equal((await sql('select "sourceRef" from credit_lots')).rows[0].sourceRef, 'legacy-opening:0000:' + legacy.accountId)
    await call('/v1/me', { token: legacy.token, status: 401, code: 'session_invalid', ...sample('me', 'revoked') })
    const { challengeId } = await challenge(emailInput(legacy.email))
    const { code } = await outbox(challengeId)
    await verify(challengeId, { code }, { status: 409, code: 'identity_conflict', ...sample('verify', 'legacy_claim_required') })
    await verify(challengeId, { code, legacyPassword: 'incorrect-password' }, { status: 401, code: 'invalid_proof' })
    legacySession = await verify(challengeId, { code, legacyPassword: legacy.password })
    assert.equal(legacySession.accountId, legacy.accountId)
    assert.equal((await wallet(legacySession.token)).buckets.opening, 17)
    const { items } = await call('/v1/wallet/entries', { token: legacySession.token })
    assert.deepEqual(items.filter(({ action }) => action === 'legacy').map(({ amount, reference }) => [reference, amount]).sort(), [
      ['model:legacy-request', -3], ['stripe:checkout:cs_old', 20],
    ])
    assert.equal(items.find(({ action }) => action === 'opening').amount, 17)
    assert.equal((await sql('select "passwordHash" from accounts where id = $1', [legacy.accountId])).rows[0].passwordHash, null)
    await sql(`insert into credit_grant_policies (plan, version, "effectiveAt", credits, "expiresAfterSeconds")
      values ('signup', 1, $1, 60, 86400)`, [clock()])
    await sql(`insert into model_rates (model, operation, version, "effectiveAt", "inputPerMillion", "outputPerMillion")
      values ('chat', 'chat', 1, $1, 1, 1000000), ('embedding', 'embedding', 1, $1, 1000, 0)`, [clock()])
  })

  await t.test('邮箱与短信验证码、邀请策略、重发、失败及尝试上限', async () => {
    await challenge({}, { status: 400, code: 'invalid_request', ...sample('challenge', 'invalid') })
    const initial = await challenge(emailInput(' Alice@example.com ', 'login', invite), sample('challenge', 'email'))
    const entry = await outbox(initial.challengeId, sample('outbox', 'delivered'))
    const wrong = entry.code === '000000' ? '999999' : '000000'
    await verify(initial.challengeId, { code: wrong }, { status: 401, code: 'invalid_proof', ...sample('verify', 'wrong_code') })
    await challenge(emailInput('alice@example.com', 'login', invite), {
      status: 429, code: 'rate_limited', ...sample('challenge', 'retry_wait'),
    })
    const delivery = (result, options = {}) => call('/__dev/auth/delivery/email', {
      method: 'POST', body: { result }, status: 204, ...options,
    })
    await delivery('timeout', sample('delivery', 'configured'))
    advance(30_000)
    await challenge(emailInput('alice@example.com'), { status: 503, code: 'delivery_unavailable', ...sample('challenge', 'delivery_unavailable') })
    assert.equal((await outbox(initial.challengeId)).code, entry.code)
    await delivery('accepted')
    advance(30_000)
    const latest = await challenge(emailInput('alice@example.com', 'login', invite))
    await verify(initial.challengeId, { code: entry.code }, { status: 410, code: 'challenge_expired', ...sample('verify', 'expired') })
    signedIn = await verify(latest.challengeId, { code: (await outbox(latest.challengeId)).code }, sample('verify', 'signed_in'))
    const me = await call('/v1/me', { token: signedIn.token, ...sample('me', 'ok') })
    assert.equal(me.email, 'alice@example.com')
    assert.equal(me.credits, 60)
    assert.equal(me.embeddingProfile, 'fixture-vectors-v1')
    assert.equal(me.entitlements.byok, false)
    await outbox(uuidFixture, { status: 404, code: 'not_found', ...sample('outbox', 'missing') })
    await delivery('bad', { status: 400, code: 'invalid_request', ...sample('delivery', 'invalid') })

    const sms = { purpose: 'login', identity: { kind: 'sms', phone: '13812345678' }, inviteCode: invite }
    const phone = await challenge(sms, sample('challenge', 'sms'))
    const phoneCode = (await outbox(phone.challengeId)).code
    const wrongCode = phoneCode === '123456' ? '654321' : '123456'
    for (let attempt = 0; attempt < 4; attempt++) {
      await verify(phone.challengeId, { code: wrongCode }, { status: 401, code: 'invalid_proof' })
    }
    await verify(phone.challengeId, { code: wrongCode }, { status: 429, code: 'rate_limited' })
    await verify(phone.challengeId, { code: phoneCode }, { status: 429, code: 'rate_limited' })
    advance(31_000)
    const fresh = await challenge(sms)
    const phoneSession = await verify(fresh.challengeId, { code: (await outbox(fresh.challengeId)).code })
    assert.equal((await call('/v1/me', { token: phoneSession.token })).email, null)
    const noInvite = await challenge(emailInput('needs-invite@example.com'))
    await verify(noInvite.challengeId, { code: (await outbox(noInvite.challengeId)).code }, {
      status: 403, code: 'signup_restricted', ...sample('verify', 'signup_restricted'),
    })
  })

  await t.test('微信领取凭据、回调单次消费、拒绝、取消与 provider 故障', async () => {
    const wechatInput = { purpose: 'login', identity: { kind: 'wechat' }, inviteCode: invite }
    const begin = (options) => challenge(wechatInput, options)
    const pathOf = (url) => { const parsed = new URL(url); return parsed.pathname + parsed.search }
    const authorization = '/__dev/auth/wechat/authorize'
    async function decide(login, result, options = {}) {
      const state = new URL(login.authorizationUrl).searchParams.get('state')
      const { callbackUrl } = await call(authorization, { method: 'POST',
        body: { state, result, ...(result === 'approved' ? { subject: 'fake_wechat_user' } : {}) }, ...options })
      return pathOf(callbackUrl)
    }
    const login = await begin(sample('challenge', 'wechat'))
    await call(pathOf(login.authorizationUrl), sample('wechatGet', 'ready'))
    await call(authorization + '?state=' + tokenFixture, { status: 404, code: 'not_found', ...sample('wechatGet', 'unknown_state') })
    await call(authorization, { method: 'POST', body: { state: tokenFixture, result: 'denied' },
      status: 404, code: 'not_found', ...sample('wechatPost', 'unknown_state') })
    await verify(login.challengeId, { claimToken: login.claimToken }, { status: 202, ...sample('verify', 'wechat_pending') })
    const fakeCallback = '/v1/auth/wechat/callback?state=' + tokenFixture + '&code=fake'
    await call(fakeCallback, { status: 400, code: 'invalid_callback', ...sample('callback', 'invalid') })
    const unavailable = await decide(login, 'unavailable')
    await call(unavailable, { status: 503, code: 'identity_provider_unavailable', ...sample('callback', 'unavailable') })
    const callback = await decide(login, 'approved', sample('wechatPost', 'approved'))
    const html = await call(callback, sample('callback', 'approved'))
    assert.doesNotMatch(html, /token|fake_wechat_user/)
    await call(callback, { status: 400, code: 'invalid_callback' })
    wechatSession = await verify(login.challengeId, { claimToken: login.claimToken })
    assert.equal(wechatSession.status, 'signed_in')
    await verify(login.challengeId, { claimToken: login.claimToken }, { status: 410, code: 'challenge_expired' })

    for (const rejection of ['denied', 'cancelled']) {
      advance(31_000)
      const other = await begin()
      await call(await decide(other, rejection))
      assert.equal((await verify(other.challengeId, { claimToken: other.claimToken })).status, rejection)
    }
    advance(31_000)
    const expired = await begin()
    const expiredUrl = await decide(expired, 'approved')
    advance(300_001)
    await call(expiredUrl, { status: 410, code: 'challenge_expired' })
    await verify(expired.challengeId, { claimToken: expired.claimToken }, { status: 410, code: 'challenge_expired' })
  })
await t.test('身份绑定与解绑、二次验证用途及三类会话撤销', async () => {
    advance(15 * 60_000)
    const token = signedIn.token
    const sessionPath = '/v1/auth/sessions'
    const identityPath = '/v1/me/identities'
    const emailId = (await call(identityPath, { token, ...sample('identityList', 'ok') })).identities[0].id
    await call(identityPath, { status: 401, code: 'session_invalid', ...sample('identityList', 'unauthorized') })
    const binding = { purpose: 'bind', identity: { kind: 'sms', phone: '+8613912345678' } }
    const bind = await challenge(binding, { token, ...sample('challenge', 'bind') })
    const bindCode = (await outbox(bind.challengeId)).code
    await verify(bind.challengeId, { code: bindCode }, { token: wechatSession.token, status: 401, code: 'session_invalid' })
    const bound = await verify(bind.challengeId, { code: bindCode }, { token, ...sample('verify', 'bound') })
    assert.equal(bound.identity.label, '+86***5678')
    assert.equal((await call(identityPath, { token })).identities.length, 2)

    advance(31_000)
    const own = await challenge(binding, { token })
    assert.equal((await verify(own.challengeId, { code: (await outbox(own.challengeId)).code }, { token })).identity.id, bound.identity.id)
    advance(31_000)
    const foreign = await challenge(binding, { token: wechatSession.token })
    await verify(foreign.challengeId, { code: (await outbox(foreign.challengeId)).code }, { token: wechatSession.token, status: 409,
      code: 'identity_conflict', ...sample('verify', 'identity_conflict') })

    const another = await login('alice@example.com')
    const sessions = await call(sessionPath, { token, ...sample('sessions', 'ok') })
    const otherSession = sessions.sessions.find((session) => !session.current)
    assert.ok(otherSession)
    await call(sessionPath, { status: 401, code: 'session_invalid', ...sample('sessions', 'unauthorized') })
    const otherPath = sessionPath + '/' + otherSession.id
    await call(otherPath, { method: 'DELETE', token, status: 403, code: 'reauth_required', ...sample('otherSession', 'proof_required') })
    advance(31_000)
    const reauth = await challenge({ purpose: 'reauth', identityId: emailId,
      scope: { action: 'revoke_session', targetId: otherSession.id } }, { token, ...sample('challenge', 'reauth') })
    const proof = (await verify(reauth.challengeId, { code: (await outbox(reauth.challengeId)).code }, { token,
      ...sample('verify', 'proof') })).proof
    await call(identityPath + '/' + bound.identity.id, { method: 'DELETE', token, proof, status: 403,
      code: 'reauth_required', ...sample('unlink', 'wrong_scope') })
    await call(otherPath, { method: 'DELETE', token, proof, status: 204, ...sample('otherSession', 'revoked') })
    await call(otherPath, { method: 'DELETE', token, proof, status: 403, code: 'reauth_required' })
    await call('/v1/chat/completions', { method: 'POST', body: chat, id: randomUUID(), token: another.token,
      status: 401, code: 'session_invalid', ...sample('chat', 'session_revoked') })

    advance(31_000)
    const unlink = await prove(token, emailId, { action: 'unlink_identity', targetId: bound.identity.id })
    await call(identityPath + '/' + bound.identity.id, { method: 'DELETE', token, proof: unlink, status: 204, ...sample('unlink', 'unlinked') })
    advance(31_000)
    const last = await prove(token, emailId, { action: 'unlink_identity', targetId: emailId })
    await call(identityPath + '/' + emailId, { method: 'DELETE', token, proof: last, status: 409, code: 'last_identity',
      ...sample('unlink', 'last_identity') })

    const current = await login('signout@example.com')
    await call('/v1/auth/session', { method: 'DELETE', token: current.token, status: 204, ...sample('signout', 'revoked') })
    await call('/v1/auth/session', { method: 'DELETE', token: current.token, status: 401, code: 'session_invalid',
      ...sample('signout', 'already_revoked') })
    const all = await login('all-sessions@example.com')
    const allId = (await call(identityPath, { token: all.token })).identities[0].id
    await call(sessionPath, { method: 'DELETE', token: all.token, status: 403, code: 'reauth_required', ...sample('allSessions', 'proof_required') })
    advance(31_000)
    const allAgain = await login('all-sessions@example.com')
    advance(31_000)
    const allProof = await prove(all.token, allId, { action: 'revoke_all_sessions' })
    await call(sessionPath, { method: 'DELETE', token: all.token, proof: allProof, status: 204, ...sample('allSessions', 'revoked') })
    await call('/v1/me', { token: allAgain.token, status: 401, code: 'session_invalid' })
  })

  await t.test('请求已鉴权但仍在等待账号锁时撤销会话，不产生预占', async () => {
    const { accountId, token } = await login('waiting@example.com')
    const id = randomUUID()
    await sql('begin')
    let response
    try {
      await sql('select id from accounts where id = $1 for update', [accountId])
      response = fetchApi('/v1/chat/completions', { method: 'POST', body: chat, id, token })
      // Only revoke once the HTTP request has passed bearer authentication and reached the lock.
      const deadline = Date.now() + 5000
      while (!(await sql('select 1 from pg_stat_activity where pg_backend_pid() = any(pg_blocking_pids(pid))')).rowCount) {
        assert.ok(Date.now() < deadline, 'request did not wait for the account lock')
        await delay(10)
      }
      await sql('update sessions set "revokedAt" = $1 where "accountId" = $2', [clock(), accountId])
      await sql('commit')
    } catch (error) {
      await sql('rollback')
      throw error
    }
    const result = await response
    assert.equal(result.status, 401)
    assert.equal((await result.json()).error.code, 'session_invalid')
    assert.equal((await sql('select 1 from ai_requests where "requestId" = $1', [id])).rowCount, 0)
  })

  await t.test('模型 JSON、工具流、请求去重、用量、积分流水及内容隔离', async () => {
    const { token } = signedIn
    await call('/v1/wallet', { token, ...sample('wallet', 'ok') })
    await call('/v1/wallet', { status: 401, code: 'session_invalid', ...sample('wallet', 'unauthorized') })
    const chatPath = '/v1/chat/completions'
    const embedPath = '/v1/embeddings'
    const aiPath = '/v1/ai/requests/'
    const id = randomUUID()
    const compatibility = { ...chat, stream: true, stream_options: { include_usage: false },
      tools: [{ type: 'function', function: { name: 'inspect', parameters: { type: 'object' } } }] }
    const frames = await call(chatPath, { method: 'POST', token, id, body: compatibility, ...sample('chat', 'stream') })
    assert.equal(frames.at(-1).data, '[DONE]')
    assert.equal(frames.at(-2).data.usage.total_tokens, 4)
    const sentUpstream = fake.upstreamTraffic.at(-1)
    assert.equal(sentUpstream.body.model, 'private-upstream-chat')
    assert.equal(sentUpstream.auth, 'Bearer private-upstream-test-secret')
    assert.equal(sentUpstream.body.max_tokens, 4)
    assert.equal(sentUpstream.body.stream_options.include_usage, true)
    assert.deepEqual(sentUpstream.body.tools, compatibility.tools)
    const before = fake.upstreamTraffic.length
    const duplicate = await call(chatPath, { method: 'POST', token, id, body: compatibility, status: 409, code: 'request_already_accepted',
      ...sample('chat', 'duplicate') })
    assert.equal(duplicate.error.statusUrl, aiPath + id)
    assert.equal(fake.upstreamTraffic.length, before)
    const settled = await call(aiPath + id, { token, ...sample('request', 'settled') })
    assert.equal(settled.state, 'settled')
    assert.equal(settled.charged, 3)
    await call(aiPath + id, { token: wechatSession.token, status: 404, code: 'not_found', ...sample('request', 'missing') })

    await call(chatPath, { method: 'POST', token, id: randomUUID(), body: chat, ...sample('chat', 'json') })
    await call(chatPath, { method: 'POST', token, id: randomUUID(), body: { ...chat, max_tokens: 65 }, status: 413,
      code: 'request_too_large', ...sample('chat', 'too_large') })
    const embedId = randomUUID()
    await call(embedPath, { method: 'POST', token, id: embedId, body: embed, ...sample('embeddings', 'ok') })
    await call(embedPath, { method: 'POST', token, id: embedId, body: embed, status: 409,
      code: 'request_already_accepted', ...sample('embeddings', 'duplicate') })
    await call(embedPath, { method: 'POST', token, id: randomUUID(), body: { ...embed, model: 'upstream' }, status: 400,
      code: 'invalid_request', ...sample('embeddings', 'invalid_model') })
    fake.mode('bad-dimensions')
    advance(1)
    const bad = randomUUID()
    await call(embedPath, { method: 'POST', token, id: bad, body: embed, status: 502,
      code: 'model_failed', ...sample('embeddings', 'upstream_failed') })
    assert.equal((await call(aiPath + bad, { token, ...sample('request', 'released') })).state, 'released')
    fake.mode('normal')
    const first = await call('/v1/usage?limit=1', { token, ...sample('usage', 'page') })
    const second = await call('/v1/usage?limit=1&cursor=' + first.nextCursor, { token })
    assert.notEqual(first.items[0].requestId, second.items[0].requestId)
    await call('/v1/usage?cursor=*', { token, status: 400, code: 'invalid_cursor', ...sample('usage', 'invalid_cursor') })
    const entryPage = await call('/v1/wallet/entries?limit=1', { token, ...sample('entries', 'page') })
    const next = await call('/v1/wallet/entries?limit=1&cursor=' + entryPage.nextCursor, { token })
    assert.notEqual(entryPage.items[0].id, next.items[0].id)
    await call('/v1/wallet/entries?cursor=*', { token, status: 400, code: 'invalid_cursor', ...sample('entries', 'invalid_cursor') })
    const found = await sql(`select count(*)::int as count from (
      select to_jsonb(r)::text as record from ai_requests r union all select to_jsonb(l)::text from credit_ledger l
      union all select to_jsonb(c)::text from wallet_commands c
      union all select to_jsonb(a)::text from ai_reservation_allocations a
    ) facts where position($1 in record) > 0 or position('model response' in record) > 0
      or position('private-upstream' in record) > 0 or position('call_fixture' in record) > 0`, [markedText])
    assert.equal(found.rows[0].count, 0)
  })

  await t.test('流中断后有证据结算，缺用量、超预算和失败释放', async () => {
    const { token } = signedIn
    const chatPath = '/v1/chat/completions'
    const statusOf = (id) => call('/v1/ai/requests/' + id, { token })
    for (const [mode, outcome, charged] of [
      ['missing', 'missing_usage', 0], ['over-budget', 'invalid_usage', 0],
      ['truncated', 'model_failed', 0], ['empty', 'missing_usage', 0], ['usage-then-truncated', 'interrupted', 3],
    ]) {
      fake.mode(mode)
      const id = randomUUID()
      const frames = await call(chatPath, { method: 'POST', token, id, body: { ...chat, stream: true },
        ...(mode === 'missing' ? sample('chat', 'stream_error') : {}) })
      assert.equal(frames.at(-1).event, 'error')
      assert.ok(!frames.some(({ data }) => data === '[DONE]'))
      const final = await statusOf(id)
      assert.equal(final.outcome, outcome, mode)
      assert.equal(final.charged, charged)
      assert.equal(final.state, charged ? 'settled' : 'released')
    }
    fake.mode('unavailable')
    const unavailable = randomUUID()
    const upstreamError = await call(chatPath, { method: 'POST', token, id: unavailable, body: { ...chat, stream: true },
      status: 502, code: 'model_failed', ...sample('chat', 'upstream_failed') })
    assert.doesNotMatch(JSON.stringify(upstreamError), /CONTENT_MUST_NOT/)
    assert.equal((await statusOf(unavailable)).state, 'released')
    for (const [mode, state, charged] of [['slow', 'settled', 3], ['slow-missing', 'released', 0], ['hang', 'released', 0]]) {
      fake.mode(mode)
      const id = randomUUID()
      const signal = new AbortController()
      const response = await fetchApi(chatPath, { method: 'POST', id, token, body: { ...chat, stream: true }, signal: signal.signal })
      const reader = response.body.getReader()
      const first = Buffer.from((await reader.read()).value).toString()
      assert.match(first, /tool_calls/)
      signal.abort()
      await reader.cancel().catch(() => undefined)
      const until = Date.now() + 2500
      let status = await statusOf(id)
      while (status.state === 'reserved' && Date.now() < until) {
        await delay(25)
        status = await statusOf(id)
      }
      assert.equal(status.state, state, mode)
      assert.equal(status.charged, charged)
      if (charged) assert.equal(status.outcome, 'interrupted')
    }
    fake.mode('normal')
  })
await t.test('并发预占、按最早到期扣款、预占跨到期、重试与恢复', async () => {
    await sql(`insert into credit_grant_policies (plan, version, "effectiveAt", credits) values ('signup', 2, $1, 0)`, [clock()])
    const account = await login('lots@example.com')
    const { token } = account
    const grant = (sourceRef, credits, expiry, startsAt) => db.transaction((tx) => grantCredits(tx, {
      accountId: account.accountId, bucket: 'purchase', sourceType: 'test', sourceRef, credits, expiresAt: expiry, startsAt,
    }, clock()))
    await grant('future', 80, undefined, new Date(ms + 30_000))
    const later = await grant('later', 3)
    const earlier = await grant('earlier', 2, new Date(ms + 1_000))
    assert.equal(await grant('later', 3), later)
    await assert.rejects(grant('later', 4), { name: 'Error' })
    await assert.rejects(grant('later', 0), { name: 'Error' })
    assert.equal((await wallet(token)).available, 5)
    const session = (await call('/v1/auth/sessions', { token })).sessions.find(({ current }) => current)
    const reserveFor = (id, limits = {}) => reserve(db, {
      accountId: account.accountId, sessionId: session.id, requestId: id, operation: 'chat',
      inputLimit: 2, outputLimit: 4, leaseMs: 5000, concurrency: 4, ...limits,
    }, clock)
    const [first, second] = await Promise.all([reserveFor(randomUUID()), reserveFor(randomUUID())])
    const accepted = first.request ?? second.request
    assert.ok(accepted)
    assert.equal(first.error ?? second.error, 'insufficient_credits')
    const allocs = await sql(`select "lotId", amount from ai_reservation_allocations where request = $1 order by position`, [accepted.id])
    assert.deepEqual(allocs.rows, [{ lotId: earlier, amount: 2 }, { lotId: later, amount: 3 }])
    assert.equal((await wallet(token)).available, 0)
    await call('/v1/ai/requests/' + accepted.requestId, { token, ...sample('request', 'reserved') })
    await call('/v1/chat/completions', { method: 'POST', token, id: randomUUID(), body: chat, status: 402,
      code: 'insufficient_credits', ...sample('chat', 'insufficient_credits') })
    await call('/v1/embeddings', { method: 'POST', token, id: randomUUID(), body: embed, status: 402,
      code: 'insufficient_credits', ...sample('embeddings', 'insufficient_credits') })
    advance(1001)
    assert.equal(await recordUsage(db, accepted, { inputTokens: 1, outputTokens: 0 }, false, clock), true)
    assert.equal((await finish(db, accepted, clock)).charged, 1)
    assert.equal((await finish(db, accepted, clock)).state, 'settled')
    const lots = await sql(`select "sourceRef", available, reserved, spent, expired from credit_lots
      where "accountId" = $1 order by "sourceRef"`, [account.accountId])
    assert.deepEqual(lots.rows, [
      { sourceRef: 'earlier', available: 0, reserved: 0, spent: 1, expired: 1 },
      { sourceRef: 'future', available: 80, reserved: 0, spent: 0, expired: 0 },
      { sourceRef: 'later', available: 3, reserved: 0, spent: 0, expired: 0 },
    ])
    await grant('crash-expiring', 2, new Date(ms + 1000))
    const crash = (await reserveFor(randomUUID(), { outputLimit: 1 })).request
    const persisted = (await reserveFor(randomUUID(), { outputLimit: 1 })).request
    assert.ok(crash && persisted)
    assert.equal(await recordUsage(db, persisted, { inputTokens: 1, outputTokens: 1 }, true, clock), true)
    await grant('expire-unreserved', 7, new Date(ms + 1000))
    advance(5001)
    assert.equal(await finish(db, crash, clock), undefined)
    await Promise.all([recoverWallets(db, clock), recoverWallets(db, clock)])
    await recoverWallets(db, clock)
    const recovered = await db.select().from(aiRequests).where(eq(aiRequests.accountId, account.accountId))
    assert.equal(recovered.find(({ id }) => id === crash.id).state, 'released')
    assert.equal(recovered.find(({ id }) => id === persisted.id).charged, 2)
    assert.equal(recovered.find(({ id }) => id === persisted.id).outcome, 'interrupted')
    assert.equal(await recordUsage(db, crash, { inputTokens: 1, outputTokens: 1 }, true, clock), false)
    assert.equal((await wallet(token)).available, 1)
    const expired = await sql(`select "sourceRef", available, expired from credit_lots where "sourceRef" like '%expir%' order by "sourceRef"`)
    assert.deepEqual(expired.rows, [
      { sourceRef: 'crash-expiring', available: 0, expired: 2 },
      { sourceRef: 'expire-unreserved', available: 0, expired: 7 },
    ])
    const sums = await sql(`select count(*)::int as invalid from credit_lots
      where granted <> available + reserved + frozen + spent + expired`)
    assert.equal(sums.rows[0].invalid, 0)
    await sql(`insert into model_rates (model, operation, version, "effectiveAt", "inputPerMillion", "outputPerMillion")
        values ('chat', 'chat', 2, $1, 0, 0)`, [clock()])
    const zeroId = randomUUID()
    const zero = (await reserveFor(zeroId)).request
    assert.equal(zero.budget, 0)
    const replay = await reserveFor(zeroId)
    assert.equal(replay.conflict, false)
    assert.equal(replay.replay.id, zero.id)
    assert.equal((await reserveFor(zeroId, { outputLimit: 3 })).conflict, true)
    assert.equal((await finish(db, zero, clock)).state, 'released')
    await call('/v1/auth/session', { method: 'DELETE', token, status: 204 })
    assert.equal((await reserveFor(randomUUID())).error, 'session_invalid')
  })

  await t.test('Stripe 结账与门户可用，签名和旧流水去重接入新钱包', async () => {
    const post = (path, options) => call(path, { method: 'POST', ...options })
    const token = legacySession.token
    const checkout = '/v1/billing/checkout'
    const portal = '/v1/billing/portal'
    const webhook = '/v1/billing/webhook'
    assert.equal((await post(checkout, { token, body: { kind: 'topup' }, ...sample('checkout', 'ok') })).url, stripeCheckout)
    assert.match(fake.stripeTraffic.at(-1).form, /customer=cus_old/)
    await post(checkout, { token, body: { kind: 'wrong' }, status: 400, code: 'invalid_request',
      ...sample('checkout', 'invalid_kind') })
    assert.equal((await post(portal, { token, ...sample('portal', 'ok') })).url, stripePortal)
    await post(portal, { token: signedIn.token, status: 404, code: 'not_found', ...sample('portal', 'no_customer') })
    function event(type, object) {
      const body = JSON.stringify({ id: 'evt_fixture', type, data: { object } })
      return { body, headers: { 'stripe-signature': Stripe.webhooks.generateTestHeaderString({ payload: body, secret: localSecret }) } }
    }
    await post(webhook, { body: '{}', headers: { 'stripe-signature': 'invalid' }, status: 400, code: 'invalid_signature',
      ...sample('webhook', 'invalid_signature') })
    const endpoint = 'POST /v1/payments/webhooks/stripe'
    await post('/v1/payments/webhooks/stripe', { body: '{}', headers: { 'stripe-signature': 'invalid' }, status: 400,
      code: 'invalid_signature', sample: [endpoint, 'invalid_signature'] })
    await post('/v1/payments/webhooks/stripe', { ...event('checkout.session.completed', {
      id: 'cs_old', mode: 'payment', payment_status: 'paid', metadata: { xenixAccountId: legacy.accountId },
    }), sample: [endpoint, 'legacy'] })
    for (const checkoutId of ['cs_old', 'cs_new', 'cs_new']) {
      await post(webhook, { ...event('checkout.session.completed', {
        id: checkoutId, mode: 'payment', payment_status: 'paid', metadata: { xenixAccountId: legacy.accountId },
      }), ...(checkoutId === 'cs_old' ? sample('webhook', 'accepted') : {}) })
    }
    fake.subscribed.set('sub_new', { metadata: { xenixAccountId: legacy.accountId }, customer: 'cus_old', status: 'active' })
    for (let i = 0; i < 2; i++) await post(webhook, event('invoice.paid', {
      id: 'invoice_new', billing_reason: 'subscription_cycle', parent: { subscription_details: { subscription: 'sub_new' } },
      lines: { data: [{ pricing: { price_details: { price: 'price_subscription' } } }] },
    }))
    assert.deepEqual((await wallet(token)).buckets, { opening: 17, purchase: 20, subscription: 50, free: 0 })
  })

  fake.mode('normal')
  const restart = await commerceTests(t, { db, sql, call, login, wallet, prove, clock, advance, env,
    commerce: application.commerce, reserve, finish })

  await t.test('Stripe SDK 对本地回环替身执行统一支付、关单、退款和账单操作', async () => {
    const provider = application.commerce.providers.stripe
    const input = { orderId: randomUUID(), amount: 100, currency: 'CNY', name: '测试', expiresAt: new Date(Date.now() + 3600000) }
    const started = await provider.createPayment(input)
    assert.equal(started.action.type, 'redirect')
    assert.equal(fake.stripeTraffic.at(-1).key, input.orderId)
    const payment = fake.stripeSessions.get(started.providerId)
    payment.payment_status = 'paid'
    payment.payment_intent = 'pi_test'
    const paid = await provider.queryPayment(started)
    assert.equal(paid.transactionId, 'pi_test')
    const another = await provider.createPayment({ ...input, orderId: randomUUID() })
    assert.equal((await provider.closePayment(another)).status, 'closed')
    const refund = await provider.createRefund({ ...paid, refundId: randomUUID() })
    assert.equal(fake.stripeTraffic.at(-1).key, refund.refundId)
    fake.stripeRefunds.get(refund.providerRefundId).status = 'succeeded'
    const returned = await provider.queryRefund(refund)
    assert.equal(returned.status, 'succeeded')
    assert.deepEqual(await provider.readReconciliation('2026-01-01'), [paid, returned])
    const payload = JSON.stringify({ id: 'evt_model', type: 'checkout.session.completed', data: { object: payment } })
    const headers = new Headers({ 'stripe-signature': Stripe.webhooks.generateTestHeaderString({ payload, secret: localSecret }) })
    assert.deepEqual((await provider.verifyNotification(Buffer.from(payload), headers)).fact, paid)
    const external = JSON.stringify({ id: 'evt_external', type: 'refund.created',
      data: { object: { id: 're_external', currency: 'cny', amount: 50, status: 'succeeded', payment_intent: 'pi_test' } } })
    const signature = Stripe.webhooks.generateTestHeaderString({ payload: external, secret: localSecret })
    await call('/v1/payments/webhooks/stripe', { method: 'POST', body: external, headers: { 'stripe-signature': signature } })
  })

  await t.test('生产双重禁用和样例覆盖', async () => {
    assert.throws(() => loadConfig({ ...env, NODE_ENV: 'production' }), /Login doubles/)
    assert.throws(() => loadConfig({ ...env, HOST: '0.0.0.0' }), /Login doubles/)
    assert.throws(() => loadConfig({ ...env, AUTH_PUBLIC_ORIGIN: 'https://example.com' }), /loopback origin/)
    const production = loadConfig({ DATABASE_URL: databaseUrl, NODE_ENV: 'production' })
    assert.throws(() => loadConfig({ DATABASE_URL: databaseUrl, NODE_ENV: 'production', WECHAT_PAY_PROVIDER: 'double' }), /Payment doubles/)
    const app = createApp(db, production, { clock })
    assert.equal((await app.request('/__dev/payments/wechat', { method: 'POST' })).status, 404)
    assert.deepEqual(await (await app.request('/v1/catalog')).json(), { items: [] })
    for (const path of ['/__dev/auth/outbox/' + uuidFixture, '/__dev/auth/wechat/authorize?state=' + tokenFixture, '/__dev/auth/delivery/email']) {
      for (const method of ['GET', 'POST']) assert.equal((await app.request(path, { method })).status, 404)
    }
    assert.equal((await app.request('/v1/auth/challenges', { method: 'POST', body: JSON.stringify(emailInput('prod@example.com')) })).status, 503)
    await call('/__dev/auth/outbox/' + uuidFixture, { headers: { Origin: 'https://foreign.example' }, status: 404, code: 'not_found' })
    assert.deepEqual(Object.keys(examples).sort(), Object.keys(endpoints).sort())
    for (const [name, cases] of Object.entries(examples)) {
      assert.deepEqual([...checked.get(name)].sort(), Object.keys(cases).sort(), name)
      assert.ok(Object.values(cases).some(({ status }) => status >= 400), name)
      assert.ok(Object.values(cases).some(({ status }) => status < 400), name)
    }
    assert.doesNotMatch(JSON.stringify(logs), /CONTENT_MUST_NOT_PERSIST|model response|private-upstream|call_fixture/)
    if (recordExamples) await writeFile(examplePath, JSON.stringify(examples, null, 2) + '\n')
  })

  await t.test('构建入口启动后自动恢复超期预占并清理过期会话', async () => {
    const account = await login('recovery-worker@example.com')
    const session = (await call('/v1/auth/sessions', { token: account.token })).sessions[0]
    const attempt = (await reserve(db, {
      accountId: account.accountId, sessionId: session.id, requestId: randomUUID(), operation: 'chat',
      inputLimit: 2, outputLimit: 4, leaseMs: 5000, concurrency: 4,
    }, clock)).request
    assert.equal(attempt.state, 'reserved')
    await db.update(aiRequests).set({ deadline: new Date(Date.now() - 1000) }).where(eq(aiRequests.id, attempt.id))
    const { rows: [expired] } = await sql(`insert into sessions (digest, "accountId", "createdAt", "expiresAt")
      values ('expired-fixture', $1, now() - interval '9 days', now() - interval '2 days') returning id`, [account.accountId])

    const probe = createServer().listen(0, host)
    await once(probe, 'listening')
    const port = probe.address().port
    await new Promise((resolve) => probe.close(resolve))
    const child = spawn(process.execPath, ['dist/server.js'], {
      env: { SystemRoot: process.env.SystemRoot, DATABASE_URL: databaseUrl, NODE_ENV: 'test', WECHAT_PAY_PROVIDER: 'double',
        HOST: host, PORT: String(port), WALLET_RECOVERY_INTERVAL_MS: '100',
        EMAIL_PROVIDER: 'disabled', SMS_PROVIDER: 'disabled', WECHAT_LOGIN_PROVIDER: 'disabled' },
      stdio: ['ignore', 'ignore', 'pipe'],
    })
    const exited = once(child, 'exit')
    let stderr = ''
    child.stderr.setEncoding('utf8').on('data', (text) => { stderr += text })
    try {
      const until = Date.now() + 5000
      const service = 'http://' + host + ':' + port
      let recovered
      while (Date.now() < until && child.exitCode === null) {
        const status = await fetch(service + '/v1/ai/requests/' + attempt.requestId, {
          headers: { Authorization: 'Bearer ' + account.token }, signal: AbortSignal.timeout(500),
        }).catch(() => undefined)
        if (status?.ok) {
          recovered = await status.json()
          if (recovered.state === 'released' && !(await sql('select id from sessions where id = $1', [expired.id])).rowCount &&
              (await sql('select status from orders where id = $1', [restart.id])).rows[0].status === 'fulfilled') break
        }
        await delay(50)
      }
      assert.equal(recovered?.state, 'released', stderr)
      assert.equal(recovered.outcome, 'deadline')
      assert.equal((await sql('select id from sessions where id = $1', [expired.id])).rowCount, 0, stderr)
      assert.equal((await fetch(service + '/healthz')).status, 200)
      const response = await fetch(service + '/v1/orders/' + restart.id, {
        headers: { Authorization: 'Bearer ' + restart.token },
      })
      assert.equal((await response.json()).status, 'fulfilled')
      assert.equal((await sql("select id from reconciliation_items where kind='external_refund' and reference='re_external'")).rowCount, 1)
      assert.equal((await sql('select id from credit_lots where "sourceRef"=$1', [restart.id])).rowCount, 1)
      assert.doesNotMatch(stderr, /CONTENT_MUST_NOT_PERSIST|private-upstream/)
    } finally {
      if (child.exitCode === null) child.kill()
      await exited
    }
  })
})
