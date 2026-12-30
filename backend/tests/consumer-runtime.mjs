import assert from 'node:assert/strict'
import { spawn } from 'node:child_process'
import { randomUUID } from 'node:crypto'
import { once } from 'node:events'
import { writeFile } from 'node:fs/promises'
import { createServer } from 'node:http'
import { setTimeout as delay } from 'node:timers/promises'
import { eq } from 'drizzle-orm'
import { createApp, loadConfig, aiRequests, reserve } from '../dist/test-support.js'
import { endpoints, problemType } from '../dist/contract.js'
import { checked, emailInput, examplePath, examples, recordExamples, tokenFixture, uuidFixture } from './consumer-http.mjs'


export async function productionContracts({ env, databaseUrl, db, clock, call, logs }) {
  assert.throws(() => loadConfig({ ...env, NODE_ENV: 'production' }), /Login doubles/)
  assert.throws(() => loadConfig({ ...env, HOST: '0.0.0.0' }), /Login doubles/)
  assert.throws(() => loadConfig({ ...env, AUTH_PUBLIC_ORIGIN: 'https://example.com' }), /loopback origin/)
  const production = loadConfig({ DATABASE_URL: databaseUrl, NODE_ENV: 'production' })
  assert.throws(() => loadConfig({ DATABASE_URL: databaseUrl, NODE_ENV: 'production', WECHAT_PAY_PROVIDER: 'double' }), /Payment doubles/)
  const app = createApp(db, production, { clock })
  for (const [url, input, code, reason] of [
    ['/v1/me', {}, 'session_invalid', 'missing_bearer'],
    ['/v1/me', { headers: { authorization: 'Basic test' } }, 'session_invalid', 'malformed_bearer'],
    ['/v1/me', { headers: { authorization: 'Bearer ' + 'A'.repeat(43) } }, 'session_invalid', 'session_unknown'],
    ['/v1/auth/challenges', { method: 'POST', body: '{' }, 'invalid_request', 'SyntaxError'],
    ['/v1/auth/challenges', { method: 'POST', body: '{}' }, 'invalid_request', 'ZodError'],
  ]) {
    const result = await (await app.request(url, input)).json()
    assert.equal(result.type, problemType(code))
    assert.equal(result.reason, undefined)
    const event = JSON.parse(logs.at(-1)[0])
    assert.equal(event.stage, 'http.request')
    assert.equal(event.detail.reason ?? event.detail.error.name, reason)
  }
  assert.equal((await app.request('/__dev/payments/wechat', { method: 'POST' })).status, 404)
  assert.deepEqual(await (await app.request('/v1/catalog')).json(), { items: [] })
  for (const path of ['/__dev/auth/outbox/' + uuidFixture, '/__dev/auth/wechat/authorize?state=' + tokenFixture, '/__dev/auth/delivery/email']) {
    for (const method of ['GET', 'POST']) assert.equal((await app.request(path, { method })).status, 404)
  }
  assert.equal((await app.request('/v1/auth/challenges', { method: 'POST', body: JSON.stringify(emailInput('prod@example.com')) })).status, 503)
  await call('/__dev/auth/outbox/' + uuidFixture, { headers: { Origin: 'https://foreign.example' }, status: 404, code: 'not_found' })
  assert.deepEqual(Object.keys(examples).sort(), Object.keys(endpoints).sort())
  for (const [name, cases] of Object.entries(examples)) {
    assert.deepEqual([...checked.get(name)].sort(), Object.keys(cases).sort(), name)
    assert.ok(Object.values(cases).some(({ status }) => status >= 400), name)
    assert.ok(Object.values(cases).some(({ status }) => status < 400), name)
  }
  assert.doesNotMatch(JSON.stringify(logs), /CONTENT_MUST_NOT_PERSIST|model response|private-upstream|call_fixture/)
  if (recordExamples) await writeFile(examplePath, JSON.stringify(examples, null, 2) + '\n')
}

export async function runtimeRecovery({ login, call, db, clock, sql, host, databaseUrl }, restart) {
  const account = await login('recovery-worker@example.com')
  const session = (await call('/v1/auth/sessions', { token: account.token })).sessions[0]
  const attempt = (await reserve(db, {
    accountId: account.accountId, sessionId: session.id, requestId: randomUUID(), operation: 'chat',
    inputLimit: 2, outputLimit: 4, leaseMs: 5000, concurrency: 4,
  }, clock)).request
  assert.equal(attempt.state, 'reserved')
  await db.update(aiRequests).set({ deadline: new Date(Date.now() - 1000) }).where(eq(aiRequests.id, attempt.id))
  const { rows: [expired] } = await sql(`insert into sessions (digest, "accountId", "createdAt", "expiresAt")
    values ('expired-fixture', $1, now() - interval '9 days', now() - interval '2 days') returning id`, [account.accountId])

  const probe = createServer().listen(0, host)
  await once(probe, 'listening')
  const port = probe.address().port
  await new Promise((resolve) => probe.close(resolve))
  const child = spawn(process.execPath, ['dist/server.js'], {
    env: { SystemRoot: process.env.SystemRoot, DATABASE_URL: databaseUrl, NODE_ENV: 'test', WECHAT_PAY_PROVIDER: 'double',
      HOST: host, PORT: String(port), WALLET_RECOVERY_INTERVAL_MS: '100',
      EMAIL_PROVIDER: 'disabled', SMS_PROVIDER: 'disabled', WECHAT_LOGIN_PROVIDER: 'disabled' },
    stdio: ['ignore', 'ignore', 'pipe'],
  })
  const exited = once(child, 'exit')
  let stderr = ''
  child.stderr.setEncoding('utf8').on('data', (text) => { stderr += text })
  try {
    const until = Date.now() + 5000
    const service = 'http://' + host + ':' + port
    let recovered
    while (Date.now() < until && child.exitCode === null) {
      const status = await fetch(service + '/v1/ai/requests/' + attempt.requestId, {
        headers: { Authorization: 'Bearer ' + account.token }, signal: AbortSignal.timeout(500),
      }).catch(() => undefined)
      if (status?.ok) {
        recovered = await status.json()
        if (recovered.state === 'released' && !(await sql('select id from sessions where id = $1', [expired.id])).rowCount &&
            (await sql('select status from orders where id = $1', [restart.id])).rows[0].status === 'fulfilled') break
      }
      await delay(50)
    }
    assert.equal(recovered?.state, 'released', stderr)
    assert.equal(recovered.outcome, 'deadline')
    assert.equal((await sql('select id from sessions where id = $1', [expired.id])).rowCount, 0, stderr)
    assert.equal((await fetch(service + '/healthz')).status, 200)
    const response = await fetch(service + '/v1/orders/' + restart.id, {
      headers: { Authorization: 'Bearer ' + restart.token },
    })
    assert.equal((await response.json()).status, 'fulfilled')
    assert.equal((await sql("select id from reconciliation_items where kind='external_refund' and reference='re_external'")).rowCount, 1)
    assert.equal((await sql('select id from credit_lots where "sourceRef"=$1', [restart.id])).rowCount, 1)
    assert.doesNotMatch(stderr, /CONTENT_MUST_NOT_PERSIST|private-upstream/)
  } finally {
    if (child.exitCode === null) child.kill()
    await exited
  }
}
