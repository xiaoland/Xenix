import assert from 'node:assert/strict'
import { randomUUID } from 'node:crypto'
import { createApp, loadConfig, reviewStore } from '../dist/test-support.js'

export async function mbdOrders({ db, env, sql, login, clock, offers }) {
  const user = await login('storefront@example.com')
  const key = 'test-only-developer-key'
  const settings = { ...env, WECHAT_PAY_PROVIDER: 'disabled', MBD_TOKEN: key, MBD_WORK: 'demo=',
    MBD_CREATOR: 'creator=', MBD_QUOTE_ID: offers.pack }
  assert.throws(() => loadConfig({ ...settings, MBD_CREATOR: undefined }))
  const requests = []
  let response
  const app = createApp(db, loadConfig(settings), { clock, mbdFetch: async (url, opts) => {
    requests.push({ url, opts })
    return response()
  } })
  const catalog = await (await app.request('/v1/catalog')).json()
  assert.deepEqual(catalog.items.map(q => [q.quoteId, q.channels]), [[offers.pack, ['mbd']]])
  async function start(quoteId = offers.pack, expected = 200) {
    const result = await app.request('/v1/orders', { method: 'POST',
      headers: { authorization: 'Bearer ' + user.token, 'idempotency-key': randomUUID(), 'content-type': 'application/json' },
      body: JSON.stringify({ quoteId, channel: 'mbd' }) })
    assert.equal(result.status, expected)
    return result.json()
  }
  await start(offers.plan, 422)
  const order = await start()
  const ref = order.id.replaceAll('-', '')
  assert.equal(order.payment.codeUrl, 'https://mbd.pub/o/bread/demo%3D?out_order_id=' + ref)
  assert.ok(!JSON.stringify(order).includes(key))
  assert.equal(requests.length, 0)
  const state = async () => (await app.commerce.get(user.accountId, order.id)).status
  const advance = () => app.commerce.advance(order.id)
  const receipt = { orderid: 'remote-payment-1', creatorid: 'creator=', urlkey: 'demo=',
    state: 'success', orderamount: order.quote.amount / 100, payway: 'alipay' }
  for (const invalid of [
    () => Response.json({ code: 403 }, { status: 403 }),
    () => Response.json({ code: 400, error_info: '无此订单' }, { status: 400 }),
    () => { throw new Error('timeout') },
    ...[{ creatorid: 'other' }, { urlkey: 'other' }, { state: 'unknown' }, { out_order_id: 'wrong' },
      { orderamount: 0 }, { orderamount: '1.99001' }].map(change =>
      () => Response.json({ code: 200, result: { ...receipt, ...change } })),
  ]) {
    response = invalid
    await advance()
    assert.equal(await state(), 'pending_payment')
  }
  assert.equal(requests[0].url, 'https://x.mbd.pub/api/order-detail?out_order_id=' + ref)
  assert.equal(requests[0].opts.headers['x-token'], key)
  assert.equal(requests[0].opts.redirect, 'error')
  response = () => Response.json({ code: 200, result: receipt })
  await Promise.all([advance(), advance()])
  assert.equal(await state(), 'fulfilled')
  const duplicate = await start()
  await app.commerce.advance(duplicate.id)
  assert.equal((await app.commerce.get(user.accountId, duplicate.id)).status, 'pending_payment')
  const count = await sql('select count(*)::int as n from credit_lots where "sourceRef"=$1', [order.id])
  assert.equal(count.rows[0].n, 1)
  const review = raw => reviewStore(app.commerce, loadConfig(settings), raw)
  const freeze = { orderId: order.id, action: 'freeze-refund', amount: order.quote.amount, currency: 'CNY',
    transactionId: receipt.orderid, key: randomUUID(), reason: '验收未使用额度整单退款' }
  await assert.rejects(review({ ...freeze, amount: 1 }), /state_conflict/)
  const frozen = await review(freeze)
  assert.equal(frozen.status, 'refund_pending')
  assert.deepEqual(await review(freeze), frozen)
  const refund = { ...freeze, action: 'confirm-refund', refundId: frozen.refundId,
    providerRefundId: 'external-ref-1', result: 'succeeded', key: randomUUID() }
  await assert.rejects(review({ ...refund, transactionId: 'other' }), /state_conflict/)
  assert.equal((await review(refund)).status, 'refunded')
  assert.equal((await review(refund)).status, 'refunded')
  assert.equal(await state(), 'refunded')
  const late = await start()
  response = () => Response.json({ code: 400, error_info: '无此订单' }, { status: 400 })
  const closed = await app.request('/v1/orders/' + late.id + '/close', {
    method: 'POST', headers: { authorization: 'Bearer ' + user.token } })
  assert.equal((await closed.json()).status, 'closed')
  const check = { ...freeze, action: 'check-payment', orderId: late.id, transactionId: 'late-transaction', key: randomUUID() }
  await assert.rejects(review(check), /state_conflict/)
  response = () => Response.json({ code: 200, result: { ...receipt, orderid: check.transactionId, out_order_id: late.id.replaceAll('-', '') } })
  await Promise.all([review(check), review(check)])
  assert.equal((await app.commerce.get(user.accountId, late.id)).status, 'fulfilled')
  assert.equal((await sql('select * from credit_lots where "sourceRef"=$1', [late.id])).rowCount, 1)
  assert.equal((await sql(`select * from operations_audit where action like 'mbd-%'`)).rowCount, 3)
}
