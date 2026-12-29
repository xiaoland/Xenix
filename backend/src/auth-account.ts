import { and, eq, gt, isNull } from 'drizzle-orm'
import type { ErrorCode } from '../contract'
import { activeIdentities, lockActiveSession, type Account } from './accounts'
import type { Transaction } from './db'
import { authChallenges, identities, sessions } from './schema'
import type { Clock } from './clock'
import { type AuthContext, type Challenge, type Scope } from './auth-context'
import { activeIdentity } from './auth-store'

function matchesReauthScope(challenge: Challenge | undefined, account: Account, scope: Scope, clock: Clock) {
  return challenge && challenge.accountId === account.id && challenge.sessionId === account.sessionId
    && challenge.reauthAction === scope.reauthAction && challenge.targetId === scope.targetId
    && challenge.proofExpiresAt && challenge.proofExpiresAt > clock() && !challenge.proofUsedAt
}

function accountMutation({ db, clock, sign }: Pick<AuthContext, 'db' | 'clock' | 'sign'>) {
  // Prevalidate the proof token and lock its challenge before taking the shared account lock.
  return async function mutate(account: Account, scope: Scope | null, proof: string | undefined, change: (
    tx: Transaction, now: Date,
  ) => Promise<ErrorCode | void>) {
    return db.transaction(async (tx) => {
      const [challenge] = scope && proof && /^[A-Za-z0-9_-]{43}$/.test(proof)
        ? await tx.select().from(authChallenges).where(eq(authChallenges.proofDigest, sign('proof', proof))).for('update') : []
      const now = await lockActiveSession(tx, account, clock)
      if (!now) return 'session_invalid'
      if (scope && !matchesReauthScope(challenge, account, scope, clock)) return 'reauth_required'
      if (challenge) {
        const identity = await activeIdentity(tx, account.id, challenge.identityId!)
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

export function accountChanges(auth: AuthContext) {
  const mutate = accountMutation(auth)

  function unlink(account: Account, id: string, proof?: string) {
    return mutate(account, { reauthAction: 'unlink_identity', targetId: id }, proof,
      async (tx, now) => {
        const active = await tx.select({ id: identities.id }).from(identities).where(activeIdentities(account.id))
        if (!active.some((identity) => identity.id === id)) return 'not_found'
        if (active.length <= 1) return 'last_identity'
        await tx.update(identities).set({ removedAt: now }).where(eq(identities.id, id))
      })
  }

  function logout(account: Account) {
    return mutate(account, null, undefined, async (tx, now) => {
      await tx.update(sessions).set({ revokedAt: now }).where(eq(sessions.id, account.sessionId))
    })
  }

  function revoke(account: Account, id: string, proof?: string) {
    const scope = id === account.sessionId ? null : { reauthAction: 'revoke_session' as const, targetId: id }
    return mutate(account, scope, proof, async (tx, now) => {
      const [revoked] = await tx.update(sessions).set({ revokedAt: now }).where(and(
        eq(sessions.id, id), eq(sessions.accountId, account.id), isNull(sessions.revokedAt), gt(sessions.expiresAt, now),
      )).returning({ id: sessions.id })
      if (!revoked) return 'not_found'
    })
  }

  function revokeAll(account: Account, proof?: string) {
    return mutate(account, { reauthAction: 'revoke_all_sessions', targetId: null }, proof,
      async (tx, now) => {
        await tx.update(sessions).set({ revokedAt: now }).where(and(eq(sessions.accountId, account.id), isNull(sessions.revokedAt)))
      })
  }

  return { unlink, logout, revoke, revokeAll }
}
