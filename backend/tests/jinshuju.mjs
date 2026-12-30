import assert from 'node:assert/strict'
import { randomUUID } from 'node:crypto'
import { createApp, loadConfig, reviewStore } from '../dist/test-support.js'

export async function jinshujuOrders({ db, env, sql, login, clock, offers, other }) {
  const customer = await login('jinshuju@example.com')
  const secret = randomUUID() + randomUUID()
  const settings = { ...env, JINSHUJU_PAID_WEBHOOK_KEY: secret, WECHAT_PAY_PROVIDER: 'disabled', JINSHUJU_FORM: 'QaPack',
    JINSHUJU_MERCHANT: 'test-shop', JINSHUJU_QUOTE_ID: offers.pack }
  const enabled = { ...settings, JINSHUJU_ACCEPT_NEW: 'true' }
  for (const bad of [{ JINSHUJU_PAID_WEBHOOK_KEY: undefined }, { JINSHUJU_PAID_WEBHOOK_KEY: 'short' },
    { JINSHUJU_FORM: undefined }, { JINSHUJU_FORM: 'abc?url=other' },
    { JINSHUJU_MERCHANT: '' }, { JINSHUJU_QUOTE_ID: 'bad' }, { WECHAT_PAY_PROVIDER: 'double' },
    { ADMIN_TOKEN: undefined, ADMIN_ACTOR: undefined }]) assert.throws(() => loadConfig({ ...enabled, ...bad }))
  const multiple = { ...enabled, JINSHUJU_FORM: undefined, JINSHUJU_QUOTE_ID: undefined,
    JINSHUJU_OFFERS: offers.pack + ':QaPack,' + randomUUID() + ':SecondPack' }
  for (const duplicate of [offers.pack + ':Other', randomUUID() + ':QaPack']) {
    assert.throws(() => loadConfig({ ...multiple, JINSHUJU_OFFERS: multiple.JINSHUJU_OFFERS + ',' + duplicate }))
  }
  assert.throws(() => loadConfig({ ...enabled, JINSHUJU_OFFERS: multiple.JINSHUJU_OFFERS }))
  assert.throws(() => loadConfig({ ...enabled, JINSHUJU_POLLING: 'true' }))
  const poller = createApp(db, loadConfig({ ...enabled, JINSHUJU_PAID_WEBHOOK_KEY: undefined,
    JINSHUJU_POLLING: 'true' }), { clock })
  const config = loadConfig(enabled)
  const app = createApp(db, config, { clock })
  const stopped = createApp(db, loadConfig(settings), { clock })
  const catalog = async a => (await (await a.request('/v1/catalog')).json()).items
  assert.deepEqual(await catalog(stopped), [])
  assert.deepEqual((await catalog(app)).map(v => [v.quoteId, v.channels]), [[offers.pack, ['jinshuju']]])
  const post = async (a, key, status = 200, extra = {}) => {
    const response = await a.request('/v1/orders', {
      method: 'POST', headers: { authorization: 'Bearer ' + customer.token, 'content-type': 'application/json',
        'idempotency-key': key, 'x-xenix-notice': '1'.repeat(32) }, body: JSON.stringify({ quoteId: offers.pack, channel: 'jinshuju', ...extra }),
    })
    assert.equal(response.status, status)
    return response.json()
  }
  assert.deepEqual(await catalog(poller), await catalog(app))
  const shared = createApp(db, loadConfig({ ...enabled, MBD_TOKEN: 'test-only-store-key', MBD_WORK: 'one',
    MBD_CREATOR: 'issuer', MBD_QUOTE_ID: offers.pack }), { clock })
  assert.deepEqual((await catalog(shared)).map(v => v.channels), [['jinshuju', 'mbd']])
  assert.deepEqual((await post(shared, randomUUID())).quote.channels, ['jinshuju'])
  const byPolling = await post(poller, randomUUID())
  assert.equal(byPolling.payment.codeUrl, 'https://jinshuju.net/f/QaPack?x_field_1=' + byPolling.id.replaceAll('-', ''))
  await post(stopped, randomUUID(), 422)
  await post(app, randomUUID(), 422, { quoteId: offers.plan })
  await post(app, randomUUID(), 400, { status: 'paid' })
  const key = randomUUID()
  const packages = createApp(db, loadConfig(multiple), { clock })
  assert.deepEqual(await catalog(packages), await catalog(app))
  const order = await post(packages, key)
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
  const webhook = bogus + '/paid'
  const review = data => reviewStore(stopped.commerce, loadConfig(settings), data)
  const notice = (o, serial = 1, overrides = {}) => ({
    form: 'QaPack', form_name: 'Xenix',
    entry: { serial_number: serial, x_field_1: o.id.replaceAll('-', ''), total_price: o.quote.amount / 100,
      field_1: 'DISCARD_THIS_CUSTOMER_INPUT', ...overrides },
  })
  async function deliver(a, body, expected = 204, auth = secret) {
    const res = await a.request(webhook, { method: 'POST', headers: {
      'content-type': 'application/json', 'X-Jinshuju-Paid-Key': auth,
    }, body: JSON.stringify(body) })
    assert.equal(res.status, expected)
  }
  const paid = notice(order)
  const disabled = createApp(db, loadConfig({ ...settings, JINSHUJU_PAID_WEBHOOK_KEY: undefined }), { clock })
  await deliver(disabled, paid, 404)
  for (const invalid of ['', customer.token, env.ADMIN_TOKEN, secret + 'extra']) await deliver(app, paid, 400, invalid)
  for (const change of [{ status: 'unpaid' }, { payment_status: 'refunded' }, { serial_number: 0 },
    { total_price: 1.991 }, { x_field_1: 'wrong' }, { total_price: 0 }]) {
    await deliver(app, notice(order, 2, change), 400)
  }
  await deliver(app, { ...paid, form: 'foreign' }, 400)
  await deliver(packages, { ...notice(order, 10), form: 'SecondPack' })
  await deliver(app, notice(order, 11, { total_price: (order.quote.amount - 1) / 100 }))
  assert.equal((await read(order.id)).status, 'pending_payment')
  assert.equal((await lots(order.id)).length, 0)
  await assert.rejects(review({ action: 'confirm-jinshuju-payment', orderId: order.id, key: randomUUID(),
    transactionId: 'old', amount: order.quote.amount, currency: 'CNY', reason: 'disabled manual channel',
    x_field_1: paid.entry.x_field_1, paidAt: clock().toISOString(), status: 'paid', form: paid.form,
    merchant: settings.JINSHUJU_MERCHANT }))
  await Promise.all([deliver(stopped, paid), deliver(stopped, paid)])
  assert.equal((await read(order.id)).status, 'fulfilled')
  assert.equal((await lots(order.id)).length, 1)
  assert.equal((await lots(order.id))[0].available, order.quote.credits)
  const saved = await sql(`select * from payment_events where channel='jinshuju' and "eventId"='QaPack-1'`)
  assert.equal(saved.rowCount, 1)
  assert.ok(saved.rows[0].processedAt)
  assert.ok(!JSON.stringify(saved.rows).includes('DISCARD_THIS_CUSTOMER_INPUT'))
  const otherOrder = await post(app, randomUUID())
  const contender = await post(app, randomUUID())
  await Promise.all([otherOrder, contender].map(o => deliver(app, notice(o, 3))))
  assert.equal((await lots(otherOrder.id)).length + (await lots(contender.id)).length, 1)
  const receipt = await sql('select revision from notice_receipts where id=$1', [order.id])
  assert.equal(receipt.rows[0].revision, '1'.repeat(32))
  const second = await post(app, randomUUID())
  await deliver(app, notice(second))
  assert.equal((await lots(second.id)).length, 0)
  const close = await app.request('/v1/orders/' + second.id + '/close', { method: 'POST',
    headers: { authorization: 'Bearer ' + customer.token } })
  assert.equal((await close.json()).status, 'closed')
  await deliver(stopped, notice(second, 4))
  assert.equal((await read(second.id)).status, 'fulfilled')
  assert.equal((await lots(second.id)).length, 1)
  const third = await post(app, randomUUID())
  const later = createApp(db, config, { clock: () => new Date(clock().getTime() + 31 * 60000) })
  await later.commerce.recover()
  assert.equal((await read(third.id)).status, 'closed')
  const freeze = { orderId: order.id, transactionId: 'QaPack-1', amount: order.quote.amount, currency: 'CNY',
    action: 'freeze-refund', key: randomUUID(), reason: '整批未使用核验' }
  const repriced = loadConfig({ ...settings, JINSHUJU_QUOTE_ID: randomUUID() })
  const replaced = createApp(db, repriced, { clock })
  const wrongForm = loadConfig({ ...settings, JINSHUJU_FORM: 'DifferentForm' })
  const wrongShop = loadConfig({ ...settings, JINSHUJU_MERCHANT: 'different-shop' })
  for (const altered of [wrongForm, wrongShop]) {
    await assert.rejects(reviewStore(createApp(db, altered, { clock }).commerce, altered, freeze), /state_conflict/)
  }
  await assert.rejects(reviewStore(replaced.commerce, repriced, { ...freeze, amount: 1 }), /state_conflict/)
  const frozen = await reviewStore(replaced.commerce, repriced, freeze)
  assert.equal(frozen.status, 'refund_pending')
  await stopped.commerce.recover()
  assert.equal((await lots(order.id))[0].frozen, order.quote.credits)
  const refund = { ...freeze, action: 'confirm-refund', key: randomUUID(), refundId: frozen.refundId,
    providerRefundId: 'JSJ-refund-1', result: 'succeeded' }
  await assert.rejects(review({ ...refund, amount: 1 }), /state_conflict/)
  assert.equal((await review(refund)).status, 'refunded')
  assert.equal((await review(refund)).status, 'refunded')
  await deliver(app, paid)
  assert.equal((await read(order.id)).status, 'refunded')
  assert.equal((await lots(order.id))[0].available, 0)
  assert.equal((await sql("select * from operations_audit where action like 'jinshuju-%'")).rowCount, 2)
  const partial = { ...freeze, orderId: second.id, transactionId: 'QaPack-4', key: randomUUID(), reason: '剩余部分按比例退款' }
  await sql('update credit_lots set spent=granted/2, available=granted/2 where "sourceRef"=$1', [second.id])
  const quote = await review(partial)
  assert.equal(quote.refundAmount, Math.round(second.quote.amount / 2))
  const result = { ...partial, action: 'confirm-refund', refundId: quote.refundId, key: randomUUID(),
    providerRefundId: 'JSJ-refund-2', result: 'failed', amount: quote.refundAmount }
  await assert.rejects(review({ ...result, amount: partial.amount }), /state_conflict/)
  assert.equal((await review(result)).status, 'fulfilled')
  assert.equal((await lots(second.id))[0].available, second.quote.credits / 2)
  const retry = await review({ ...partial, key: randomUUID() })
  const success = { ...result, key: randomUUID(), refundId: retry.refundId, providerRefundId: 'JSJ-refund-3', result: 'succeeded' }
  for (let n = 0; n < 2; n++) assert.equal((await review(success)).status, 'refunded')
  const [returned] = await lots(second.id)
  assert.equal(returned.expired, second.quote.credits / 2)
  assert.equal(returned.spent, second.quote.credits / 2)
}
