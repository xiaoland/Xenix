import { createHmac, randomInt, randomUUID } from 'node:crypto'
import { isIP } from 'node:net'
import { and, asc, desc, eq, gt, inArray, isNull, lt, ne, notExists, sql } from 'drizzle-orm'
import { Hono } from 'hono'
import { z } from 'zod'
import {
  callbackQuery, callbackResponse, challengeRequest, doubleDeliveryConfig,
  doubleWechatRequest, verifyRequest, type ErrorCode, type challengeResponse,
  type identitiesResponse, type pendingResponse, type sessionsResponse, type verifyResponse,
} from '../contract'
import {
  activeIdentities, identitySummary, issueSession, lockAccount, lockActiveSession, matchesSecret,
  opaqueToken, sessionAccount, sessionIsActive, verifyLegacyPassword, type Account,
} from './accounts'
import type { AuthProviders } from './auth-providers'
import { loopback, type Config } from './config'
import type { Database, Transaction } from './db'
import { body, fail, type ConnectionInfo, type Env } from './http'
import { accounts, authChallenges, identities, sessions } from './schema'
import { trace } from './traces'
import { takeCall } from './budget'
import type { Clock } from './clock'
import { createWallet, grantSignupCredits } from './wallet'

const retrySeconds = 30
const windowMs = 15 * 60_000
const challengeMs = 5 * 60_000
const proofMs = 5 * 60_000
const maxAttempts = 5
const uuid = z.uuid()
const stateQuery = z.strictObject({ state: z.base64url().length(43) })
type Challenge = typeof authChallenges.$inferSelect
type ChallengeInput = z.infer<typeof challengeRequest>
type Target = Pick<Challenge, 'kind' | 'namespace' | 'subject'>
type Scope = Pick<Challenge, 'reauthAction' | 'targetId'>
type Sign = (kind: string, value: string) => string
const rejected = (error: ErrorCode, retryAfter?: number) => ({ error, retryAfter } as const)

async function advisoryLock(tx: Transaction, key: string) {
  await tx.execute(sql`select pg_advisory_xact_lock(hashtextextended(${key}, 0))`)
}

export function signer(config: Config): Sign {
  return (kind, value) => createHmac('sha256', config.AUTH_SECRET!).update(JSON.stringify([kind, value])).digest('hex')
}

function findIdentity(tx: Transaction, target: Target) {
  return tx.select().from(identities).where(and(
    eq(identities.kind, target.kind), eq(identities.namespace, target.namespace),
    eq(identities.subject, target.subject!), isNull(identities.removedAt),
  ))
}

function targetFor(input: Exclude<ChallengeInput, { purpose: 'reauth' }>, providers: AuthProviders): Target {
  switch (input.identity.kind) {
    case 'email': return { kind: 'email', namespace: 'email', subject: input.identity.email }
    case 'sms': return { kind: 'sms', namespace: 'e164', subject: input.identity.phone }
    case 'wechat': return { kind: 'wechat', namespace: providers.wechat?.appId ?? '', subject: null }
  }
}

type AuthContext = { db: Database; config: Config; providers: AuthProviders; clock: Clock; sign: Sign }
type Identify = (authorization?: string) => Promise<Account | undefined>

export function createAuthRoutes(db: Database, config: Config, providers: AuthProviders, clock: Clock, connInfo?: ConnectionInfo) {
  const publicRoutes = new Hono<Env>()
  const privateRoutes = new Hono<Env>()
  const controls = new Hono<Env>()
  const sign = signer(config)
  const auth = { db, config, providers, clock, sign }
  const identify = (authorization?: string) => sessionAccount(db, clock(), authorization)
  challengeIssueRoute(publicRoutes, auth, identify, connInfo)
  challengeVerifyRoute(publicRoutes, auth, identify)
  wechatCallbackRoute(publicRoutes, auth)
  accountRoutes(privateRoutes, auth)
  testControls(controls, auth)
  return { publicRoutes, privateRoutes, controls: providers.controls ? controls : undefined }
}

