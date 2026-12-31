import assert from 'node:assert/strict'
import { randomUUID } from 'node:crypto'
import { setTimeout as delay } from 'node:timers/promises'
import { eq } from 'drizzle-orm'
import { aiRequests, finish, grantCredits, recordUsage, recoverWallets, reserve } from '../dist/test-support.js'
import { chat, embed, markedText, sample } from './consumer-http.mjs'


export async function modelRequests({ call, fake, advance, sql, logins }) {
  const { token } = logins.signedIn
  await call('/v1/wallet', { token, ...sample('wallet', 'ok') })
  await call('/v1/wallet', { status: 401, code: 'session_invalid', ...sample('wallet', 'unauthorized') })
  const event = {
    eventId: randomUUID(), turnId: randomUUID(), elapsedMs: 2000, notice: 'c'.repeat(32), action: 'completed',
    response: { prompt: '看看销量', answer: '周五最高', model: 'chat', format: 'text', tools: 1,
      attachments: 1, visible: true, firstActivityMs: 120 },
  }
  const path = '/v1/response-events'
  const eventRequest = { token, method: 'POST', body: event, status: 204 }
  await call(path, { ...eventRequest, ...sample('responses', 'ok') })
  await call(path, eventRequest)
  await call(path, { ...eventRequest, body: { ...event, action: 'copied', eventId: randomUUID(), response: undefined } })
  await call(path, { ...eventRequest, ...sample('responses', 'unauthorized'), token: undefined, status: 401, code: 'session_invalid' })
  await call(path, { ...eventRequest, body: { ...event, action: 'other' }, status: 400, code: 'invalid_request' })
  const actions = await sql('select action from response_events where "turnId" = $1 order by action', [event.turnId])
  assert.deepEqual(actions.rows, [{ action: 'completed' }, { action: 'copied' }])
  const chatPath = '/v1/chat/completions'
  const embedPath = '/v1/embeddings'
  const aiPath = '/v1/ai/requests/'
  const id = randomUUID()
  const conversation = randomUUID()
  const headers = { 'x-xenix-conversation-id': conversation }
  const summaryPath = '/v1/usage/conversations/' + conversation
  const compatibility = { ...chat, stream: true, stream_options: { include_usage: false },
    tools: [{ type: 'function', function: { name: 'inspect', parameters: { type: 'object' } } }] }
  const frames = await call(chatPath, { method: 'POST', token, id, headers, body: compatibility, ...sample('chat', 'stream') })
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
  assert.equal(duplicate.statusUrl, aiPath + id)
  assert.equal(fake.upstreamTraffic.length, before)
  const settled = await call(aiPath + id, { token, ...sample('request', 'settled') })
  assert.equal(settled.state, 'settled')
  assert.equal(settled.charged, 2.000002)
  await call(aiPath + id, { token: logins.wechatSession.token, status: 404, code: 'not_found', ...sample('request', 'missing') })

  await call(chatPath, { method: 'POST', token, id: randomUUID(), headers, body: chat, ...sample('chat', 'json') })
  const summary = await call(summaryPath, { token, ...sample('conversation', 'settled') })
  assert.deepEqual(summary, { charged: 4.000004, pending: false, since: settled.acceptedAt })
  await call(summaryPath, { status: 401, code: 'session_invalid', ...sample('conversation', 'unauthorized') })
  const other = await call(summaryPath, { token: logins.wechatSession.token })
  assert.deepEqual(other, { charged: 0, pending: false, since: null })
  await call('/v1/usage/conversations/bad', { token, status: 400, code: 'invalid_request' })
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
  fake.mode('throttle')
  const throttled = randomUUID()
  const sent = fake.upstreamTraffic.length
  await call(chatPath, { method: 'POST', token, id: throttled, body: chat, status: 429, code: 'rate_limited' })
  const released = await call(aiPath + throttled, { token })
  assert.equal(released.state, 'released')
  assert.equal(released.charged, 0)
  await call(chatPath, { method: 'POST', token, id: throttled, body: chat, status: 409, code: 'request_already_accepted' })
  assert.equal(fake.upstreamTraffic.length, sent + 1)
  fake.mode('normal')
}

