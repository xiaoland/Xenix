import { observeHttp } from './instrumentation'
import { Hono } from 'hono'
import { bodyLimit } from 'hono/body-limit'
import { checkoutRequest, conversationId, pageQuery, responseEventRequest } from '../contract'
import { createAuthRoutes } from './auth'
import { BillingUnavailable } from './billing'
import { InvalidWebhook } from './payments'
import type { Commerce } from './commerce'
import { commerceRoutes } from './commerce-http'
import { loopback } from './config'
import { createGateway } from './local-gateway'
import { BusinessError } from './errors'
import { requireAccount } from './session-http'
import { body, fail, requestFailures, validate, type ConnectionInfo, type Env } from './http'
import type { Clock } from './clock'
import { administration } from './operations'
import type { Services } from './app'

export function publicRoutes(api: Services, connectionInfo?: ConnectionInfo) {
  const { config, clock, billing, wechat, commerce } = api
  const app = new Hono<Env>()
  app.use('*', observeHttp('api'))
  const auth = createAuthRoutes(api.auth, config.TRUST_LOCAL_PROXY, connectionInfo)
  app.use('*', requestFailures(config, 'http.request'))
  app.use('*', async (c, next) => {
    c.header('Cache-Control', 'no-store')
    await next()
  })
  app.use('*', bodyLimit({ maxSize: 4 * 1024 * 1024, onError: (c) => fail(c, 'request_too_large') }))
  app.onError((err, c) => {
    if (err instanceof BusinessError) return fail(c, err.code)
    if (err instanceof InvalidWebhook) return fail(c, 'invalid_signature')
    if (err instanceof BillingUnavailable) return fail(c, 'billing_unavailable')
    return fail(c, 'service_unavailable')
  })
  app.notFound((c) => fail(c, 'not_found'))
  app.get('/healthz', async (c) => {
    await api.health()
    c.header('X-Xenix-Revision', config.XENIX_REVISION)
    return c.json({ status: 'ok' })
  })
  app.route('/v1', auth.publicRoutes)
  if (auth.controls || wechat) {
    app.use('/__dev/*', async (c, next) => {
      const origin = c.req.header('Origin')
      const browserOrigin = origin ? URL.parse(origin) : null
      const remote = connectionInfo?.(c).remote.address?.replace(/^::ffff:/, '')
      if (!loopback(new URL(c.req.url).hostname) || (remote && !loopback(remote))
          || (origin && (!browserOrigin || !loopback(browserOrigin.hostname)))) return fail(c, 'not_found')
      await next()
    })
    if (auth.controls) app.route('/__dev/auth', auth.controls)
  }
  const authorize = requireAccount(api.auth.identify)
  app.use('/v1/orders/*', authorize)
  commerceRoutes(app, commerce, config, wechat)
  administration(app, api.admin, config)
  billingWebhook(app, billing, commerce)

  // /v1 下的私有路由共享同一个会话检查，支付通知在上方独立验签。
  const authenticated = new Hono<Env>()
  authenticated.use('*', authorize)
  authenticated.post('/response-events', async c => {
    const input = await body(c, responseEventRequest)
    if (!input.success) return fail(c, 'invalid_request')
    await api.recordResponse(c.get('account'), input.data)
    return c.body(null, 204)
  })
  authenticated.route('/', auth.privateRoutes)
  authenticated.route('/', createGateway(api.ledger, config, clock))
  accountRoutes(authenticated, api.account)
  billingAccountRoutes(authenticated, billing, clock)
  app.route('/v1', authenticated)
  return app
}

function accountRoutes(app: Hono<Env>, account: Services['account']) {
  app.get('/me', async c => c.json(await account.profile(c.get('account'))))
  app.get('/wallet', async c => c.json(await account.balance(c.get('account').id)))
  app.get('/wallet/entries', async c => {
    const page = validate(c, pageQuery, c.req.query())
    if (!page.success) return fail(c, 'invalid_cursor')
    return c.json(await account.entries(c.get('account').id, page.data))
  })
  app.get('/usage/conversations/:id', async c => {
    const id = validate(c, conversationId, c.req.param('id'))
    if (!id.success) return fail(c, 'invalid_request')
    return c.json(await account.conversation(c.get('account').id, id.data))
  })
  app.get('/usage', async c => {
    const page = validate(c, pageQuery, c.req.query())
    if (!page.success) return fail(c, 'invalid_cursor')
    return c.json(await account.usage(c.get('account').id, page.data))
  })
}

type LegacyBilling = Services['billing']

function billingWebhook(app: Hono<Env>, billing: LegacyBilling, commerce: Pick<Commerce, 'accept'>) {
  app.post('/v1/billing/webhook', async (c) => {
    if (!billing) return fail(c, 'service_unavailable')
    const event = await billing.provider.verifyNotification(Buffer.from(await c.req.arrayBuffer()), c.req.raw.headers)
    if (event) await commerce.accept(billing.provider, event)
    return c.json({ received: true })
  })
}

function billingAccountRoutes(authenticated: Hono<Env>, billing: LegacyBilling, clock: Clock) {
  authenticated.post('/billing/checkout', async (c) => {
    if (!billing) return fail(c, 'billing_unavailable')
    const input = await body(c, checkoutRequest)
    if (!input.success) return fail(c, 'invalid_request')
    const url = await billing.checkout(c.get('account'), input.data.kind, clock)
    return c.json({ url })
  })
  authenticated.post('/billing/portal', async (c) => {
    const url = await billing?.portal(c.get('account').id)
    return url ? c.json({ url }) : fail(c, 'not_found')
  })
}
