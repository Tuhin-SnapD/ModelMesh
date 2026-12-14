"""Tests for OpenTelemetry TracerProvider bootstrap."""

from opentelemetry.sdk.resources import DEPLOYMENT_ENVIRONMENT, SERVICE_NAME

from modelmesh_common.telemetry import configure_telemetry, shutdown_telemetry


def test_telemetry_disabled_returns_none() -> None:
    provider = configure_telemetry(
        service_name="modelmesh-api",
        environment="test",
        otlp_endpoint="http://localhost:4317",
        enabled=False,
    )
    assert provider is None


def test_telemetry_enabled_sets_resource_attributes() -> None:
    provider = configure_telemetry(
        service_name="modelmesh-api",
        environment="ci",
        otlp_endpoint=None,
        enabled=True,
    )
    assert provider is not None
    try:
        attrs = provider.resource.attributes
        assert attrs[SERVICE_NAME] == "modelmesh-api"
        assert attrs[DEPLOYMENT_ENVIRONMENT] == "ci"
    finally:
        shutdown_telemetry(provider)
