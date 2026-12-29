import { jinshujuOrders } from './jinshuju.mjs'
import { mbdOrders } from './mbd.mjs'
import assert from 'node:assert/strict'
import { randomUUID } from 'node:crypto'

const reason = '隔离联调'
const product = 'PUT /v1/admin/catalog/products/{id}'
const quote = 'POST /v1/admin/catalog/products/{id}/quotes'
const policy = 'POST /v1/admin/credit-grant-policies'
const rate = 'POST /v1/admin/model-rates'
const catalog = 'GET /v1/catalog'
const create = 'POST /v1/orders'
const page = 'GET /v1/orders'
const detail = 'GET /v1/orders/{id}'
const close = 'POST /v1/orders/{id}/close'
const control = 'POST /__dev/payments/wechat'
const webhook = 'POST /v1/payments/webhooks/wechat'
const refund = 'POST /v1/admin/orders/{id}/refunds'
const scan = 'POST /v1/admin/reconciliation'
const issues = 'GET /v1/admin/reconciliation'
const retry = 'POST /v1/admin/reconciliation/{id}/retry'
const audit = 'GET /v1/admin/audit'
const merge = 'POST /v1/admin/account-merges'

async function commerceFixture({ db, sql, call, login, wallet, prove, clock, advance, env, commerce, reserve, finish }) {
  const request = (name, { id, key, body, query, label, token, headers, ...rest } = {}) => {
    const [method, path] = name.split(' ')
    const admin = path.startsWith('/v1/admin/')
    return call(path.replace('{id}', id) + (query ? '?' + new URLSearchParams(query) : ''), {
      method, body, token: token ?? (admin ? env.ADMIN_TOKEN : undefined),
      headers: { ...((admin && method !== 'GET') || name === create ? { 'idempotency-key': key ?? randomUUID() } : {}), ...headers },
      ...(label ? { sample: [name, label] } : {}), ...rest,
    })
  }
  const fault = (operation, result) => request(control, { body: { action: 'fault', operation, result }, status: 204 })
  const pay = (orderId, result = 'paid', notify = false, label) =>
    request(control, { body: { action: 'payment', orderId, result, notify }, status: notify ? 200 : 204, label })
  const returnMoney = (refundId, result, notify = false) =>
    request(control, { body: { action: 'refund', refundId, result, notify }, status: notify ? 200 : 204 })
  const send = (notice, label) => request(webhook, { ...notice, status: 204, label })
  const recover = async () => {
    advance(2100)
    await Promise.all([commerce.recover(), commerce.recover()])
  }
  advance(16 * 60_000)
  const buyer = await login('buyer@example.com')
  const other = await login('other@example.com')
  const { token } = buyer
  const buy = (quoteId, options) => request(create, { body: { quoteId, channel: 'wechat' }, token, ...options })
  const get = (id, label) => request(detail, { id, token, label })
  const credit = async (quoteId) => {
    const order = await buy(quoteId)
    await pay(order.id)
    await recover()
    assert.equal((await get(order.id)).status, 'fulfilled')
    return order.id
  }

  return { db, sql, call, login, wallet, prove, clock, advance, env, reserve, finish, request,
    fault, pay, returnMoney, send, recover, buyer, other, token, buy, get, credit, offers: {} }
}

export async function commerceTests(t, dependencies) {
  const fixture = await commerceFixture(dependencies)
  await t.test('独立运营权限、报价与策略版本、真实目录、幂等审计', () => catalogVersions(fixture))
  await t.test('面包多普通作品查单限定报价与收款方，错误和重复交易不发放', () => mbdOrders(fixture))
  await t.test('金数据已支付通知自动到账，停单后仍可去重、补发和整单冲正', () => jinshujuOrders(fixture))
  await t.test('并发下单、换价快照、跨账号隔离、签名原文及通知去重', () => orderIdempotency(fixture))
  await t.test('响应丢失、到期确认、关单和付款竞态、游标稳定', () => paymentRaces(fixture))
  await t.test('手动续期、末期资格、冻结、退款失败恢复及重复成功', () => refundRecovery(fixture))
  await t.test('对账发现漏单，按原单补发，错金额和交易号冲突不入账', () => reconciliation(fixture))
  await t.test('同批次预占与已消费阻止退款，合并双证及会话与账本隔离', () => accountMerge(fixture))

  await t.test('积分包逐单保留下单时的期限，从实际到账时计时', () => packValidity(fixture))

  const { buy, pay, sql, token, offers } = fixture
  const interrupted = await buy(offers.pack)
  await pay(interrupted.id)
  await sql('update orders set "nextCheck" = now() where id=$1', [interrupted.id])
  return { id: interrupted.id, token }
}