export async function interruptedStreams({ call, fake, fetchApi, logins }) {
  const { token } = logins.signedIn
  const chatPath = '/v1/chat/completions'
  const statusOf = (id) => call('/v1/ai/requests/' + id, { token })
  for (const [mode, outcome, charged] of [
    ['missing', 'missing_usage', 0], ['over-budget', 'invalid_usage', 0],
    ['duplicate-usage', 'invalid_usage', 0], ['late-output', 'invalid_usage', 0],
    ['truncated', 'model_failed', 0], ['empty', 'missing_usage', 0], ['usage-then-truncated', 'interrupted', 2.000002],
  ]) {
    fake.mode(mode)
    const id = randomUUID()
    const frames = await call(chatPath, { method: 'POST', token, id, body: { ...chat, stream: true },
      ...(mode === 'missing' ? sample('chat', 'stream_error') : {}) })
    assert.equal(frames.at(-1).event, 'error')
    assert.ok(!frames.some(({ data }) => data === '[DONE]'))
    assert.ok(!frames.some(({ data }) => data.usage || data.choices?.[0]?.delta?.content === 'late'), mode)
    const final = await statusOf(id)
    assert.equal(final.outcome, outcome, mode)
    assert.equal(final.charged, charged)
    assert.equal(final.state, charged ? 'settled' : 'released')
  }
  // A parseable JSON prefix without end-of-body must not settle after a timeout.
  fake.mode('json-hang')
  const incomplete = randomUUID()
  await call(chatPath, { method: 'POST', token, id: incomplete, body: chat, status: 502, code: 'model_failed' })
  assert.equal((await statusOf(incomplete)).state, 'released')
  fake.mode('unavailable')
  const unavailable = randomUUID()
  const upstreamError = await call(chatPath, { method: 'POST', token, id: unavailable, body: { ...chat, stream: true },
    status: 502, code: 'model_failed', ...sample('chat', 'upstream_failed') })
  assert.doesNotMatch(JSON.stringify(upstreamError), /CONTENT_MUST_NOT/)
  assert.equal((await statusOf(unavailable)).state, 'released')
  for (const [mode, state, charged] of [['slow', 'settled', 2.000002], ['slow-missing', 'released', 0], ['hang', 'released', 0]]) {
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
}

export async function walletSettlement({ sql, clock, login, db, wallet, call, advance }) {
  await sql(`insert into credit_grant_policies (plan, version, "effectiveAt", credits) values ('signup', 2, $1, 0)`, [clock()])
  const account = await login('lots@example.com')
  const { token } = account
  const grant = (sourceRef, credits, expiry, startsAt) => db.transaction((tx) => grantCredits(tx, {
    accountId: account.accountId, bucket: 'purchase', sourceType: 'test', sourceRef, credits, expiresAt: expiry, startsAt,
  }, clock()))
  await grant('future', 80, undefined, new Date(clock().getTime() + 30_000))
  const later = await grant('later', 3)
  const earlier = await grant('earlier', 2, new Date(clock().getTime() + 1_000))
  assert.equal(await grant('later', 3), later)
  await assert.rejects(grant('later', 4), { name: 'Error' })
  await assert.rejects(grant('later', 0), { name: 'Error' })
  const beforeHold = await wallet(token)
  assert.equal(beforeHold.available, 5)
  assert.deepEqual(beforeHold.validity, [
    { expiresAt: new Date(clock().getTime() + 1_000).toISOString(), available: 2, buckets: { free: 0, purchase: 2, subscription: 0, opening: 0 } },
    { expiresAt: null, available: 3, buckets: { free: 0, purchase: 3, subscription: 0, opening: 0 } },
  ])
  const session = (await call('/v1/auth/sessions', { token })).sessions.find(({ current }) => current)
  // This fixture reserves one input credit per million, plus one credit per output token.
  const reserveFor = (id, limits = {}) => reserve(db, {
    accountId: account.accountId, sessionId: session.id, requestId: id, operation: 'chat',
    inputLimit: 1_000_000, outputLimit: 4, leaseMs: 5000, concurrency: 4, ...limits,
  }, clock)
  const [first, second] = await Promise.all([reserveFor(randomUUID()), reserveFor(randomUUID())])
  const accepted = first.request ?? second.request
  assert.ok(accepted)
  assert.equal(first.error ?? second.error, 'insufficient_credits')
  const allocs = await sql(`select "lotId", amount from ai_reservation_allocations where request = $1 order by position`, [accepted.id])
  assert.deepEqual(allocs.rows, [{ lotId: earlier, amount: 2 }, { lotId: later, amount: 3 }])
  const held = await wallet(token)
  assert.equal(held.available, 0)
  assert.deepEqual(held.validity, [])
  await call('/v1/ai/requests/' + accepted.requestId, { token, ...sample('request', 'reserved') })
  await call('/v1/chat/completions', { method: 'POST', token, id: randomUUID(), body: chat, status: 402,
    code: 'insufficient_credits', ...sample('chat', 'insufficient_credits') })
  await call('/v1/embeddings', { method: 'POST', token, id: randomUUID(), body: embed, status: 402,
    code: 'insufficient_credits', ...sample('embeddings', 'insufficient_credits') })
  advance(1001)
  assert.equal(await recordUsage(db, accepted, { inputTokens: 1_000_000, outputTokens: 0 }, false, clock), true)
  assert.equal((await finish(db, accepted, clock)).charged, 1)
  assert.equal((await finish(db, accepted, clock)).state, 'settled')
  const lots = await sql(`select "sourceRef", available, reserved, spent, expired from credit_lots
    where "accountId" = $1 order by "sourceRef"`, [account.accountId])
  assert.deepEqual(lots.rows, [
    { sourceRef: 'earlier', available: 0, reserved: 0, spent: 1, expired: 1 },
    { sourceRef: 'future', available: 80, reserved: 0, spent: 0, expired: 0 },
    { sourceRef: 'later', available: 3, reserved: 0, spent: 0, expired: 0 },
  ])
  await grant('crash-expiring', 2, new Date(clock().getTime() + 1000))
  const crash = (await reserveFor(randomUUID(), { outputLimit: 1 })).request
  const persisted = (await reserveFor(randomUUID(), { outputLimit: 1 })).request
  assert.ok(crash && persisted)
  assert.equal(await recordUsage(db, persisted, { inputTokens: 1_000_000, outputTokens: 1 }, true, clock), true)
  await grant('expire-unreserved', 7, new Date(clock().getTime() + 1000))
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
  await lastPaidRequest({ login, db, call, clock, wallet })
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
}

async function lastPaidRequest({ login, db, call, clock, wallet }) {
  const { accountId, token } = await login('fractional@example.com')
  const sessionId = (await call('/v1/auth/sessions', { token })).sessions[0].id
  const grant = (sourceRef, credits) => db.transaction(tx => grantCredits(tx, {
    accountId, sourceType: 'test', sourceRef, credits, bucket: 'purchase',
  }, clock()))
  const start = (requestId = randomUUID()) => reserve(db, {
    accountId, sessionId, requestId, operation: 'chat', inputLimit: 50, outputLimit: 3, leaseMs: 5000, concurrency: 4,
  }, clock)
  assert.equal((await start()).error, 'insufficient_credits')
  await grant('small', 0.125)
  const attempts = await Promise.all([start(), start(), start()])
  assert.equal(attempts.filter(a => a.error === 'insufficient_credits').length, 2)
  const request = attempts.find(a => a.request).request
  assert.equal((await wallet(token)).available, 0)
  assert.equal(await recordUsage(db, request, { inputTokens: 3, outputTokens: 1 }, false, clock), true)
  assert.equal((await finish(db, request, clock)).charged, 1.000003)
  assert.equal((await start(request.requestId)).replay.charged, 1.000003)
  assert.equal((await wallet(token)).available, -0.875003)
  assert.equal((await call('/v1/me', { token })).credits, -0.875003)
  assert.equal((await start()).error, 'insufficient_credits')
  await grant('pay-part', 0.1)
  await grant('pay-part', 0.1)
  assert.equal((await wallet(token)).available, -0.775003)
  await grant('pay-rest', 0.775003)
  assert.equal((await start()).error, 'insufficient_credits')
  await grant('recharged', 0.003)
  const last = (await start()).request
  assert.equal((await finish(db, last, clock, 'model_failed')).state, 'released')
  assert.equal((await wallet(token)).available, 0.003)
  const speech = () => reserve(db, {
    accountId, sessionId, requestId: randomUUID(), operation: 'transcription', inputLimit: 1, outputLimit: 0,
    leaseMs: 5000, quote: { budget: 2.376, hold: 0.00396, tariff: { revision: 'qa', model: 'asr', source: 'bailian',
      input: 0, output: 0, cached: 0, group: 'default', perSecond: 0.00033, multiplier: 1.2 } },
  }, clock)
  const silent = (await speech()).request
  assert.equal(silent.held, 0.003)
  assert.equal((await finish(db, silent, clock, 'missing_usage')).state, 'released')
  await grant('audio', 0.007)
  // A model's theoretical maximum no longer serializes small independent requests.
  const burst = await Promise.all([speech(), speech(), speech(), speech()])
  assert.equal(burst.filter(r => r.error === 'insufficient_credits').length, 1)
  const accepted = burst.filter(r => r.request).map(r => r.request)
  assert.deepEqual(accepted.map(r => r.held).sort(), [0.00208, 0.00396, 0.00396])
  assert.equal((await wallet(token)).available, 0)
  const live = accepted.find(r => r.held === 0.00396)
  for (const other of accepted.filter(r => r !== live)) await finish(db, other, clock, 'model_failed')
  assert.equal((await wallet(token)).available, 0.00604)
  for (let n = 0; n < 2; n++) {
    assert.ok(await recordUsage(db, live, { inputTokens: 0, outputTokens: 0, audioSeconds: 3 }, false, clock,
      0.01188, { provider: 'bailian', providerCost: '0.000990000000' }))
    assert.equal((await finish(db, live, clock)).charged, 0.01188)
  }
  assert.equal((await wallet(token)).available, -0.00188)
  assert.equal((await speech()).error, 'insufficient_credits')
  await grant('restore', 0.00488)
  const expiresAt = new Date(clock().getTime() + 60_000)
  for (const [sourceRef, bucket, credits] of [['gift-a', 'free', 0.1], ['gift-b', 'free', 0.2], ['pack', 'purchase', 0.000001]]) {
    await db.transaction(tx => grantCredits(tx, {
      accountId, sourceType: 'test', sourceRef, bucket, credits, expiresAt,
    }, clock()))
  }
  const balance = await wallet(token)
  assert.equal(balance.nextExpiryAt, expiresAt.toISOString())
  assert.deepEqual(balance.validity, [
    { expiresAt: balance.nextExpiryAt, available: 0.300001, buckets: { free: 0.3, purchase: 0.000001, subscription: 0, opening: 0 } },
    { expiresAt: null, available: 0.003, buckets: { free: 0, purchase: 0.003, subscription: 0, opening: 0 } },
  ])
}
