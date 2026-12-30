import { recordNotice } from './notice'
import { pageResult, type Page } from './pagination'
import {
  activeQuotes, accountOrder, accountOrders, orderByKey, lastPeriod, lockQuotedProduct, pendingEvents, dueOrders,
} from './order-store'
import { randomUUID } from 'node:crypto'
import { isDeepStrictEqual } from 'node:util'
import { and, eq, gte, isNull, lt } from 'drizzle-orm'
import { lockAccount, lockActiveSession, type Account } from './accounts'
import { advisoryLock, type Database, type Transaction } from './db'
import { BusinessError } from './errors'
import { formLink, type JinshujuStore } from './jinshuju'
import type { Channel, CheckoutChannel, Fact, OrderView, PaymentEvent, PaymentProvider, Quote, PaymentFact, RefundFact } from './payments'
import { sumCredits, unusedPrice } from './credits'
import { aiRequests, creditLots, discrepancies, orders, paymentEvents, planPeriods, refunds } from './schema'
import type { Clock } from './clock'
import { grantCredits, moveCredits } from './wallet'

type Order = typeof orders.$inferSelect
type Refund = typeof refunds.$inferSelect
type Scope = Pick<PaymentProvider, 'channel' | 'merchant'>
const byId = (id: string) => eq(orders.id, id)
const orderLot = (id: string) => and(eq(creditLots.sourceType, 'order'), eq(creditLots.sourceRef, id))
const day = 86400_000

export function orderView(order: Order, now: Date, store?: JinshujuStore): OrderView {
  const { id, status, quote, createdAt, expiresAt, action } = order
  const enabled = order.channel !== 'jinshuju' || (store?.accepting && order.providerId === store.forms.get(order.quoteId) &&
    order.merchant === store.merchant)
  return {
    id, status, quote, createdAt: createdAt.toISOString(), expiresAt: expiresAt.toISOString(),
    payment: enabled && status === 'pending_payment' && expiresAt > now && action?.type === 'qr' ? action : null,
  }
}

export function refundView({ id, orderId, status, amount, currency, createdAt }: Refund) {
  return { id, orderId, status, amount, currency, createdAt: createdAt.toISOString() }
}

export async function lockedOrder(tx: Transaction, id: string, caller?: { account: Account; clock: Clock }) {
  const [owner] = await tx.select({ id: orders.accountId }).from(orders).where(byId(id))
  if (!owner || (caller && caller.account.id !== owner.id)) throw new BusinessError('not_found')
  if (caller) {
    if (!await lockActiveSession(tx, caller.account, caller.clock)) throw new BusinessError('session_invalid')
  } else {
    await lockAccount(tx, owner.id)
  }
  const [order] = await tx.select().from(orders).where(byId(id))
  return order!
}

async function fulfill(tx: Transaction, order: Order, now: Date) {
  const { id, accountId, family, quote } = order
  const [previous] = family ? await lastPeriod(tx, accountId, family) : []
  // A failed refund must restore the exact old term. Defer sequencing until the outcome is final.
  if (previous?.status === 'frozen') return
  const startsAt = previous && previous.endsAt > now ? previous.endsAt : now
  const expiresAt = quote.validDays ? new Date(startsAt.getTime() + quote.validDays * day) : undefined
  if (family) await tx.insert(planPeriods).values({
    orderId: id, accountId, family, name: quote.name, startsAt, endsAt: expiresAt!, status: 'granted',
  })
  await grantCredits(tx, {
    accountId, bucket: family ? 'subscription' : 'purchase', credits: quote.credits,
    sourceType: 'order', sourceRef: id, startsAt, expiresAt,
  }, now)
  await tx.update(orders).set({ status: 'fulfilled', fulfilledAt: now }).where(byId(id))
}

