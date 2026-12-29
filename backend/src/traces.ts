import { createHash, randomBytes, randomUUID } from 'node:crypto'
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

type Event = (
  | { stage: 'desktop.connect'; desktop: z.output<typeof desktopTiming> }
  | { stage: 'ledger.reserve'; result: string }
  | { stage: 'gateway.upstream'; gateway: z.output<typeof gatewayTiming>; model: string; result: string }
  | { stage: 'ledger.settle'; result: string; charged: number }
  | { stage: 'commerce.order' | 'commerce.receipt'; result: string }
  | { stage: 'auth.challenge' | 'http.request' | 'ledger.http' | 'recovery.job' | 'billing.collect' | 'commerce.reader'; result: string }
) & { detail?: Record<string, unknown> }

export type TraceConfig = Pick<Config, 'XENIX_OTLP_TRACES_ENDPOINT' | 'XENIX_ENVIRONMENT' | 'XENIX_REVISION'>

// Error properties and nested causes are non-enumerable. Drizzle appends bound
// parameter values to the query message, after the SQL needed to locate the failure.
export function errorInfo(error: unknown, seen = new Set<Error>()): Record<string, unknown> {
  if (!(error instanceof Error)) return { message: String(error) }
  if (seen.has(error)) return { message: 'Circular cause' }
  seen.add(error)
  const { name, cause } = error
  const message = error.message.split('\nparams: ')[0]
  const stack = error.stack?.split('\n').filter(line => /^\s+at /.test(line)).join('\n')
  const fields = Object.fromEntries(['code', 'status', 'statusCode', 'requestId', 'request_id', 'syscall', 'hostname',
    'constraint', 'table', 'column', 'detail', 'hint', 'position'].flatMap(key => {
    const value: unknown = Reflect.get(error, key)
    return typeof value === 'string' || typeof value === 'number' ? [[key, value]] : []
  }))
  return { name, message, ...fields, stack, ...(cause !== undefined && { cause: errorInfo(cause, seen) }) }
}

export function backgroundFailure(config: TraceConfig, stage: 'recovery.job' | 'billing.collect' | 'commerce.reader',
  task: string, error: unknown, started = Date.now()) {
  trace(config, randomUUID(), started, { stage, result: 'failed', detail: { task, error: errorInfo(error) } })
}

const hash = (key: string) => createHash('sha256').update(key).digest('hex')
export const traceIdFor = (key: string) => hash(key).slice(0, 32)

// Link FC lifecycle events to the existing OTLP spans. No request or provider object is serialized.
export function gatewayEvent(key: string, stage: 'reserve' | 'upstream' | 'settle' | 'provider-receipt' | 'failed' | 'voice' | 'model' | 'http',
  status: number, durationMs: number) {
  return {
    event: 'xenix.gateway', traceId: traceIdFor(key), stage, status, durationMs: Math.max(0, durationMs),
    revision: process.env.XENIX_REVISION,
  }
}
const attr = (key: string, stringValue: string) => ({ key, value: { stringValue } })
const nanos = (ms: number) => String(BigInt(Math.trunc(ms)) * 1000000n)

// Keep the same structured diagnostic context in OTLP, journald and CI.
export function tracePayload(config: Pick<Config, 'XENIX_ENVIRONMENT' | 'XENIX_REVISION'>, key: string, start: number, end: number, event: Event, turn?: string | null) {
  const attrs = turn ? [attr('xenix.turn', hash(turn).slice(0, 32))] : []
  if (event.detail) attrs.push(attr('xenix.detail', JSON.stringify(event.detail)))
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
export function trace(config: TraceConfig, key: string, start: number, event: Event, turn?: string | null, end = Date.now()) {
  const url = config.XENIX_OTLP_TRACES_ENDPOINT
  const context = { event: 'xenix.backend', traceId: traceIdFor(key), revision: config.XENIX_REVISION,
    at: new Date(start).toISOString(), durationMs: end - start, ...event }
  if (event.detail && 'result' in event && event.result !== 'ok') console.error(JSON.stringify(context))
  else if (process.env.XENIX_TRACE_STDOUT === 'true') console.log(JSON.stringify(context))
  if (!url) return
  if (pending >= 64) {
    console.error(JSON.stringify({ ...context, exportError: 'OTLP queue full', pending }))
    return
  }
  const payload = tracePayload(config, key, start, end, event, turn)
  pending++
  void fetch(url, { method: 'POST', headers: { 'content-type': 'application/json' }, redirect: 'error',
    body: JSON.stringify(payload), signal: AbortSignal.timeout(1500) })
    .then(async res => {
      if (!res.ok) throw new Error('OTLP HTTP ' + res.status + ' ' + await res.text())
      await res.body?.cancel()
    }).catch(error => console.error(JSON.stringify({ ...context, exportError: errorInfo(error) })))
    .finally(() => { pending-- })
}
