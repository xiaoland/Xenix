import { and, desc, eq, isNotNull, lt, or } from 'drizzle-orm'
import { Hono } from 'hono'
import { bodyLimit } from 'hono/body-limit'
import type Stripe from 'stripe'
import { z } from 'zod'
import {
  checkoutRequest, pageQuery, type entriesResponse, type meResponse, type usageResponse, type walletResponse,
} from '../contract'
import { sessionAccount, verifiedEmail } from './accounts'
import { createAuthProviders } from './auth-providers'
import { createAuthRoutes } from './auth'
import { BillingUnavailable, createBilling } from './billing'
import { InvalidWebhook } from './payments'
import { Commerce, planSummary } from './commerce'
import { commerceRoutes } from './commerce-http'
import { wechatDouble } from './wechat'
import { loopback, type Config } from './config'
import type { Database } from './db'
import { createGateway, requestSummary } from './gateway'
import { body, BusinessError, fail, type ConnectionInfo, type Env } from './http'
import { accounts, aiRequests, creditLots, ledger, orders, subscriptions } from './schema'
import { currentRate, walletBalance, type Clock } from './wallet'

type Options = { clock?: Clock; connectionInfo?: ConnectionInfo; stripe?: Stripe }
const cursorId = z.uuid()
const cursorDate = z.iso.datetime({ precision: 3 })
const ledgerCursor = z.string().regex(/^[1-9]\d{0,18}$/).refine((value) => BigInt(value) <= 9_223_372_036_854_775_807n)
const encodeCursor = (cursor: string) => Buffer.from(cursor).toString('base64url')
function decodeCursor(cursor: string) {
  const value = Buffer.from(cursor, 'base64url').toString()
  return encodeCursor(value) === cursor ? value : ''
}

