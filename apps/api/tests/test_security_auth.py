"""Unit tests for M1 cryptography, SSRF validation, and tenant scope enforcement."""

import base64
import os
import uuid

import pytest

from modelmesh_api.auth import AuthContext, enforce_tenant_scope
from modelmesh_api.errors import BadRequestError, ForbiddenError, ServiceUnavailableError
from modelmesh_api.security import (
    SecretCipher,
    generate_api_key,
    hash_api_key,
    validate_provider_base_url,
)


def _gen_key_b64() -> str:
    return base64.urlsafe_b64encode(os.urandom(32)).decode("ascii")


def test_api_key_generation_and_hashing() -> None:
    pepper = "unit-test-pepper-value"
    raw, prefix, digest = generate_api_key(pepper)

    assert raw.startswith(prefix)
    assert prefix.startswith("mm_live_")
    assert len(digest) == 64
    assert hash_api_key(raw, pepper) == digest
    assert hash_api_key(raw, "different-pepper") != digest


def test_hash_api_key_requires_pepper() -> None:
    with pytest.raises(ServiceUnavailableError):
        hash_api_key("mm_live_1234_abcd", "")


def test_secret_cipher_roundtrip_and_tamper_detection() -> None:
    cipher = SecretCipher(_gen_key_b64())
    secret = "sk-upstream-provider-secret"
    enc1 = cipher.encrypt(secret)
    enc2 = cipher.encrypt(secret)

    assert enc1.startswith("v1:")
    assert enc1 != enc2  # random 96-bit nonce
    assert cipher.decrypt(enc1) == secret
    assert cipher.decrypt(enc2) == secret

    tampered = enc1[:-2] + ("AA" if enc1[-2:] != "AA" else "BB")
    with pytest.raises(ServiceUnavailableError):
        cipher.decrypt(tampered)

    other_cipher = SecretCipher(_gen_key_b64())
    with pytest.raises(ServiceUnavailableError):
        other_cipher.decrypt(enc1)


def test_secret_cipher_rejects_invalid_key_length() -> None:
    short_b64 = base64.urlsafe_b64encode(b"too-short").decode("ascii")
    with pytest.raises(ServiceUnavailableError):
        SecretCipher(short_b64)


def test_ssrf_validation_defaults_and_opt_in() -> None:
    assert (
        validate_provider_base_url(
            "https://api.openai.com/",
            allow_private=False,
            resolver=lambda _h: ["104.18.7.192"],
        )
        == "https://api.openai.com"
    )

    for blocked in (
        "http://api.openai.com",
        "https://127.0.0.1:8080",
        "https://10.0.0.5",
        "https://localhost:11434",
        "https://ollama.internal",
        "file:///etc/passwd",
        "https://user:pass@api.openai.com",
        "https://api.openai.com?foo=bar",
    ):
        with pytest.raises(BadRequestError):
            validate_provider_base_url(blocked, allow_private=False)

    # DNS resolving to private IP must be blocked when allow_private=False
    with pytest.raises(BadRequestError):
        validate_provider_base_url(
            "https://rebind.example.com",
            allow_private=False,
            resolver=lambda _h: ["192.168.1.10"],
        )

    # Metadata endpoints remain blocked even with allow_private=True
    for meta in ("http://169.254.169.254/latest", "https://metadata.google.internal"):
        with pytest.raises(BadRequestError):
            validate_provider_base_url(meta, allow_private=True)

    # Explicit opt-in allows local/private Ollama URLs
    assert (
        validate_provider_base_url(
            "http://host.docker.internal:11434/",
            allow_private=True,
        )
        == "http://host.docker.internal:11434"
    )


def test_enforce_tenant_scope_blocks_cross_tenant_access() -> None:
    org_a = uuid.uuid4()
    org_b = uuid.uuid4()
    auth = AuthContext(
        auth_kind="api_key",
        organization_id=org_a,
        team_id=None,
        api_key_id=uuid.uuid4(),
        scopes=frozenset({"org:admin"}),
    )

    assert enforce_tenant_scope(auth, None) == org_a
    assert enforce_tenant_scope(auth, org_a) == org_a
    with pytest.raises(ForbiddenError):
        enforce_tenant_scope(auth, org_b)
