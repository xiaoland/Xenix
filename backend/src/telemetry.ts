import { metrics } from '@opentelemetry/api'
import { AggregationTemporalityPreference, OTLPMetricExporter } from '@opentelemetry/exporter-metrics-otlp-http'
import { OTLPTraceExporter } from '@opentelemetry/exporter-trace-otlp-http'
import { MeterProvider, PeriodicExportingMetricReader } from '@opentelemetry/sdk-metrics'
import { BatchSpanProcessor } from '@opentelemetry/sdk-trace'
import type { TraceConfig } from './traces'
import { enableTracing, InvocationLog } from './instrumentation'

export function startTelemetry(config: TraceConfig) {
  const url = config.XENIX_OTLP_TRACES_ENDPOINT
  if (!url && process.env.XENIX_TRACE_STDOUT !== 'true') return
  const processor = url ? new BatchSpanProcessor({ exporter: new OTLPTraceExporter({ url }) }) : new InvocationLog('backend')
  const { provider, resource } = enableTracing('xenix-backend', config.XENIX_REVISION, processor)
  if (!url) return () => provider.shutdown()
  const exporter = new OTLPMetricExporter({
    url: new URL('metrics', url).href, temporalityPreference: AggregationTemporalityPreference.DELTA,
  })
  const meter = new MeterProvider({ resource, readers: [new PeriodicExportingMetricReader({ exporter })] })
  metrics.setGlobalMeterProvider(meter)
  return async () => { await Promise.all([meter.shutdown(), provider.shutdown()]) }
}