// The local proxy must overwrite X-Forwarded-For with a single connection address.
export function challengeSource(peer: string, forwarded: string | undefined, trusted: boolean) {
  if (trusted && loopback(peer.replace(/^::ffff:/i, '')) && forwarded && isIP(forwarded)) return forwarded
  return peer
}

function challengeIssueRoute(publicRoutes: Hono<Env>, auth: AuthContext, identify: Identify, connInfo?: ConnectionInfo) {
  const { db, providers, sign } = auth
  publicRoutes.post('/auth/challenges', async (c) => {
    const parsed = await body(c, challengeRequest)
    if (!parsed.success) return fail(c, 'invalid_request')
    const input = parsed.data
    const account = input.purpose === 'login' ? undefined : await identify(c.req.header('Authorization'))
    if (input.purpose !== 'login' && !account) return fail(c, 'session_invalid')

    const target = await challengeTarget(db, providers, input, account)
    if (!target) return fail(c, 'not_found')
    const { kind, subject } = target
    if (!providerAvailable(providers, target) || (kind === 'sms' && providers.sms?.allowed?.(subject!) === false)) return fail(c, 'delivery_unavailable')

    const source = challengeSource(connInfo?.(c).remote.address ?? 'local', c.req.header('X-Forwarded-For'), auth.config.TRUST_LOCAL_PROXY)
    const draft = challengeDraft(sign, input, target, account, source)
    const { state, claimToken, code } = draft
    const challenge = await reserveChallenge(auth, input, draft)
    if ('error' in challenge) return fail(c, challenge.error, { retryAfter: challenge.retryAfter })

    const response = {
      challengeId: challenge.id, expiresAt: challenge.expiresAt.toISOString(), retryAt: challenge.retryAt.toISOString(),
    } satisfies z.output<typeof challengeResponse>
    if (state) {
      return c.json({
        ...response, authorizationUrl: providers.wechat!.authorizeUrl(state, providers.callbackUrl), claimToken,
      } satisfies z.output<typeof challengeResponse>, 201)
    }

    const sender = providers[kind === 'email' ? 'email' : 'sms']!
    const started = Date.now()
    const delivery = await sender.send({ subject: subject!, code: code!, challengeId: challenge.id, expiresAt: challenge.expiresAt })
      .catch(() => 'unavailable' as const)
    const ready = await completeDelivery(auth, challenge, delivery)
    trace(auth.config, challenge.id, started, { stage: 'auth.challenge', result: ready ? 'ok' : delivery })
    if (!ready) return fail(c, delivery === 'throttled' ? 'rate_limited' : 'delivery_unavailable', { retryAfter: retrySeconds })
    return c.json(response, 201)
  })
}

async function challengeTarget(db: Database, providers: AuthProviders, input: ChallengeInput, account?: Account): Promise<Target | undefined> {
  if (input.purpose !== 'reauth') return targetFor(input, providers)
  const [identity] = await db.select().from(identities)
    .where(and(activeIdentities(account!.id), eq(identities.id, input.identityId)))
  return identity
}

function challengeDraft(sign: Sign, input: ChallengeInput, target: Target, account: Account | undefined, source: string): ChallengeDraft {
  const { kind, namespace, subject } = target
  const sourceKey = sign('source', source)
  const targetKey = sign('target', JSON.stringify([kind, namespace, subject ?? account?.id ?? sourceKey]))
  const scopeKey = sign('resend', JSON.stringify([targetKey, input.purpose, account?.sessionId,
    input.purpose === 'reauth' ? input.scope : null]))
  const state = kind === 'wechat' ? opaqueToken() : undefined
  const claimToken = state ? opaqueToken() : undefined
  const code = state ? undefined : String(randomInt(1_000_000)).padStart(6, '0')
  return { target, account, sourceKey, targetKey, scopeKey, state, claimToken, code }
}

function providerAvailable(providers: AuthProviders, { kind, namespace }: Target) {
  return providers[kind] && (kind !== 'wechat' || namespace === providers.wechat?.appId)
}

type ChallengeDraft = {
  target: Target
  account?: Account
  sourceKey: string
  targetKey: string
  scopeKey: string
  state?: string
  claimToken?: string
  code?: string
}

