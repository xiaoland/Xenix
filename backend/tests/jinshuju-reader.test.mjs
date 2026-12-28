import { test } from 'node:test'
import assert from 'node:assert/strict'
import { randomUUID } from 'node:crypto'
import { receipts } from '../src/jinshuju-receipt.ts'

const id = randomUUID()
const form = 'Example'
const paid = {
  serial: '1', due: '10', discount: '0', trade: '1234567890123456789012345678',
  status: '已付款', channel: '微信支付', product: '择析 AI 分析基础包 · 100 积分\n（数量：1）',
  reference: id.replaceAll('-', ''),
}
const quote = { kind: 'pack', amount: 1000, currency: 'CNY', name: '择析 AI 分析基础包', credits: '100' }
const read = (...rows) => receipts({ form, rows }, form)(id, quote)

test('a matched receipt maps to one payment event regardless of row order', () => {
  const other = { ...paid, reference: randomUUID().replaceAll('-', ''), serial: '2', trade: '0'.repeat(28) }
  assert.deepEqual(read(paid, other), read(other, paid))
  assert.deepEqual(read(paid), {
    eventId: 'Example-1', fact: { kind: 'payment', status: 'paid', currency: 'CNY', amount: 1000,
      transactionId: paid.trade, sourceForm: form, orderId: id },
  })
  assert.deepEqual(read({ ...paid, due: '10.00', discount: '0.00' }), read(paid))
})

test('unpaid, timed out or unlinked rows never prove a purchase', () => {
  for (const status of ['未付款', '未支付', '已超时']) {
    assert.equal(read({ ...paid, status, trade: '' }), undefined)
  }
  assert.equal(read({ ...paid, reference: '' }), undefined)
  assert.equal(read({ ...paid, reference: randomUUID().replaceAll('-', '') }), undefined)
})

test('refunds, conflicts, altered prices, stale selectors and malformed identifiers fail closed', () => {
  for (const bad of [
    { status: '已退款' }, { status: '部分退款' }, { due: '9.99' }, { due: '10元' }, { discount: '0.01' },
    { channel: '模拟支付' }, { product: '其他产品' }, { trade: '' }, { serial: '0' }, { unknown: 'column' },
  ]) assert.throws(() => read({ ...paid, ...bad }))
  assert.throws(() => read(paid, paid))
  assert.throws(() => read(paid, { ...paid, serial: '2', reference: 'other' }))
  assert.throws(() => read(paid, { ...paid, trade: '0'.repeat(28), reference: 'other' }))
  assert.throws(() => receipts({ form, rows: [paid] }, 'Different'))
  assert.equal(read(), undefined)
})

test('receipt pricing follows the order snapshot beyond the first five rows', () => {
  const old = Array.from({ length: 67 }, (_, i) => ({ ...paid, serial: String(i+2), status: '未付款', trade: '' }))
  for (const [amount, credits] of [[2899, 300], [4688, 500]]) {
    const name = '择析 AI 分析服务包'
    const rows = [...old, { ...paid, product: name + ' · ' + credits + ' 积分\n（数量：1）', due: (amount / 100).toFixed(2) }]
    const readReceipt = receipts({form, rows}, form)
    const order = { ...quote, credits, name, amount }
    assert.equal(readReceipt(id, order).fact.amount, amount)
    for (const change of [{ currency: 'USD' }, { amount: 10 }, { credits: 100 }, { name: 'Other' }])
      assert.throws(() => readReceipt(id, { ...order, ...change }))
  }
})
