import { eq, sql } from 'drizzle-orm'
import Stripe from 'stripe'
import { z } from 'zod'
import { grantCredits, lockAccount, sessionIsActive, type Clock } from './wallet'
import { InvalidWebhook, type ExternalRefund, type Fact, type PaymentFact, type PaymentProvider, type RefundFact } from './payments'
import { BusinessError } from './http'
import type { Account } from './accounts'
import type { Config } from './config'
import type { Database } from './db'
import { accounts, subscriptions } from './schema'

export const checkoutKind = z.enum(['topup', 'subscription'])
export type CheckoutKind = z.infer<typeof checkoutKind>

export class BillingUnavailable extends Error {}

const accountIdSchema = z.uuid()

export function createBilling(db: Database, config: Config, client?: Stripe) {
  if (!config.STRIPE_SECRET_KEY) return
  const stripe = client ?? new Stripe(config.STRIPE_SECRET_KEY, { timeout: 10_000 })
  const returnUrl = config.BILLING_RETURN_URL!
  const topupPrice = config.STRIPE_TOPUP_PRICE!
  const subscriptionPrice = config.STRIPE_SUBSCRIPTION_PRICE!
  const webhookSecret = config.STRIPE_WEBHOOK_SECRET!

  const findCustomer = async (accountId: string) => {
    const [record] = await db.select({ id: subscriptions.customerId }).from(subscriptions)
      .where(eq(subscriptions.accountId, accountId)).limit(1)
    return record?.id
  }

  async function checkout(account: Account & { email?: string }, kind: CheckoutKind, clock: Clock) {
    // A legacy checkout can still deliver a paid event after its browser has been closed.
    await db.transaction(async (tx) => {
      const owner = await lockAccount(tx, account.id)
      if (owner?.status !== 'active' || !await sessionIsActive(tx, account.id, account.sessionId, clock())) {
        throw new BusinessError('session_invalid')
      }
      await tx.update(accounts).set({ legacyCheckoutAt: clock() }).where(eq(accounts.id, account.id))
    })
    const customer = await findCustomer(account.id)
    const metadata = { xenixAccountId: account.id }
    const session = await stripe.checkout.sessions.create({
      mode: kind === 'topup' ? 'payment' : 'subscription',
      line_items: [{ price: kind === 'topup' ? topupPrice : subscriptionPrice, quantity: 1 }],
      client_reference_id: account.id,
      metadata,
      ...(customer ? { customer } : { customer_email: account.email }),
      ...(kind === 'subscription' ? { subscription_data: { metadata } } : {}),
      success_url: returnUrl,
      cancel_url: returnUrl,
    })
    if (!session.url) throw new BillingUnavailable()
    return session.url
  }

  async function portal(accountId: string) {
    const customer = await findCustomer(accountId)
    if (!customer) return
    return (await stripe.billingPortal.sessions.create({ customer, return_url: returnUrl })).url
  }

  async function syncSubscription(id: string, invoice?: Stripe.Invoice) {
    // Fetch live subscription state so an older webhook cannot restore an expired entitlement.
    await db.transaction(async (tx) => {
      await tx.execute(sql`select pg_advisory_xact_lock(hashtextextended(${id}, 0))`)
      const subscription = await stripe.subscriptions.retrieve(id)
      const accountId = accountIdSchema.safeParse(subscription.metadata.xenixAccountId)
      if (!accountId.success) return
      const customerId = typeof subscription.customer === 'string' ? subscription.customer : subscription.customer.id
      const owner = await lockAccount(tx, accountId.data)
      const [previous] = await tx.select().from(subscriptions).where(eq(subscriptions.id, id))
      if (!owner || owner.status === 'merged' || (previous &&
          (previous.accountId !== accountId.data || previous.customerId !== customerId))) throw new InvalidWebhook()
      await tx.insert(subscriptions).values({
        id, accountId: accountId.data, customerId, status: subscription.status,
      }).onConflictDoUpdate({ target: subscriptions.id, set: { status: subscription.status } })
      if (
        invoice &&
        ['subscription_create', 'subscription_cycle'].some((reason) => reason === invoice.billing_reason) &&
        invoice.lines.data.some((line) => line.pricing?.price_details?.price === subscriptionPrice)
      ) {
        await grantCredits(tx, {
          accountId: accountId.data, credits: config.STRIPE_SUBSCRIPTION_CREDITS,
          sourceType: 'stripe', sourceRef: `stripe:invoice:${invoice.id}`, bucket: 'subscription',
        }, new Date())
      }
    })
  }

  async function verifyNotification(payload: Buffer, headers: Headers) {
    let event: Stripe.Event
    try {
      event = stripe.webhooks.constructEvent(payload, headers.get('stripe-signature') ?? '', webhookSecret)
    } catch {
      throw new InvalidWebhook()
    }
    if (event.account) throw new InvalidWebhook()
    if (event.type === 'refund.created' || event.type === 'refund.updated' || event.type === 'refund.failed') {
      return { eventId: event.id, fact: refundFact(event.data.object) }
    } else if (event.type === 'checkout.session.completed' || event.type === 'checkout.session.async_payment_succeeded'
        || event.type === 'checkout.session.expired') {
      const session = event.data.object
      if (session.metadata?.xenixOrderId) return { eventId: event.id, fact: paymentFact(session) }
      if (event.type === 'checkout.session.expired') return
      const accountId = accountIdSchema.safeParse(session.metadata?.xenixAccountId)
      if (!accountId.success || session.mode !== 'payment' || session.payment_status !== 'paid'
          || (session.client_reference_id && session.client_reference_id !== accountId.data)) return
      const lineItems = await stripe.checkout.sessions.listLineItems(session.id)
      const [line] = lineItems.data
      if (lineItems.has_more || lineItems.data.length !== 1 || line?.price?.id !== topupPrice || line.quantity !== 1) return
      await db.transaction((tx) => grantCredits(tx, {
        accountId: accountId.data, credits: config.STRIPE_TOPUP_CREDITS,
        sourceType: 'stripe', sourceRef: `stripe:checkout:${session.id}`, bucket: 'purchase',
      }, new Date()))
    } else if (event.type === 'invoice.paid') {
      const invoice = event.data.object
      const subscription = invoice.parent?.subscription_details?.subscription
      if (subscription) await syncSubscription(typeof subscription === 'string' ? subscription : subscription.id, invoice)
    } else if (event.type === 'customer.subscription.updated' || event.type === 'customer.subscription.deleted') {
      await syncSubscription(event.data.object.id)
    }
  }

  function paymentFact(session: Stripe.Checkout.Session): PaymentFact {
    const order = accountIdSchema.safeParse(session.metadata?.xenixOrderId)
    if (!order.success || session.mode !== 'payment' || !session.amount_total || !session.currency
        || session.client_reference_id !== order.data) throw new InvalidWebhook()
    const info = { kind: 'payment' as const, orderId: order.data, amount: session.amount_total, currency: session.currency.toUpperCase() }
    if (session.payment_status === 'paid') {
      const intent = session.payment_intent
      if (!intent) throw new InvalidWebhook()
      return { ...info, status: 'paid', transactionId: typeof intent === 'string' ? intent : intent.id }
    }
    if (session.status === 'expired') return { ...info, status: 'closed' }
    return { ...info, status: 'pending', providerId: session.id, action: session.url ? { type: 'redirect', url: session.url } : null }
  }

  function refundFact(row: Stripe.Refund): RefundFact | ExternalRefund {
    const order = accountIdSchema.safeParse(row.metadata?.xenixOrderId)
    const refund = accountIdSchema.safeParse(row.metadata?.xenixRefundId)
    const intent = row.payment_intent
    const transaction = intent ?? row.charge
    if (!transaction) throw new InvalidWebhook()
    const common: Omit<ExternalRefund, 'kind'> = {
      providerRefundId: row.id, amount: row.amount, currency: row.currency.toUpperCase(),
      transactionId: typeof transaction === 'string' ? transaction : transaction.id,
      status: row.status === 'succeeded' ? 'succeeded' : row.status === 'failed' || row.status === 'canceled' ? 'failed' : 'pending',
    }
    return order.success && refund.success && intent
      ? { ...common, kind: 'refund', orderId: order.data, refundId: refund.data }
      : { ...common, kind: 'external_refund' }
  }

  function linkedRefund(row?: Stripe.Refund) {
    const fact = row && refundFact(row)
    return fact?.kind === 'refund' ? fact : 'unknown' as const
  }

  // These operations use immutable Xenix orders. Legacy Price/Invoice events above retain their old delivery references.
  const provider: PaymentProvider = {
    channel: 'stripe', merchant: 'stripe-direct', verifyNotification,
    async createPayment(input) {
      const session = await stripe.checkout.sessions.create({
        mode: 'payment', client_reference_id: input.orderId, metadata: { xenixOrderId: input.orderId },
        line_items: [{ quantity: 1, price_data: { currency: input.currency.toLowerCase(), unit_amount: input.amount,
          product_data: { name: input.name } } }],
        success_url: returnUrl, cancel_url: returnUrl, expires_at: Math.floor(input.expiresAt.getTime() / 1000),
      }, { idempotencyKey: input.orderId }).catch(() => undefined)
      return session ? paymentFact(session) : 'unknown'
    },
    async queryPayment({ providerId }) {
      if (!providerId) return 'missing'
      const session = await stripe.checkout.sessions.retrieve(providerId).catch(() => undefined)
      return session ? paymentFact(session) : 'unknown'
    },
    async closePayment({ providerId }) {
      if (!providerId) return 'unknown'
      const session = await stripe.checkout.sessions.expire(providerId).catch(() => undefined)
      return session ? paymentFact(session) : 'unknown'
    },
    async createRefund(input) {
      const row = await stripe.refunds.create({
        payment_intent: input.transactionId, amount: input.amount,
        metadata: { xenixOrderId: input.orderId, xenixRefundId: input.refundId },
      }, { idempotencyKey: input.refundId }).catch(() => undefined)
      return linkedRefund(row)
    },
    async queryRefund({ providerRefundId, transactionId, refundId }) {
      if (providerRefundId) {
        const row = await stripe.refunds.retrieve(providerRefundId).catch(() => undefined)
        return linkedRefund(row)
      }
      const rows = await stripe.refunds.list({ payment_intent: transactionId, limit: 100 }).catch(() => undefined)
      if (!rows || rows.has_more) return 'unknown'
      const row = rows.data.find((item) => item.metadata?.xenixRefundId === refundId)
      return row ? linkedRefund(row) : 'missing'
    },
    async readReconciliation(date) {
      const gte = Date.parse(date) / 1000
      const created = { gte, lt: gte + 86400 }
      const facts: Fact[] = []
      for await (const item of stripe.checkout.sessions.list({ created, limit: 100 })) {
        if (item.metadata?.xenixOrderId && item.payment_status === 'paid') facts.push(paymentFact(item))
      }
      for await (const row of stripe.refunds.list({ created, limit: 100 })) {
        facts.push(refundFact(row))
      }
      return facts
    },
  }
  return { checkout, portal, provider }
}