async function reserveChallenge({ db, clock, sign, config }: AuthContext, input: ChallengeInput, draft: ChallengeDraft) {
  const { account, targetKey, state } = draft
  return db.transaction(async (tx) => {
    // Serialize sends across purposes and replicas by recipient. Many users can share a NAT.
    await advisoryLock(tx, `auth-target:${targetKey}`)
    const now = clock()
    if (account && !await sessionIsActive(tx, account.id, account.sessionId, now)) return rejected('session_invalid')
    const throttled = await checkChallengeCapacity(tx, targetKey, now)
    if (throttled) return throttled
    if (input.purpose === 'reauth') {
      const [identity] = await tx.select({ id: identities.id }).from(identities)
        .where(and(activeIdentities(account!.id), eq(identities.id, input.identityId)))
      if (!identity) return rejected('not_found')
    }
    const id = randomUUID()
    const sms = draft.target.kind === 'sms'
    if (sms && config.SMS_DAILY_LIMIT !== undefined && !await takeCall(tx, 'sms', config.SMS_DAILY_LIMIT, now)) {
      const seconds = Math.ceil((86400_000 - (now.getTime() + 8 * 3600_000) % 86400_000) / 1000)
      return rejected('rate_limited', seconds)
    }
    const interval = sms && config.SMS_PROVIDER.endsWith('pnvs') ? 60 : retrySeconds
    const [created] = await tx.insert(authChallenges).values(challengeRecord(input, draft, { id, now, sign }, interval)).returning()
    if (state) await replaceChallenges(tx, created!, now)
    return created!
  })
}

async function checkChallengeCapacity(tx: Transaction, targetKey: string, now: Date) {
  const windowStart = new Date(now.getTime() - windowMs)
  const recent = await tx.select().from(authChallenges).where(and(
    eq(authChallenges.targetKey, targetKey), gt(authChallenges.createdAt, windowStart),
  )).orderBy(desc(authChallenges.createdAt), desc(authChallenges.id)).limit(5)
  if (recent.length >= 5) return rejected('rate_limited', windowMs / 1000)
  const latest = recent[0]
  if (latest && latest.retryAt > now) {
    return rejected('rate_limited', Math.ceil((latest.retryAt.getTime() - now.getTime()) / 1000))
  }
}

function challengeRecord(input: ChallengeInput, draft: ChallengeDraft, { id, now, sign }: { id: string; now: Date; sign: Sign }, interval: number) {
  const { target: { kind, namespace, subject }, account, sourceKey, targetKey, scopeKey, state, claimToken, code } = draft
  return {
    id, purpose: input.purpose, kind, namespace, subject, sourceKey, targetKey, scopeKey,
    accountId: account?.id, sessionId: account?.sessionId,
    identityId: input.purpose === 'reauth' ? input.identityId : undefined,
    reauthAction: input.purpose === 'reauth' ? input.scope.action : undefined,
    targetId: input.purpose === 'reauth' && 'targetId' in input.scope ? input.scope.targetId : undefined,
    inviteDigest: input.purpose === 'login' && input.inviteCode ? sign('invite', input.inviteCode) : undefined,
    codeDigest: code ? sign(id, code) : undefined,
    stateDigest: state ? sign('state', state) : undefined,
    claimDigest: claimToken ? sign('claim', claimToken) : undefined,
    delivery: state ? 'ready' : 'pending',
    createdAt: now, expiresAt: new Date(now.getTime() + challengeMs), retryAt: new Date(now.getTime() + interval * 1000),
  } satisfies typeof authChallenges.$inferInsert
}

async function completeDelivery({ db, clock }: AuthContext, challenge: Challenge, delivery: string) {
  const { targetKey, scopeKey } = challenge
  return db.transaction(async (tx) => {
    await advisoryLock(tx, `auth-target:${targetKey}`)
    const now = clock()
    const [replacement] = await tx.select({ id: authChallenges.id }).from(authChallenges).where(and(
      eq(authChallenges.scopeKey, scopeKey), gt(authChallenges.createdAt, challenge.createdAt), eq(authChallenges.delivery, 'ready'),
    )).limit(1)
    const accepted = delivery === 'accepted' && !replacement && challenge.expiresAt > now
    await tx.update(authChallenges).set({ delivery: accepted ? 'ready' : 'failed' })
      .where(eq(authChallenges.id, challenge.id))
    if (accepted) await replaceChallenges(tx, challenge, now)
    return accepted
  })
}

