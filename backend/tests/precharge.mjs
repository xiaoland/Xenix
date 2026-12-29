import assert from 'node:assert/strict'
import { randomUUID } from 'node:crypto'
import { Hono } from 'hono'
import { chat } from './consumer-http.mjs'
import {
  estimatePrompt, finish, grantCredits, loadConfig, precharge, proxy, recordUsage, recoverWallets, relayChat, reserve,
} from '../dist/test-support.js'

export async function hostedPrecharge({ db, clock, advance, sql, login, call, wallet }) {
  const { token, accountId } = await login('precharge@example.com')
  const sessionId = (await call('/v1/auth/sessions', { token })).sessions[0].id
  await db.transaction(tx => grantCredits(tx, {
    accountId, sourceType: 'test', sourceRef: 'prepaid', credits: 100, bucket: 'purchase',
  }, clock()))
  const before = (await wallet(token)).available
  const tariff = { revision: 'qa', model: 'chat', group: 'default', input: 1, cached: 0, output: 4, multiplier: 1.2 }
  const start = (requestId = randomUUID(), trustAboveCredits = 0) => reserve(db, {
    accountId, sessionId, requestId, operation: 'chat', inputLimit: 1000000, outputLimit: 300000,
    leaseMs: 5000, quote: { budget: 250, hold: 0.1, trustAboveCredits, tariff },
  }, clock)
  const balance = async () => (await wallet(token)).available
  const [a, b, c, d, e] = await Promise.all(Array.from({ length: 5 }, () => start().then(r => r.request)))
  assert.ok([a,b,c,d,e].every(r => r.charged === 0.1 && !r.finalDraw))
  assert.equal((await start(a.requestId)).replay.charged, 0.1)
  assert.equal(await balance(), before - 0.5)
  assert.equal((await sql('select sum(spent) as paid from credit_lots where "accountId"=$1', [accountId])).rows[0].paid, 0.5)
  const trust = (await start(randomUUID(), 1)).request
  assert.equal(trust.held, 0)
  for (let n = 0; n < 2; n++) assert.equal((await finish(db, a, clock, 'model_failed')).state, 'released')
  const usage = { inputTokens: 1200, outputTokens: 5 }
  assert.ok(await recordUsage(db, b, usage, false, clock, 0.03))
  assert.equal((await finish(db, b, clock)).charged, 0.03)
  assert.equal((await finish(db, b, clock)).billingBasis, 'metered')
  assert.ok(await recordUsage(db, c, usage, true, clock, 0.13, { estimated: true }))
  assert.equal((await finish(db, c, clock)).billingBasis, 'estimated')
  assert.ok(await recordUsage(db, d, usage, false, clock, 0.05))
  advance(5001)
  await Promise.all([recoverWallets(db, clock), recoverWallets(db, clock)])
  await recoverWallets(db, clock)
  const receipt = r => call('/v1/ai/requests/' + r.requestId, { token })
  assert.equal((await receipt(d)).charged, 0.05)
  assert.equal((await receipt(trust)).state, 'released')
  const lost = await receipt(e)
  assert.equal(lost.billingBasis, 'precharge')
  assert.equal(lost.outcome, 'deadline')
  assert.equal(lost.state, 'settled')
  assert.equal(lost.inputTokens, null)
  assert.equal(lost.charged, 0.1)
  assert.equal(await recordUsage(db, e, usage, false, clock, 0.12), false)
  assert.equal(await balance(), Math.round((before - 0.31) * 1e6) / 1e6)
  const entries = await sql(`select "requestId", sum(amount) as net from credit_ledger where "accountId"=$1
    and action in ('precharge','precharge_return','settle') group by 1`, [accountId])
  assert.deepEqual(entries.rows.map(row => row.net).sort((x,y) => x-y), [-0.13,-0.1,-0.05,-0.03,0])
}

export async function hostedEstimates({ fake, env }) {
  assert.equal(precharge({prechargeMultiplier: 2}, 0.047, 10), 0.094)
  assert.equal(precharge({prechargeMultiplier: 4}, 0.04, 0.05), 0.05)
  assert.equal(precharge({prechargeMultiplier: 1}, 0, 0), 0)
  assert.ok(estimatePrompt({input: '你好 <|endoftext|>'}) > 0)
  const received = []
  const diagnostics = []
  const app = new Hono()
  const gateway = {
    report: (step, detail) => diagnostics.push({ step, ...detail }),
    config: loadConfig(env), hosted: true, clock: () => new Date(),
    admit: async (_, limits) => ({ request: { ...limits, id: randomUUID(), deadline: new Date(Date.now()+10000) } }),
    settle: async (_, decision) => {
      received.push(decision)
      return { state: decision.kind === 'release' ? 'released' : 'settled', outcome: decision.kind }
    },
  }
  app.post('/chat', c => proxy(c, gateway, 'chat'))
  const query = stream => app.request('/chat', {
    method: 'POST', headers: { 'X-Request-ID': randomUUID(), 'Content-Type': 'application/json' },
    body: JSON.stringify({ ...chat, stream }),
  })
  try {
    fake.mode('missing')
    const json = await query(false)
    assert.equal(json.status, 200)
    assert.equal((await json.json()).usage.prompt_tokens, estimatePrompt(chat))
    assert.equal(received.at(-1).estimated, true)
    const sse = await (await query(true)).text()
    assert.ok(sse.includes('[DONE]'))
    assert.equal(received.at(-1).estimated, true)
    fake.mode('truncated')
    await (await query(true)).text()
    assert.equal(received.at(-1).kind, 'interrupted')
    assert.equal(received.at(-1).estimated, true)
    fake.mode('throttle')
    assert.equal((await query(false)).status, 429)
    assert.equal(received.at(-1).kind, 'release')
    const rejected = diagnostics.find(e => e.step === 'upstream_error')
    assert.equal(rejected.error.status, 429)
    assert.match(rejected.error.message, /UPSTREAM_QUOTA/)
    assert.equal(rejected.providerRequestId, 'quota-fixture')
    assert.equal(rejected.retryAfter, '30')
    fake.mode('duplicate-usage')
    await (await query(true)).text()
    assert.equal(received.at(-1).failure, 'invalid_usage')
    const bad = diagnostics.find(e => e.step === 'invalid_frame')
    assert.equal(bad.receivedUsage, true)
    assert.match(bad.response, /prompt_tokens/)
  } finally { fake.mode('normal') }
  const chunks = []
  const combined = JSON.stringify({ id: 'x', object:'chat.completion.chunk', model:'m', created:1,
    choices:[{ index:0, delta:{content:'Hi'}, finish_reason:'stop' }],
    usage:{prompt_tokens:22,completion_tokens:4,total_tokens:26} })
  const result = await relayChat([combined, '[DONE]'], { inputLimit: 100, outputLimit: 10 },
    async frame => { chunks.push(frame); return true }, 50)
  assert.equal(result.receipt.usage.inputTokens,22)
  assert.ok(result.finishedChoice && chunks[0].includes('Hi') && !chunks[0].includes('prompt_tokens'))
  assert.deepEqual(result.receipt.frame.choices,[])
}
