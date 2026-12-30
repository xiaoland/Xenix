import { problemType } from '../dist/contract.js'
import { checkPrivileges } from './privileges.mjs'
import assert from 'node:assert/strict'
import { randomUUID } from 'node:crypto'
import { setTimeout as delay } from 'node:timers/promises'
import { createApp, loadConfig, migrateForward, reviewAccount } from '../dist/test-support.js'
import { chat, emailInput, sample, tokenFixture, uuidFixture } from './consumer-http.mjs'


export async function legacyMigration({ ciHost, call, databaseUrl, sql, legacy, challenge, outbox, verify, wallet, clock, logins }) {
  await call('/healthz', { status: 503, code: 'service_unavailable', ...sample('health', 'unavailable') })
  await call('/v1/catalog', { status: 503, code: 'service_unavailable', sample: ['GET /v1/catalog', 'unavailable'] })
  await migrateForward(databaseUrl, 'drizzle')
  await migrateForward(databaseUrl, 'drizzle')
  if (ciHost) await checkPrivileges(sql)
  await call('/healthz', sample('health', 'ok'))
  assert.equal((await sql('select status from accounts where id = $1', [legacy.accountId])).rows[0].status, 'legacy_pending')
  assert.equal((await sql('select count(*)::int as count from identities')).rows[0].count, 0)
  assert.equal((await sql('select "sourceRef" from credit_lots')).rows[0].sourceRef, 'legacy-opening:0000:' + legacy.accountId)
  await call('/v1/me', { token: legacy.token, status: 401, code: 'session_invalid', ...sample('me', 'revoked') })
  const { challengeId } = await challenge(emailInput(legacy.email))
  const { code } = await outbox(challengeId)
  await verify(challengeId, { code }, { status: 409, code: 'identity_conflict', ...sample('verify', 'legacy_claim_required') })
  await verify(challengeId, { code, legacyPassword: 'incorrect-password' }, { status: 401, code: 'invalid_proof' })
  logins.legacySession = await verify(challengeId, { code, legacyPassword: legacy.password })
  assert.equal(logins.legacySession.accountId, legacy.accountId)
  assert.equal((await wallet(logins.legacySession.token)).buckets.opening, 17)
  const { items } = await call('/v1/wallet/entries', { token: logins.legacySession.token })
  assert.deepEqual(items.filter(({ action }) => action === 'legacy').map(({ amount, reference }) => [reference, amount]).sort(), [
    ['model:legacy-request', -3], ['stripe:checkout:cs_old', 20],
  ])
  assert.equal(items.find(({ action }) => action === 'opening').amount, 17)
  assert.equal((await sql('select "passwordHash" from accounts where id = $1', [legacy.accountId])).rows[0].passwordHash, null)
  await sql(`insert into credit_grant_policies (plan, version, "effectiveAt", credits, "expiresAfterSeconds")
    values ('signup', 1, $1, 60, 86400)`, [clock()])
  await sql(`insert into model_rates (model, operation, version, "effectiveAt", "inputPerMillion", "outputPerMillion")
    values ('chat', 'chat', 1, $1, 1, 1000000), ('embedding', 'embedding', 1, $1, 1000, 0)`, [clock()])
}

