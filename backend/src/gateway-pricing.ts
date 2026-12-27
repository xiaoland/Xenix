import { z } from 'zod'
import type { Usage } from './wallet'

// Rates are yuan per million tokens. One credit is one tenth of a yuan.
const price = z.number().min(0).max(10_000).multipleOf(0.000001)
const prices = z.strictObject({ input: price, cached: price, output: price }).refine(r => r.cached <= r.input)
const target = z.strictObject({
  model: z.string().min(1).max(160),
  baseUrl: z.url({ protocol: /^https$/ }),
  apiKey: z.string().trim().min(1),
})
const route = z.strictObject({
  ...target.shape, ...prices.shape,
  limits: z.union([
    z.strictObject({ context: z.int32().positive(), input: z.int32().positive(), output: z.int32().positive() })
      .refine(l => l.input <= l.context && l.output <= l.context),
    z.strictObject({ input: z.int32().positive(), batch: z.int32().positive() }),
  ]).optional(),
  // A pool contains equivalent deployments with the SAME tariff. Pin users for prompt caching.
  pool: z.array(target).max(8).optional(),
  peak: prices.optional(),
  label: z.enum(['DeepSeek-V4.1-Flash', 'Qwen4-Max']).optional(),
}).refine(r => r.cached <= r.input)
const group = z.string().regex(/^[a-zA-Z0-9_-]{1,40}$/)
export const runtimeConfig = z.strictObject({
  revision: z.string().regex(/^[a-zA-Z0-9_-]{1,64}$/),
  groups: z.record(group, z.number().positive().max(100).multipleOf(0.0001)),
  assignments: z.record(z.uuid(), group),
  chat: route, embedding: route,
  alternatives: z.array(route).max(8).optional(),
  holidays: z.array(z.iso.date()).optional(),
}).refine(c => {
  const models = [c.chat, ...c.alternatives ?? []]
  return (!c.embedding.limits || 'batch' in c.embedding.limits)
    && models.every(m => !m.limits || 'context' in m.limits)
    && !c.embedding.label && (!c.alternatives?.length || models.every(m => m.label))
    && new Set(models.map(m => m.label)).size === models.length
}).refine(c => c.groups.default !== undefined && Object.values(c.assignments).every(g => Object.hasOwn(c.groups, g)))
export type RuntimeConfig = z.output<typeof runtimeConfig>

export function selectRoute(c: RuntimeConfig, requested: string, accountId: string) {
  const route = requested === 'chat' ? c.chat : requested === 'embedding' ? c.embedding
    : [c.chat, ...c.alternatives ?? []].find(item => item.label === requested)
  if (!route) return
  const targets = [route, ...route.pool ?? []]
  const selected = targets[parseInt(accountId.slice(0, 8), 16) % targets.length]!
  return { ...route, ...selected, pool: undefined }
}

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
  return { revision: c.revision, model: route.model, group, multiplier: c.groups[group]!, input, cached, output }
}
export type Tariff = ReturnType<typeof tariff>

// Round once at the wallet boundary, to the nearest millionth of a credit.
export function charge(rate: Tariff, usage: Usage) {
  const { inputTokens, outputTokens, cachedTokens = 0 } = usage
  if (![inputTokens, outputTokens, cachedTokens].every(n => Number.isSafeInteger(n) && n >= 0) || cachedTokens > inputTokens)
    throw new RangeError('Invalid token counts')
  const line = (tokens: number, price: number) => BigInt(tokens) * BigInt(Math.round(price * 1_000_000))
  const total = line(inputTokens - cachedTokens, rate.input) + line(cachedTokens, rate.cached) + line(outputTokens, rate.output)
  const scaled = total * 10n * BigInt(Math.round(rate.multiplier * 10_000))
  const units = (scaled + 5_000_000_000n) / 10_000_000_000n
  if (units > 2_147_483_647_000_000n) throw new RangeError('Charge exceeds limit')
  return Number(units) / 1_000_000
}
