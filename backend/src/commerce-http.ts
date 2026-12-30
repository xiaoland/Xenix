import type { Hono } from 'hono'
import { bind } from './contract-routes'
import { endpoints } from '../contract'
import type { Services } from './app'
import type { Config } from './config'
import { fail, jsonInput, validate, type Env } from './http'
import { trace } from './traces'
import { matchesSecret } from './accounts'
import { paidEvent } from './jinshuju'
import type { wechatDouble } from './wechat'

export function commerceRoutes(app: Hono<Env>, service: Services['commerce'], config: Config, wechat?: ReturnType<typeof wechatDouble>) {
  bind(app, 'GET /v1/catalog', () => service.catalog())
  bind(app, 'POST /v1/orders', async ({ body, headers }, c) => {
    const start = Date.now()
    const order = await service.create(c.get('account'), headers['idempotency-key'], body.quoteId, body.channel, c.req.header('X-Xenix-Notice'))
    trace(config, order.id, start, { stage: 'commerce.order', result: order.status })
    return order
  })
  bind(app, 'GET /v1/orders/{id}', ({ params }, c) => service.get(c.get('account').id, params.id))
  bind(app, 'POST /v1/orders/{id}/close', ({ params }, c) => service.close(c.get('account'), params.id))
  bind(app, 'GET /v1/orders', ({ query }, c) => service.list(c.get('account').id, query))
  if (wechat) bind(app, 'POST /__dev/payments/wechat', async ({ body }) => await wechat.control(body) ?? null)

  // The proxy restricts source addresses, strips the private URL parameter
  // and replaces any client-supplied copy of this header.
  app.post('/v1/payments/webhooks/jinshuju/paid', async c => {
    const store = service.jinshuju
    const key = config.JINSHUJU_PAID_WEBHOOK_KEY
    if (!store || !key) return fail(c, 'not_found')
    if (!matchesSecret(key, c.req.header('X-Jinshuju-Paid-Key') ?? '')) return fail(c, 'invalid_signature')
    const event = paidEvent(store, await jsonInput(c))
    if ('reason' in event) return fail(c, 'invalid_request', { reason: event.reason })
    await service.accept(store, event)
    return c.body(null, 204)
  })

  for (const channel of ['wechat', 'stripe'] as const) {
    const key = `POST /v1/payments/webhooks/${channel}` as const
    app.post(key.slice(5), async (c) => {
      const provider = service.providers[channel]
      if (!provider) return fail(c, 'not_found')
      const schema = endpoints[key]
      if (!validate(c, schema.headers, c.req.header()).success) return fail(c, 'invalid_signature')
      const event = await provider.verifyNotification(Buffer.from(await c.req.arrayBuffer()), c.req.raw.headers)
      if (event) await service.accept(provider, event)
      return channel === 'wechat' ? c.body(null, 204) : c.json({ received: true })
    })
  }
}
