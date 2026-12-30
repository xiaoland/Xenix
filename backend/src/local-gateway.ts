import { Hono } from 'hono'
import { requestId } from '../contract'
import { fail, type Env } from './http'
import type { Clock } from './clock'
import type { ModelConfig as Config } from './config'
import { inferenceRoutes } from './gateway'
import type { LedgerService } from './ledger-service'

export function createGateway(ledger: LedgerService, config: Config, clock: Clock) {
  const routes = new Hono<Env>()

  if (!config.LEDGER_SERVICE_SECRET) {
    routes.route('/', inferenceRoutes({
      config, clock,
      alreadyAccepted: (c, id) => ledger.alreadyAccepted(c.get('account').id, id),
      admit: (c, limits) => ledger.admitLocal(c.get('account'), limits),
      settle: ledger.settleLocal,
    }))
  }
  routes.get('/ai/requests/:requestId', async (c) => {
    const id = requestId.safeParse(c.req.param('requestId'))
    if (!id.success) return fail(c, 'not_found')
    c.header('X-Request-ID', id.data)
    const request = await ledger.status(c.get('account').id, id.data)
    return request ? c.json(request) : fail(c, 'not_found')
  })

  return routes
}