function challengeVerifyRoute(publicRoutes: Hono<Env>, auth: AuthContext, identify: Identify) {
  const { db, config } = auth
  publicRoutes.post('/auth/challenges/:id/verify', async (c) => {
    const id = uuid.safeParse(c.req.param('id'))
    const input = await body(c, verifyRequest)
    if (!id.success || !input.success) return fail(c, 'invalid_request')
    if (!config.AUTH_SECRET) return fail(c, 'invalid_proof')
    const account = await identify(c.req.header('Authorization'))
    const result = await db.transaction((tx) => verifyChallenge(tx, auth, { id: id.data, input: input.data, account }))
    if ('error' in result) return fail(c, result.error, { retryAfter: result.retryAfter })
    if ('pending' in result) return c.json({ status: 'pending' } satisfies z.output<typeof pendingResponse>, 202)
    return c.json(result satisfies z.output<typeof verifyResponse>)
  })
}

type VerifyInput = z.infer<typeof verifyRequest>
type Verification = { id: string; input: VerifyInput; account?: Account }
type VerifiedChallenge = { challenge: Challenge; input: VerifyInput; account?: Account; now: Date }
type Identity = typeof identities.$inferSelect

const attemptRetryAfter = (challenge: Challenge, now: Date) => Math.ceil((challenge.expiresAt.getTime() - now.getTime()) / 1000)

function matchesChallengeAccount(challenge: Challenge, account?: Account) {
  return !challenge.accountId || (challenge.accountId === account?.id && challenge.sessionId === account.sessionId)
}

async function rejectAttempt(tx: Transaction, challenge: Challenge, now: Date) {
  const attempts = challenge.attempts + 1
  await tx.update(authChallenges).set({ attempts }).where(eq(authChallenges.id, challenge.id))
  return attempts >= maxAttempts
    ? rejected('rate_limited', attemptRetryAfter(challenge, now))
    : rejected('invalid_proof')
}

function consumeChallenge(tx: Transaction, challenge: Challenge, now: Date) {
  return tx.update(authChallenges).set({ consumedAt: now }).where(eq(authChallenges.id, challenge.id))
}

function matchesCredential(challenge: Challenge, input: VerifyInput, sign: Sign) {
  const { codeDigest, claimDigest, kind } = challenge
  return kind === 'wechat'
    ? 'claimToken' in input && matchesSecret(claimDigest!, sign('claim', input.claimToken))
    : 'code' in input && matchesSecret(codeDigest!, sign(challenge.id, input.code))
}

async function verifyChallenge(tx: Transaction, auth: AuthContext, { id, input, account }: Verification) {
  const { clock, sign } = auth
  const [challenge] = await tx.select().from(authChallenges).where(eq(authChallenges.id, id)).for('update')
  if (!challenge) return rejected('invalid_proof')
  if (!matchesChallengeAccount(challenge, account)) {
    return rejected('session_invalid')
  }
  const now = clock()
  if (challenge.expiresAt <= now || challenge.consumedAt) return rejected('challenge_expired')
  if (challenge.attempts >= maxAttempts) return rejected('rate_limited', attemptRetryAfter(challenge, now))
  if (challenge.delivery !== 'ready') return rejected('invalid_proof')

  if (!matchesCredential(challenge, input, sign)) return rejectAttempt(tx, challenge, now)
  if (challenge.kind === 'wechat' && !challenge.wechatResult) return { pending: true } as const

  return finalizeChallenge(tx, auth, { challenge, input, account, now })
}

