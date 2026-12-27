import { and, eq } from 'drizzle-orm'
import { Hono } from 'hono'
import { bodyLimit } from 'hono/body-limit'
import { z } from 'zod'
import { requestId } from '../contract'
import { matchesSecret } from './accounts'
import type { Clock } from './clock'
import type { Config } from './config'
import type { Database } from './db'
import { desktopTiming, gatewayTiming, trace } from './traces'
import { requestSummary } from './gateway'
import { aiRequests } from './schema'
import { finish, recordUsage, reserve, validUsage } from './wallet'

const credits = z.number().nonnegative().max(2_147_483_647).multipleOf(0.000001)
const usage = z.strictObject({
  inputTokens: z.int().nonnegative(), outputTokens: z.int().nonnegative(), cachedTokens: z.int().nonnegative(),
})
const decision = z.discriminatedUnion('kind', [
  z.strictObject({ kind: z.literal('release'), failure: z.enum(['model_failed', 'missing_usage', 'invalid_usage']) }),
  z.strictObject({ kind: z.enum(['completed', 'interrupted']), usage, charged: credits }),
])
const settlement = z.strictObject({ id: z.uuid(), owner: z.uuid(), decision, timing: gatewayTiming.optional() })
const tariff = z.strictObject({
  revision: z.string().min(1).max(64), model: z.string().min(1).max(160), group: z.string().min(1).max(40),
  multiplier: z.number().positive(), input: z.number().nonnegative(), cached: z.number().nonnegative(),
  output: z.number().nonnegative(),
})

// The gateway authenticates the JWT. Wallet mutations still lock the account and
// guard against a revoked session racing the debit. No user bearer crosses this boundary.
export function createPrivateLedger(db: Database, config: Config, clock: Clock, secret: string) {
  const app = new Hono()
  const admission = z.strictObject({
    accountId: z.uuid(), sessionId: z.uuid(), requestId, turnId: z.uuid().optional(), operation: z.enum(['chat', 'embedding']),
    desktop: desktopTiming.optional(),
    inputLimit: z.int32().positive(),
    outputLimit: z.int32().nonnegative(),
    quote: z.strictObject({ budget: credits, tariff }),
  })
  app.onError((_, c) => c.json({ error: 'service_unavailable' }, 503))
  app.use('*', bodyLimit({ maxSize: 4096 }))
  app.use('*', async (c, next) => {
    if (!matchesSecret(secret, c.req.header('X-Xenix-Service') ?? '')) return c.body(null, 403)
    c.header('Cache-Control', 'no-store')
    await next()
  })
  app.post('/reserve', async c => {
    const input = admission.safeParse(await c.req.json())
    if (!input.success) return c.json({ error: 'invalid_request' })
    const started = Date.now()
    const { desktop, ...intent } = input.data
    if (desktop) trace(config, intent.requestId, started - desktop.connectMs, { stage: 'desktop.connect', desktop }, intent.turnId, started)
    const result = await reserve(db, {
      ...intent, concurrency: config.AI_MAX_CONCURRENT, leaseMs: config.AI_TIMEOUT_MS + 5000,
    }, clock)
    trace(config, intent.requestId, started,
      { stage: 'ledger.reserve', result: result.request ? 'ok' : result.error ?? 'replay' }, intent.turnId)
    if (!result.request) return c.json(result)
    const { id, owner, accountId, deadline, budget } = result.request
    return c.json({ request: { id, owner, accountId, deadline, budget } })
  })
  app.post('/settle', async c => {
    const parsed = settlement.safeParse(await c.req.json())
    if (!parsed.success) return c.body(null, 400)
    const { id, owner, decision, timing } = parsed.data
    const started = Date.now()
    const [row] = await db.select().from(aiRequests).where(and(eq(aiRequests.id, id), eq(aiRequests.owner, owner)))
    if (!row?.gatewayTariff) return c.body(null, 404)
    if (decision.kind !== 'release') {
      if (!validUsage(row, decision.usage) || decision.charged > row.budget) return c.body(null, 400)
      if (!await recordUsage(db, row, decision.usage, decision.kind === 'interrupted', clock, decision.charged))
        return c.body(null, 409)
    }
    const result = await finish(db, row, clock, decision.kind === 'release' ? decision.failure : undefined)
    if (!result) return c.body(null, 409)
    const outcome = result.outcome ?? result.state
    if (timing && !row.finishedAt) trace(config, row.requestId, started - timing.upstreamMs,
      { stage: 'gateway.upstream', gateway: timing, model: row.gatewayTariff.model, result: outcome }, row.turnId, started)
    trace(config, row.requestId, started, { stage: 'ledger.settle', result: outcome }, row.turnId)
    return c.json({ state: result.state, outcome: result.outcome, charged: result.charged })
  })
  app.post('/status', async c => {
    const { requestId: id, accountId } = z.strictObject({ requestId, accountId: z.uuid() }).parse(await c.req.json())
    const [row] = await db.select().from(aiRequests).where(and(eq(aiRequests.accountId, accountId), eq(aiRequests.requestId, id)))
    return row ? c.json(requestSummary(row)) : c.body(null, 404)
  })
  return app
}
