"""Unit tests for zero-dependency deterministic prompt/output guardrails."""

import uuid

from modelmesh_api.config import Settings
from modelmesh_api.events import KafkaEventPublisher
from modelmesh_api.guardrails import evaluate_guardrail_texts


class _RecordingProducer:
    def __init__(self) -> None:
        self.messages: list[tuple[str, str, dict[str, object]]] = []

    async def send_and_wait(
        self, topic: str, *, key: str, value: dict[str, object]
    ) -> None:
        self.messages.append((topic, key, value))

    async def stop(self) -> None:
        return None


def test_guardrail_redact_pii_and_secrets_with_luhn() -> None:
    rules = {
        "pii_email": True,
        "pii_ssn": True,
        "pii_credit_card": True,
        "pii_phone": True,
        "secret_leak": True,
        "blocked_terms": ["project-x-secret"],
    }
    raw = (
        "Email alice@example.com, SSN 123-45-6789, card 4111-1111-1111-1111, "
        "fake 4111-1111-1111-1112, key sk-live-abcdefghijklmnop1234, "
        "and mention project-x-secret."
    )
    res = evaluate_guardrail_texts([raw], mode="redact", rules_json=rules)

    assert res.action_taken == "redact"
    assert res.blocked is False
    out = res.texts[0]
    assert "alice@example.com" not in out
    assert "123-45-6789" not in out
    assert "4111-1111-1111-1111" not in out
    assert "4111-1111-1111-1112" in out  # fails Luhn check, left untouched
    assert "sk-live-abcdefghijklmnop1234" not in out
    assert "project-x-secret" not in out
    assert "[REDACTED:PII_EMAIL]" in out
    assert "[REDACTED:PII_SSN]" in out
    assert "[REDACTED:PII_CREDIT_CARD]" in out
    assert "[REDACTED:SECRET_LEAK]" in out
    assert "[REDACTED:BLOCKED_TERM]" in out

    by_code = {m.rule_code: m.match_count for m in res.matches}
    assert by_code == {
        "blocked_term": 1,
        "pii_credit_card": 1,
        "pii_email": 1,
        "pii_ssn": 1,
        "secret_leak": 1,
    }


def test_guardrail_block_and_audit_and_max_chars() -> None:
    rules = {"pii_email": True, "max_input_chars": 10}
    text = "bob@example.com"

    blocked = evaluate_guardrail_texts([text], mode="block", rules_json=rules)
    assert blocked.action_taken == "block"
    assert blocked.blocked is True
    assert blocked.texts == [text]
    assert {m.rule_code for m in blocked.matches} == {"max_input_chars", "pii_email"}

    audited = evaluate_guardrail_texts([text], mode="audit", rules_json=rules)
    assert audited.action_taken == "audit"
    assert audited.blocked is False
    assert audited.texts == [text]


async def test_guardrail_kafka_event_never_contains_raw_prompt_or_pii() -> None:
    settings = Settings(
        _env_file=None,
        kafka_enabled=True,
        kafka_guardrails_topic="modelmesh.guardrail.events.v1",
    )
    pub = KafkaEventPublisher(settings)
    rec = _RecordingProducer()
    pub._producer = rec  # type: ignore[assignment]

    await pub.publish_guardrail_event(
        request_id="req-guard-1",
        trace_id="0" * 32,
        organization_id=uuid.uuid4(),
        team_id=None,
        policy_id=uuid.uuid4(),
        direction="input",
        rule_code="pii_ssn",
        action_taken="block",
        match_count=1,
    )
    assert len(rec.messages) == 1
    topic, _, payload = rec.messages[0]
    assert topic == "modelmesh.guardrail.events.v1"
    assert payload["rule_code"] == "pii_ssn"
    assert payload["action_taken"] == "block"
    assert "prompt" not in payload
    assert "messages" not in payload
    assert "input" not in payload
