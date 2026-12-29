import type { Hono } from 'hono'
import { matchesSecret } from './accounts'
import type { Commerce } from './commerce'
import type { Config } from './config'
import { bind } from './contract-routes'
import { fail, type Env } from './http'
import { adminService } from './admin-service'

export function administration(app: Hono<Env>, service: Commerce, config: Config) {
  app.use('/v1/admin/*', async (c, next) => {
    if (!config.ADMIN_TOKEN || !matchesSecret('Bearer ' + config.ADMIN_TOKEN, c.req.header('Authorization') ?? '')) {
      return fail(c, 'forbidden')
    }
    await next()
  })

  const admin = adminService(service, config)
  bind(app, 'PUT /v1/admin/catalog/products/{id}', ({ params, headers, body }) => admin.product(params.id, headers['idempotency-key'], body))
  bind(app, 'POST /v1/admin/catalog/products/{id}/quotes', ({ params, headers, body }) => admin.quote(params.id, headers['idempotency-key'], body))
  bind(app, 'POST /v1/admin/model-rates', ({ headers, body }) => admin.rate(headers['idempotency-key'], body))
  bind(app, 'POST /v1/admin/credit-grant-policies', ({ headers, body }) => admin.grantPolicy(headers['idempotency-key'], body))
  bind(app, 'POST /v1/admin/account-merges', ({ headers, body }) => admin.mergeAccounts(headers['idempotency-key'], body))
  bind(app, 'POST /v1/admin/orders/{id}/refunds', ({ params, headers, body }) => admin.refund(params.id, headers['idempotency-key'], body))
  bind(app, 'GET /v1/admin/reconciliation', ({ query }) => admin.issues(query))
  bind(app, 'POST /v1/admin/reconciliation', ({ headers, body }) => admin.reconcileDay(headers['idempotency-key'], body))
  bind(app, 'POST /v1/admin/reconciliation/{id}/retry', ({ params, headers, body }) => admin.retry(params.id, headers['idempotency-key'], body))
  bind(app, 'GET /v1/admin/audit', ({ query }) => admin.audit(query))
}
