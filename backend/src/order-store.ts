import { and, asc, desc, eq, gt, inArray, isNull, lte, ne, or } from 'drizzle-orm'
import type { Database, Transaction } from './db'
import { BusinessError } from './errors'
import type { Quote } from './payments'
import { orders, paymentEvents, planPeriods, products, quotes } from './schema'
import { pagePosition, type Page } from './pagination'

export async function activeQuotes(db: Database | Transaction, now: Date, productId?: string) {
  const rows = await db.selectDistinctOn([products.id], { product: products, quote: quotes })
    .from(products).innerJoin(quotes, eq(products.id, quotes.productId)).where(and(
      eq(products.active, true), lte(quotes.effectiveAt, now), productId ? eq(products.id, productId) : undefined,
    )).orderBy(products.id, desc(quotes.effectiveAt))
  return rows.map(({ product, quote }) => ({
    family: product.family, value: {
      quoteId: quote.id, productId: product.id, name: product.name, kind: product.kind,
      amount: quote.amount, currency: quote.currency, credits: quote.credits, validDays: quote.validDays,
    } satisfies Omit<Quote, 'channels'>,
  }))
}

export async function planSummary(db: Database, accountId: string, now: Date) {
  const rows = await db.select().from(planPeriods).where(and(eq(planPeriods.accountId, accountId),
    eq(planPeriods.status, 'granted'), gt(planPeriods.endsAt, now))).orderBy(asc(planPeriods.startsAt), planPeriods.orderId)
  return rows.map(({ name, startsAt, endsAt }) => ({ name, startsAt: startsAt.toISOString(), endsAt: endsAt.toISOString() }))
}

export function lastPeriod(tx: Transaction, accountId: string, family: string) {
  return tx.select().from(planPeriods).where(and(eq(planPeriods.accountId, accountId),
    eq(planPeriods.family, family), ne(planPeriods.status, 'revoked'))).orderBy(desc(planPeriods.endsAt)).limit(1)
}

export async function lockQuotedProduct(tx: Transaction, quoteId: string) {
  const [quote] = await tx.select().from(quotes).where(eq(quotes.id, quoteId))
  if (!quote) throw new BusinessError('quote_changed')
  await tx.select().from(products).where(eq(products.id, quote.productId)).for('share')
  return quote.productId
}

export async function orderByKey(tx: Transaction, accountId: string, key: string) {
  const [existing] = await tx.select().from(orders).where(and(eq(orders.accountId, accountId), eq(orders.checkoutKey, key)))
  return existing
}

export async function accountOrder(db: Database, accountId: string, id: string) {
  const [order] = await db.select().from(orders).where(and(eq(orders.id, id), eq(orders.accountId, accountId)))
  return order
}

export async function accountOrders(db: Database, accountId: string, query: Page) {
  const { limit, before } = pagePosition(query, orders)
  const rows = await db.select().from(orders).where(and(eq(orders.accountId, accountId), before))
    .orderBy(desc(orders.createdAt), desc(orders.id)).limit(limit + 1)
  return { rows, limit }
}

export function pendingEvents(db: Database) {
  return db.select().from(paymentEvents).where(isNull(paymentEvents.processedAt))
    .orderBy(paymentEvents.createdAt, paymentEvents.id).limit(100)
}

export function dueOrders(db: Database, now: Date) {
  return db.select({ id: orders.id }).from(orders).where(and(
    inArray(orders.status, ['pending_payment', 'closing', 'paid', 'refund_pending']),
    or(ne(orders.status, 'refund_pending'), and(ne(orders.channel, 'mbd'), ne(orders.channel, 'jinshuju'))),
    or(lte(orders.nextCheck, now), and(eq(orders.status, 'pending_payment'), lte(orders.expiresAt, now))),
  )).orderBy(orders.nextCheck, orders.id).limit(100)
}