export async function loginDelivery({ challenge, outbox, verify, call, advance, logins }) {
  await challenge({}, { status: 400, code: 'invalid_request', ...sample('challenge', 'invalid') })
  const initial = await challenge(emailInput(' Alice@example.com ', 'login'), sample('challenge', 'email'))
  const entry = await outbox(initial.challengeId, sample('outbox', 'delivered'))
  const wrong = entry.code === '000000' ? '999999' : '000000'
  await verify(initial.challengeId, { code: wrong }, { status: 401, code: 'invalid_proof', ...sample('verify', 'wrong_code') })
  await challenge(emailInput('alice@example.com', 'login'), {
    status: 429, code: 'rate_limited', ...sample('challenge', 'retry_wait'),
  })
  const delivery = (result, options = {}) => call('/__dev/auth/delivery/email', {
    method: 'POST', body: { result }, status: 204, ...options,
  })
  await delivery('timeout', sample('delivery', 'configured'))
  advance(30_000)
  await challenge(emailInput('alice@example.com'), { status: 503, code: 'delivery_unavailable', ...sample('challenge', 'delivery_unavailable') })
  assert.equal((await outbox(initial.challengeId)).code, entry.code)
  await delivery('accepted')
  advance(30_000)
  const latest = await challenge(emailInput('alice@example.com', 'login'))
  await verify(initial.challengeId, { code: entry.code }, { status: 410, code: 'challenge_expired', ...sample('verify', 'expired') })
  logins.signedIn = await verify(latest.challengeId, { code: (await outbox(latest.challengeId)).code }, sample('verify', 'signed_in'))
  const me = await call('/v1/me', { token: logins.signedIn.token, ...sample('me', 'ok') })
  assert.equal(me.email, 'alice@example.com')
  assert.equal(me.credits, 60)
  assert.equal(me.embeddingProfile, 'fixture-vectors-v1')
  assert.equal(me.entitlements.byok, false)
  await outbox(uuidFixture, { status: 404, code: 'not_found', ...sample('outbox', 'missing') })
  await delivery('bad', { status: 400, code: 'invalid_request', ...sample('delivery', 'invalid') })

  const sms = { purpose: 'login', identity: { kind: 'sms', phone: '13812345678' } }
  const phone = await challenge(sms, sample('challenge', 'sms'))
  const phoneCode = (await outbox(phone.challengeId)).code
  const wrongCode = phoneCode === '123456' ? '654321' : '123456'
  for (let attempt = 0; attempt < 4; attempt++) {
    await verify(phone.challengeId, { code: wrongCode }, { status: 401, code: 'invalid_proof' })
  }
  await verify(phone.challengeId, { code: wrongCode }, { status: 429, code: 'rate_limited' })
  await verify(phone.challengeId, { code: phoneCode }, { status: 429, code: 'rate_limited' })
  advance(31_000)
  const fresh = await challenge(sms)
  const phoneSession = await verify(fresh.challengeId, { code: (await outbox(fresh.challengeId)).code })
  assert.equal((await call('/v1/me', { token: phoneSession.token })).email, null)
}

export async function wechatCallback({ challenge, call, verify, advance, logins }) {
  const wechatInput = { purpose: 'login', identity: { kind: 'wechat' } }
  const begin = (options) => challenge(wechatInput, options)
  const pathOf = (url) => { const parsed = new URL(url); return parsed.pathname + parsed.search }
  const authorization = '/__dev/auth/wechat/authorize'
  async function decide(login, result, options = {}) {
    const state = new URL(login.authorizationUrl).searchParams.get('state')
    const { callbackUrl } = await call(authorization, { method: 'POST',
      body: { state, result, ...(result === 'approved' ? { subject: 'fake_wechat_user' } : {}) }, ...options })
    return pathOf(callbackUrl)
  }
  const login = await begin(sample('challenge', 'wechat'))
  await call(pathOf(login.authorizationUrl), sample('wechatGet', 'ready'))
  await call(authorization + '?state=' + tokenFixture, { status: 404, code: 'not_found', ...sample('wechatGet', 'unknown_state') })
  await call(authorization, { method: 'POST', body: { state: tokenFixture, result: 'denied' },
    status: 404, code: 'not_found', ...sample('wechatPost', 'unknown_state') })
  await verify(login.challengeId, { claimToken: login.claimToken }, { status: 202, ...sample('verify', 'wechat_pending') })
  const fakeCallback = '/v1/auth/wechat/callback?state=' + tokenFixture + '&code=fake'
  await call(fakeCallback, { status: 400, code: 'invalid_callback', ...sample('callback', 'invalid') })
  const unavailable = await decide(login, 'unavailable')
  await call(unavailable, { status: 503, code: 'identity_provider_unavailable', ...sample('callback', 'unavailable') })
  const callback = await decide(login, 'approved', sample('wechatPost', 'approved'))
  const html = await call(callback, sample('callback', 'approved'))
  assert.doesNotMatch(html, /token|fake_wechat_user/)
  await call(callback, { status: 400, code: 'invalid_callback' })
  logins.wechatSession = await verify(login.challengeId, { claimToken: login.claimToken })
  assert.equal(logins.wechatSession.status, 'signed_in')
  await verify(login.challengeId, { claimToken: login.claimToken }, { status: 410, code: 'challenge_expired' })

  for (const rejection of ['denied', 'cancelled']) {
    advance(31_000)
    const other = await begin()
    await call(await decide(other, rejection))
    assert.equal((await verify(other.challengeId, { claimToken: other.claimToken })).status, rejection)
  }
  advance(31_000)
  const expired = await begin()
  const expiredUrl = await decide(expired, 'approved')
  advance(300_001)
  await call(expiredUrl, { status: 410, code: 'challenge_expired' })
  await verify(expired.challengeId, { claimToken: expired.claimToken }, { status: 410, code: 'challenge_expired' })
}

