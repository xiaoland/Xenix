import assert from 'node:assert/strict'
import { randomUUID } from 'node:crypto'
import { createApp, loadConfig, reviewStore } from '../dist/test-support.js'

export async function jinshujuOrders({ db, env, sql, login, clock, offers, other }) {
  const customer = await login('jinshuju@example.com')
  const settings = { ...env, WECHAT_PAY_PROVIDER: 'disabled', JINSHUJU_FORM: 'QaPack',
    JINSHUJU_MERCHANT: 'test-shop', JINSHUJU_QUOTE_ID: offers.pack }
  const enabled = { ...settings, JINSHUJU_ACCEPT_NEW: 'true' }
  for (const bad of [{ JINSHUJU_FORM: undefined }, { JINSHUJU_FORM: 'abc?url=other' },
    { JINSHUJU_MERCHANT: '' }, { JINSHUJU_QUOTE_ID: 'bad' }, { WECHAT_PAY_PROVIDER: 'double' },
    { MBD_TOKEN: 'test-only-store-key', MBD_WORK: 'one', MBD_CREATOR: 'issuer', MBD_QUOTE_ID: offers.pack },
    { ADMIN_TOKEN: undefined, ADMIN_ACTOR: undefined }]) assert.throws(() => loadConfig({ ...enabled, ...bad }))
  const config = loadConfig(enabled)
  const app = createApp(db, config, { clock })
  const stopped = createApp(db, loadConfig(settings), { clock })
  const catalog = async a => (await (await a.request('/v1/catalog')).json()).items
  assert.deepEqual(await catalog(stopped), [])
  assert.deepEqual((await catalog(app)).map(v => [v.quoteId, v.channels]), [[offers.pack, ['jinshuju']]])
  const post = async (a, key, status = 200, extra = {}) => {
    const response = await a.request('/v1/orders', {
      method: 'POST', headers: { authorization: 'Bearer ' + customer.token, 'content-type': 'application/json',
        'idempotency-key': key }, body: JSON.stringify({ quoteId: offers.pack, channel: 'jinshuju', ...extra }),
    })
    assert.equal(response.status, status)
    return response.json()
  }
  await post(stopped, randomUUID(), 422)
  await post(app, randomUUID(), 422, { quoteId: offers.plan })
  await post(app, randomUUID(), 400, { status: 'paid' })
  const key = randomUUID()
  const order = await post(app, key)
  assert.deepEqual(await post(app, key), order)
  assert.equal(order.payment.codeUrl, 'https://jinshuju.net/f/QaPack?x_field_1=' + order.id.replaceAll('-', ''))
  assert.equal((await post(stopped, key)).payment, null)
  assert.equal((await stopped.commerce.get(customer.accountId, order.id)).payment, null)
  await assert.rejects(app.commerce.get(other.accountId, order.id), /not_found/)
  const bogus = '/v1/payments/webhooks/jinshuju'
  assert.equal((await app.request(bogus, { method: 'POST', body: '{}' })).status, 401)
  assert.equal((await app.request(bogus, { method: 'POST', body: '{}',
    headers: { authorization: 'Bearer ' + customer.token } })).status, 404)
  const lots = async id => (await sql('select * from credit_lots where "sourceRef"=$1', [id])).rows
  const read = async id => (await sql('select * from orders where id=$1', [id])).rows[0]
  assert.equal((await read(order.id)).nextCheck.toISOString(), order.expiresAt)
  await app.commerce.recover()
  assert.equal((await lots(order.id)).length, 0)
  const receipt = (o, transactionId) => ({
    action: 'confirm-jinshuju-payment', orderId: o.id, key: randomUUID(), transactionId, amount: o.quote.amount,
    currency: 'CNY', merchant: settings.JINSHUJU_MERCHANT, form: settings.JINSHUJU_FORM, status: 'paid',
    x_field_1: new URL(o.payment.codeUrl).searchParams.get('x_field_1'), paidAt: clock().toISOString(),
    reason: '隔离交易中心核对测试',
  })
  const observed = receipt(order, 'JSJ20261228001')
  const review = data => reviewStore(stopped.commerce, loadConfig(settings), data)
  for (const bad of [{ amount: 1 }, { merchant: 'other' }, { form: 'other' }, { x_field_1: 'a'.repeat(32) },
    { currency: 'USD' }, { paidAt: new Date(clock().getTime() - 3000).toISOString() },
    { paidAt: new Date(clock().getTime() + 1000).toISOString() },
    { status: 'refunded' }, { status: 'partial_refund' }, { status: 'unpaid' }, { transactionId: '' }]) {
    await assert.rejects(review({ ...observed, ...bad }))
  }
  assert.equal((await read(order.id)).status, 'pending_payment')
  assert.equal((await lots(order.id)).length, 0)
  const [a, b] = await Promise.all([review(observed), review(observed)])
  assert.deepEqual(a, b)
  assert.equal(a.status, 'fulfilled')
  assert.equal((await read(order.id)).paidAt.toISOString(), observed.paidAt)
  const audit = (await sql('select actor, action, after from operations_audit where id=$1', [a.auditId])).rows[0]
  assert.equal(audit.actor, settings.ADMIN_ACTOR)
  assert.equal(audit.action, 'jinshuju-confirm-payment')
  assert.equal(audit.after.transactionId, observed.transactionId)
  assert.equal((await lots(order.id)).length, 1)
  assert.equal((await lots(order.id))[0].available, order.quote.credits)
  await assert.rejects(review({ ...observed, transactionId: 'other' }), /idempotency_conflict/)
  await assert.rejects(review({ ...observed, key: randomUUID(), transactionId: 'other' }), /state_conflict/)
  const otherOrder = await post(app, randomUUID())
  const contender = await post(app, randomUUID())
  const race = await Promise.allSettled([otherOrder, contender].map(o => review(receipt(o, 'JSJ-RACE-1'))))
  assert.equal(race.filter(r => r.status === 'fulfilled').length, 1)
  assert.equal((await lots(otherOrder.id)).length + (await lots(contender.id)).length, 1)
  const second = await post(app, randomUUID())
  await assert.rejects(review(receipt(second, observed.transactionId)), /state_conflict/)
  assert.equal((await lots(second.id)).length, 0)
  const close = await app.request('/v1/orders/' + second.id + '/close', { method: 'POST',
    headers: { authorization: 'Bearer ' + customer.token } })
  assert.equal((await close.json()).status, 'closed')
  assert.equal((await review(receipt(second, 'JSJ20261228002'))).status, 'fulfilled')
  assert.equal((await lots(second.id)).length, 1)
  const third = await post(app, randomUUID())
  const later = createApp(db, config, { clock: () => new Date(clock().getTime() + 31 * 60000) })
  await later.commerce.recover()
  assert.equal((await read(third.id)).status, 'closed')
  const freeze = { orderId: order.id, transactionId: observed.transactionId, amount: observed.amount, currency: 'CNY',
    action: 'freeze-refund', key: randomUUID(), reason: '整批未使用核验' }
  const frozen = await review(freeze)
  assert.equal(frozen.status, 'refund_pending')
  await stopped.commerce.recover()
  assert.equal((await lots(order.id))[0].frozen, order.quote.credits)
  const refund = { ...freeze, action: 'confirm-refund', key: randomUUID(), refundId: frozen.refundId,
    providerRefundId: 'JSJ-refund-1', result: 'succeeded' }
  await assert.rejects(review({ ...refund, amount: 1 }), /state_conflict/)
  assert.equal((await review(refund)).status, 'refunded')
  assert.equal((await review(refund)).status, 'refunded')
  assert.equal((await review(observed)).status, 'refunded')
  assert.equal((await lots(order.id))[0].available, 0)
  assert.equal((await sql("select * from operations_audit where action like 'jinshuju-%'")).rowCount, 5)
}
