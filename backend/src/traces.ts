import { createHash, randomBytes } from 'node:crypto'
import { z } from 'zod'
import type { Config } from './config'

export const desktopTiming = z.strictObject({
  version: z.string().regex(/^\d+\.\d+\.\d+$/).max(32),
  connectMs: z.int32().nonnegative(),
})
export const gatewayTiming = z.strictObject({
  upstreamMs: z.int32().nonnegative(),
  status: z.int().min(0).max(599),
  revision: z.string().regex(/^[a-f0-9]{8,64}$/),
})

type Event =
  | { stage: 'desktop.connect'; desktop: z.output<typeof desktopTiming> }
  | { stage: 'ledger.reserve'; result: string }
  | { stage: 'gateway.upstream'; gateway: z.output<typeof gatewayTiming>; model: string; result: string }
  | { stage: 'ledger.settle'; result: string; charged: number }
  | { stage: 'commerce.order' | 'commerce.receipt'; result: string }
  | { stage: 'auth.challenge'; result: string }

const hash = (key: string) => createHash('sha256').update(key).digest('hex')
const traceIdFor = (key: string) => hash(key).slice(0, 32)

// Link FC lifecycle events to the existing OTLP spans. No request or provider object is serialized.
export function gatewayEvent(key: string, stage: 'reserve' | 'upstream' | 'settle' | 'provider-receipt' | 'failed' | 'voice',
  status: number, durationMs: number) {
  return {
    event: 'xenix.gateway', traceId: traceIdFor(key), stage, status, durationMs: Math.max(0, durationMs),
    revision: process.env.XENIX_REVISION,
  }
}
const attr = (key: string, stringValue: string) => ({ key, value: { stringValue } })
const nanos = (ms: number) => String(BigInt(Math.trunc(ms)) * 1000000n)

// Build OTLP/HTTP JSON from an allowlist. Never export headers, URLs, exceptions,
// account identifiers, untrusted request IDs, prompts, model output or credentials.
export function tracePayload(config: Pick<Config, 'XENIX_ENVIRONMENT' | 'XENIX_REVISION'>, key: string, start: number, end: number, event: Event, turn?: string | null) {
  const attrs = turn ? [attr('xenix.turn', hash(turn).slice(0, 32))] : []
  const service = event.stage.split('.')[0]!
  let revision = config.XENIX_REVISION
  let failed = false
  if ('result' in event) {
    attrs.push(attr('xenix.result', event.result))
    failed = !['ok', 'completed', 'fulfilled', 'pending_payment', 'refunded'].includes(event.result)
  }
  if ('charged' in event) attrs.push(attr('xenix.charged', String(event.charged)))
  if ('desktop' in event) revision = event.desktop.version
  if ('gateway' in event) {
    revision = event.gateway.revision
    attrs.push(attr('http.response.status_code', String(event.gateway.status)), attr('gen_ai.request.model', event.model))
  }
  const traceId = traceIdFor(key)
  const span = {
    traceId, spanId: randomBytes(8).toString('hex'), name: event.stage, kind: 1,
    startTimeUnixNano: nanos(start), endTimeUnixNano: nanos(end),
    attributes: attrs, status: { code: failed ? 2 : 1 },
  }
  const resource = { attributes: [
    attr('service.name', 'xenix-' + (['gateway','desktop'].includes(service) ? service : 'backend')),
    attr('service.version', revision), attr('deployment.environment.name', config.XENIX_ENVIRONMENT),
  ] }
  return { resourceSpans: [{ resource, scopeSpans: [{ scope: { name: 'xenix.consumer' }, spans: [span] }] }] }
}

let pending = 0
export function trace(config: Pick<Config, 'XENIX_OTLP_TRACES_ENDPOINT' | 'XENIX_ENVIRONMENT' | 'XENIX_REVISION'>, key: string, start: number, event: Event, turn?: string | null, end = Date.now()) {
  const url = config.XENIX_OTLP_TRACES_ENDPOINT
  if (!url || pending >= 64) return
  const payload = tracePayload(config, key, start, end, event, turn)
  pending++
  void fetch(url, { method: 'POST', headers: { 'content-type': 'application/json' }, redirect: 'error',
    body: JSON.stringify(payload), signal: AbortSignal.timeout(1500) })
    .then(res => res.body?.cancel()).catch(() => undefined).finally(() => { pending-- })
}
