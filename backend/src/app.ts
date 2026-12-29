import { eq } from 'drizzle-orm'
import { Hono } from 'hono'
import { bodyLimit } from 'hono/body-limit'
import type Stripe from 'stripe'
import { takeCall } from './budget'
import { checkoutRequest } from '../contract'
import { accountQueries } from './account-queries'
import { verifiedEmail } from './accounts'
import { createAuthProviders } from './auth-providers'
import { createAuthRoutes } from './auth'
import { BillingUnavailable, createBilling } from './billing'
import { InvalidWebhook } from './payments'
import { Commerce } from './commerce'
import { jinshujuStore } from './jinshuju'
import { mbdProvider } from './mbd'
import { commerceRoutes } from './commerce-http'
import { wechatDouble } from './wechat'
import { loopback, type Config } from './config'
import type { Database } from './db'
import { createGateway } from './local-gateway'
import { BusinessError } from './errors'
import { requireAccount } from './session-http'
import { body, fail, type ConnectionInfo, type Env } from './http'
import { accounts, orders } from './schema'
import type { Clock } from './clock'

type Options = { clock?: Clock; connectionInfo?: ConnectionInfo; stripe?: Stripe; mbdFetch?: typeof fetch }

export function createApp(db: Database, config: Config, options: Options = {}) {
  const clock = options.clock ?? (() => new Date())
  const app = new Hono<Env>()
  const billing = createBilling(db, config, options.stripe)
  const wechat = config.WECHAT_PAY_PROVIDER === 'double' && process.env.NODE_ENV !== 'production'
    && config.NODE_ENV !== 'production' && loopback(config.HOST) ? wechatDouble(db, clock) : undefined
  const commerce = new Commerce(db, clock, {
    wechat: wechat?.provider, stripe: billing?.provider, mbd: mbdProvider(config, () => takeCall(db, 'mbd', config.MBD_DAILY_LIMIT, clock()), options.mbdFetch),
  }, jinshujuStore(config))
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
    c.header('X-Xenix-Revision', config.XENIX_REVISION)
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
  billingWebhook(app, billing, commerce)

  // /v1 下的私有路由共享同一个会话检查，支付通知在上方独立验签。
  const authenticated = new Hono<Env>()
  authenticated.use('*', requireAccount(db, clock))
  authenticated.route('/', auth.privateRoutes)
  authenticated.route('/', createGateway(db, config, clock))
  authenticated.route('/', accountQueries(db, config, clock, Boolean(billing)))
  billingAccountRoutes(authenticated, billing, db, clock)
  app.route('/v1', authenticated)
  return Object.assign(app, { commerce })
}


type LegacyBilling = ReturnType<typeof createBilling>

function billingWebhook(app: Hono<Env>, billing: LegacyBilling, commerce: Commerce) {
  app.post('/v1/billing/webhook', async (c) => {
    if (!billing) return fail(c, 'service_unavailable')
    const event = await billing.provider.verifyNotification(Buffer.from(await c.req.arrayBuffer()), c.req.raw.headers)
    if (event) await commerce.accept(billing.provider, event)
    return c.json({ received: true })
  })
}

function billingAccountRoutes(authenticated: Hono<Env>, billing: LegacyBilling, db: Database, clock: Clock) {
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
}
