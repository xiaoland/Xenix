import { Hono } from 'hono'
import { requestId } from '../contract'
import { fail, type Env } from './http'
import type { Clock } from './clock'
import type { Database } from './db'
import type { ModelConfig as Config } from './config'
import { inferenceRoutes, type Gateway, type Settlement, type Reservation } from './gateway'
import { finish, recordUsage, reserve } from './wallet'
import { acceptedRequest, requestSummary } from './request-store'

export function createGateway(db: Database, config: Config, clock: Clock) {
  const routes = new Hono<Env>()

  if (!config.LEDGER_SERVICE_SECRET) {
    const gateway: Gateway = {
      config, clock,
      async alreadyAccepted(c, id) { return Boolean(await acceptedRequest(db, c.get('account').id, id)) },
      admit(c, input) {
        const account = c.get('account')
        return reserve(db, {
          ...input, accountId: account.id, sessionId: account.sessionId,
          leaseMs: config.AI_TIMEOUT_MS + 5000, concurrency: config.AI_MAX_CONCURRENT,
        }, clock)
      },
      settle: (request, decision) => settleLocal(db, clock, request, decision),
    }
    routes.route('/', inferenceRoutes(gateway))
  }
  routes.get('/ai/requests/:requestId', async (c) => {
    const id = requestId.safeParse(c.req.param('requestId'))
    if (!id.success) return fail(c, 'not_found')
    c.header('X-Request-ID', id.data)
    const request = await acceptedRequest(db, c.get('account').id, id.data)
    return request ? c.json(requestSummary(request)) : fail(c, 'not_found')
  })

  return routes
}

export async function settleLocal(db: Database, clock: Clock, request: Reservation, decision: Settlement) {
  if (decision.kind === 'release') return finish(db, request, clock, decision.failure)
  if (await recordUsage(db, request, decision.usage, decision.kind === 'interrupted', clock)) {
    return finish(db, request, clock)
  }
}
