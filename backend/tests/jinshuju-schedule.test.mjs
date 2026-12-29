import { test } from 'node:test'
import assert from 'node:assert/strict'
import { nextReview, planChecks } from '../src/jinshuju-schedule.ts'
import { recentWindow, responseBlock, restriction } from '../../infra/consumer/jinshuju/reader-policy.mjs'

test('no idle navigation, 100 checkouts on one form share one read, an audit supersedes a quick read', () => {
  const forms = ['first', 'second', 'third']
  assert.equal(planChecks(forms, []).size, 0)
  const pending = Array.from({length: 100}, () => ({form: 'first', status: 'pending_payment'}))
  assert.deepEqual([...planChecks(forms, pending)], [['first','recent']])
  const work = [...pending, {form:'second',status:'closing'}, {form:'first',status:'closed'}, pending[0]]
  assert.deepEqual([...planChecks(forms, work)], [['first','full'],['second','recent']])
  assert.throws(() => planChecks(forms,[{form:'unconfigured',status:'closing'}]))
})

test('late payment checks share the same wall-clock interval, including at midnight', () => {
  for (const when of ['12:00:00','14:17:22','17:59:59']) {
    assert.equal(nextReview(new Date('2026-12-28T'+when+'+08:00')).toISOString(), '2026-12-28T10:00:00.000Z')
  }
  assert.equal(nextReview(new Date('2026-12-28T18:00:00+08:00')).toISOString(), '2026-12-28T16:00:00.000Z')
})

test('only a completed scan can defer a repeat. Force, new rows, new payment state or time require another complete scan', () => {
  const read = recentWindow()
  const slice = {count:20, entries:[{serial:'20',status:'pending'}, {serial:'19',status:'unpaid'}]}
  assert.equal(read('first',slice,false,0).skip,false)
  const complete = read('first',slice,false,1)
  assert.equal(complete.skip,false)
  complete.commit()
  assert.equal(read('first',slice,false,1000).skip,true)
  assert.equal(read('second',slice,false,1000).skip,false)
  assert.equal(read('first',slice,true,1000).skip,false)
  assert.equal(read('first',{...slice,count:21},false,1000).skip,false)
  assert.equal(read('first',{...slice,entries:[{serial:'20',status:'paid'}, {serial:'19',status:'unpaid'}]},false,1000).skip,false)
  assert.equal(read('first',slice,false,180001).skip,false)
  assert.equal(read('first',{...slice,count:2},false,2000).skip,false)
  assert.equal(read('first',{...slice,entries:slice.entries.reverse()},false,2000).skip,false)
})

test('rate limits, authentication, permissions and interactive challenges halt reads', () => {
  const url = 'https://next.jinshuju.net/forms/demo'
  assert.equal(responseBlock(429,'xhr',url),'RATE_LIMIT')
  assert.equal(responseBlock(401,'document',url),'LOGIN_REQUIRED')
  assert.equal(responseBlock(403,'fetch',url),'ACCESS_DENIED')
  assert.equal(responseBlock(429,'xhr','https://example.org/'),undefined)
  assert.equal(responseBlock(403,'image',url),undefined)
  assert.equal(restriction('请完成安全验证'),'CHALLENGE')
  assert.equal(restriction('访问过于频繁'),'RATE_LIMIT')
  assert.equal(restriction('暂无数据'),undefined)
})

test('fresh closures share a quick catch-up, older orders share the daily windows', () => {
  const expires = new Date('2026-12-28T10:02:00Z')
  for (const [minute, due] of [[2, 5], [9, 15], [18, 60], [63, 360]]) {
    assert.equal(nextReview(new Date(Date.UTC(2026, 11, 28, 10, minute)), expires).getTime(),
      Date.UTC(2026, 11, 28, 10, due))
  }
})