async function finalizeChallenge(tx: Transaction, auth: AuthContext, verified: VerifiedChallenge) {
  const { challenge, account, now } = verified
  const { clock, sign } = auth
  const { kind } = challenge
  if (challenge.wechatResult === 'denied' || challenge.wechatResult === 'cancelled') {
    await consumeChallenge(tx, challenge, now)
    return { status: challenge.wechatResult }
  }
  await advisoryLock(tx, `auth-identity:${JSON.stringify([kind, challenge.namespace, challenge.subject])}`)
  if (challenge.accountId && (!account || !await lockActiveSession(tx, account, clock))) return rejected('session_invalid')
  if (challenge.expiresAt <= clock()) return rejected('challenge_expired')
  const [existing] = await findIdentity(tx, challenge)

  switch (challenge.purpose) {
    case 'reauth': return issueReauthProof(tx, { challenge, accountId: account!.id, existing, now, sign })
    case 'bind': return bindIdentity(tx, { challenge, accountId: account!.id, existing, now })
    default: return loginWithIdentity(tx, auth, verified, existing)
  }
}

type IdentityChange = { challenge: Challenge; accountId: string; existing?: Identity; now: Date }

async function issueReauthProof(tx: Transaction, { challenge, accountId, existing, now, sign }: IdentityChange & { sign: Sign }) {
  if (!existing || existing.id !== challenge.identityId || existing.accountId !== accountId) {
    return rejected('invalid_proof')
  }
  const proof = opaqueToken()
  const expiresAt = new Date(now.getTime() + proofMs)
  await tx.update(authChallenges).set({ consumedAt: now, proofDigest: sign('proof', proof), proofExpiresAt: expiresAt })
    .where(eq(authChallenges.id, challenge.id))
  return { status: 'verified' as const, proof, expiresAt: expiresAt.toISOString() }
}

async function bindIdentity(tx: Transaction, { challenge, accountId, existing, now }: IdentityChange) {
  if (existing && existing.accountId !== accountId) return rejected('identity_conflict')
  if (challenge.kind === 'email') {
    const [legacy] = await tx.select({ id: accounts.id }).from(accounts).where(and(
      eq(accounts.email, challenge.subject!), eq(accounts.status, 'legacy_pending'),
    ))
    if (legacy) return rejected('identity_conflict')
  }
  const identity = existing ?? await insertIdentity(tx, accountId, challenge, now)
  await consumeChallenge(tx, challenge, now)
  return { status: 'bound' as const, identity: identitySummary(identity) }
}

async function loginWithIdentity(tx: Transaction, { clock, config, sign }: AuthContext,
  { challenge, input, now }: VerifiedChallenge, existing?: Identity,
) {
  if (existing) {
    const owner = await lockAccount(tx, existing.accountId)
    const [current] = await findIdentity(tx, challenge)
    if (owner?.status !== 'active' || current?.id !== existing.id) return rejected('invalid_proof')
    if (challenge.expiresAt <= clock()) return rejected('challenge_expired')
    await consumeChallenge(tx, challenge, now)
    return issueSession(tx, owner.id, clock())
  }
  const [legacy] = challenge.kind === 'email' ? await tx.select().from(accounts).where(and(
    eq(accounts.email, challenge.subject!), eq(accounts.status, 'legacy_pending'),
  )) : []
  if (legacy) return claimLegacyAccount(tx, legacy, { challenge, input, now, clock })
  if (config.SIGNUP_INVITE_CODE && (!challenge.inviteDigest
    || !matchesSecret(challenge.inviteDigest, sign('invite', config.SIGNUP_INVITE_CODE)))) {
    return rejected('signup_restricted')
  }
  const [created] = await tx.insert(accounts).values({ createdAt: now }).returning({ id: accounts.id })
  await createWallet(tx, created!.id)
  await insertIdentity(tx, created!.id, challenge, now)
  await grantSignupCredits(tx, created!.id, now)
  await consumeChallenge(tx, challenge, now)
  return issueSession(tx, created!.id, now)
}