export async function freezeRefund(tx: Transaction, id: string, clock: Clock, review?: 'reviewed-store') {
  const order = await lockedOrder(tx, id)
  const now = clock()
  if (order.status !== 'fulfilled') throw new BusinessError('state_conflict')
  // These storefronts have no programmatic refund. Only the audited offline review can freeze a lot.
  if ((order.channel === 'mbd' || order.channel === 'jinshuju') && review !== 'reviewed-store')
    throw new BusinessError('refund_ineligible')
  const [lot] = await tx.select().from(creditLots).where(orderLot(id))
  if (!lot || lot.accountId !== order.accountId || lot.granted !== order.quote.credits || lot.available <= 0
      || sumCredits(lot.available, lot.spent) !== lot.granted
      || (lot.expiresAt && lot.expiresAt <= now)) throw new BusinessError('refund_ineligible')
  if (lot.spent > 0) {
    if (order.channel !== 'jinshuju' || order.family) throw new BusinessError('refund_ineligible')
    // A precharge already sits in spent, but settlement may return it to the lot.
    const [unfinished] = await tx.select({ id: aiRequests.id }).from(aiRequests).where(and(
      eq(aiRequests.accountId, order.accountId), eq(aiRequests.state, 'reserved'))).limit(1)
    if (unfinished) throw new BusinessError('refund_ineligible')
  }
  const amount = unusedPrice(order.quote.amount, lot.available, lot.granted)
  if (!amount) throw new BusinessError('refund_ineligible')
  if (order.family) {
    const [last] = await lastPeriod(tx, order.accountId, order.family)
    if (last?.orderId !== id || last.status !== 'granted') throw new BusinessError('refund_ineligible')
    await tx.update(planPeriods).set({ status: 'frozen' }).where(eq(planPeriods.orderId, id))
  }
  const [refund] = await tx.insert(refunds).values({
    orderId: id, channel: order.channel, merchant: order.merchant, status: 'pending',
    amount, currency: order.quote.currency, createdAt: now,
  }).returning()
  await moveCredits(tx, lot, 'refund_freeze', refund!.id, now)
  await tx.update(orders).set({ status: 'refund_pending', nextCheck: now }).where(byId(id))
  return refundView(refund!)
}

function discrepanciesFor(tx: Transaction, { channel, merchant }: Scope, now: Date) {
  return async function openIssue(kind: string, reference: string, fact?: Fact) {
    await tx.insert(discrepancies).values({ channel, merchant, kind, reference, status: 'open', createdAt: now, fact })
      .onConflictDoUpdate({
        target: [discrepancies.channel, discrepancies.merchant, discrepancies.kind, discrepancies.reference],
        set: { status: 'open' },
      })
    return false
  }
}

function matchesOrder(order: Order | undefined, scope: Scope, fact: PaymentFact | RefundFact): order is Order {
  return Boolean(order && order.channel === scope.channel && order.merchant === scope.merchant
    && (fact.kind === 'refund' && order.channel === 'jinshuju' || order.quote.amount === fact.amount) && order.quote.currency === fact.currency)
}

async function claimExternalId(tx: Transaction, order: Order, externalId: string, refundId?: string) {
  const { channel, merchant } = order
  const scope = JSON.stringify([channel, merchant, refundId ? 'refund' : 'payment', externalId])
  await advisoryLock(tx, scope)
  const table = refundId ? refunds : orders
  const [existing] = await tx.select({ id: table.id }).from(table).where(and(eq(table.channel, channel),
    eq(table.merchant, merchant), eq(refundId ? refunds.providerRefundId : orders.transactionId, externalId)))
  return !existing || existing.id === (refundId ?? order.id)
}

// Called for verified callbacks, merchant lookups and bill rows. Never infer a terminal outcome from a timeout.
export async function applyFact(tx: Transaction, scope: Scope, fact: Fact, now: Date, expected?: { orderId: string; refundId?: string }) {
  const recordIssue = discrepanciesFor(tx, scope, now)
  if (fact.kind === 'external_refund') return recordIssue('external_refund', fact.providerRefundId, fact)
  const refundId = fact.kind === 'refund' ? fact.refundId : undefined
  const issue = (kind: string) => recordIssue(kind, refundId ?? fact.orderId, fact)
  if (expected && (expected.orderId !== fact.orderId ||
    expected.refundId !== refundId)) return issue('reference_mismatch')
  const [match] = await tx.select({ accountId: orders.accountId }).from(orders).where(byId(fact.orderId))
  if (!match) return issue('unknown_order')
  await lockAccount(tx, match.accountId)
  const [order] = await tx.select().from(orders).where(byId(fact.orderId))
  if (!matchesOrder(order, scope, fact)) return issue('payment_mismatch')
  const state = { order, now, issue }
  return fact.kind === 'payment' ? applyPayment(tx, state, fact) : applyRefund(tx, state, fact)
}

