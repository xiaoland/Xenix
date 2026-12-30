"""Select enabled OTLP signals and load only their configured transports."""

import os

from opentelemetry.sdk.metrics.export import MetricExporter
from opentelemetry.sdk.resources import Resource
from opentelemetry.sdk.trace.export import SpanExporter


def sdk_disabled() -> bool:
    return _env_truthy("OTEL_SDK_DISABLED", default=False)


def trace_export_enabled() -> bool:
    return _signal_export_enabled("TRACES", "XENIX_OTEL_EXPORT_TRACES")


def metric_export_enabled() -> bool:
    return _signal_export_enabled("METRICS", "XENIX_OTEL_EXPORT_METRICS")


def log_export_enabled() -> bool:
    return _env_truthy("XENIX_OTEL_EXPORT_LOGS", default=False) and _signal_endpoint_configured("LOGS")


def _signal_export_enabled(signal: str, override_name: str) -> bool:
    override = os.getenv(override_name)
    if override is not None:
        return _env_truthy(override_name, default=False) and _signal_endpoint_configured(signal)
    if _signal_endpoint_configured(signal, include_global=False):
        return True
    return bool(os.getenv("OTEL_EXPORTER_OTLP_ENDPOINT"))


def _signal_endpoint_configured(signal: str, *, include_global: bool = True) -> bool:
    signal_endpoint = os.getenv(f"OTEL_EXPORTER_OTLP_{signal}_ENDPOINT")
    return bool(signal_endpoint or (include_global and os.getenv("OTEL_EXPORTER_OTLP_ENDPOINT")))


def _otlp_protocol(signal: str | None = None) -> str:
    if signal is not None:
        signal_protocol = os.getenv(f"OTEL_EXPORTER_OTLP_{signal}_PROTOCOL")
        if signal_protocol:
            return signal_protocol.lower()
    return os.getenv("OTEL_EXPORTER_OTLP_PROTOCOL", "grpc").lower()


def build_span_exporter() -> SpanExporter:
    if _otlp_protocol("TRACES") == "http/protobuf":
        from opentelemetry.exporter.otlp.proto.http.trace_exporter import (
            OTLPSpanExporter as HttpSpanExporter,
        )

        return HttpSpanExporter()
    from opentelemetry.exporter.otlp.proto.grpc.trace_exporter import OTLPSpanExporter

    return OTLPSpanExporter()


def build_metric_exporter() -> MetricExporter:
    if _otlp_protocol("METRICS") == "http/protobuf":
        from opentelemetry.exporter.otlp.proto.http.metric_exporter import (
            OTLPMetricExporter as HttpMetricExporter,
        )

        return HttpMetricExporter()
    from opentelemetry.exporter.otlp.proto.grpc.metric_exporter import (
        OTLPMetricExporter,
    )

    return OTLPMetricExporter()


def setup_otlp_log_export(resource: Resource) -> None:
    import logging

    from opentelemetry.instrumentation.logging.handler import LoggingHandler
    from opentelemetry.sdk._logs import LoggerProvider
    from opentelemetry.sdk._logs.export import BatchLogRecordProcessor

    if _otlp_protocol("LOGS") == "http/protobuf":
        from opentelemetry.exporter.otlp.proto.http._log_exporter import (
            OTLPLogExporter as HttpLogExporter,
        )

        processor = BatchLogRecordProcessor(HttpLogExporter())
    else:
        from opentelemetry.exporter.otlp.proto.grpc._log_exporter import OTLPLogExporter

        processor = BatchLogRecordProcessor(OTLPLogExporter())
    from opentelemetry._logs import set_logger_provider

    logger_provider = LoggerProvider(resource=resource)
    logger_provider.add_log_record_processor(processor)
    set_logger_provider(logger_provider)
    logger = logging.getLogger(os.getenv("XENIX_OTEL_LOGGER"))
    logger.addHandler(LoggingHandler(level=logging.NOTSET, logger_provider=logger_provider))


def _env_truthy(name: str, *, default: bool) -> bool:
    value = os.getenv(name)
    if value is None:
        return default
    return value.strip().lower() in {"1", "true", "yes", "on"}