async function claimLegacyAccount(tx: Transaction, legacy: typeof accounts.$inferSelect,
  { challenge, input, now, clock }: Pick<VerifiedChallenge, 'challenge' | 'input' | 'now'> & { clock: Clock },
) {
  const password = 'code' in input ? input.legacyPassword : undefined
  if (!password) return rejected('identity_conflict')
  if (!await verifyLegacyPassword(password, legacy.passwordHash)) return rejectAttempt(tx, challenge, now)
  if (challenge.expiresAt <= clock()) return rejected('challenge_expired')
  await lockAccount(tx, legacy.id)
  if (challenge.expiresAt <= clock()) return rejected('challenge_expired')
  await tx.update(accounts).set({ status: 'active', email: null, passwordHash: null }).where(eq(accounts.id, legacy.id))
  await insertIdentity(tx, legacy.id, challenge, now)
  await consumeChallenge(tx, challenge, now)
  return issueSession(tx, legacy.id, clock())
}

function wechatCallbackRoute(publicRoutes: Hono<Env>, { db, providers, clock, sign }: AuthContext) {
  publicRoutes.get('/auth/wechat/callback', async (c) => {
    c.header('Referrer-Policy', 'no-referrer')
    c.header('Content-Security-Policy', "default-src 'none'; frame-ancestors 'none'")
    const input = callbackQuery.safeParse(c.req.query())
    if (!input.success || !providers.wechat) return fail(c, 'invalid_callback')
    const provider = providers.wechat
    // Reserve the callback before the network exchange. Retriable provider failures reopen it.
    const stateDigest = sign('state', input.data.state)
    const claimed = await db.transaction(async (tx) => {
      const [challenge] = await tx.select().from(authChallenges).where(eq(authChallenges.stateDigest, stateDigest)).for('update')
      if (!challenge || challenge.kind !== 'wechat' || challenge.namespace !== provider.appId) return rejected('invalid_callback')
      const now = clock()
      if (challenge.expiresAt <= now || challenge.consumedAt) return rejected('challenge_expired')
      if (challenge.callbackUsedAt) return rejected('invalid_callback')
      await tx.update(authChallenges).set({ callbackUsedAt: now }).where(eq(authChallenges.id, challenge.id))
      return challenge
    })
    if ('error' in claimed) return fail(c, claimed.error)
    const received = 'code' in input.data
      ? await provider.exchangeCode(input.data.code, providers.callbackUrl).catch(() => ({ result: 'unavailable' } as const))
      : { result: input.data.error === 'access_denied' ? 'denied' : 'cancelled' } as const
    const final = await db.transaction(async (tx) => {
      const [challenge] = await tx.select().from(authChallenges).where(eq(authChallenges.id, claimed.id)).for('update')
      if (!challenge || challenge.expiresAt <= clock() || challenge.consumedAt) return rejected('challenge_expired')
      const invalid = received.result === 'invalid' || (received.result === 'approved'
        && (received.appId !== challenge.namespace || (challenge.subject && challenge.subject !== received.subject)))
      if (received.result === 'invalid' || received.result === 'unavailable' || invalid) {
        await tx.update(authChallenges).set({ callbackUsedAt: null }).where(eq(authChallenges.id, claimed.id))
        return rejected(received.result === 'unavailable' ? 'identity_provider_unavailable' : 'invalid_callback')
      }
      await tx.update(authChallenges).set({
        subject: received.result === 'approved' ? received.subject : challenge.subject, wechatResult: received.result,
      }).where(eq(authChallenges.id, challenge.id))
      return { approved: received.result === 'approved' }
    })
    if ('error' in final) return fail(c, final.error)
    return c.html(callbackResponse.options[final.approved ? 0 : 1]!)
  })
}

function matchesReauthScope(challenge: Challenge | undefined, account: Account, scope: Scope, clock: Clock) {
  return challenge && challenge.accountId === account.id && challenge.sessionId === account.sessionId
    && challenge.reauthAction === scope.reauthAction && challenge.targetId === scope.targetId
    && challenge.proofExpiresAt && challenge.proofExpiresAt > clock() && !challenge.proofUsedAt
}