async function packValidity({ request, clock, offers, buy, pay, get, recover, advance, credit, sql }) {
  const id = 'validity-pack'
  await request(product, { id, body: { kind: 'pack', name: '有期限的积分包', active: true, reason } })
  const offer = (version, validDays) => request(quote, {
    id, body: { ...offers.terms, version, validDays, effectiveAt: clock().toISOString() },
  })
  const original = await buy((await offer(1, null)).id)
  advance(1000)
  const annual = await buy((await offer(2, 365)).id)
  advance(1000)
  const short = await offer(3, 90)
  await pay(original.id)
  await pay(annual.id)
  await recover()
  const latest = await credit(short.id)
  for (const [orderId, days] of [[original.id, null], [annual.id, 365], [latest, 90]]) {
    const order = await get(orderId)
    assert.equal(order.status, 'fulfilled')
    assert.equal(order.quote.validDays, days)
    const { rows: [lot] } = await sql('select "startsAt", "expiresAt" from credit_lots where "sourceRef"=$1', [orderId])
    if (days === null) assert.equal(lot.expiresAt, null)
    else {
      assert.ok(lot.startsAt > new Date(order.createdAt))
      assert.equal(lot.expiresAt - lot.startsAt, days * 86400_000)
    }
  }
}

async function catalogVersions({ request, token, advance, clock, env, offers }) {
  const body = { kind: 'pack', name: '体验积分包', active: true, reason }
  const key = randomUUID()
  const args = { id: 'pack', key, body }
  await request(product, { ...args, token, status: 403, code: 'forbidden', label: 'forbidden' })
  const saved = await request(product, { ...args, label: 'pack' })
  assert.deepEqual(await request(product, args), saved)
  await request(product, { ...args, body: { ...body, active: false }, status: 409, code: 'idempotency_conflict' })
  await request(product, { id: 'plan', body: { ...body, kind: 'plan', family: 'test', name: '手动续购套餐' }, label: 'plan' })
  advance(1000)
  const effectiveAt = clock().toISOString()
  offers.terms = { version: 1, amount: 199, currency: 'CNY', credits: 100, validDays: null, effectiveAt, reason }
  offers.pack = (await request(quote, { id: 'pack', body: offers.terms, label: 'pack' })).id
  await request(quote, { id: 'pack', body: offers.terms, status: 409, code: 'version_conflict', label: 'duplicate' })
  await request(quote, { id: 'plan', body: offers.terms, status: 422, code: 'invalid_policy' })
  offers.plan = (await request(quote, { id: 'plan', body: { ...offers.terms, validDays: 2 }, label: 'plan' })).id
  const rows = (await request(catalog, { label: 'available' })).items
  assert.deepEqual(rows.map((item) => item.quoteId), [offers.pack, offers.plan])
  const grant = { plan: 'signup', version: 3, credits: 7, expiresAfterSeconds: 600, effectiveAt, reason }
  await request(policy, { body: grant, label: 'published' })
  await request(policy, { body: grant, status: 409, code: 'version_conflict', label: 'conflict' })
  advance(1)
  const pricing = { model: 'chat', operation: 'chat', version: 3, effectiveAt, inputPerMillion: 1000000, outputPerMillion: 1000000, reason }
  await request(rate, { body: pricing, label: 'published' })
  await request(rate, { body: { ...pricing, model: 'embedding' }, status: 422, code: 'invalid_policy', label: 'invalid_policy' })
  const log = await request(audit, { query: { limit: 1 }, label: 'latest' })
  assert.equal(log.items[0].action, 'rate')
  assert.equal(log.items[0].actor, env.ADMIN_ACTOR)
  await request(audit, { token, status: 403, code: 'forbidden', label: 'forbidden' })
}