type OrderUpdate = { order: Order; now: Date; issue: (kind: string) => Promise<boolean> }

async function applyPayment(tx: Transaction, { order, now, issue }: OrderUpdate, fact: PaymentFact) {
  const open = order.status === 'pending_payment' || order.status === 'closing'
  if (fact.status === 'paid') {
    const hosted = order.channel === 'jinshuju'
    if (hosted && (!order.providerId || fact.sourceForm !== order.providerId)) return issue('provider_id_mismatch')
    if (order.transactionId === fact.transactionId) return true
    // Closing the local checkout cannot retract a hosted form already opened by a buyer.
    if (!(open || (hosted && order.status === 'closed')) || !await claimExternalId(tx, order, fact.transactionId))
      return issue('payment_conflict')
    const [paid] = await tx.update(orders).set({
      status: 'paid', transactionId: fact.transactionId, paidAt: now, action: null, nextCheck: now,
    }).where(byId(order.id)).returning()
    if (hosted) await fulfill(tx, paid!, now)
  } else if (fact.status === 'closed') {
    if (order.transactionId) return issue('close_after_payment')
    if (open) await tx.update(orders).set({ status: 'closed', action: null }).where(byId(order.id))
  } else if (order.status === 'pending_payment') {
    if (order.providerId && order.providerId !== fact.providerId) return issue('provider_id_mismatch')
    await tx.update(orders).set({ providerId: fact.providerId, action: fact.action ?? order.action }).where(byId(order.id))
  }
  return true
}

async function applyRefund(tx: Transaction, { order, now, issue }: OrderUpdate, fact: RefundFact) {
  const [record] = await tx.select().from(refunds).where(eq(refunds.id, fact.refundId))
  if (!record || record.orderId !== order.id || order.transactionId !== fact.transactionId
      || record.amount !== fact.amount || record.currency !== fact.currency
      || (record.providerRefundId && record.providerRefundId !== fact.providerRefundId)) return issue('refund_mismatch')
  if (record.status !== 'pending') {
    if (fact.status === 'pending' || fact.status === record.status) return true
    return issue('refund_conflict')
  }
  if (fact.status === 'abnormal' || order.status !== 'refund_pending'
      || !await claimExternalId(tx, order, fact.providerRefundId, record.id)) return issue('refund_conflict')
  if (fact.status !== 'pending' && !await settleRefund(tx, { order, now, issue }, record.id, fact.status === 'succeeded')) {
    return false
  }
  await tx.update(refunds).set({
    providerRefundId: fact.providerRefundId, status: fact.status, finishedAt: fact.status === 'pending' ? null : now,
  }).where(eq(refunds.id, record.id))
  return true
}

async function settleRefund(tx: Transaction, { order, now, issue }: OrderUpdate, refundId: string, success: boolean) {
  const [lot] = await tx.select().from(creditLots).where(orderLot(order.id))
  if (!lot || lot.accountId !== order.accountId || lot.frozen <= 0 || sumCredits(lot.frozen, lot.spent) !== order.quote.credits) return issue('frozen_mismatch')
  await moveCredits(tx, lot, success ? 'refund_revoke' : 'refund_release', refundId, now)
  if (order.family) await tx.update(planPeriods).set({ status: success ? 'revoked' : 'granted' })
    .where(eq(planPeriods.orderId, order.id))
  await tx.update(orders).set({ status: success ? 'refunded' : 'fulfilled' }).where(byId(order.id))
  return true
}