function accountMutation({ db, clock, sign }: Pick<AuthContext, 'db' | 'clock' | 'sign'>) {
  // Prevalidate the proof token and lock its challenge before taking the shared account lock.
  return async function mutate(account: Account, promise: Scope | null, proof: string | undefined, change: (
    tx: Transaction, now: Date,
  ) => Promise<ErrorCode | void>) {
    return db.transaction(async (tx) => {
      const [challenge] = promise && proof && /^[A-Za-z0-9_-]{43}$/.test(proof)
        ? await tx.select().from(authChallenges).where(eq(authChallenges.proofDigest, sign('proof', proof))).for('update') : []
      const now = await lockActiveSession(tx, account, clock)
      if (!now) return 'session_invalid'
      if (promise && !matchesReauthScope(challenge, account, promise, clock)) return 'reauth_required'
      if (challenge) {
        const [identity] = await tx.select({ id: identities.id }).from(identities)
          .where(and(activeIdentities(account.id), eq(identities.id, challenge.identityId!)))
        if (!identity) return 'reauth_required'
      }
      const error = await change(tx, now)
      if (!error && challenge) {
        await tx.update(authChallenges).set({ proofUsedAt: now }).where(eq(authChallenges.id, challenge.id))
      }
      return error
    })
  }
}

function accountRoutes(privateRoutes: Hono<Env>, { db, clock, sign }: AuthContext) {
  privateRoutes.get('/me/identities', async (c) => {
    const records = await db.select().from(identities).where(activeIdentities(c.get('account').id))
      .orderBy(asc(identities.verifiedAt), asc(identities.id))
    return c.json({ identities: records.map(identitySummary) } satisfies z.output<typeof identitiesResponse>)
  })

  privateRoutes.get('/auth/sessions', async (c) => {
    const account = c.get('account')
    const records = await db.select().from(sessions).where(and(
      eq(sessions.accountId, account.id), isNull(sessions.revokedAt), gt(sessions.expiresAt, clock()),
    )).orderBy(desc(sessions.createdAt), asc(sessions.id))
    return c.json({ sessions: records.map(({ id, createdAt, expiresAt }) => ({
      id, createdAt: createdAt.toISOString(), expiresAt: expiresAt.toISOString(), current: id === account.sessionId,
    })) } satisfies z.output<typeof sessionsResponse>)
  })

  const mutate = accountMutation({ db, clock, sign })
  privateRoutes.delete('/me/identities/:id', async (c) => {
    const id = uuid.safeParse(c.req.param('id'))
    if (!id.success) return fail(c, 'not_found')
    const account = c.get('account')
    const error = await mutate(account, { reauthAction: 'unlink_identity', targetId: id.data }, c.req.header('X-Reauth-Proof'),
      async (tx, now) => {
        const active = await tx.select({ id: identities.id }).from(identities).where(activeIdentities(account.id))
        if (!active.some((identity) => identity.id === id.data)) return 'not_found'
        if (active.length <= 1) return 'last_identity'
        await tx.update(identities).set({ removedAt: now }).where(eq(identities.id, id.data))
      })
    return error ? fail(c, error) : c.body(null, 204)
  })

  privateRoutes.delete('/auth/session', async (c) => {
    const account = c.get('account')
    const error = await mutate(account, null, undefined, async (tx, now) => {
      await tx.update(sessions).set({ revokedAt: now }).where(eq(sessions.id, account.sessionId))
    })
    return error ? fail(c, error) : c.body(null, 204)
  })

  privateRoutes.delete('/auth/sessions/:id', async (c) => {
    const id = uuid.safeParse(c.req.param('id'))
    if (!id.success) return fail(c, 'not_found')
    const account = c.get('account')
    const scope = id.data === account.sessionId ? null : { reauthAction: 'revoke_session' as const, targetId: id.data }
    const error = await mutate(account, scope, c.req.header('X-Reauth-Proof'), async (tx, now) => {
      const [revoked] = await tx.update(sessions).set({ revokedAt: now }).where(and(
        eq(sessions.id, id.data), eq(sessions.accountId, account.id), isNull(sessions.revokedAt), gt(sessions.expiresAt, now),
      )).returning({ id: sessions.id })
      if (!revoked) return 'not_found'
    })
    return error ? fail(c, error) : c.body(null, 204)
  })

  privateRoutes.delete('/auth/sessions', async (c) => {
    const account = c.get('account')
    const error = await mutate(account, { reauthAction: 'revoke_all_sessions', targetId: null }, c.req.header('X-Reauth-Proof'),
      async (tx, now) => {
        await tx.update(sessions).set({ revokedAt: now }).where(and(eq(sessions.accountId, account.id), isNull(sessions.revokedAt)))
      })
    return error ? fail(c, error) : c.body(null, 204)
  })
}

