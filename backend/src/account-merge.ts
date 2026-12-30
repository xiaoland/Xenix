import { and, asc, eq, gt, inArray, isNull } from 'drizzle-orm'
import type { z } from 'zod'
import { accountMergeRequest } from '../contract'
import { activeIdentities, sessionIsActive } from './accounts'
import { signer } from './auth-context'
import type { Config } from './config'
import type { Transaction } from './db'
import { BusinessError } from './errors'
import { accounts, aiRequests, authChallenges, creditLots, identities, loginDevices, orders, sessions, subscriptions, wallets } from './schema'
import type { Clock } from './clock'
import { moveCredits } from './wallet'

type Merge = z.infer<typeof accountMergeRequest>

export async function merge(tx: Transaction, config: Config, input: Merge, auditId: string, clock: Clock) {
  const { sourceId, targetId, sourceProof, targetProof } = input
  if (sourceId === targetId) throw new BusinessError('merge_ineligible')
  if (!config.AUTH_SECRET) throw new BusinessError('invalid_merge_proof')
  const sign = signer(config)
  const proofs = [sign('proof', sourceProof), sign('proof', targetProof)]
  // Match the lock order used by the identity endpoints. Both proofs and accounts are exclusive.
  const challenges = await tx.select().from(authChallenges).where(inArray(authChallenges.proofDigest, proofs))
    .orderBy(asc(authChallenges.id)).for('update')
  const parties = [sourceId, targetId]
  const owners = await tx.select().from(accounts).where(inArray(accounts.id, parties)).orderBy(asc(accounts.id)).for('update')
  if (owners.length !== 2 || owners.some((row) => row.status !== 'active' || (row.id === sourceId && row.legacyCheckoutAt))) {
    throw new BusinessError('merge_ineligible')
  }
  const now = clock()
  for (const [index, id] of parties.entries()) {
    const proof = challenges.find((item) => item.proofDigest === proofs[index])
    if (!proof || !mergeProofMatches(proof, id, parties[1 - index]!, now, index === 0 ? 'merge_into' : 'accept_merge')
        || !await sessionIsActive(tx, id, proof.sessionId!, now)) throw new BusinessError('invalid_merge_proof')
    const [identity] = await tx.select().from(identities).where(and(activeIdentities(id), eq(identities.id, proof.identityId!)))
    if (!identity) throw new BusinessError('invalid_merge_proof')
  }
  const lots = await mergeableCredits(tx, sourceId)
  for (const lot of lots) {
    if (lot.available) await moveCredits(tx, lot, 'merge_revoke', auditId + ':' + lot.id, now)
  }
  await tx.update(authChallenges).set({ proofUsedAt: now }).where(inArray(authChallenges.proofDigest, proofs))
  const moved = await tx.update(identities).set({ accountId: targetId }).where(activeIdentities(sourceId))
    .returning({ id: identities.id })
  await tx.update(loginDevices).set({ accountId: targetId }).where(eq(loginDevices.accountId, sourceId))
  await tx.update(accounts).set({ status: 'merged', mergedInto: targetId }).where(eq(accounts.id, sourceId))
  const revoked = await tx.update(sessions).set({ revokedAt: now }).where(and(
    inArray(sessions.accountId, parties), isNull(sessions.revokedAt), gt(sessions.expiresAt, now),
  )).returning({ id: sessions.id })
  const result = { accountId: targetId, revokedSessions: revoked.length, auditId }
  return { result, before: { sourceId, targetId, free: lots.reduce((sum, lot) => sum + lot.available, 0) },
    after: { ...result, sourceId, identitiesMoved: moved.length } }
}

function mergeProofMatches(proof: typeof authChallenges.$inferSelect, accountId: string, targetId: string,
  now: Date, action: 'merge_into' | 'accept_merge',
) {
  return proof.accountId === accountId && proof.targetId === targetId && proof.purpose === 'reauth'
    && proof.reauthAction === action && !proof.proofUsedAt && proof.proofExpiresAt && proof.proofExpiresAt > now
    && proof.sessionId
}

async function mergeableCredits(tx: Transaction, sourceId: string) {
  const [source] = await tx.select({ debt: wallets.debt }).from(wallets).where(eq(wallets.accountId, sourceId))
  if (source?.debt) throw new BusinessError('merge_ineligible')
  const [order] = await tx.select({ id: orders.id }).from(orders).where(eq(orders.accountId, sourceId)).limit(1)
  const [subscription] = await tx.select().from(subscriptions).where(eq(subscriptions.accountId, sourceId)).limit(1)
  const [reservation] = await tx.select({ id: aiRequests.id }).from(aiRequests).where(and(
    eq(aiRequests.accountId, sourceId), eq(aiRequests.state, 'reserved'))).limit(1)
  const lots = await tx.select().from(creditLots).where(eq(creditLots.accountId, sourceId))
  if (order || subscription || reservation || lots.some((lot) => lot.bucket !== 'free' || lot.reserved || lot.frozen)) {
    throw new BusinessError('merge_ineligible')
  }
  return lots
}
