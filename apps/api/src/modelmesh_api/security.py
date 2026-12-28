"""Cryptographic helpers for API key hashing, AES-256-GCM secrets, and SSRF validation."""

import base64
import hashlib
import hmac
import ipaddress
import os
import secrets
import socket
from collections.abc import Callable
from urllib.parse import urlsplit

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import AESGCM

from modelmesh_api.errors import BadRequestError, ServiceUnavailableError

KEY_PREFIX_TAG = "mm_live_"
_METADATA_HOSTS = frozenset({"metadata.google.internal", "metadata.goog"})
_METADATA_IPS = frozenset({"169.254.169.254", "fd00:ec2::254"})


def hash_api_key(raw_key: str, pepper: str) -> str:
    """Compute keyed HMAC-SHA256 hex digest for a tenant API key."""
    if not pepper:
        raise ServiceUnavailableError(
            "API key pepper is not configured.",
            code="security_configuration_error",
        )
    return hmac.new(
        pepper.encode("utf-8"),
        raw_key.encode("utf-8"),
        hashlib.sha256,
    ).hexdigest()


def generate_api_key(pepper: str) -> tuple[str, str, str]:
    """Generate (raw_key, key_prefix, key_hash) for a new tenant API key."""
    prefix_hex = secrets.token_hex(4)
    key_prefix = f"{KEY_PREFIX_TAG}{prefix_hex}"
    secret_part = secrets.token_urlsafe(24)
    raw_key = f"{key_prefix}_{secret_part}"
    key_hash = hash_api_key(raw_key, pepper)
    return raw_key, key_prefix, key_hash


class SecretCipher:
    """AES-256-GCM envelope encryption for stored upstream provider API keys."""

    def __init__(self, encoded_key: str) -> None:
        self._key = self._decode_key(encoded_key) if encoded_key else None

    @staticmethod
    def _decode_key(encoded_key: str) -> bytes:
        try:
            raw = base64.urlsafe_b64decode(encoded_key.encode("ascii"))
        except Exception as exc:
            raise ServiceUnavailableError(
                "Invalid encryption key encoding.",
                code="security_configuration_error",
            ) from exc
        if len(raw) != 32:
            raise ServiceUnavailableError(
                "Encryption key must decode to exactly 32 bytes for AES-256-GCM.",
                code="security_configuration_error",
            )
        return raw

    def _require_key(self) -> bytes:
        if self._key is None:
            raise ServiceUnavailableError(
                "Provider encryption key is not configured.",
                code="security_configuration_error",
            )
        return self._key

    def encrypt(self, plaintext: str) -> str:
        """Encrypt a plaintext provider secret with a fresh 96-bit nonce."""
        key = self._require_key()
        nonce = os.urandom(12)
        ciphertext = AESGCM(key).encrypt(nonce, plaintext.encode("utf-8"), None)
        payload = base64.urlsafe_b64encode(nonce + ciphertext).decode("ascii")
        return f"v1:{payload}"

    def decrypt(self, token: str) -> str:
        """Decrypt a versioned AES-256-GCM ciphertext token."""
        key = self._require_key()
        if not token.startswith("v1:"):
            raise ServiceUnavailableError(
                "Unsupported encrypted credential version.",
                code="security_configuration_error",
            )
        try:
            raw = base64.urlsafe_b64decode(token[3:].encode("ascii"))
            if len(raw) <= 12:
                raise ValueError("Ciphertext payload too short")
            nonce, ciphertext = raw[:12], raw[12:]
            plaintext = AESGCM(key).decrypt(nonce, ciphertext, None)
            return plaintext.decode("utf-8")
        except (ValueError, InvalidTag) as exc:
            raise ServiceUnavailableError(
                "Failed to decrypt provider credential.",
                code="security_configuration_error",
            ) from exc


def _is_disallowed_ip(
    addr: ipaddress.IPv4Address | ipaddress.IPv6Address,
    *,
    allow_private: bool,
) -> bool:
    if str(addr) in _METADATA_IPS or addr.is_link_local or addr.is_multicast or addr.is_unspecified:
        return True
    return bool(not allow_private and (addr.is_private or addr.is_loopback or addr.is_reserved))


def validate_provider_base_url(
    base_url: str,
    *,
    allow_private: bool,
    resolver: Callable[[str], list[str]] | None = None,
) -> str:
    """Validate an upstream provider base URL against SSRF and insecure-scheme risks."""
    cleaned = base_url.strip().rstrip("/")
    parsed = urlsplit(cleaned)

    if parsed.scheme not in {"http", "https"}:
        raise BadRequestError(
            "Provider base_url must use http or https.",
            code="invalid_provider_url",
            param="base_url",
        )
    if parsed.username or parsed.password:
        raise BadRequestError(
            "Provider base_url must not contain embedded credentials.",
            code="invalid_provider_url",
            param="base_url",
        )
    if parsed.query or parsed.fragment:
        raise BadRequestError(
            "Provider base_url must not contain query parameters or fragments.",
            code="invalid_provider_url",
            param="base_url",
        )
    hostname = (parsed.hostname or "").strip().lower()
    if not hostname:
        raise BadRequestError(
            "Provider base_url must include a valid hostname.",
            code="invalid_provider_url",
            param="base_url",
        )

    if parsed.scheme == "http" and not allow_private:
        raise BadRequestError(
            "Plaintext http provider URLs require MODELMESH_ALLOW_PRIVATE_PROVIDER_URLS=true.",
            code="insecure_provider_url",
            param="base_url",
        )

    if hostname in _METADATA_HOSTS or hostname in _METADATA_IPS:
        raise BadRequestError(
            "Provider base_url cannot target cloud metadata endpoints.",
            code="ssrf_blocked_url",
            param="base_url",
        )

    try:
        ip_literal = ipaddress.ip_address(hostname)
    except ValueError:
        ip_literal = None

    if ip_literal is not None:
        if _is_disallowed_ip(ip_literal, allow_private=allow_private):
            raise BadRequestError(
                "Provider base_url IP address is not permitted.",
                code="ssrf_blocked_url",
                param="base_url",
            )
        return cleaned

    if not allow_private and (
        hostname == "localhost"
        or hostname.endswith(".localhost")
        or hostname.endswith(".local")
        or hostname.endswith(".internal")
    ):
        raise BadRequestError(
            "Private or local provider hostnames require explicit opt-in.",
            code="ssrf_blocked_url",
            param="base_url",
        )

    resolved_ips: list[str] = []
    if resolver is not None:
        resolved_ips = resolver(hostname)
    else:
        try:
            infos = socket.getaddrinfo(hostname, None, proto=socket.IPPROTO_TCP)
            resolved_ips = [str(info[4][0]) for info in infos]
        except OSError:
            resolved_ips = []

    for ip_str in resolved_ips:
        try:
            addr = ipaddress.ip_address(ip_str)
        except ValueError:
            continue
        if _is_disallowed_ip(addr, allow_private=allow_private):
            raise BadRequestError(
                "Provider base_url resolves to a restricted network address.",
                code="ssrf_blocked_url",
                param="base_url",
            )

    return cleaned
