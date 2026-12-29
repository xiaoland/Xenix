import { and, eq, sql } from 'drizzle-orm'
import { Hono } from 'hono'
import { bodyLimit } from 'hono/body-limit'
import { z } from 'zod'
import { requestId } from '../contract'
import { matchesSecret } from './accounts'
import type { Clock } from './clock'
import type { Config } from './config'
import type { Database } from './db'
import { desktopTiming, gatewayTiming, trace } from './traces'
import { requestSummary } from './request-store'
import { aiRequests } from './schema'
import { finish, recordUsage, reserve } from './wallet'
import { validUsage } from './usage'

const credits = z.number().nonnegative().max(2_147_483_647).multipleOf(0.000001)
const usage = z.strictObject({
  inputTokens: z.int().nonnegative(), outputTokens: z.int().nonnegative(), cachedTokens: z.int().nonnegative(), audioSeconds: z.int().nonnegative().optional(),
})
const decision = z.discriminatedUnion('kind', [
  z.strictObject({ kind: z.literal('release'), failure: z.enum(['model_failed', 'missing_usage', 'invalid_usage']) }),
  z.strictObject({ kind: z.enum(['completed', 'interrupted']), usage, charged: credits,
    estimated: z.boolean().optional(), provider: z.enum(['bailian', 'deepseek']).optional(),
    providerCost: z.string().regex(/^\d{1,10}\.\d{12}$/).optional(),
  }),
])
const settlement = z.strictObject({ id: z.uuid(), owner: z.uuid(), decision, timing: gatewayTiming.optional() })
const tariff = z.strictObject({
  revision: z.string().min(1).max(64), model: z.string().min(1).max(160), group: z.string().min(1).max(40),
  multiplier: z.number().positive(), input: z.number().nonnegative(), cached: z.number().nonnegative(),
  tiers: z.array(z.strictObject({ above: z.int().positive(), input: credits, output: credits, cached: credits })).optional(),
  output: z.number().nonnegative(), perSecond: z.number().positive().optional(), source: z.enum(['bailian', 'deepseek']).optional(),
})

// The gateway authenticates the JWT. Wallet mutations still lock the account and
// guard against a revoked session racing the debit. No user bearer crosses this boundary.
export function createPrivateLedger(db: Database, config: Config, clock: Clock, secret: string) {
  const app = new Hono()
  const admission = z.strictObject({
    accountId: z.uuid(), sessionId: z.uuid(), requestId, turnId: z.uuid().optional(), operation: z.enum(['chat', 'embedding', 'title', 'transcription']),
    desktop: desktopTiming.optional(),
    inputLimit: z.int32().positive(),
    outputLimit: z.int32().nonnegative(),
    quote: z.strictObject({ budget: credits, hold: credits.optional(), trustAboveCredits: credits.max(2_147_483_647).optional(), tariff }),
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
  // Bind the provider handshake to the reservation before accepting the first byte of speech.
  app.post('/provider-receipt', async c => {
    const { id, owner, reference } = z.strictObject({
      id: z.uuid(), owner: z.uuid(), reference: z.string().regex(/^[A-Za-z0-9_-]{8,128}$/),
    }).parse(await c.req.json())
    const recorded = await db.update(aiRequests).set({ providerRequestId: reference })
      .where(and(eq(aiRequests.id, id), eq(aiRequests.owner, owner), eq(aiRequests.state, 'reserved'),
        eq(aiRequests.operation, 'transcription'), sql`(${aiRequests.providerRequestId} is null or ${aiRequests.providerRequestId} = ${reference})`))
      .returning({ id: aiRequests.id })
    return c.body(null, recorded.length ? 204 : 409)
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
      if (!await recordUsage(db, row, decision.usage, decision.kind === 'interrupted', clock, decision.charged,
        { provider: decision.provider, providerCost: decision.providerCost, estimated: decision.estimated }))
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
