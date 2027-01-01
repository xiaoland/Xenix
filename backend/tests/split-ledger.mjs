import { mkdtemp, rm, writeFile } from 'node:fs/promises'
import { tmpdir } from 'node:os'
import { join } from 'node:path'
import assert from 'node:assert/strict'
import { generateKeyPairSync, randomUUID } from 'node:crypto'
import {
  recordCost, costCollection, charge, createApp, createPrivateLedger, gatewayAccount, issueGatewayAccess, loadConfig, runtimeConfig, agentConfig, providerCost, tariff,
} from '../dist/test-support.js'

export async function splitLedger({ db, clock, login, databaseUrl, call, sql }) {
  const service = 'test-ledger-' + randomUUID()
  const issuer = 'https://api.test'
  const { privateKey, publicKey } = generateKeyPairSync('rsa', {
    modulusLength: 2048, privateKeyEncoding: { type: 'pkcs8', format: 'pem' }, publicKeyEncoding: { type: 'spki', format: 'pem' },
  })
  const base = {
    DATABASE_URL: databaseUrl, LEDGER_SERVICE_SECRET: service, AUTH_PUBLIC_ORIGIN: issuer,
    GATEWAY_SIGNING_KEY: Buffer.from(privateKey).toString('base64'), EMBEDDING_DIMENSIONS: '1024', EMBEDDING_PROFILE: 'qa',
  }
  assert.throws(() => loadConfig({ ...base, HOST: '0.0.0.0' }), /local proxy/)
  assert.throws(() => loadConfig({ ...base, EMAIL_PROVIDER: 'worker' }), /Email delivery/)
  const config = loadConfig(base)
  const app = createApp(db, config, { clock })
  const ledger = createPrivateLedger(db, config, clock, service)
  const { token, accountId } = await login('split-ledger@example.com')
  const sessionId = (await call('/v1/auth/sessions', { token })).sessions[0].id
  const identity = { id: accountId, sessionId }
  // The fixture's business clock runs ahead of the JWT verifier's wall clock.
  const access = await issueGatewayAccess(identity, issuer, privateKey, new Date())
  const auth = 'Bearer ' + access.jwt
  assert.deepEqual(await gatewayAccount(auth, issuer, publicKey), { account: identity })
  assert.deepEqual(await gatewayAccount(auth, 'https://other.test', publicKey), { reason: 'issuer_mismatch' })
  assert.deepEqual(await gatewayAccount(undefined, issuer, publicKey), { reason: 'missing_bearer' })
  assert.deepEqual(await gatewayAccount('Bearer ' + token, issuer, publicKey), { reason: 'JwtTokenInvalid' })
  const signature = auth.lastIndexOf('.') + 1
  const tampered = auth.slice(0, signature) + (auth[signature] === 'A' ? 'B' : 'A') + auth.slice(signature + 1)
  assert.deepEqual(await gatewayAccount(tampered, issuer, publicKey), { reason: 'JwtTokenSignatureMismatched' })
  const recent = await issueGatewayAccess(identity, issuer, privateKey, new Date(Date.now() - 700_000))
  assert.deepEqual(await gatewayAccount('Bearer ' + recent.jwt, issuer, publicKey), { account: identity })
  assert.equal(access.expiresAt - JSON.parse(Buffer.from(access.jwt.split('.')[1], 'base64url')).iat, 1800)
  const expired = await issueGatewayAccess(identity, issuer, privateKey, new Date(Date.now() - 1_801_000))
  assert.deepEqual(await gatewayAccount('Bearer ' + expired.jwt, issuer, publicKey), { reason: 'JwtTokenExpired' })
  const route = { model: 'qwen-flash', baseUrl: 'https://upstream.test/v1', apiKey: 'fixture', input: 0.15, output: 1.5, cached: 0.03 }
  const runtime = runtimeConfig.parse({
    revision: 'test', groups: { default: 1, premium: 1.5 }, assignments: { [accountId]: 'premium' }, chat: route, embedding: route,
  })
  const live = runtimeConfig.parse({
    ...runtime, title: route, groups: { default: 1.2 }, assignments: {}, holidays: ['2027-01-01'],
    chat: { ...route, model: 'deepseek-v4.1-flash-1214', label: 'DeepSeek-V4.1-Flash',
      limits: { input: 1000000, context: 1000000, output: 393216 },
      input: 1, cached: 0.02, output: 4, peak: { input: 2, cached: 0.04, output: 8 },
      pool: [{ model: 'deepseek-flash', apiKey: 'other', baseUrl: 'https://api.deepseek.com' }] },
    alternatives: [{ ...route, label: 'Qwen4-Max', model: 'qwen4-max', input: 10, cached: 0.5, output: 30 }],
  })
  assert.ok(runtimeConfig.safeParse({ ...runtime, chat: { ...route, label: 'glm-5.3-flash' } }).success)
  for (const label of ['title', 'embedding', 'chat', 'transcription', "bad'url", 'https://private.test'])
    assert.equal(runtimeConfig.safeParse({ ...runtime, chat: { ...route, label } }).success, false)
  const { llm } = agentConfig(live, 12000, 'secret')
  const models = new Map(llm.models.map(m => [m.name, m]))
  assert.equal(models.get('Qwen4-Max').params.model, 'qwen4-max')
  assert.deepEqual(models.get('title').overrides, { enable_thinking: false, stream: false })
  assert.deepEqual(llm.policies.retry.codes, [429])
  const targets = llm.virtualModels[0].routing.failover.targets
  assert.deepEqual(targets.map(t => models.get(t.model).params.model), ['deepseek-v4.1-flash-1214', 'deepseek-flash'])
  assert.ok(targets.every(t => models.get(t.model).visibility === 'internal'))
  const estimate = (stamp) => charge(tariff(live, 'chat', accountId, live.chat, new Date(stamp + '+08:00')),
    { inputTokens: 8000, outputTokens: 800 })
  assert.equal(estimate('2026-12-28T09:00'), 0.2688)
  for (const at of ['2026-12-28T12:00', '2026-12-28T18:00', '2026-12-27T09:00', '2027-01-01T09:00'])
    assert.equal(estimate(at), 0.1344)
  const standard = tariff(runtime, 'chat', randomUUID())
  const premium = tariff(runtime, 'chat', accountId)
  const usage = { inputTokens: 8000, outputTokens: 800, cachedTokens: 0 }
  assert.equal(charge(standard, usage), 0.024)
  assert.equal(charge(standard, { ...usage, cachedTokens: 4000 }), 0.0192)
  assert.equal(charge(premium, usage), 0.036)
  assert.throws(() => charge(standard, { ...usage, cachedTokens: 8001 }))
  assert.ok(!('apiKey' in standard) && !('baseUrl' in standard))
  const requestId = randomUUID()
  const intent = { accountId, sessionId, requestId, turnId: randomUUID(), conversationId: randomUUID(), operation: 'chat', inputLimit: 9000, outputLimit: 1000,
    quote: { budget: 0.05, tariff: premium } }
  function post(path, payload, key = service, endpoint = ledger) {
    return endpoint.request(path, { method: 'POST', body: JSON.stringify(payload),
      headers: { 'Content-Type': 'application/json', 'X-Xenix-Service': key,
        ...(endpoint === app ? { Authorization: 'Bearer ' + token } : {}) } })
  }
  for (const path of ['/reserve', '/v1/chat/completions', '/v1/embeddings']) {
    assert.equal((await post(path, intent, service, app)).status, 404)
  }
  assert.equal((await post('/reserve', intent, 'wrong')).status, 403)
  assert.deepEqual(await (await post('/reserve', { ...intent, sessionId: randomUUID() })).json(), { error: 'session_invalid' })
  assert.deepEqual(await (await post('/reserve', { ...intent, messages: [] })).json(), { error: 'invalid_request' })
  const { request } = await (await post('/reserve', intent)).json()
  const { id, owner } = request
  assert.equal((await (await post('/reserve', intent)).json()).replay.id, id)
  const usagePath = '/v1/usage/conversations/' + intent.conversationId
  const pending = await call(usagePath, { token })
  assert.equal(pending.pending, true)
  assert.equal(pending.charged, 0)
  const decision = { kind: 'completed', usage, charged: charge(premium, usage),
    provider: 'bailian', providerCost: providerCost(premium, usage) }
  assert.equal(decision.providerCost, '0.002400000000')
  assert.equal((await post('/settle', { id, owner: randomUUID(), decision })).status, 404)
  for (const bad of [{ charged: 0.051 }, { usage: { ...usage, outputTokens: 1001 } },
    { usage: { ...usage, cachedTokens: 8001 } }, { charged: -0.01 }]) {
    assert.equal((await post('/settle', { id, owner, decision: { ...decision, ...bad } })).status, 400)
  }
  assert.equal((await post('/status', { accountId: randomUUID(), requestId })).status, 404)
  assert.equal((await (await post('/status', { accountId, requestId })).json()).state, 'reserved')
  for (let i = 0; i < 2; i++) assert.equal((await post('/settle', { id, owner, decision })).status, 200)
  const receipt = await call('/v1/ai/requests/' + requestId, { token })
  const trace = await sql('select "turnId", model from ai_requests where id=$1', [id])
  assert.deepEqual(trace.rows, [{ turnId: intent.turnId, model: premium.model }])
  assert.equal(receipt.state, 'settled')
  assert.equal(receipt.charged, 0.036)
  assert.deepEqual(await call(usagePath, { token }), { charged: receipt.charged, pending: false, since: pending.since })
  const dir = await mkdtemp(join(tmpdir(), 'model-catalog-'))
  try {
    const file = join(dir, 'models.json')
    const choices = [
      { label: 'First', model: 'unused', icon: 'quick', priceLevel: 1, description: '快速核对' },
      { label: 'Second', model: 'unused-2', icon: 'fast', priceLevel: 2, description: '整理数据' },
      { label: 'Third', model: premium.model, icon: 'pro', priceLevel: 5, description: '深入分析' },
    ]
    const chatModels = choices.map(c => c.label)
    await writeFile(file, JSON.stringify({ chatModels, choices }))
    const consumer = createApp(db, { ...config, GATEWAY_CATALOG_FILE: file }, { clock })
    const result = await consumer.request('/v1/me', { headers: { authorization: 'Bearer ' + token } })
    assert.equal(result.status, 200)
    const me = await result.json()
    assert.deepEqual(me.chatModels, chatModels)
    assert.deepEqual(me.chatModelOptions, [choices[2], choices[0], choices[1]].map(({ model, ...display }) => display))
  } finally {
    await rm(dir, { recursive: true })
  }
  // No remote write endpoint remains, even with a valid ledger credential.
  assert.equal((await post('/cost-snapshot', {})).status, 404)
  const period = clock()
  await assert.rejects(recordCost(db, clock(), 'deepseek', period, 'bad', 'CNY'))
  await assert.rejects(recordCost(db, clock(), 'deepseek', period, '1', 'USD'))
  for (let i = 0; i < 2; i++) await recordCost(db, clock(), 'deepseek', period, '10.0000', 'CNY')
  await recordCost(db, clock(), 'bailian', period, '0.00', 'CNY', ['qwen-flash'])
  await recordCost(db, clock(), 'bailian', period, '0.01', 'CNY', ['qwen-flash', 'asr'])
  assert.deepEqual((await sql('select models from ai_cost_snapshots where provider=$1', ['bailian'])).rows,
    [{ models: ['qwen-flash', 'asr'] }])
  assert.equal((await sql('select 1 from ai_cost_snapshots where provider=$1', ['deepseek'])).rowCount, 1)
  const options = { BAILIAN_COST_KEY_ID: '123' }
  let now = new Date('2026-12-28T01:16:00Z')
  const calls = []
  const run = async (_db, _clock, _config, hour) => { calls.push(hour.toISOString()) }
  const job = costCollection(db, () => now, options, run)
  job.tick()
  job.tick()
  await job.drain()
  now = new Date('2026-12-28T02:06:59Z')
  job.tick()
  await job.drain()
  now = new Date('2026-12-28T02:07:00Z')
  job.tick()
  await job.drain()
  costCollection(db, clock, {}, run).tick()
  assert.deepEqual(calls, ['2026-12-28T01:00:00.000Z', '2026-12-28T02:00:00.000Z'])
  assert.deepEqual(await (await post('/status', { accountId, requestId })).json(), receipt)
}
