import { and, asc, desc, eq, gt, inArray, isNull, lt, ne, notExists, sql } from 'drizzle-orm'
import { activeIdentities } from './accounts'
import type { Database, Transaction } from './db'
import { authChallenges, identities, sessions } from './schema'
import type { Clock } from './clock'
import { type Challenge, type Target } from './auth-context'

export const challengeWindowMs = 15 * 60_000

export async function advisoryLock(tx: Transaction, key: string) {
  await tx.execute(sql`select pg_advisory_xact_lock(hashtextextended(${key}, 0))`)
}

export function findIdentity(tx: Transaction, target: Target) {
  return tx.select().from(identities).where(and(
    eq(identities.kind, target.kind), eq(identities.namespace, target.namespace),
    eq(identities.subject, target.subject!), isNull(identities.removedAt),
  ))
}

export function consumeChallenge(tx: Transaction, challenge: Challenge, now: Date) {
  return tx.update(authChallenges).set({ consumedAt: now }).where(eq(authChallenges.id, challenge.id))
}

export async function replaceChallenges(tx: Transaction, challenge: Challenge, now: Date) {
  // Consume older proofs only once delivery of the replacement has been accepted.
  await tx.update(authChallenges).set({ consumedAt: now }).where(and(
    eq(authChallenges.scopeKey, challenge.scopeKey), ne(authChallenges.id, challenge.id),
    lt(authChallenges.createdAt, challenge.createdAt), isNull(authChallenges.consumedAt),
  ))
}

export async function insertIdentity(tx: Transaction, accountId: string, target: Target, verifiedAt: Date) {
  const [record] = await tx.insert(identities).values({
    accountId, kind: target.kind, namespace: target.namespace, subject: target.subject!, verifiedAt,
  }).returning()
  return record!
}

export async function pruneAuth(db: Database, clock: Clock) {
  const now = clock().getTime()
  const cutoff = new Date(now - challengeWindowMs)
  const expired = db.select({ id: authChallenges.id }).from(authChallenges)
    .where(lt(authChallenges.expiresAt, cutoff)).orderBy(asc(authChallenges.expiresAt)).limit(1000)
  await db.delete(authChallenges).where(inArray(authChallenges.id, expired))
  const retained = db.select({ id: authChallenges.id }).from(authChallenges).where(eq(authChallenges.sessionId, sessions.id))
  const expiredSessions = db.select({ id: sessions.id }).from(sessions)
    .where(and(lt(sessions.expiresAt, new Date(now - 86400_000)), notExists(retained)))
    .orderBy(asc(sessions.expiresAt)).limit(1000)
  await db.delete(sessions).where(inArray(sessions.id, expiredSessions))
}

export async function pendingWechat(db: Database, digest: string, now: Date) {
  const [challenge] = await db.select().from(authChallenges).where(and(
    eq(authChallenges.stateDigest, digest), gt(authChallenges.expiresAt, now),
    isNull(authChallenges.consumedAt), isNull(authChallenges.callbackUsedAt),
  ))
  return challenge
}

export function listIdentities(db: Database, accountId: string) {
  return db.select().from(identities).where(activeIdentities(accountId))
    .orderBy(asc(identities.verifiedAt), asc(identities.id))
}

export function listSessions(db: Database, accountId: string, now: Date) {
  return db.select().from(sessions).where(and(
    eq(sessions.accountId, accountId), isNull(sessions.revokedAt), gt(sessions.expiresAt, now),
  )).orderBy(desc(sessions.createdAt), asc(sessions.id))
}

export async function lockedChallenge(tx: Transaction, id: string) {
  const [challenge] = await tx.select().from(authChallenges).where(eq(authChallenges.id, id)).for('update')
  return challenge
}

export function recentChallenges(tx: Transaction, targetKey: string, windowStart: Date, maximum: number) {
  return tx.select().from(authChallenges).where(and(
    eq(authChallenges.targetKey, targetKey), gt(authChallenges.createdAt, windowStart),
  )).orderBy(desc(authChallenges.createdAt), desc(authChallenges.id)).limit(maximum)
}

export async function activeIdentity(db: Database | Transaction, accountId: string, id: string) {
  const [identity] = await db.select().from(identities).where(and(activeIdentities(accountId), eq(identities.id, id)))
  return identity
}
