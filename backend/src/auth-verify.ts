import { recordNotice } from './notice'
import { allowsIdentity } from './auth-access'
import { and, eq } from 'drizzle-orm'
import { z } from 'zod'
import { callbackQuery, verifyRequest } from '../contract'
import { identitySummary, issueSession, lockAccount, lockActiveSession, matchesSecret, opaqueToken, verifyLegacyPassword, type Account } from './accounts'
import { advisoryLock, type Transaction } from './db'
import { accounts, authChallenges, identities } from './schema'
import type { Clock } from './clock'
import { createWallet, grantSignupCredits } from './wallet'
import { rejected, type AuthContext, type Challenge, type Sign } from './auth-context'
import { consumeChallenge, findIdentity, insertIdentity, lockedChallenge } from './auth-store'

const proofMs = 5 * 60_000
const maxAttempts = 5

export async function verifyProof(auth: AuthContext, proof: Verification) {
  if (!auth.config.AUTH_SECRET) return rejected('invalid_proof')
  return auth.db.transaction(tx => verifyChallenge(tx, auth, proof))
}

type VerifyInput = z.infer<typeof verifyRequest>
type Verification = { id: string; notice?: string; input: VerifyInput; account?: Account }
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

function matchesCredential(challenge: Challenge, input: VerifyInput, sign: Sign) {
  const { codeDigest, claimDigest, kind } = challenge
  return kind === 'wechat'
    ? 'claimToken' in input && matchesSecret(claimDigest!, sign('claim', input.claimToken))
    : 'code' in input && matchesSecret(codeDigest!, sign(challenge.id, input.code))
}

async function verifyChallenge(tx: Transaction, auth: AuthContext, { id, input, account, notice }: Verification) {
  const { clock, sign } = auth
  const challenge = await lockedChallenge(tx, id)
  if (!challenge) return rejected('invalid_proof')
  if (!allowsIdentity(auth.config.AUTH_ALLOWLIST, challenge)) return rejected('forbidden')
  if (!matchesChallengeAccount(challenge, account)) {
    return rejected('session_invalid')
  }
  const now = clock()
  if (challenge.expiresAt <= now || challenge.consumedAt) return rejected('challenge_expired')
  if (challenge.attempts >= maxAttempts) return rejected('rate_limited', attemptRetryAfter(challenge, now))
  if (challenge.delivery !== 'ready') return rejected('invalid_proof')

  if (!matchesCredential(challenge, input, sign)) return rejectAttempt(tx, challenge, now)
  if (challenge.kind === 'wechat' && !challenge.wechatResult) return { pending: true } as const

  const result = await finalizeChallenge(tx, auth, { challenge, input, account, now })
  if ('accountId' in result && result.status === 'signed_in') {
    await recordNotice(tx, 'login', id, result.accountId, now, notice)
  }
  return result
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

async function loginWithIdentity(tx: Transaction, { clock }: AuthContext,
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

export async function wechatCallback({ db, providers, clock, sign }: AuthContext, input: z.infer<typeof callbackQuery>) {
  const provider = providers.wechat
  if (!provider) return rejected('invalid_callback')
  // Reserve the callback before the network exchange. Retriable provider failures reopen it.
  const stateDigest = sign('state', input.state)
  const claimed = await db.transaction(async (tx) => {
    const [challenge] = await tx.select().from(authChallenges).where(eq(authChallenges.stateDigest, stateDigest)).for('update')
    if (!challenge || challenge.kind !== 'wechat' || challenge.namespace !== provider.appId) return rejected('invalid_callback')
    const now = clock()
    if (challenge.expiresAt <= now || challenge.consumedAt) return rejected('challenge_expired')
    if (challenge.callbackUsedAt) return rejected('invalid_callback')
    await tx.update(authChallenges).set({ callbackUsedAt: now }).where(eq(authChallenges.id, challenge.id))
    return challenge
  })
  if ('error' in claimed) return claimed
  const received = 'code' in input
    ? await provider.exchangeCode(input.code, providers.callbackUrl).catch(() => ({ result: 'unavailable' } as const))
    : { result: input.error === 'access_denied' ? 'denied' : 'cancelled' } as const
  return db.transaction(async (tx) => {
    const challenge = await lockedChallenge(tx, claimed.id)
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
}