// Keep the supported products and display order together. A new channel must declare its coverage.
const offers = {
  jinshuju: ['pack'], mbd: ['pack'], wechat: ['pack', 'plan'],
} satisfies Record<CheckoutChannel, Quote['kind'][]>
const checkoutMethods = Object.keys(offers) as CheckoutChannel[]
function supports(channel: CheckoutChannel, value: Pick<Quote, 'kind'>) {
  return offers[channel].some(kind => kind === value.kind)
}

export class Commerce {
  constructor(readonly db: Database, readonly clock: Clock, readonly providers: Partial<Record<Channel, PaymentProvider>>,
    readonly jinshuju?: JinshujuStore) {}

  private checkout(channel: CheckoutChannel, quoteId: string) {
    if (channel === 'jinshuju') {
      const form = this.jinshuju?.forms.get(quoteId)
      if (form && this.jinshuju?.accepting) return { merchant: this.jinshuju.merchant, form }
      return
    }
    const provider = this.providers[channel]
    if (!provider || (provider.quoteId && provider.quoteId !== quoteId)) return
    return { merchant: provider.merchant, form: undefined }
  }

  async catalog() {
    const items: Quote[] = []
    for (const { value } of await activeQuotes(this.db, this.clock())) {
      const channels = checkoutMethods.filter(channel => supports(channel, value) && this.checkout(channel, value.quoteId))
      if (channels.length) items.push({ ...value, channels })
    }
    if (this.jinshuju?.accepting) items.sort((a, b) => a.amount - b.amount)
    return { items }
  }

  async list(accountId: string, query: Page) {
    const { rows, limit } = await accountOrders(this.db, accountId, query)
    const now = this.clock()
    return pageResult(rows, limit, row => orderView(row, now, this.jinshuju))
  }

  async create(account: Account, key: string, quoteId: string, channel: CheckoutChannel, notice?: string) {
    const order = await this.db.transaction(async (tx) => {
      if (!await lockActiveSession(tx, account, this.clock)) {
        throw new BusinessError('session_invalid')
      }
      const existing = await orderByKey(tx, account.id, key)
      if (existing) {
        if (existing.quoteId !== quoteId || existing.channel !== channel) throw new BusinessError('idempotency_conflict')
        return existing
      }
      const provider = this.checkout(channel, quoteId)
      if (!provider) throw new BusinessError('channel_unavailable')
      const { form } = provider
      const productId = await lockQuotedProduct(tx, quoteId)
      const now = this.clock()
      const [active] = await activeQuotes(tx, now, productId)
      if (active?.value.quoteId !== quoteId || !supports(channel, active.value)) throw new BusinessError('quote_changed')
      const expiresAt = new Date(now.getTime() + 30 * 60_000)
      // The hosted form has no remote order creation step. Persist its link and binding atomically.
      const id = randomUUID()
      const [row] = await tx.insert(orders).values({
        id, accountId: account.id, checkoutKey: key, quoteId, quote: { ...active.value, channels: [channel] }, family: active.family,
        status: 'pending_payment', channel, merchant: provider.merchant,
        createdAt: now, expiresAt, nextCheck: form ? expiresAt : now,
        ...(form && { providerId: form, action: formLink(form, id) }),
      }).returning()
      await recordNotice(tx, 'order', id, account.id, now, notice)
      return row!
    })
    if (order.status === 'pending_payment' && !order.action) await this.advance(order.id)
    return this.get(account.id, order.id)
  }

  async get(accountId: string, id: string) {
    const order = await accountOrder(this.db, accountId, id)
    if (!order) throw new BusinessError('not_found')
    return orderView(order, this.clock(), this.jinshuju)
  }

  async close(account: Account, id: string) {
    await this.db.transaction(async (tx) => {
      const order = await lockedOrder(tx, id, { account, clock: this.clock })
      if (order.status === 'pending_payment') {
        await tx.update(orders).set({ status: 'closing', action: null, nextCheck: this.clock() }).where(byId(id))
      } else if (!['closing', 'closed'].includes(order.status)) throw new BusinessError('order_state_conflict')
    })
    await this.advance(id)
    return this.get(account.id, id)
  }

