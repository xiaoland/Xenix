import assert from 'node:assert/strict'
import { randomUUID } from 'node:crypto'
import { readFile } from 'node:fs/promises'
import { completedChatTurns, expireResponses, finish, grantCredits, recordUsage, reserve } from '../dist/test-support.js'

export async function responseAnalysis({ call, login, db, clock, sql }) {
  const { token, accountId } = await login('response-study@example.com')
  const other = await login('response-other@example.com')
  const sessionId = (await call('/v1/auth/sessions', { token })).sessions[0].id
  const turnId = randomUUID()
  const send = (auth, action, elapsedMs, response, id = turnId) => call('/v1/response-events', {
    method: 'POST', token: auth, status: 204,
    body: { eventId: randomUUID(), turnId: id, elapsedMs, action, notice: 'b'.repeat(32), response },
  })
  const answer = { prompt: '上个月呢', answer: '多了两成', model: 'quick', format: 'text',
    tools: 1, attachments: 0, visible: true, firstActivityMs: 123 }
  await send(token, 'completed', 500, answer)
  await send(token, 'copied', 800)
  await send(token, 'copied', 700) // A late event can still be the first copy.
  await send(token, 'revised', 900)
  await send(token, 'completed', 600, { ...answer, prompt: '那上周呢', previousTurnId: turnId }, randomUUID())
  // A turn ID is client supplied. The same UUID in another account must not join this answer.
  await send(other.token, 'completed', 300, { ...answer, prompt: '看一下库存' })
  await send(other.token, 'interacted', 400)

  await db.transaction(tx => grantCredits(tx, {
    accountId, credits: 1, bucket: 'purchase', sourceType: 'test', sourceRef: 'response-analysis',
  }, clock()))
  const tariff = { revision: 'qa', model: 'resolved-model', group: 'default', input: 1, cached: 0, output: 4, multiplier: 1 }
  for (const cost of [0.01, 0.02]) {
    const { request } = await reserve(db, {
      accountId, sessionId, requestId: randomUUID(), turnId, operation: 'chat', leaseMs: 5000,
      inputLimit: 4000, outputLimit: 100, quote: { budget: 0.1, hold: 0.01, tariff },
    }, clock)
    await recordUsage(db, request, { inputTokens: cost * 100000, outputTokens: 0 }, false, clock, cost)
    await finish(db, request, clock)
  }

  assert.equal((await completedChatTurns(db, accountId)).get(tariff.model), 1)
  assert.equal((await completedChatTurns(db, other.accountId)).size, 0)

  const { rows } = await sql(await readFile(new URL('../../analytics/response-review.sql', import.meta.url), 'utf8'))
  const answers = rows.filter(row => row.turnId === turnId)
  assert.equal(answers.length, 2)
  const first = answers.find(row => row.question === answer.prompt)
  assert.deepEqual(first.models, [tariff.model])
  assert.equal(Number(first.requests), 2)
  assert.equal(first.credits, 0.03)
  assert.deepEqual(first.subsequent_questions, ['那上周呢'])
  const second = answers.find(row => row.question === '看一下库存')
  assert.equal(second.credits, null)
  assert.equal(second.subsequent_questions, null)
  assert.deepEqual(second.sequence, ['completed @300ms', 'interacted @400ms'])
  const patterns = await sql(`select responses, accounts, copied, copied_and_revised, interacted, median_copy_ms
    from xenix_bi.response_patterns where model='quick'`)
  assert.deepEqual(patterns.rows, [{ responses: '3', accounts: '2', copied: '1', copied_and_revised: '1',
    interacted: '1', median_copy_ms: 700 }])

  // Retention is based on ingestion time. Expiring feedback must leave metering intact.
  await sql(`update response_events set "createdAt"=$1 where "accountId"=$2 and "turnId"=$3`,
    [new Date(clock().getTime() - 31 * 86400_000), accountId, turnId])
  await expireResponses(db, clock)
  assert.deepEqual((await sql('select distinct "accountId" from response_events where "turnId"=$1', [turnId])).rows,
    [{ accountId: other.accountId }])
  assert.equal((await sql('select sum(charged) as total from ai_requests where "turnId"=$1', [turnId])).rows[0].total, 0.03)
}
