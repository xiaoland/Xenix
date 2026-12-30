import { beforeLogin } from './registration'
import { allowsIdentity } from './auth-access'
import { randomInt, randomUUID } from 'node:crypto'
import { and, eq, gt } from 'drizzle-orm'
import { z } from 'zod'
import type { challengeResponse } from '../contract'
import { opaqueToken, sessionIsActive, type Account } from './accounts'
import type { AuthProviders } from './auth-providers'
import { advisoryLock, type Database, type Transaction } from './db'
import { authChallenges } from './schema'
import { errorInfo, trace, traceIdFor } from './traces'
import { takeCall } from './budget'
import { rejected, type AuthContext, type Challenge, type ChallengeInput, type Sign, type Target } from './auth-context'
import { activeIdentity, challengeWindowMs, recentChallenges, replaceChallenges } from './auth-store'

const retrySeconds = 30
const challengeMs = 5 * 60_000
const windowLimit = 5

function targetFor(input: Exclude<ChallengeInput, { purpose: 'reauth' }>, providers: AuthProviders): Target {
  switch (input.identity.kind) {
    case 'email': return { kind: 'email', namespace: 'email', subject: input.identity.email }
    case 'sms': return { kind: 'sms', namespace: 'e164', subject: input.identity.phone }
    case 'wechat': return { kind: 'wechat', namespace: providers.wechat?.appId ?? '', subject: null }
  }
}

async function challengeTarget(db: Database, providers: AuthProviders, input: ChallengeInput, account?: Account): Promise<Target | undefined> {
  if (input.purpose !== 'reauth') return targetFor(input, providers)
  return activeIdentity(db, account!.id, input.identityId)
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
      const identity = await activeIdentity(tx, account!.id, input.identityId)
      if (!identity) return rejected('not_found')
    }
    const id = randomUUID()
    const sms = draft.target.kind === 'sms'
    if (sms && !await takeCall(tx, 'sms', config.SMS_DAILY_LIMIT, now)) {
      const seconds = Math.ceil((86400_000 - (now.getTime() + 8 * 3600_000) % 86400_000) / 1000)
      return rejected('rate_limited', seconds)
    }
    const interval = sms && config.SMS_PROVIDER === 'pnvs' ? 60 : retrySeconds
    const [created] = await tx.insert(authChallenges).values(challengeRecord(input, draft, { id, now, sign }, interval)).returning()
    if (state) await replaceChallenges(tx, created!, now)
    return created!
  })
}

async function checkChallengeCapacity(tx: Transaction, targetKey: string, now: Date) {
  const windowStart = new Date(now.getTime() - challengeWindowMs)
  const recent = await recentChallenges(tx, targetKey, windowStart, windowLimit)
  if (recent.length >= windowLimit) return rejected('rate_limited', challengeWindowMs / 1000)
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

export async function issueChallenge(auth: AuthContext, input: ChallengeInput, account: Account | undefined, source: string, requestKey?: string, device?: string) {
  const { db, providers, sign } = auth
  const target = await challengeTarget(db, providers, input, account)
  if (!target) return rejected('not_found')
  if (!allowsIdentity(auth.config.AUTH_ALLOWLIST, target)) return rejected('forbidden')
  const { kind, subject } = target
  if (!providerAvailable(providers, target)) return rejected('delivery_unavailable')

  if (input.purpose === 'login') {
    const refusal = await beforeLogin(db, target, device)
    if (refusal) return refusal
  }
  const draft = challengeDraft(sign, input, target, account, source)
  const { state, claimToken, code } = draft
  const challenge = await reserveChallenge(auth, input, draft)
  if ('error' in challenge) return challenge

  const response = {
    challengeId: challenge.id, expiresAt: challenge.expiresAt.toISOString(), retryAt: challenge.retryAt.toISOString(),
  } satisfies z.output<typeof challengeResponse>
  if (state) {
    return {
      ...response, authorizationUrl: providers.wechat!.authorizeUrl(state, providers.callbackUrl), claimToken,
    } satisfies z.output<typeof challengeResponse>
  }

  const sender = providers[kind === 'email' ? 'email' : 'sms']!
  const started = Date.now()
  const { result: delivery, detail } = await sender.send({ subject: subject!, code: code!, challengeId: challenge.id, expiresAt: challenge.expiresAt })
    .catch(error => ({ result: 'unavailable' as const, detail: { error: errorInfo(error) } }))
  const ready = await completeDelivery(auth, challenge, delivery)
  trace(auth.config, ready ? challenge.id : requestKey ?? challenge.id, started, {
    stage: 'auth.challenge', result: ready ? 'ok' : delivery === 'accepted' ? 'superseded_or_expired' : delivery,
    detail: { kind, challengeTrace: traceIdFor(challenge.id), ...detail },
  })
  if (!ready) return rejected(delivery === 'throttled' ? 'rate_limited' : 'delivery_unavailable', retrySeconds)
  return response
}
