import { z } from 'zod'
import { requestId } from '../contract'
import type { Clock } from './clock'
import type { Config } from './config'
import type { Database } from './db'
import { desktopTiming, gatewayTiming, trace } from './traces'
import { finish, recordUsage, reserve } from './wallet'
import { validUsage } from './usage'
import { acceptedRequest, bindReceipt, ownedRequest, requestSummary } from './request-store'
import type { Account } from './accounts'
import type { Limits, Reservation, Settlement } from './gateway'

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
export const settlement = z.strictObject({ id: z.uuid(), owner: z.uuid(), decision, timing: gatewayTiming.optional() })
const tariff = z.strictObject({
  revision: z.string().min(1).max(64), model: z.string().min(1).max(160), group: z.string().min(1).max(40),
  multiplier: z.number().positive(), input: z.number().nonnegative(), cached: z.number().nonnegative(),
  tiers: z.array(z.strictObject({ above: z.int().positive(), input: credits, output: credits, cached: credits })).optional(),
  output: z.number().nonnegative(), perSecond: z.number().positive().optional(), source: z.enum(['bailian', 'deepseek']).optional(),
})

export const admission = z.strictObject({
  accountId: z.uuid(), sessionId: z.uuid(), requestId, turnId: z.uuid().optional(), conversationId: z.uuid().optional(),
  operation: z.enum(['chat', 'embedding', 'title', 'transcription']),
  desktop: desktopTiming.optional(),
  inputLimit: z.int32().positive(),
  outputLimit: z.int32().nonnegative(),
  quote: z.strictObject({ budget: credits, hold: credits.optional(), trustAboveCredits: credits.max(2_147_483_647).optional(), tariff }),
})

function reservationPolicy(config: Config) {
  return { allowlist: config.AUTH_ALLOWLIST, concurrency: config.AI_MAX_CONCURRENT, leaseMs: config.AI_TIMEOUT_MS + 5000 }
}

async function admitRequest(db: Database, config: Config, clock: Clock, input: z.infer<typeof admission>) {
  const started = Date.now()
  const { desktop, ...intent } = input
  if (desktop) trace(config, intent.requestId, started - desktop.connectMs, { stage: 'desktop.connect', desktop }, intent.turnId, started)
  const result = await reserve(db, { ...intent, ...reservationPolicy(config) }, clock)
  trace(config, intent.requestId, started,
    { stage: 'ledger.reserve', result: result.request ? 'ok' : result.error ?? 'replay' }, intent.turnId)
  if (!result.request) return result
  const { id, owner, accountId, deadline, budget } = result.request
  return { request: { id, owner, accountId, deadline, budget } }
}

// Commit usage evidence before finalizing. Recovery can complete this step after an interruption.
async function settleRequest(db: Database, config: Config, clock: Clock, input: z.infer<typeof settlement>) {
  const { id, owner, decision, timing } = input
  const started = Date.now()
  const row = await ownedRequest(db, id, owner)
  if (!row?.gatewayTariff) return 'missing' as const
  if (decision.kind !== 'release') {
    if (!validUsage(row, decision.usage) || decision.charged > row.budget) return 'invalid' as const
    if (!await recordUsage(db, row, decision.usage, decision.kind === 'interrupted', clock, decision.charged,
      { provider: decision.provider, providerCost: decision.providerCost, estimated: decision.estimated }))
      return 'conflict' as const
  }
  const result = await finish(db, row, clock, decision.kind === 'release' ? decision.failure : undefined)
  if (!result) return 'conflict' as const
  const outcome = result.outcome ?? result.state
  if (timing && !row.finishedAt) trace(config, row.requestId, started - timing.upstreamMs,
    { stage: 'gateway.upstream', gateway: timing, model: row.gatewayTariff.model, result: outcome,
      detail: { operation: row.operation,
        ...(decision.kind !== 'release' && { provider: decision.provider, usage: decision.usage, cost: decision.providerCost }) } }, row.turnId, started)
  trace(config, row.requestId, started, { stage: 'ledger.settle', result: outcome, charged: result.charged }, row.turnId)
  return { state: result.state, outcome: result.outcome, charged: result.charged }
}

async function settleLocal(db: Database, clock: Clock, request: Reservation, decision: Settlement) {
  if (decision.kind === 'release') return finish(db, request, clock, decision.failure)
  if (await recordUsage(db, request, decision.usage, decision.kind === 'interrupted', clock)) {
    return finish(db, request, clock)
  }
}

export function ledgerService(db: Database, config: Config, clock: Clock) {
  return {
    admit: admitRequest.bind(null, db, config, clock),
    settle: settleRequest.bind(null, db, config, clock),
    bindReceipt: bindReceipt.bind(null, db),
    async status(accountId: string, id: string) {
      const row = await acceptedRequest(db, accountId, id)
      return row && requestSummary(row)
    },
    async alreadyAccepted(accountId: string, id: string) {
      return Boolean(await acceptedRequest(db, accountId, id))
    },
    admitLocal(account: Account, limits: Limits & { conversationId?: string }) {
      return reserve(db, {
        ...limits, accountId: account.id, sessionId: account.sessionId,
        ...reservationPolicy(config),
      }, clock)
    },
    settleLocal: settleLocal.bind(null, db, clock),
  }
}

export type LedgerService = ReturnType<typeof ledgerService>