async function orderIdempotency({
  buy, wallet, token, request, other, advance, clock,
  pay, sql, fault, send, get, recover, offers,
}) {
  const key = randomUUID()
  const [first, again] = await Promise.all([buy(offers.pack, { key, label: 'pending' }), buy(offers.pack, { key })])
  assert.deepEqual(first, again)
  const id = first.id
  assert.match(first.payment.codeUrl, /^weixin:\/\/wxpay\//)
  assert.equal((await wallet(token)).available, 0)
  await buy(offers.plan, { key, status: 409, code: 'idempotency_conflict', label: 'conflict' })
  await buy(offers.pack, { body: { quoteId: offers.pack, channel: 'stripe' }, status: 422, code: 'channel_unavailable' })
  await buy(offers.pack, { body: { quoteId: offers.pack, channel: 'wechat', amount: 1 }, status: 400, code: 'invalid_request' })
  await request(detail, { id, token: other.token, status: 404, code: 'not_found', label: 'isolated' })
  await request(close, { id, token: other.token, status: 404, code: 'not_found', label: 'isolated' })
  assert.deepEqual((await request(page, { token: other.token })).items, [])
  await request(page, { token, query: { cursor: 'bad' }, status: 400, code: 'invalid_cursor', label: 'cursor' })
  await request(page, { token, label: 'mine' })
  advance(1000)
  const previous = offers.pack
  const effectiveAt = clock().toISOString()
  offers.pack = (await request(quote, { id: 'pack', body: { ...offers.terms, effectiveAt, version: 2, amount: 299 } })).id
  await buy(previous, { status: 409, code: 'quote_changed', label: 'quote_changed' })
  assert.equal((await buy(previous, { key })).quote.amount, 199)
  const notice = await pay(id, 'paid', true, 'notice')
  await request(webhook, { ...notice, body: notice.body + ' ', status: 400, code: 'invalid_signature', label: 'tampered' })
  await request(webhook, { ...notice, headers: { ...notice.headers, 'wechatpay-serial': 'unknown' }, status: 400, code: 'invalid_signature' })
  assert.equal((await sql('select count(*)::int n from payment_events where channel=\'wechat\'')).rows[0].n, 0)
  await fault('queryPayment', 'unknown')
  await Promise.all([send(notice, 'accepted'), send(notice)])
  assert.equal((await sql('select count(*)::int n from payment_events where channel=\'wechat\'')).rows[0].n, 1)
  assert.equal((await get(id)).status, 'pending_payment')
  await recover()
  assert.equal((await get(id, 'fulfilled')).status, 'fulfilled')
  await send(await pay(id, 'paid', true))
  await recover()
  await fault('queryPayment', 'normal')
  assert.equal((await wallet(token)).buckets.purchase, 100)
  await request(close, { id, token, status: 409, code: 'order_state_conflict' })
  await request(control, { body: { action: 'payment', orderId: randomUUID(), result: 'paid' },
    status: 404, code: 'not_found', label: 'not_found' })
  await request(control, { body: { action: 'fault', operation: 'bill', result: 'normal' }, headers: { Origin: 'https://foreign.example' },
    status: 404, code: 'not_found' })
}

async function paymentRaces({ fault, buy, recover, get, pay, request, token, send, wallet, advance, offers }) {
  await fault('createPayment', 'lost_response')
  const order = await buy(offers.pack, { label: 'creating' })
  assert.equal(order.payment, null)
  await fault('createPayment', 'normal')
  await recover()
  assert.ok((await get(order.id)).payment)
  await pay(order.id, 'pay_on_close')
  assert.equal((await request(close, { id: order.id, token, label: 'paid_first' })).status, 'fulfilled')
  const { id } = await buy(offers.pack)
  await fault('closePayment', 'lost_response')
  assert.equal((await request(close, { id, token, label: 'closing' })).status, 'closing')
  await fault('closePayment', 'normal')
  await recover()
  assert.equal((await get(id, 'closed')).status, 'closed')
  await send(await pay(id, 'paid', true))
  await recover()
  assert.equal((await get(id)).status, 'closed')
  assert.equal((await wallet(token)).available, 200)
  const expiring = await buy(offers.pack)
  advance(1800_001)
  await fault('queryPayment', 'unknown')
  await recover()
  assert.equal((await get(expiring.id)).status, 'closing')
  assert.equal((await get(expiring.id)).payment, null)
  await fault('queryPayment', 'normal')
  await recover()
  assert.equal((await get(expiring.id)).status, 'closed')
  const all = (await request(page, { token })).items
  const first = await request(page, { token, query: { limit: 2 } })
  const next = await request(page, { token, query: { cursor: first.nextCursor } })
  assert.deepEqual([...first.items, ...next.items], all)
}

async function refundRecovery({
  credit, call, token, wallet, request, fault, recover,
  get, returnMoney, send, pay, buy, advance, sql, offers,
}) {
  const a = await credit(offers.plan)
  const b = await credit(offers.plan)
  const me = () => call('/v1/me', { token })
  const periods = (await call('/v1/me', { token, sample: ['GET /v1/me', 'renewal'] })).planPeriods
  assert.equal(periods.length, 2)
  assert.equal(periods[0].endsAt, periods[1].startsAt)
  assert.equal((await wallet(token)).buckets.subscription, 100)
  await request(refund, { id: a, body: { reason }, status: 422, code: 'refund_ineligible', label: 'later_term' })
  const key = randomUUID()
  const args = { id: b, body: { reason }, key }
  await fault('createRefund', 'lost_response')
  const pending = await request(refund, { ...args, label: 'frozen' })
  await fault('createRefund', 'normal')
  await fault('queryRefund', 'unknown')
  await recover()
  assert.equal((await get(b)).status, 'refund_pending')
  await fault('queryRefund', 'normal')
  assert.equal((await request(refund, args)).id, pending.id)
  await request(refund, { ...args, key: randomUUID(), status: 409, code: 'state_conflict' })
  assert.equal((await get(b, 'refund_pending')).status, 'refund_pending')
  assert.equal((await me()).planPeriods.length, 1)
  await returnMoney(pending.id, 'failed')
  await recover()
  assert.deepEqual((await me()).planPeriods, periods)
  assert.equal((await request(refund, args)).status, 'failed')
  const retry = await request(refund, { id: b, body: { reason } })
  const notice = await returnMoney(retry.id, 'succeeded', true)
  await Promise.all([send(notice), send(notice)])
  await recover()
  await send(await pay(b, 'paid', true))
  await recover()
  assert.equal((await get(b, 'refunded')).status, 'refunded')
  assert.deepEqual((await me()).planPeriods, periods.slice(0, 1))
  const last = await request(refund, { id: a, body: { reason } })
  assert.equal((await wallet(token)).buckets.subscription, 0)
  const queued = await buy(offers.plan)
  await pay(queued.id)
  await recover()
  assert.equal((await get(queued.id, 'paid')).status, 'paid')
  advance(2 * 86400_000 + 1)
  await returnMoney(last.id, 'failed')
  await recover()
  await recover()
  assert.equal((await get(queued.id)).status, 'fulfilled')
  assert.equal((await wallet(token)).buckets.subscription, 100)
  assert.equal((await sql('select expired from credit_lots where "sourceRef"=$1', [a])).rows[0].expired, 100)
  assert.equal((await sql(`select count(*)::int n from credit_ledger where action='refund_revoke'
    and "accountId"=(select "accountId" from orders where id=$1)`, [b])).rows[0].n, 1)
  const queuedRefund = await request(refund, { id: queued.id, body: { reason } })
  await returnMoney(queuedRefund.id, 'succeeded')
  await recover()
  assert.equal((await wallet(token)).buckets.subscription, 0)
}

async function reconciliation({ buy, pay, clock, fault, request, token, get, sql, send, recover, wallet, offers }) {
  const order = await buy(offers.pack)
  await pay(order.id)
  const body = { channel: 'wechat', date: clock().toISOString().slice(0, 10), reason }
  await fault('bill', 'unknown')
  await request(scan, { body, status: 503, code: 'service_unavailable', label: 'retry_later' })
  await fault('bill', 'normal')
  const result = await request(scan, { body, label: 'daily' })
  assert.ok(result.checked >= 1)
  await request(scan, { body })
  await request(issues, { token, status: 403, code: 'forbidden', label: 'forbidden' })
  const list = await request(issues, { query: { limit: 1 }, label: 'unfulfilled' })
  const item = list.items[0]
  assert.equal(item.reference, order.id)
  assert.equal(item.kind, 'payment_delivery')
  await request(retry, { id: randomUUID(), body: { reason }, status: 404, code: 'not_found', label: 'absent' })
  const resolved = await request(retry, { id: item.id, body: { reason }, label: 'recovered' })
  assert.equal(resolved.status, 'resolved')
  assert.equal((await get(order.id)).status, 'fulfilled')
  const wrong = await buy(offers.pack)
  await sql('update double_trades set amount = amount + 1 where "orderId"=$1', [wrong.id])
  await send(await pay(wrong.id, 'paid', true))
  await recover()
  assert.equal((await get(wrong.id)).status, 'pending_payment')
  const [prior] = (await sql('select "transactionId" from orders where id=$1', [order.id])).rows
  await sql('update double_trades set "transactionId"=$1 where "orderId"=$2', [randomUUID(), order.id])
  await sql('update double_trades set amount=299, "transactionId"=$1 where "orderId"=$2', [prior.transactionId, wrong.id])
  await send(await pay(wrong.id, 'paid', true))
  await recover()
  assert.equal((await get(wrong.id)).status, 'pending_payment')
  assert.equal((await wallet(token)).available, 300)
  const kinds = (await request(issues)).items.map((row) => row.kind)
  for (const kind of ['payment_mismatch', 'payment_conflict']) assert.ok(kinds.includes(kind))
  await pay(wrong.id, 'closed')
  await recover()
}

async function accountMerge({
  credit, call, token, reserve, db, clock, buyer, request,
  finish, login, prove, advance, wallet, sql, env, other, offers,
}) {
  const id = await credit(offers.plan)
  const session = (await call('/v1/auth/sessions', { token })).sessions[0]
  const reserveFor = (owner, sessionId) => reserve(db, {
    accountId: owner.accountId, sessionId, requestId: randomUUID(), operation: 'chat',
    inputLimit: 1, outputLimit: 2, leaseMs: 5000, concurrency: 4,
  }, clock)
  const held = (await reserveFor(buyer, session.id)).request
  assert.equal(held.budget, 3)
  await request(refund, { id, body: { reason }, status: 422, code: 'refund_ineligible' })
  await finish(db, held, clock)
  await call('/v1/chat/completions', { token, method: 'POST', id: randomUUID(),
    body: { model: 'chat', max_tokens: 4, messages: [{ role: 'user', content: 'test' }] } })
  await request(refund, { id, body: { reason }, status: 422, code: 'refund_ineligible' })
  const source = await login('merge-source@example.com')
  const target = await login('merge-target@example.com')
  const reauth = async (owner, action, targetId) => {
    const identity = (await call('/v1/me/identities', { token: owner.token })).identities[0]
    return prove(owner.token, identity.id, { action, targetId })
  }
  advance(31_000)
  const body = { sourceId: source.accountId, targetId: target.accountId, reason, confirmed: true,
    sourceProof: await reauth(source, 'merge_into', target.accountId),
    targetProof: await reauth(target, 'accept_merge', source.accountId) }
  await request(merge, { body: { ...body, targetProof: body.sourceProof }, status: 422,
    code: 'invalid_merge_proof', label: 'wrong_proof' })
  const sourceSession = (await call('/v1/auth/sessions', { token: source.token })).sessions[0]
  const inFlight = (await reserveFor(source, sourceSession.id)).request
  await request(merge, { body, status: 409, code: 'merge_ineligible' })
  await finish(db, inFlight, clock)
  const key = randomUUID()
  const result = await request(merge, { body, key, label: 'approved' })
  assert.equal(result.revokedSessions, 2)
  assert.deepEqual(await request(merge, { body, key }), result)
  for (const owner of [source, target]) {
    await call('/v1/me', { token: owner.token, status: 401, code: 'session_invalid' })
  }
  assert.equal((await reserveFor(source, sourceSession.id)).error, 'session_invalid')
  advance(31_000)
  const recovered = await login('merge-source@example.com')
  assert.equal(recovered.accountId, target.accountId)
  assert.equal((await wallet(recovered.token)).available, 7)
  assert.equal((await sql('select available from credit_lots where "accountId"=$1', [source.accountId])).rows[0].available, 0)
  const log = JSON.stringify((await sql('select * from operations_audit')).rows)
  for (const secret of [body.sourceProof, body.targetProof, env.ADMIN_TOKEN]) assert.ok(!log.includes(secret))
  advance(31_000)
  const blocked = { ...body, sourceId: buyer.accountId, targetId: other.accountId,
    sourceProof: await reauth(buyer, 'merge_into', other.accountId),
    targetProof: await reauth(other, 'accept_merge', buyer.accountId) }
  await request(merge, { body: blocked, status: 409, code: 'merge_ineligible' })
  assert.equal((await sql('select id from credit_lots where granted <> available + reserved + frozen + spent + expired')).rowCount, 0)
}
