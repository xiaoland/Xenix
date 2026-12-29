import { randomUUID } from 'node:crypto'
import { isDeepStrictEqual } from 'node:util'
import { and, asc, desc, eq, gt, isNull, lte, or } from 'drizzle-orm'
import type { Database, Transaction } from './db'
import { aiRequests, creditGrantPolicies, creditLots, ledger, modelRates, walletCommands, wallets } from './schema'

type WalletCommand = typeof walletCommands.$inferInsert
export class WalletCommandConflict extends Error {}

export async function command(tx: Transaction, input: WalletCommand) {
  const [existing] = await tx.select().from(walletCommands).where(and(
    eq(walletCommands.accountId, input.accountId), eq(walletCommands.kind, input.kind),
    eq(walletCommands.reference, input.reference),
  ))
  if (existing) {
    if (!isDeepStrictEqual(existing.parameters, input.parameters)) throw new WalletCommandConflict()
    return existing
  }
  const [created] = await tx.insert(walletCommands).values(input).returning()
  return created!
}

type Entry = Omit<typeof ledger.$inferInsert, 'reference' | 'id' | 'reason'>
export async function post(tx: Transaction, entry: Entry & { action: NonNullable<Entry['action']> }) {
  await tx.insert(ledger).values({ ...entry, reference: randomUUID(), reason: entry.action })
}

function activeLots(accountId: string, now: Date) {
  return and(eq(creditLots.accountId, accountId), gt(creditLots.available, 0), lte(creditLots.startsAt, now),
    or(isNull(creditLots.expiresAt), gt(creditLots.expiresAt, now)))
}

// Account mutations take the account lock before using this order for repayment or reservation.
export function spendableLots(tx: Transaction, accountId: string, now: Date) {
  return tx.select().from(creditLots).where(activeLots(accountId, now))
    .orderBy(asc(creditLots.expiresAt), asc(creditLots.createdAt), asc(creditLots.id))
}

export function balanceLots(db: Database, accountId: string, now: Date) {
  return db.select({
    debt: wallets.debt, bucket: creditLots.bucket, available: creditLots.available, expiresAt: creditLots.expiresAt,
  }).from(wallets).leftJoin(creditLots, and(eq(creditLots.accountId, wallets.accountId), activeLots(accountId, now)))
    .where(eq(wallets.accountId, accountId)).orderBy(asc(creditLots.expiresAt))
}

export function expiredLots(db: Database, now: Date) {
  return db.select({ id: creditLots.id, accountId: creditLots.accountId }).from(creditLots)
    .where(and(lte(creditLots.expiresAt, now), gt(creditLots.available, 0)))
    .orderBy(asc(creditLots.expiresAt)).limit(100)
}

export async function signupPolicy(tx: Transaction, now: Date) {
  const [policy] = await tx.select().from(creditGrantPolicies)
    .where(and(eq(creditGrantPolicies.plan, 'signup'), lte(creditGrantPolicies.effectiveAt, now)))
    .orderBy(desc(creditGrantPolicies.effectiveAt)).limit(1)
  return policy
}

export async function currentRate(db: Database | Transaction, operation: typeof aiRequests.$inferSelect.operation, now: Date) {
  const [rate] = await db.select().from(modelRates).where(and(
    eq(modelRates.operation, operation), eq(modelRates.model, operation), lte(modelRates.effectiveAt, now),
  )).orderBy(desc(modelRates.effectiveAt)).limit(1)
  return rate
}