export async function identityAndSessions({ advance, call, challenge, outbox, verify, login, prove, logins }) {
  advance(15 * 60_000)
  const token = logins.signedIn.token
  const sessionPath = '/v1/auth/sessions'
  const identityPath = '/v1/me/identities'
  const emailId = (await call(identityPath, { token, ...sample('identityList', 'ok') })).identities[0].id
  await call(identityPath, { status: 401, code: 'session_invalid', ...sample('identityList', 'unauthorized') })
  const binding = { purpose: 'bind', identity: { kind: 'sms', phone: '+8613912345678' } }
  const bind = await challenge(binding, { token, ...sample('challenge', 'bind') })
  const bindCode = (await outbox(bind.challengeId)).code
  await verify(bind.challengeId, { code: bindCode }, { token: logins.wechatSession.token, status: 401, code: 'session_invalid' })
  const bound = await verify(bind.challengeId, { code: bindCode }, { token, ...sample('verify', 'bound') })
  assert.equal(bound.identity.label, '+86***5678')
  assert.equal((await call(identityPath, { token })).identities.length, 2)

  advance(31_000)
  const own = await challenge(binding, { token })
  assert.equal((await verify(own.challengeId, { code: (await outbox(own.challengeId)).code }, { token })).identity.id, bound.identity.id)
  advance(31_000)
  const foreign = await challenge(binding, { token: logins.wechatSession.token })
  await verify(foreign.challengeId, { code: (await outbox(foreign.challengeId)).code }, { token: logins.wechatSession.token, status: 409,
    code: 'identity_conflict', ...sample('verify', 'identity_conflict') })

  const another = await login('alice@example.com')
  const sessions = await call(sessionPath, { token, ...sample('sessions', 'ok') })
  const otherSession = sessions.sessions.find((session) => !session.current)
  assert.ok(otherSession)
  await call(sessionPath, { status: 401, code: 'session_invalid', ...sample('sessions', 'unauthorized') })
  const otherPath = sessionPath + '/' + otherSession.id
  await call(otherPath, { method: 'DELETE', token, status: 403, code: 'reauth_required', ...sample('otherSession', 'proof_required') })
  advance(31_000)
  const reauth = await challenge({ purpose: 'reauth', identityId: emailId,
    scope: { action: 'revoke_session', targetId: otherSession.id } }, { token, ...sample('challenge', 'reauth') })
  const proof = (await verify(reauth.challengeId, { code: (await outbox(reauth.challengeId)).code }, { token,
    ...sample('verify', 'proof') })).proof
  await call(identityPath + '/' + bound.identity.id, { method: 'DELETE', token, proof, status: 403,
    code: 'reauth_required', ...sample('unlink', 'wrong_scope') })
  await call(otherPath, { method: 'DELETE', token, proof, status: 204, ...sample('otherSession', 'revoked') })
  await call(otherPath, { method: 'DELETE', token, proof, status: 403, code: 'reauth_required' })
  await call('/v1/chat/completions', { method: 'POST', body: chat, id: randomUUID(), token: another.token,
    status: 401, code: 'session_invalid', ...sample('chat', 'session_revoked') })

  advance(31_000)
  const unlink = await prove(token, emailId, { action: 'unlink_identity', targetId: bound.identity.id })
  await call(identityPath + '/' + bound.identity.id, { method: 'DELETE', token, proof: unlink, status: 204, ...sample('unlink', 'unlinked') })
  advance(31_000)
  const last = await prove(token, emailId, { action: 'unlink_identity', targetId: emailId })
  await call(identityPath + '/' + emailId, { method: 'DELETE', token, proof: last, status: 409, code: 'last_identity',
    ...sample('unlink', 'last_identity') })

  const current = await login('signout@example.com')
  await call('/v1/auth/session', { method: 'DELETE', token: current.token, status: 204, ...sample('signout', 'revoked') })
  await call('/v1/auth/session', { method: 'DELETE', token: current.token, status: 401, code: 'session_invalid',
    ...sample('signout', 'already_revoked') })
  const all = await login('all-sessions@example.com')
  const allId = (await call(identityPath, { token: all.token })).identities[0].id
  await call(sessionPath, { method: 'DELETE', token: all.token, status: 403, code: 'reauth_required', ...sample('allSessions', 'proof_required') })
  advance(31_000)
  const allAgain = await login('all-sessions@example.com')
  advance(31_000)
  const allProof = await prove(all.token, allId, { action: 'revoke_all_sessions' })
  await call(sessionPath, { method: 'DELETE', token: all.token, proof: allProof, status: 204, ...sample('allSessions', 'revoked') })
  await call('/v1/me', { token: allAgain.token, status: 401, code: 'session_invalid' })
}