  async accept(provider: Scope, { eventId, fact }: PaymentEvent) {
    const { channel, merchant } = provider
    await this.db.transaction(async (tx) => {
      const [inserted] = await tx.insert(paymentEvents).values({ channel, merchant, eventId, fact, createdAt: this.clock() })
        .onConflictDoNothing().returning({ id: paymentEvents.id })
      if (!inserted) {
        const [existing] = await tx.select().from(paymentEvents).where(and(eq(paymentEvents.channel, channel),
          eq(paymentEvents.merchant, merchant), eq(paymentEvents.eventId, eventId)))
        if (!isDeepStrictEqual(existing!.fact, fact)) {
          await discrepanciesFor(tx, provider, this.clock())('event_conflict', eventId, fact)
        }
      } else if (channel === 'jinshuju') {
        // Commit the event and the credit lot together before acknowledging delivery.
        await applyFact(tx, provider, fact, this.clock())
        await tx.update(paymentEvents).set({ processedAt: this.clock() }).where(eq(paymentEvents.id, inserted.id))
      }
    })
  }

  async advance(id: string, expectedRefundId?: string) {
    const order = await this.db.transaction(async (tx) => {
      const row = await lockedOrder(tx, id)
      const now = this.clock()
      const status = row.status === 'pending_payment' && row.expiresAt <= now ? 'closing' : row.status
      if (!['pending_payment', 'closing', 'paid', 'refund_pending'].includes(status)) return
      if (row.channel === 'jinshuju' && status !== 'paid') {
        if (status === 'closing') await tx.update(orders).set({ status: 'closed', action: null }).where(byId(id))
        return
      }
      const delay = this.providers[row.channel]?.checkIntervalMs ?? 2000
      await tx.update(orders).set({ status, nextCheck: new Date(now.getTime() + delay),
        action: status === 'closing' ? null : row.action }).where(byId(id))
      if (status === 'paid') return fulfill(tx, row, now)
      return { ...row, status }
    })
    if (!order) return
    const provider = this.providers[order.channel]
    if (!provider || order.merchant !== provider.merchant) return
    if (order.status === 'refund_pending') {
      const [record] = await this.db.select().from(refunds).where(and(eq(refunds.orderId, id), eq(refunds.status, 'pending')))
      if (!record || (expectedRefundId && record.id !== expectedRefundId)) return
      const input = { orderId: id, transactionId: order.transactionId!, refundId: record.id,
        amount: record.amount, currency: record.currency }
      const seen = await provider.queryRefund({ ...input, providerRefundId: record.providerRefundId })
      const result = seen === 'missing' && !record.providerRefundId ? await provider.createRefund(input) : seen
      if (typeof result !== 'string') await this.db.transaction((tx) => applyFact(tx, provider, result, this.clock(), input))
      return
    }
    const input = { ...order.quote, orderId: id, providerId: order.providerId, expiresAt: order.expiresAt }
    let result = await provider.queryPayment(input)
    if (result === 'unknown') return
    if (order.status === 'closing' && (result === 'missing' || result.status === 'pending')) {
      result = await provider.closePayment(input)
    } else if (result === 'missing' && !order.providerId) {
      result = await provider.createPayment(input)
    }
    if (typeof result === 'string') return
    const fact = result
    await this.db.transaction((tx) => applyFact(tx, provider, fact, this.clock(), input))
    if (fact.status === 'paid') await this.deliver(id)
  }

  private async deliver(id: string) {
    await this.db.transaction(async (tx) => {
      const row = await lockedOrder(tx, id)
      if (row.status === 'paid') await fulfill(tx, row, this.clock())
    })
  }

  async recover() {
    for (const event of await pendingEvents(this.db)) {
      await this.db.transaction(async (tx) => {
        const [claimed] = await tx.update(paymentEvents).set({ processedAt: this.clock() }).where(and(
          eq(paymentEvents.id, event.id), isNull(paymentEvents.processedAt))).returning({ id: paymentEvents.id })
        if (claimed) await applyFact(tx, event, event.fact, this.clock())
      })
    }
    const now = this.clock()
    for (const { id } of await dueOrders(this.db, now)) await this.advance(id)
  }
}

