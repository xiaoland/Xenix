import { eq, sql } from 'drizzle-orm'
import Stripe from 'stripe'
import { z } from 'zod'
import type { Clock } from './clock'
import { grantCredits } from './wallet'
import { InvalidWebhook, type ExternalRefund, type Fact, type PaymentFact, type PaymentProvider, type RefundFact } from './payments'
import { BusinessError } from './errors'
import { lockAccount, lockActiveSession, type Account } from './accounts'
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
  const billing = { db, config, stripe }
  return { ...legacyCheckout(billing), provider: stripeOrders(billing) }
}

type StripeBilling = { db: Database; config: Config; stripe: Stripe }

function legacyCheckout({ db, config, stripe }: StripeBilling) {
  const returnUrl = config.BILLING_RETURN_URL!
  const topupPrice = config.STRIPE_TOPUP_PRICE!
  const subscriptionPrice = config.STRIPE_SUBSCRIPTION_PRICE!

  const findCustomer = async (accountId: string) => {
    const [record] = await db.select({ id: subscriptions.customerId }).from(subscriptions)
      .where(eq(subscriptions.accountId, accountId)).limit(1)
    return record?.id
  }

  async function checkout(account: Account & { email?: string }, kind: CheckoutKind, clock: Clock) {
    // A legacy checkout can still deliver a paid event after its browser has been closed.
    await db.transaction(async (tx) => {
      const now = await lockActiveSession(tx, account, clock)
      if (!now) throw new BusinessError('session_invalid')
      await tx.update(accounts).set({ legacyCheckoutAt: now }).where(eq(accounts.id, account.id))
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

  return { checkout, portal }
}

async function syncSubscription(billing: StripeBilling, id: string, invoice?: Stripe.Invoice) {
  const { db, stripe, config } = billing
  const subscriptionPrice = config.STRIPE_SUBSCRIPTION_PRICE!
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
    if (invoice && grantsSubscriptionCredits(invoice, subscriptionPrice)) {
      await grantCredits(tx, {
        accountId: accountId.data, credits: config.STRIPE_SUBSCRIPTION_CREDITS,
        sourceType: 'stripe', sourceRef: `stripe:invoice:${invoice.id}`, bucket: 'subscription',
      }, new Date())
    }
  })
}

function grantsSubscriptionCredits(invoice: Stripe.Invoice, subscriptionPrice: string) {
  return ['subscription_create', 'subscription_cycle'].some((reason) => reason === invoice.billing_reason)
    && invoice.lines.data.some((line) => line.pricing?.price_details?.price === subscriptionPrice)
}

async function grantLegacyTopup({ db, stripe, config }: StripeBilling, session: Stripe.Checkout.Session) {
  const topupPrice = config.STRIPE_TOPUP_PRICE!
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
}

function notifications(billing: StripeBilling) {
  const { config, stripe } = billing
  const webhookSecret = config.STRIPE_WEBHOOK_SECRET!

  return async function verifyNotification(payload: Buffer, headers: Headers) {
    let event: Stripe.Event
    try {
      event = stripe.webhooks.constructEvent(payload, headers.get('stripe-signature') ?? '', webhookSecret)
    } catch {
      throw new InvalidWebhook()
    }
    if (event.account) throw new InvalidWebhook()
    switch (event.type) {
      case 'refund.created':
      case 'refund.updated':
      case 'refund.failed':
        return { eventId: event.id, fact: refundFact(event.data.object) }
      case 'checkout.session.completed':
      case 'checkout.session.async_payment_succeeded':
      case 'checkout.session.expired': {
        const session = event.data.object
        if (session.metadata?.xenixOrderId) return { eventId: event.id, fact: paymentFact(session) }
        if (event.type !== 'checkout.session.expired') await grantLegacyTopup(billing, session)
        return
      }
      case 'invoice.paid': {
        const invoice = event.data.object
        const subscription = invoice.parent?.subscription_details?.subscription
        if (subscription) await syncSubscription(billing, typeof subscription === 'string' ? subscription : subscription.id, invoice)
        return
      }
      case 'customer.subscription.updated':
      case 'customer.subscription.deleted':
        await syncSubscription(billing, event.data.object.id)
    }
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


function stripeOrders(billing: StripeBilling): PaymentProvider {
  const { config, stripe } = billing
  const returnUrl = config.BILLING_RETURN_URL!
  // These operations use immutable Xenix orders. Legacy Price/Invoice events above retain their old delivery references.
  return {
    channel: 'stripe', merchant: 'stripe-direct', verifyNotification: notifications(billing),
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
}