function testControls(controls: Hono<Env>, { db, providers, clock, sign }: AuthContext) {
  if (providers.controls) {
    const { email, sms, wechat } = providers.controls
    controls.get('/outbox/:id', (c) => {
      const message = email?.read(c.req.param('id')) ?? sms?.read(c.req.param('id'))
      return message ? c.json(message) : fail(c, 'not_found')
    })
    controls.post('/delivery/:kind', async (c) => {
      const kind = c.req.param('kind')
      const sender = kind === 'email' ? email : kind === 'sms' ? sms : undefined
      if (!sender) return fail(c, 'not_found')
      const input = await body(c, doubleDeliveryConfig)
      if (!input.success) return fail(c, 'invalid_request')
      sender.result = input.data.result
      return c.body(null, 204)
    })
    if (wechat) {
      async function activeState(state: string) {
        const [challenge] = await db.select().from(authChallenges).where(and(
          eq(authChallenges.stateDigest, sign('state', state)), gt(authChallenges.expiresAt, clock()),
          isNull(authChallenges.consumedAt), isNull(authChallenges.callbackUsedAt),
        ))
        return challenge
      }
      controls.get('/wechat/authorize', async (c) => {
        const input = stateQuery.safeParse(c.req.query())
        if (!input.success) return fail(c, 'invalid_request')
        return await activeState(input.data.state) ? c.json(input.data) : fail(c, 'not_found')
      })
      controls.post('/wechat/authorize', async (c) => {
        const input = await body(c, doubleWechatRequest)
        if (!input.success) return fail(c, 'invalid_request')
        const { state, result } = input.data
        const challenge = await activeState(state)
        if (!challenge) return fail(c, 'not_found')
        const subject = 'subject' in input.data ? input.data.subject : undefined
        return c.json({ callbackUrl: wechat.callback(state, providers.callbackUrl, result, challenge.expiresAt, subject) })
      })
    }
  }
}

async function replaceChallenges(tx: Transaction, challenge: Challenge, now: Date) {
  // Consume older proofs only once delivery of the replacement has been accepted.
  await tx.update(authChallenges).set({ consumedAt: now }).where(and(
    eq(authChallenges.scopeKey, challenge.scopeKey), ne(authChallenges.id, challenge.id),
    lt(authChallenges.createdAt, challenge.createdAt), isNull(authChallenges.consumedAt),
  ))
}

async function insertIdentity(tx: Transaction, accountId: string, target: Target, verifiedAt: Date) {
  const [record] = await tx.insert(identities).values({
    accountId, kind: target.kind, namespace: target.namespace, subject: target.subject!, verifiedAt,
  }).returning()
  return record!
}

export async function pruneAuth(db: Database, clock: Clock) {
  const now = clock().getTime()
  const cutoff = new Date(now - windowMs)
  const expired = db.select({ id: authChallenges.id }).from(authChallenges)
    .where(lt(authChallenges.expiresAt, cutoff)).orderBy(asc(authChallenges.expiresAt)).limit(1000)
  await db.delete(authChallenges).where(inArray(authChallenges.id, expired))
  const retained = db.select({ id: authChallenges.id }).from(authChallenges).where(eq(authChallenges.sessionId, sessions.id))
  const expiredSessions = db.select({ id: sessions.id }).from(sessions)
    .where(and(lt(sessions.expiresAt, new Date(now - 86400_000)), notExists(retained)))
    .orderBy(asc(sessions.expiresAt)).limit(1000)
  await db.delete(sessions).where(inArray(sessions.id, expiredSessions))
}