export type Issue = typeof discrepancies.$inferSelect

async function delivered(tx: Transaction, order: Order) {
  if (!order.fulfilledAt) return false
  const [lot] = await tx.select().from(creditLots).where(orderLot(order.id))
  if (!lot || lot.accountId !== order.accountId || lot.granted !== order.quote.credits) return false
  if (order.status === 'refund_pending' && sumCredits(lot.frozen, lot.spent) !== lot.granted) return false
  if (order.status === 'refunded' && sumCredits(lot.expired, lot.spent) !== lot.granted) return false
  if (!order.family) return true
  const [term] = await tx.select().from(planPeriods).where(eq(planPeriods.orderId, order.id))
  const state = order.status === 'refunded' ? 'revoked' : order.status === 'refund_pending' ? 'frozen' : 'granted'
  return term?.status === state && term.accountId === order.accountId && term.family === order.family
    && term.startsAt.getTime() === lot.startsAt.getTime() && term.endsAt.getTime() === lot.expiresAt?.getTime()
}

export async function reconcile(tx: Transaction, provider: PaymentProvider, date: string, facts: Fact[], now: Date) {
  const { channel, merchant } = provider
  const start = new Date(date)
  const end = new Date(start.getTime() + day)
  const seen = new Set<string>()
  const issue = discrepanciesFor(tx, provider, now)
  for (const fact of facts) {
    if (fact.kind === 'external_refund') {
      await issue('external_refund', fact.providerRefundId, fact)
      continue
    }
    const reference = fact.kind === 'payment' ? fact.orderId : fact.refundId
    seen.add(fact.kind + reference)
    const [order] = await tx.select().from(orders).where(byId(fact.orderId))
    if (!matchesOrder(order, provider, fact)) {
      await issue('bill_mismatch', reference, fact)
      continue
    }
    if (!await billDelivered(tx, order, fact)) await issue(fact.kind + '_delivery', reference, fact)
  }
  // Also check the reverse direction. Local recognition may occur on a different day from the bill.
  const paid = await tx.select().from(orders).where(and(eq(orders.channel, channel), eq(orders.merchant, merchant),
    gte(orders.paidAt, start), lt(orders.paidAt, end)))
  for (const row of paid) {
    if (!seen.has('payment' + row.id)) await issue('missing_payment_bill', row.id)
  }
  const returned = await tx.select().from(refunds).where(and(eq(refunds.channel, channel), eq(refunds.merchant, merchant),
    eq(refunds.status, 'succeeded'), gte(refunds.finishedAt, start), lt(refunds.finishedAt, end)))
  for (const row of returned) {
    if (!seen.has('refund' + row.id)) await issue('missing_refund_bill', row.id)
  }
}

async function billDelivered(tx: Transaction, order: Order, fact: PaymentFact | RefundFact) {
  if (fact.kind === 'payment') {
    return fact.status === 'paid' && order.transactionId === fact.transactionId && await delivered(tx, order)
  }
  const [record] = await tx.select().from(refunds).where(eq(refunds.id, fact.refundId))
  return record && record.orderId === order.id && order.transactionId === fact.transactionId
    && record.providerRefundId === fact.providerRefundId && record.status === fact.status && await delivered(tx, order)
}

// Only replay a verified bill against the original references. Contradictory terminal facts require review.
export async function retryIssue(tx: Transaction, item: Issue, now: Date) {
  const fact = item.fact
  if (item.status === 'resolved' || !fact || fact.kind === 'external_refund'
      || !['payment_delivery', 'refund_delivery'].includes(item.kind)) return item
  if (!await applyFact(tx, item, fact, now)) return item
  const [order] = await tx.select().from(orders).where(byId(fact.orderId))
  if (order!.status === 'paid') await fulfill(tx, order!, now)
  const [current] = await tx.select().from(orders).where(byId(fact.orderId))
  if (!await delivered(tx, current!)) return item
  const [resolved] = await tx.update(discrepancies).set({ status: 'resolved' }).where(eq(discrepancies.id, item.id)).returning()
  return resolved!
}
