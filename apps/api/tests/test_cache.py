"""Unit tests for tenant-isolated Redis exact-match inference cache."""

import uuid
from typing import Any

from modelmesh_api.cache import InferenceCache, build_cache_key, is_cache_eligible


class _FakeRedisCacheClient:
    def __init__(self) -> None:
        self.store: dict[str, str] = {}

    async def get(self, key: str) -> str | None:
        return self.store.get(key)

    async def setex(self, key: str, _ttl: int, val: str) -> None:
        self.store[key] = val


def test_cache_eligibility_and_explicit_bypass() -> None:
    assert is_cache_eligible(
        cache_enabled_global=True,
        policy_cache_enabled=True,
        cache_header=None,
        stream=False,
        temperature=None,
    ) == (True, False)
    assert is_cache_eligible(
        cache_enabled_global=True,
        policy_cache_enabled=True,
        cache_header="auto",
        stream=False,
        temperature=0.0,
    ) == (True, False)
    assert is_cache_eligible(
        cache_enabled_global=True,
        policy_cache_enabled=True,
        cache_header="bypass",
        stream=False,
        temperature=0.0,
    ) == (False, True)
    assert is_cache_eligible(
        cache_enabled_global=True,
        policy_cache_enabled=True,
        cache_header=None,
        stream=True,
        temperature=0.0,
    ) == (False, False)
    assert is_cache_eligible(
        cache_enabled_global=True,
        policy_cache_enabled=True,
        cache_header=None,
        stream=False,
        temperature=0.7,
    ) == (False, False)


def test_cache_key_strictly_isolates_tenants_models_and_params() -> None:
    org_a = uuid.uuid4()
    org_b = uuid.uuid4()
    base_payload: dict[str, Any] = {
        "messages": [{"role": "user", "content": "hello"}],
        "temperature": 0.0,
    }
    key_a = build_cache_key(
        organization_id=org_a,
        endpoint_type="chat_completions",
        public_model="gpt-4o-mini",
        canonical_payload=base_payload,
    )
    key_b = build_cache_key(
        organization_id=org_b,
        endpoint_type="chat_completions",
        public_model="gpt-4o-mini",
        canonical_payload=base_payload,
    )
    key_other_model = build_cache_key(
        organization_id=org_a,
        endpoint_type="chat_completions",
        public_model="gpt-4o",
        canonical_payload=base_payload,
    )
    key_other_param = build_cache_key(
        organization_id=org_a,
        endpoint_type="chat_completions",
        public_model="gpt-4o-mini",
        canonical_payload={**base_payload, "max_tokens": 128},
    )

    assert key_a != key_b
    assert key_a != key_other_model
    assert key_a != key_other_param
    assert key_a == build_cache_key(
        organization_id=org_a,
        endpoint_type="chat_completions",
        public_model="gpt-4o-mini",
        canonical_payload={"temperature": 0.0, "messages": [{"content": "hello", "role": "user"}]},
    )


async def test_inference_cache_roundtrip() -> None:
    fake = _FakeRedisCacheClient()
    cache = InferenceCache(fake)  # type: ignore[arg-type]
    key = build_cache_key(
        organization_id=uuid.uuid4(),
        endpoint_type="embeddings",
        public_model="text-embedding-3-small",
        canonical_payload={"input": ["modelmesh"]},
    )
    assert await cache.get_json(key, endpoint_type="embeddings") is None

    expected = {"object": "list", "data": [{"index": 0, "embedding": [0.1, 0.2]}]}
    await cache.set_json(key, expected, ttl_seconds=60, endpoint_type="embeddings")
    assert await cache.get_json(key, endpoint_type="embeddings") == expected