export async function revocationDuringAdmission({ login, sql, fetchApi, clock }) {
  const { accountId, token } = await login('waiting@example.com')
  const id = randomUUID()
  await sql('begin')
  let response
  try {
    await sql('select id from accounts where id = $1 for update', [accountId])
    response = fetchApi('/v1/chat/completions', { method: 'POST', body: chat, id, token })
    // Only revoke once the HTTP request has passed bearer authentication and reached the lock.
    const deadline = Date.now() + 5000
    while (!(await sql('select 1 from pg_stat_activity where pg_backend_pid() = any(pg_blocking_pids(pid))')).rowCount) {
      assert.ok(Date.now() < deadline, 'request did not wait for the account lock')
      await delay(10)
    }
    await sql('update sessions set "revokedAt" = $1 where "accountId" = $2', [clock(), accountId])
    await sql('commit')
  } catch (error) {
    await sql('rollback')
    throw error
  }
  const result = await response
  assert.equal(result.status, 401)
  assert.equal((await result.json()).type, problemType('session_invalid'))
  assert.equal((await sql('select 1 from ai_requests where "requestId" = $1', [id])).rowCount, 0)
}

export async function accessList({ db, env, clock, logins, challenge, outbox }) {
  const token = logins.signedIn.token
  const app = entries => createApp(db, loadConfig({ ...env, AUTH_ALLOWLIST: entries }), { clock })
  const closed = app('13812345678,shared+one@example.com')
  const request = (url, data) => closed.request(url, { method: 'POST',
    headers: { 'content-type': 'application/json' }, body: JSON.stringify(data) })
  const send = data => request('/v1/auth/challenges', data)
  assert.throws(() => app(''))
  assert.throws(() => app('*@example.com'))
  assert.throws(() => app('shared+*@example.com'))
  const me = target => target.request('/v1/me', { headers: { authorization: 'Bearer ' + token } })
  assert.equal((await me(closed)).status, 401)
  assert.equal((await me(app('ALICE@example.com'))).status, 200)
  for (const recipient of ['other@example.com', 'shared@example.com', 'shared+two@example.com', 'shared+a@example.net']) {
    assert.equal((await send(emailInput(recipient))).status, 403)
  }
  assert.equal((await send({ purpose: 'login', identity: { kind: 'sms', phone: '13812345679' } })).status, 403)
  assert.equal((await send(emailInput('shared+one@example.com'))).status, 201)
  const { challengeId } = await challenge(emailInput('sent-before-change@example.com'))
  const { code } = await outbox(challengeId)
  assert.equal((await request('/v1/auth/challenges/' + challengeId + '/verify', { code })).status, 403)
}

export async function accountLifecycle({ application, env, call, challenge, verify, outbox, sql }) {
  const { challengeId } = await challenge(emailInput('close@example.com'))
  const headers = { 'x-xenix-notice': 'e'.repeat(32) }
  const { token, accountId } = await verify(challengeId, { code: (await outbox(challengeId)).code }, { headers })
  const receipt = await sql('select revision from notice_receipts where id=$1', [challengeId])
  assert.equal(receipt.rows[0].revision, headers['x-xenix-notice'])
  const command = action => ({ action, key: randomUUID(), accountId, ticket: 'support-1', reason: '本人已确认' })
  const review = input => reviewAccount(application.commerce, loadConfig(env), input)
  const suspend = command('suspend-account')
  assert.deepEqual(await review(suspend), await review(suspend))
  await call('/v1/me', { token, status: 401, code: 'session_invalid' })
  assert.equal((await review(command('restore-account'))).status, 'active')
  await call('/v1/me', { token, status: 401, code: 'session_invalid' })
  const close = command('close-account')
  await sql('update wallets set debt=1 where "accountId"=$1', [accountId])
  await assert.rejects(review(close), /state_conflict/)
  await sql('update wallets set debt=0 where "accountId"=$1', [accountId])
  assert.equal((await review(close)).status, 'closed')
  await assert.rejects(review(command('restore-account')), /state_conflict/)
  const old = await sql('select * from identities where "accountId"=$1', [accountId])
  assert.ok(old.rows.every(id => id.removedAt && !id.subject.includes('@')))
  assert.equal((await sql('select * from credit_ledger where "accountId"=$1', [accountId])).rowCount, 1)
}

