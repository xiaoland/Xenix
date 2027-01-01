import { z } from 'zod'
import { modelLabel } from '../contract'
import type { Usage } from './wallet'
export { chatModelOption } from '../contract'

// Rates are yuan per million tokens. One credit is one tenth of a yuan.
const price = z.number().min(0).max(10_000).multipleOf(0.000001)
const prices = z.strictObject({ input: price, cached: price, output: price }).refine(r => r.cached <= r.input)
const target = z.strictObject({
  model: z.string().min(1).max(160),
  baseUrl: z.url({ protocol: /^https$/ }),
  apiKey: z.string().trim().min(1),
})
const tiers = z.array(z.strictObject({ above: z.int().positive(), ...prices.shape }))
const speech = z.strictObject({
  model: z.literal('qwen-audio-3.0-asr-flash-streaming'),
  baseUrl: target.shape.baseUrl, apiKey: target.shape.apiKey,
  perSecond: price.refine(n => n > 0),
})
const route = z.strictObject({
  ...target.shape, ...prices.shape,
  limits: z.union([
    z.strictObject({ context: z.int32().positive(), input: z.int32().positive(), output: z.int32().positive() })
      .refine(l => l.input <= l.context && l.output <= l.context),
    z.strictObject({ input: z.int32().positive(), batch: z.int32().positive() }),
  ]).optional(),
  // A pool contains equivalent deployments with the SAME tariff. Agentgateway applies priority failover.
  pool: z.array(target).max(8).optional(),
  peak: prices.optional(), tiers: tiers.optional(),
  label: modelLabel.refine(label => !['chat', 'title', 'embedding', 'transcription'].includes(label)).optional(),
}).refine(r => r.cached <= r.input)
const group = z.string().regex(/^[a-zA-Z0-9_-]{1,40}$/)
export const runtimeConfig = z.strictObject({
  revision: z.string().regex(/^[a-zA-Z0-9_-]{1,64}$/),
  groups: z.record(group, z.number().positive().max(100).multipleOf(0.0001)),
  assignments: z.record(z.uuid(), group),
  prechargeMultiplier: z.number().positive().default(1),
  trustAboveCredits: z.number().min(0).max(2_147_483_647).multipleOf(0.000001).default(0),
  chat: route, embedding: route, title: route.optional(), transcription: speech.optional(),
  alternatives: z.array(route).max(8).optional(),
  holidays: z.array(z.iso.date()).optional(),
}).refine(c => {
  const models = [c.chat, ...c.alternatives ?? []]
  return (!c.embedding.limits || 'batch' in c.embedding.limits)
    && models.every(m => !m.limits || 'context' in m.limits)
    && !c.title?.label && (!c.title?.limits || 'context' in c.title.limits)
    && !c.embedding.label && (!c.alternatives?.length || models.every(m => m.label))
    && new Set(models.map(m => m.label)).size === models.length
}).refine(c => c.groups.default !== undefined && Object.values(c.assignments).every(g => Object.hasOwn(c.groups, g)))
export type RuntimeConfig = z.output<typeof runtimeConfig>

function busy(c: RuntimeConfig, now: Date) {
  const local = new Date(now.getTime() + 8 * 3600_000)
  const hour = local.getUTCHours()
  return local.getUTCDay() >= 1 && local.getUTCDay() <= 5
    && ((hour >= 9 && hour < 12) || (hour >= 14 && hour < 18))
    && !c.holidays?.includes(local.toISOString().slice(0, 10))
}

export function tariff(c: RuntimeConfig, operation: 'chat' | 'embedding', accountId: string,
  route = c[operation], now = new Date()) {
  const group = c.assignments[accountId] ?? 'default'
  const { input, cached, output } = route.peak && busy(c, now) ? route.peak : route
  return { revision: c.revision, model: route.model, group, multiplier: c.groups[group]!, input, cached, output,
    ...(route.tiers && { tiers: route.tiers }) }
}
export type Tariff = ReturnType<typeof tariff> & { perSecond?: number; source?: 'bailian' | 'deepseek' }

export function speechTariff(c: RuntimeConfig, accountId: string): Tariff {
  const { model, perSecond } = c.transcription!
  const group = c.assignments[accountId] ?? 'default'
  return { revision: c.revision, model, group, multiplier: c.groups[group]!, source: 'bailian',
    input: 0, output: 0, cached: 0, perSecond }
}

// The precharge factor affects only the debit before forwarding, never the metered bill.
export function precharge(config: RuntimeConfig, estimate: number, budget: number) {
  if (budget === 0) return 0
  const adjusted = Math.round(estimate * config.prechargeMultiplier * 1_000_000) / 1_000_000
  return Math.min(budget, Math.max(0.000001, adjusted))
}
function supplierUnits(rate: Tariff, usage: Usage) {
  const { inputTokens, outputTokens, cachedTokens = 0 } = usage
  if (![inputTokens, outputTokens, cachedTokens].every(n => Number.isSafeInteger(n) && n >= 0) || cachedTokens > inputTokens)
    throw new RangeError('Invalid token counts')
  const line = (tokens: number, price: number) => BigInt(tokens) * BigInt(Math.round(price * 1_000_000))
  const seconds = usage.audioSeconds
  if (rate.perSecond !== undefined
      ? !Number.isSafeInteger(seconds) || seconds! < 0 || inputTokens + outputTokens !== 0
      : seconds !== undefined) throw new RangeError('Inconsistent billing unit')
  const band = rate.tiers?.findLast(t => inputTokens > t.above) ?? rate
  return rate.perSecond !== undefined
    ? line(seconds!, rate.perSecond) * 1_000_000n
    : line(inputTokens - cachedTokens, band.input) + line(cachedTokens, band.cached) + line(outputTokens, band.output)
}

export function providerCost(rate: Tariff, usage: Usage) {
  const units = supplierUnits(rate, usage)
  return String(units / 1_000_000_000_000n) + '.' + String(units % 1_000_000_000_000n).padStart(12, '0')
}

export function charge(rate: Tariff, usage: Usage) {
  const scaled = supplierUnits(rate, usage) * 10n * BigInt(Math.round(rate.multiplier * 10_000))
  const units = (scaled + 5_000_000_000n) / 10_000_000_000n
  if (units > 2_147_483_647_000_000n) throw new RangeError('Charge exceeds limit')
  return Number(units) / 1_000_000
}
