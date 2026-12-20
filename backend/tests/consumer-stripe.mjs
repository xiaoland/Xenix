import assert from 'node:assert/strict'
import { randomUUID } from 'node:crypto'
import Stripe from 'stripe'
import { sample } from './consumer-http.mjs'
import { localSecret, stripeCheckout, stripePortal } from './upstream-double.mjs'


export async function legacyStripe({ call, fake, legacy, wallet, logins }) {
  const post = (path, options) => call(path, { method: 'POST', ...options })
  const token = logins.legacySession.token
  const checkout = '/v1/billing/checkout'
  const portal = '/v1/billing/portal'
  const webhook = '/v1/billing/webhook'
  assert.equal((await post(checkout, { token, body: { kind: 'topup' }, ...sample('checkout', 'ok') })).url, stripeCheckout)
  assert.match(fake.stripeTraffic.at(-1).form, /customer=cus_old/)
  await post(checkout, { token, body: { kind: 'wrong' }, status: 400, code: 'invalid_request',
    ...sample('checkout', 'invalid_kind') })
  assert.equal((await post(portal, { token, ...sample('portal', 'ok') })).url, stripePortal)
  await post(portal, { token: logins.signedIn.token, status: 404, code: 'not_found', ...sample('portal', 'no_customer') })
  function event(type, object) {
    const body = JSON.stringify({ id: 'evt_fixture', type, data: { object } })
    return { body, headers: { 'stripe-signature': Stripe.webhooks.generateTestHeaderString({ payload: body, secret: localSecret }) } }
  }
  await post(webhook, { body: '{}', headers: { 'stripe-signature': 'invalid' }, status: 400, code: 'invalid_signature',
    ...sample('webhook', 'invalid_signature') })
  const endpoint = 'POST /v1/payments/webhooks/stripe'
  await post('/v1/payments/webhooks/stripe', { body: '{}', headers: { 'stripe-signature': 'invalid' }, status: 400,
    code: 'invalid_signature', sample: [endpoint, 'invalid_signature'] })
  await post('/v1/payments/webhooks/stripe', { ...event('checkout.session.completed', {
    id: 'cs_old', mode: 'payment', payment_status: 'paid', metadata: { xenixAccountId: legacy.accountId },
  }), sample: [endpoint, 'legacy'] })
  for (const checkoutId of ['cs_old', 'cs_new', 'cs_new']) {
    await post(webhook, { ...event('checkout.session.completed', {
      id: checkoutId, mode: 'payment', payment_status: 'paid', metadata: { xenixAccountId: legacy.accountId },
    }), ...(checkoutId === 'cs_old' ? sample('webhook', 'accepted') : {}) })
  }
  fake.subscribed.set('sub_new', { metadata: { xenixAccountId: legacy.accountId }, customer: 'cus_old', status: 'active' })
  for (let i = 0; i < 2; i++) await post(webhook, event('invoice.paid', {
    id: 'invoice_new', billing_reason: 'subscription_cycle', parent: { subscription_details: { subscription: 'sub_new' } },
    lines: { data: [{ pricing: { price_details: { price: 'price_subscription' } } }] },
  }))
  assert.deepEqual((await wallet(token)).buckets, { opening: 17, purchase: 20, subscription: 50, free: 0 })
}

export async function stripeOrders({ application, fake, call }) {
  const provider = application.commerce.providers.stripe
  const input = { orderId: randomUUID(), amount: 100, currency: 'CNY', name: '测试', expiresAt: new Date(Date.now() + 3600000) }
  const started = await provider.createPayment(input)
  assert.equal(started.action.type, 'redirect')
  assert.equal(fake.stripeTraffic.at(-1).key, input.orderId)
  const payment = fake.stripeSessions.get(started.providerId)
  payment.payment_status = 'paid'
  payment.payment_intent = 'pi_test'
  const paid = await provider.queryPayment(started)
  assert.equal(paid.transactionId, 'pi_test')
  const another = await provider.createPayment({ ...input, orderId: randomUUID() })
  assert.equal((await provider.closePayment(another)).status, 'closed')
  const refund = await provider.createRefund({ ...paid, refundId: randomUUID() })
  assert.equal(fake.stripeTraffic.at(-1).key, refund.refundId)
  fake.stripeRefunds.get(refund.providerRefundId).status = 'succeeded'
  const returned = await provider.queryRefund(refund)
  assert.equal(returned.status, 'succeeded')
  assert.deepEqual(await provider.readReconciliation('2026-01-01'), [paid, returned])
  const payload = JSON.stringify({ id: 'evt_model', type: 'checkout.session.completed', data: { object: payment } })
  const headers = new Headers({ 'stripe-signature': Stripe.webhooks.generateTestHeaderString({ payload, secret: localSecret }) })
  assert.deepEqual((await provider.verifyNotification(Buffer.from(payload), headers)).fact, paid)
  const external = JSON.stringify({ id: 'evt_external', type: 'refund.created',
    data: { object: { id: 're_external', currency: 'cny', amount: 50, status: 'succeeded', payment_intent: 'pi_test' } } })
  const signature = Stripe.webhooks.generateTestHeaderString({ payload: external, secret: localSecret })
  await call('/v1/payments/webhooks/stripe', { method: 'POST', body: external, headers: { 'stripe-signature': signature } })
}
