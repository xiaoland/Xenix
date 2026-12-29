import assert from 'node:assert/strict'
import { setImmediate } from 'node:timers/promises'
import test from 'node:test'
import { allocateHold, recoveryJobs } from '../dist/test-support.js'

test('恢复任务各自防重入，停服等待在途任务，错误仅记录任务名', async t => {
  const log = t.mock.method(console, 'error', () => {})
  const release = Promise.withResolvers()
  let wallet = 0
  let payments = 0
  const jobs = recoveryJobs({
    payments: () => { payments++; return release.promise },
    wallet: async () => { wallet++ },
    sessions: async () => { throw Error('secret') },
  })
  jobs.tick()
  jobs.tick()
  await setImmediate()
  assert.equal(wallet, 1)
  assert.deepEqual(log.mock.calls[0].arguments, ['Consumer background recovery failed', { task: 'sessions' }])
  jobs.tick()
  await setImmediate()
  assert.equal(payments, 1)
  assert.equal(wallet, 2)
  let done = false
  const stopped = jobs.drain().then(() => { done = true })
  jobs.tick()
  await setImmediate()
  assert.equal(done, false)
  release.resolve()
  await stopped
  assert.equal(wallet, 2)
  assert.equal(done, true)
})

test('按批次顺序预扣小数积分，信任阈值包含等值边界和余额不足情形', () => {
  const lots = [{ available: 0.1 }, { available: 0.2 }]
  const paid = allocateHold(lots, 0.3, true, 0.3)
  assert.deepEqual(paid.allocations, lots.map(lot => ({ lot, amount: lot.available })))
  assert.equal(paid.debit, 0.3)
  assert.equal(paid.finalDraw, false)
  assert.equal(allocateHold(lots, 0.3, true, 0.2).debit, 0)
  assert.equal(allocateHold(lots, 0.3, false, 0.2).debit, 0.3)
  const low = allocateHold(lots, 0.300001, true, 0.2)
  assert.equal(low.finalDraw, true)
  assert.equal(low.debit, 0.3)
})