export async function registrationRisk({ challenge, verify, outbox, call, fetchApi, sql, advance, application, env }) {
  const device = 'a'.repeat(64)
  const headers = { 'x-xenix-device': device }
  const other = { 'x-xenix-device': 'b'.repeat(64) }
  const blocked = code => ({ status: 403, code, headers })
  const issue = async (address, head = headers) => {
    const { challengeId } = await challenge(emailInput(address), { headers: head })
    return { id: challengeId, body: { code: (await outbox(challengeId)).code } }
  }
  const login = async (address, head = headers) => {
    const { id, body } = await issue(address, head)
    return verify(id, body, { headers: head })
  }
  await sql('insert into registration_policy ("singleAccountPerDevice", "emailDomains") values (true, $1)', [['gmail.com']])
  try {
    await challenge(emailInput('new@gmail.com'), { status: 403, code: 'device_required' })
    for (const address of ['x@sub.gmail.com', 'x@gmail.com.other', 'x@hotmail.com']) {
      await challenge(emailInput(address), blocked('registration_domain'))
    }
    const inFlight = await issue('late@gmail.com')
    await sql('update registration_policy set "emailDomains"=$1', [['example.org']])
    await verify(inFlight.id, inFlight.body, blocked('registration_domain'))
    const addresses = ['first@example.org', 'second@example.org']
    const pending = await Promise.all(addresses.map(address => issue(address)))
    await verify(pending[0].id, pending[0].body, { status: 403, code: 'device_required' })
    const results = await Promise.all(pending.map(({ id, body }) =>
      fetchApi('/v1/auth/challenges/' + id + '/verify', { method: 'POST', headers, body }).then(r => r.json())))
    const winner = results.findIndex(result => result.token)
    assert.notEqual(winner, -1)
    assert.equal(results[1 - winner].type, problemType('device_conflict'))
    const { accountId, token } = results[winner]
    assert.equal((await sql('select 1 from identities where subject = any($1)', [addresses])).rowCount, 1)
    assert.ok((await call('/v1/me', { headers, token })).credits > 0)
    await call('/v1/me', { headers: other, token, status: 401, code: 'session_invalid' })
    advance(61_000)
    const second = await login(addresses[1 - winner], other)
    const wrong = await issue(addresses[winner], other)
    await verify(wrong.id, wrong.body, { ...blocked('device_conflict'), headers: other })
    await sql('update registration_policy set "emailDomains"=$1', [['gmail.com']])
    advance(61_000)
    const third = { 'x-xenix-device': 'c'.repeat(64) }
    const moved = await login(addresses[winner], third)
    assert.equal(moved.accountId, accountId)
    const unbind = { action: 'unbind-device', device, accountId, key: randomUUID(), ticket: 'move-1', reason: '更换账号' }
    const review = input => reviewAccount(application.commerce, loadConfig(env), input)
    await assert.rejects(review({ ...unbind, accountId: second.accountId }), /state_conflict/)
    assert.deepEqual(await review(unbind), await review(unbind))
    await call('/v1/me', { headers, token, status: 401, code: 'session_invalid' })
    await call('/v1/me', { headers: third, token: moved.token })
    const next = await login('after@gmail.com')
    assert.equal((await call('/v1/me', { headers, token: next.token })).credits, 0)
    const fresh = { 'x-xenix-device': 'd'.repeat(64) }
    const alias = { 'x-xenix-device': 'e'.repeat(64) }
    const [a, b] = await Promise.all([login('risk.user@gmail.com', fresh), login('riskuser+tag@gmail.com', alias)])
    assert.notEqual(a.accountId, b.accountId)
    assert.equal((await sql('select 1 from signup_claims where "accountId" = any($1)', [[a.accountId, b.accountId]])).rowCount, 1)
  } finally {
    await sql('delete from registration_policy')
  }
}
