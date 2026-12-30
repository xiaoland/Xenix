import { httpInstrumentationMiddleware } from '@hono/otel'
import { context, diag, DiagConsoleLogger, DiagLogLevel, propagation, trace } from '@opentelemetry/api'
import { AsyncLocalStorageContextManager } from '@opentelemetry/context-async-hooks'
import { hrTimeToMilliseconds, W3CTraceContextPropagator } from '@opentelemetry/core'
import { resourceFromAttributes } from '@opentelemetry/resources'
import { NoopSpanProcessor, TracerProvider, type ReadableSpan, type SpanProcessor } from '@opentelemetry/sdk-trace'
import type { Context } from 'hono'
import { createMiddleware } from 'hono/factory'
import { matchedRoutes } from 'hono/route'
import type { Env } from './http'
import { traceIdFor } from './traces'

export function enableTracing(service: string, version: string, processor: SpanProcessor) {
  diag.setLogger(new DiagConsoleLogger(), DiagLogLevel.WARN)
  context.setGlobalContextManager(new AsyncLocalStorageContextManager().enable())
  propagation.setGlobalPropagator(new W3CTraceContextPropagator())
  const resource = resourceFromAttributes({ 'service.name': service, 'service.version': version })
  const provider = new TracerProvider({ resource, spanProcessors: [processor] })
  trace.setGlobalTracerProvider(provider)
  return { provider, resource }
}

export function observeHttp(surface: 'api' | 'ledger' | 'gateway') {
  // ALL middleware may be registered after an endpoint, including on nested routers.
  const route = (c: Context) => matchedRoutes(c).find(r => r.method !== 'ALL')?.path ?? 'unmatched'
  const instrument = httpInstrumentationMiddleware({
    getUrlFull: route, getRoute: route, spanNameFactory: c => c.req.method + ' ' + route(c),
  })
  return createMiddleware<Env>((c, next) => instrument(c, async () => {
    await next()
    const id = c.var.rejection?.id ?? c.req.header('X-Request-ID')
    const span = trace.getActiveSpan()
    span?.setAttribute('xenix.surface', surface)
    if (id) span?.setAttribute('xenix.request', traceIdFor(id))
    if (c.var.rejection) span?.setAttribute('xenix.result', c.var.rejection.code)
  }))
}

// FC captures stdout before suspension. A periodic exporter could lose the last invocation.
export class InvocationLog extends NoopSpanProcessor {
  constructor(private service: 'gateway' | 'backend') { super() }
  override onEnd(span: ReadableSpan) {
    const a = span.attributes
    const { traceId: otelTraceId, spanId } = span.spanContext()
    console.log(JSON.stringify({
      event: 'xenix.' + this.service, stage: 'http.server', surface: a['xenix.surface'],
      traceId: a['xenix.request'] ?? otelTraceId, otelTraceId, spanId, parentSpanId: span.parentSpanContext?.spanId,
      at: new Date().toISOString(), revision: span.resource.attributes['service.version'],
      route: a['http.route'], method: a['http.request.method'], status: a['http.response.status_code'],
      durationMs: hrTimeToMilliseconds(span.duration), result: a['xenix.result'],
    }))
  }
}
