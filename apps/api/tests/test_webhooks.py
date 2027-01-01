"""Unit tests for HMAC webhook signing, verification, and bounded dispatcher logic."""

import base64
import json
import os
import uuid

import httpx

from modelmesh_api.config import Settings
from modelmesh_api.security import SecretCipher
from modelmesh_api.webhooks import (
    WebhookDispatcher,
    sign_webhook_payload,
    verify_webhook_signature,
)


def test_webhook_hmac_signature_sign_and_verify() -> None:
    secret = "whsec_test_secret_123"
    body = json.dumps({"event_type": "budget.threshold_reached"}, sort_keys=True).encode("utf-8")
    sig_header = sign_webhook_payload(secret, 1767260000, body)

    assert sig_header.startswith("t=1767260000,v1=")
    assert verify_webhook_signature(secret, sig_header, body) is True
    assert verify_webhook_signature("wrong_secret", sig_header, body) is False
    assert verify_webhook_signature(secret, sig_header, b'{"tampered":true}') is False


async def test_webhook_dispatcher_single_send_status_handling() -> None:
    enc_key = base64.urlsafe_b64encode(os.urandom(32)).decode("ascii")
    settings = Settings(
        _env_file=None,
        otel_enabled=False,
        encryption_key=enc_key,
        allow_private_provider_urls=True,
        webhook_timeout_seconds=2.0,
    )
    encrypted_secret = SecretCipher(enc_key).encrypt("whsec_signing_key")
    seen_headers: list[dict[str, str]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen_headers.append(dict(request.headers))
        if request.url.path == "/ok":
            return httpx.Response(202, json={"received": True})
        if request.url.path == "/retry":
            return httpx.Response(503, text="busy")
        return httpx.Response(410, text="gone")

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        dispatcher = WebhookDispatcher(settings, client)
        delivery_id = uuid.uuid4()

        res_ok = await dispatcher._send_single(
            delivery_id,
            "https://hooks.example.test/ok",
            encrypted_secret,
            "budget.threshold_reached",
            {"budget_id": "b1"},
            1767260000,
        )
        assert res_ok == (delivery_id, True, False, 202, None)
        assert seen_headers[0]["x-modelmesh-delivery-id"] == str(delivery_id)
        assert seen_headers[0]["x-modelmesh-event"] == "budget.threshold_reached"
        assert verify_webhook_signature(
            "whsec_signing_key",
            seen_headers[0]["x-modelmesh-signature"],
            b'{"budget_id":"b1"}',
        )

        res_retry = await dispatcher._send_single(
            delivery_id,
            "https://hooks.example.test/retry",
            encrypted_secret,
            "budget.threshold_reached",
            {"budget_id": "b1"},
            1767260000,
        )
        assert res_retry == (delivery_id, False, True, 503, "HTTP 503")

        res_perm = await dispatcher._send_single(
            delivery_id,
            "https://hooks.example.test/gone",
            encrypted_secret,
            "budget.threshold_reached",
            {"budget_id": "b1"},
            1767260000,
        )
        assert res_perm == (delivery_id, False, False, 410, "HTTP 410")

        # SSRF block applies when private URLs disallowed
        strict_settings = Settings(
            _env_file=None,
            otel_enabled=False,
            encryption_key=enc_key,
            allow_private_provider_urls=False,
        )
        strict_dispatcher = WebhookDispatcher(strict_settings, client)
        res_ssrf = await strict_dispatcher._send_single(
            delivery_id,
            "https://127.0.0.1/hook",
            encrypted_secret,
            "webhook.test",
            {"ok": True},
            1767260000,
        )
        assert res_ssrf[1] is False and res_ssrf[2] is False
