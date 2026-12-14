"""OpenTelemetry tracer provider bootstrap."""

from opentelemetry import trace
from opentelemetry.exporter.otlp.proto.grpc.trace_exporter import OTLPSpanExporter
from opentelemetry.sdk.resources import DEPLOYMENT_ENVIRONMENT, SERVICE_NAME, Resource
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import BatchSpanProcessor


def configure_telemetry(
    *,
    service_name: str,
    environment: str,
    otlp_endpoint: str | None,
    enabled: bool = True,
) -> TracerProvider | None:
    """Initialize OpenTelemetry TracerProvider exporting to the OTel Collector."""
    if not enabled:
        return None

    resource = Resource.create(
        {
            SERVICE_NAME: service_name,
            DEPLOYMENT_ENVIRONMENT: environment,
        }
    )
    provider = TracerProvider(resource=resource)

    if otlp_endpoint:
        exporter = OTLPSpanExporter(endpoint=otlp_endpoint, insecure=True)
        provider.add_span_processor(BatchSpanProcessor(exporter))

    trace.set_tracer_provider(provider)
    return provider


def shutdown_telemetry(provider: TracerProvider | None) -> None:
    """Flush and shut down the active TracerProvider cleanly."""
    if provider is not None:
        provider.shutdown()
