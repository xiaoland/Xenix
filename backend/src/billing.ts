import { eq, sql } from 'drizzle-orm'
import Stripe from 'stripe'
import { z } from 'zod'
import { grantCredits, type Account } from './accounts'
import type { Config } from './config'
import type { Database } from './db'
import { subscriptions } from './schema'

export const checkoutKind = z.enum(['topup', 'subscription'])
export type CheckoutKind = z.infer<typeof checkoutKind>

export class BillingUnavailable extends Error {}
export class InvalidWebhook extends Error {}

const accountIdSchema = z.uuid()

export function createBilling(db: Database, config: Config) {
  if (!config.STRIPE_SECRET_KEY) return
  const stripe = new Stripe(config.STRIPE_SECRET_KEY, { timeout: 10_000 })
  const returnUrl = config.BILLING_RETURN_URL!
  const topupPrice = config.STRIPE_TOPUP_PRICE!
  const subscriptionPrice = config.STRIPE_SUBSCRIPTION_PRICE!
  const webhookSecret = config.STRIPE_WEBHOOK_SECRET!

  const findCustomer = async (accountId: string) => {
    const [record] = await db.select({ id: subscriptions.customerId }).from(subscriptions)
      .where(eq(subscriptions.accountId, accountId)).limit(1)
    return record?.id
  }

  async function checkout(account: Account, kind: CheckoutKind) {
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
      await tx.insert(subscriptions).values({
        id, accountId: accountId.data, customerId, status: subscription.status,
      }).onConflictDoUpdate({ target: subscriptions.id, set: { status: subscription.status } })
      if (
        invoice &&
        ['subscription_create', 'subscription_cycle'].some((reason) => reason === invoice.billing_reason) &&
        invoice.lines.data.some((line) => line.pricing?.price_details?.price === subscriptionPrice)
      ) {
        await grantCredits(tx, accountId.data, config.STRIPE_SUBSCRIPTION_CREDITS, `stripe:invoice:${invoice.id}`, 'subscription')
      }
    })
  }

  async function webhook(payload: string, signature: string) {
    let event: Stripe.Event
    try {
      event = stripe.webhooks.constructEvent(payload, signature, webhookSecret)
    } catch {
      throw new InvalidWebhook()
    }
    if (event.type === 'checkout.session.completed' || event.type === 'checkout.session.async_payment_succeeded') {
      const session = event.data.object
      const accountId = accountIdSchema.safeParse(session.metadata?.xenixAccountId)
      if (!accountId.success || session.mode !== 'payment' || session.payment_status !== 'paid') return
      const lineItems = await stripe.checkout.sessions.listLineItems(session.id)
      if (!lineItems.data.some((line) => line.price?.id === topupPrice && line.quantity === 1)) return
      await db.transaction((tx) => grantCredits(tx, accountId.data, config.STRIPE_TOPUP_CREDITS, `stripe:checkout:${session.id}`, 'topup'))
    } else if (event.type === 'invoice.paid') {
      const invoice = event.data.object
      const subscription = invoice.parent?.subscription_details?.subscription
      if (subscription) await syncSubscription(typeof subscription === 'string' ? subscription : subscription.id, invoice)
    } else if (event.type === 'customer.subscription.updated' || event.type === 'customer.subscription.deleted') {
      await syncSubscription(event.data.object.id)
    }
  }

  return { checkout, portal, webhook }
}