export function createApp(db: Database, config: Config, options: Options = {}) {
  const clock = options.clock ?? (() => new Date())
  const app = new Hono<Env>()
  const billing = createBilling(db, config, options.stripe)
  const wechat = config.WECHAT_PAY_PROVIDER === 'double' && process.env.NODE_ENV !== 'production'
    && config.NODE_ENV !== 'production' && loopback(config.HOST) ? wechatDouble(db, clock) : undefined
  const commerce = new Commerce(db, clock, { wechat: wechat?.provider, stripe: billing?.provider })
  const providers = createAuthProviders(config, clock)
  const auth = createAuthRoutes(db, config, providers, clock, options.connectionInfo)
  app.use('*', async (c, next) => {
    c.header('Cache-Control', 'no-store')
    await next()
  })
  app.use('*', bodyLimit({ maxSize: 4 * 1024 * 1024, onError: (c) => fail(c, 'request_too_large') }))
  app.onError((err, c) => {
    if (err instanceof BusinessError) return fail(c, err.code)
    if (err instanceof InvalidWebhook) return fail(c, 'invalid_signature')
    if (err instanceof BillingUnavailable) return fail(c, 'billing_unavailable')
    // Database and transport errors can embed raw input and must not be logged.
    console.error('Consumer API failed')
    return fail(c, 'service_unavailable')
  })
  app.notFound((c) => fail(c, 'not_found'))
  app.get('/healthz', async (c) => {
    await db.select({ migrated: accounts.legacyCheckoutAt }).from(orders)
      .innerJoin(accounts, eq(accounts.id, orders.accountId)).limit(0)
    return c.json({ status: 'ok' })
  })
  app.route('/v1', auth.publicRoutes)
  if (auth.controls || wechat) {
    app.use('/__dev/*', async (c, next) => {
      const origin = c.req.header('Origin')
      const browserOrigin = origin ? URL.parse(origin) : null
      const remote = options.connectionInfo?.(c).remote.address?.replace(/^::ffff:/, '')
      if (!loopback(new URL(c.req.url).hostname) || (remote && !loopback(remote))
          || (origin && (!browserOrigin || !loopback(browserOrigin.hostname)))) return fail(c, 'not_found')
      await next()
    })
    if (auth.controls) app.route('/__dev/auth', auth.controls)
  }
  commerceRoutes(app, commerce, config, wechat)
  app.post('/v1/billing/webhook', async (c) => {
    if (!billing) return fail(c, 'service_unavailable')
    const event = await billing.provider.verifyNotification(Buffer.from(await c.req.arrayBuffer()), c.req.raw.headers)
    if (event) await commerce.accept(billing.provider, event)
    return c.json({ received: true })
  })

  const authenticated = new Hono<Env>()
  authenticated.use('*', async (c, next) => {
    const account = await sessionAccount(db, clock(), c.req.header('Authorization'))
    if (!account) return fail(c, 'session_invalid')
    c.set('account', account)
    await next()
  })
  authenticated.route('/', auth.privateRoutes)
  authenticated.route('/', createGateway(db, config, clock))

  authenticated.get('/me', async (c) => {
    const { id } = c.get('account')
    const now = clock()
    const [email, balance, chatRate, embeddingRate, paymentProfiles, planPeriods] = await Promise.all([
      verifiedEmail(db, id), walletBalance(db, id, now),
      config.CHAT_MODEL ? currentRate(db, 'chat', now) : undefined,
      config.EMBEDDING_MODEL ? currentRate(db, 'embedding', now) : undefined,
      db.select({ status: subscriptions.status }).from(subscriptions).where(eq(subscriptions.accountId, id)),
      planSummary(db, id, now),
    ])
    return c.json({
      id, email: email ?? null, credits: balance.available,
      subscription: paymentProfiles.find(({ status }) => ['active', 'trialing'].includes(status))?.status ?? null,
      billing: Boolean(billing), billingPortal: Boolean(billing && paymentProfiles.length),
      entitlements: { byok: false }, planPeriods,
      chat: Boolean(chatRate),
      embeddingDimensions: embeddingRate ? config.EMBEDDING_DIMENSIONS! : null,
      embeddingProfile: embeddingRate ? config.EMBEDDING_PROFILE! : null,
    } satisfies z.output<typeof meResponse>)
  })
  authenticated.get('/wallet', async (c) => {
    const balance = await walletBalance(db, c.get('account').id, clock())
    return c.json(balance satisfies z.output<typeof walletResponse>)
  })
  authenticated.get('/wallet/entries', async (c) => {
    const query = pageQuery.safeParse(c.req.query())
    if (!query.success) return fail(c, 'invalid_cursor')
    const { cursor, limit = 50 } = query.data
    const position = cursor === undefined ? undefined : ledgerCursor.safeParse(decodeCursor(cursor))
    if (position && !position.success) return fail(c, 'invalid_cursor')
    const rows = await db.select({
      id: ledger.id, reference: ledger.reference, lotId: ledger.lotId, requestId: ledger.requestId,
      action: ledger.action, reason: ledger.reason, amount: ledger.amount, createdAt: ledger.createdAt,
      source: { type: creditLots.sourceType, reference: creditLots.sourceRef, bucket: creditLots.bucket },
    }).from(ledger).leftJoin(creditLots, eq(ledger.lotId, creditLots.id)).where(and(
      eq(ledger.accountId, c.get('account').id), position ? lt(ledger.id, BigInt(position.data)) : undefined,
    )).orderBy(desc(ledger.id)).limit(limit + 1)
    const items = rows.slice(0, limit).map(({ id, createdAt, ...entry }) => ({
      ...entry, id: id.toString(), createdAt: createdAt.toISOString(),
    }))
    return c.json({
      items, nextCursor: rows.length > limit ? encodeCursor(items.at(-1)!.id) : null,
    } satisfies z.output<typeof entriesResponse>)
  })
  authenticated.get('/usage', async (c) => {
    const query = pageQuery.safeParse(c.req.query())
    if (!query.success) return fail(c, 'invalid_cursor')
    const { cursor, limit = 50 } = query.data
    const [date, id, extra] = cursor === undefined ? [] : decodeCursor(cursor).split('~')
    const before = cursorDate.safeParse(date)
    const last = cursorId.safeParse(id)
    if (cursor !== undefined && (!before.success || !last.success || extra !== undefined)) return fail(c, 'invalid_cursor')
    const at = before.success ? new Date(before.data) : undefined
    const rows = await db.select().from(aiRequests).where(and(
      eq(aiRequests.accountId, c.get('account').id), isNotNull(aiRequests.finishedAt),
      at && last.success ? or(lt(aiRequests.finishedAt, at), and(eq(aiRequests.finishedAt, at), lt(aiRequests.id, last.data))) : undefined,
    )).orderBy(desc(aiRequests.finishedAt), desc(aiRequests.id)).limit(limit + 1)
    return c.json({
      items: rows.slice(0, limit).map(requestSummary),
      nextCursor: rows.length > limit ? encodeCursor(`${rows[limit - 1]!.finishedAt!.toISOString()}~${rows[limit - 1]!.id}`) : null,
    } satisfies z.output<typeof usageResponse>)
  })
  authenticated.post('/billing/checkout', async (c) => {
    if (!billing) return fail(c, 'billing_unavailable')
    const input = await body(c, checkoutRequest)
    if (!input.success) return fail(c, 'invalid_request')
    const accountId = c.get('account').id
    const email = await verifiedEmail(db, accountId)
    const url = await billing.checkout({ ...c.get('account'), email }, input.data.kind, clock)
    return c.json({ url })
  })
  authenticated.post('/billing/portal', async (c) => {
    const url = await billing?.portal(c.get('account').id)
    return url ? c.json({ url }) : fail(c, 'not_found')
  })
  app.route('/v1', authenticated)
  return Object.assign(app, { commerce })
}
