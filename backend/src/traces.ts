import { createHash, randomUUID } from 'node:crypto'
import { trace as otel, SpanStatusCode, type Tracer } from '@opentelemetry/api'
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
  | { stage: 'auth.challenge' | 'auth.signup' | 'http.request' | 'ledger.http' | 'recovery.job' | 'billing.collect' | 'commerce.reader'; result: string }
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
  const fields = Object.fromEntries(['code', 'status', 'statusCode', 'requestId', 'request_id', 'syscall', 'hostname', 'address', 'port', 'errno',
    'constraint', 'table', 'column', 'detail', 'hint', 'position'].flatMap(key => {
    const value: unknown = Reflect.get(error, key)
    return typeof value === 'string' || typeof value === 'number' ? [[key, value]] : []
  }))
  // Node may report a failed connection to multiple addresses with an empty outer message.
  const errors = error instanceof AggregateError ? error.errors.map(item => errorInfo(item, seen)) : undefined
  return { name, message, ...fields, stack, ...(errors && { errors }), ...(cause !== undefined && { cause: errorInfo(cause, seen) }) }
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

export function recordEvent(tracer: Tracer, key: string, start: number, end: number, event: Event, turn?: string | null) {
  const span = tracer.startSpan(event.stage, { startTime: start, attributes: { 'xenix.request': traceIdFor(key) } })
  if (turn) span.setAttribute('xenix.turn', traceIdFor(turn))
  if (event.detail) span.setAttribute('xenix.detail', JSON.stringify(event.detail))
  if ('result' in event) {
    span.setAttribute('xenix.result', event.result)
    if (!['ok', 'completed', 'fulfilled', 'verified', 'pending_payment', 'refunded', 'replay'].includes(event.result))
      span.setStatus({ code: SpanStatusCode.ERROR })
  }
  if ('charged' in event) span.setAttribute('xenix.charged', event.charged)
  if ('desktop' in event) span.setAttribute('xenix.revision', event.desktop.version)
  if ('gateway' in event) span.setAttributes({
    'xenix.revision': event.gateway.revision, 'http.response.status_code': event.gateway.status,
    'gen_ai.request.model': event.model,
  })
  span.end(end)
}

export function trace(config: TraceConfig, key: string, start: number, event: Event, turn?: string | null, end = Date.now()) {
  const context = { event: 'xenix.backend', traceId: traceIdFor(key), revision: config.XENIX_REVISION,
    at: new Date(start).toISOString(), durationMs: end - start, ...event }
  if (event.detail && 'result' in event && event.result !== 'ok' && event.result !== 'completed' && event.result !== 'fulfilled' && event.result !== 'verified')
    console.error(JSON.stringify(context))
  else if (process.env.XENIX_TRACE_STDOUT === 'true') console.log(JSON.stringify(context))
  if (config.XENIX_OTLP_TRACES_ENDPOINT) recordEvent(otel.getTracer('xenix.consumer'), key, start, end, event, turn)
}
