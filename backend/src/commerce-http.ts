import { and, desc, eq } from 'drizzle-orm'
import type { Hono } from 'hono'
import { bind, pagePosition, pageResult } from './contract-routes'
import { endpoints } from '../contract'
import { sessionAccount } from './accounts'
import { administration } from './operations'
import { Commerce, orderView } from './commerce'
import type { Config } from './config'
import { fail, type Env } from './http'
import { orders } from './schema'
import type { wechatDouble } from './wechat'

export function commerceRoutes(app: Hono<Env>, service: Commerce, config: Config, wechat?: ReturnType<typeof wechatDouble>) {
  const { db, clock } = service
  bind(app, 'GET /v1/catalog', () => service.catalog())
  app.use('/v1/orders/*', async (c, next) => {
    const account = await sessionAccount(db, clock(), c.req.header('Authorization'))
    if (!account) return fail(c, 'session_invalid')
    c.set('account', account)
    await next()
  })
  bind(app, 'POST /v1/orders', ({ body, headers }, c) =>
    service.create(c.get('account'), headers['idempotency-key'], body.quoteId, body.channel))
  bind(app, 'GET /v1/orders/{id}', ({ params }, c) => service.get(c.get('account').id, params.id))
  bind(app, 'POST /v1/orders/{id}/close', ({ params }, c) => service.close(c.get('account'), params.id))
  bind(app, 'GET /v1/orders', async ({ query }, c) => {
    const { limit, before } = pagePosition(query, orders)
    const rows = await db.select().from(orders).where(and(eq(orders.accountId, c.get('account').id), before))
      .orderBy(desc(orders.createdAt), desc(orders.id)).limit(limit + 1)
    const now = clock()
    return pageResult(rows, limit, (row) => orderView(row, now))
  })
  if (wechat) bind(app, 'POST /__dev/payments/wechat', async ({ body }) => await wechat.control(body) ?? null)

  for (const channel of ['wechat', 'stripe'] as const) {
    const key = `POST /v1/payments/webhooks/${channel}` as const
    app.post(key.slice(5), async (c) => {
      const provider = service.providers[channel]
      if (!provider) return fail(c, 'not_found')
      const schema = endpoints[key]
      if (!schema.headers.safeParse(c.req.header()).success) return fail(c, 'invalid_signature')
      const event = await provider.verifyNotification(Buffer.from(await c.req.arrayBuffer()), c.req.raw.headers)
      if (event) await service.accept(provider, event)
      return channel === 'wechat' ? c.body(null, 204) : c.json({ received: true })
    })
  }
  administration(app, service, config)
}
