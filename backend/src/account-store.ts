import { and, countDistinct, desc, eq, isNotNull, lt, or, sql } from 'drizzle-orm'
import type { Database } from './db'
import { aiRequests, creditLots, ledger, subscriptions } from './schema'

export async function completedChatTurns(db: Database, accountId: string) {
  // A tool loop can bill several requests for one user turn. Older requests may lack a turn ID.
  const rows = await db.select({
    model: aiRequests.model,
    turns: countDistinct(sql`coalesce(${aiRequests.turnId}, ${aiRequests.id})`),
  }).from(aiRequests).where(and(
    eq(aiRequests.accountId, accountId), eq(aiRequests.operation, 'chat'),
    eq(aiRequests.state, 'settled'), eq(aiRequests.outcome, 'completed'),
  )).groupBy(aiRequests.model)
  return new Map(rows.map(r => [r.model, r.turns]))
}

export function ledgerPage(db: Database, accountId: string, limit: number, before: bigint | undefined) {
  return db.select({
    id: ledger.id, reference: ledger.reference, lotId: ledger.lotId, requestId: ledger.requestId,
    action: ledger.action, reason: ledger.reason, amount: ledger.amount, createdAt: ledger.createdAt,
    source: { type: creditLots.sourceType, reference: creditLots.sourceRef, bucket: creditLots.bucket },
  }).from(ledger).leftJoin(creditLots, eq(ledger.lotId, creditLots.id)).where(and(
    eq(ledger.accountId, accountId), before ? lt(ledger.id, before) : undefined,
  )).orderBy(desc(ledger.id)).limit(limit + 1)
}

export async function conversationUsage(db: Database, accountId: string, conversationId: string) {
  const [summary] = await db.select({
    charged: sql<number>`coalesce(sum(${aiRequests.charged}) filter (where ${aiRequests.state} = 'settled'), 0)`.mapWith(Number),
    pending: sql<boolean>`coalesce(bool_or(${aiRequests.state} = 'reserved'), false)`,
    since: sql`min(${aiRequests.acceptedAt})`.mapWith(aiRequests.acceptedAt),
  }).from(aiRequests).where(and(eq(aiRequests.accountId, accountId), eq(aiRequests.conversationId, conversationId)))
  return summary!
}

export function usagePage(db: Database, accountId: string, limit: number, position: { at: Date; id: string } | undefined) {
  return db.select().from(aiRequests).where(and(
    eq(aiRequests.accountId, accountId), isNotNull(aiRequests.finishedAt),
    position ? or(lt(aiRequests.finishedAt, position.at),
      and(eq(aiRequests.finishedAt, position.at), lt(aiRequests.id, position.id))) : undefined,
  )).orderBy(desc(aiRequests.finishedAt), desc(aiRequests.id)).limit(limit + 1)
}

export function paymentProfiles(db: Database, id: string) {
  return db.select({ status: subscriptions.status }).from(subscriptions).where(eq(subscriptions.accountId, id))
}
