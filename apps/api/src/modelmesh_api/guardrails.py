"""Zero-dependency deterministic prompt and output guardrail detectors."""

import re
from dataclasses import dataclass
from typing import Any, Literal

GuardrailMode = Literal["audit", "redact", "block"]
GuardrailDirection = Literal["input", "output"]

_EMAIL_RE = re.compile(r"\b[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}\b")
_SSN_RE = re.compile(r"\b(?!000|666|9\d{2})\d{3}-(?!00)\d{2}-(?!0000)\d{4}\b")
_PHONE_RE = re.compile(
    r"(?<!\w)(?:\+\d{1,3}[\s.-])?(?:\(\d{3}\)|\d{3})[\s.-]\d{3}[\s.-]\d{4}\b"
)
_CARD_CANDIDATE_RE = re.compile(r"\b(?:\d[ -]*?){13,19}\b")
_SECRET_LEAK_RE = re.compile(
    r"(?:"
    r"\bsk-(?:proj-|live-|test-)?[A-Za-z0-9_-]{16,}\b"
    r"|\bmm_[A-Za-z0-9_-]{16,}\b"
    r"|\bAKIA[0-9A-Z]{16}\b"
    r"|Bearer\s+[A-Za-z0-9._-]{16,}"
    r"|-----BEGIN [A-Z ]*PRIVATE KEY-----"
    r")"
)


def _passes_luhn(candidate: str) -> bool:
    digits = [int(ch) for ch in candidate if ch.isdigit()]
    if len(digits) < 13 or len(digits) > 19:
        return False
    checksum = 0
    parity = len(digits) % 2
    for idx, digit in enumerate(digits):
        if idx % 2 == parity:
            doubled = digit * 2
            checksum += doubled - 9 if doubled > 9 else doubled
        else:
            checksum += digit
    return checksum % 10 == 0


@dataclass(frozen=True, slots=True)
class GuardrailRuleMatch:
    """Structured metadata for a triggered guardrail detector (never holds raw content)."""

    rule_code: str
    match_count: int


@dataclass(frozen=True, slots=True)
class GuardrailEvaluation:
    """Outcome of running active guardrail detectors against a list of text segments."""

    action_taken: Literal["none", "audit", "redact", "block"]
    blocked: bool
    texts: list[str]
    matches: list[GuardrailRuleMatch]


def _apply_pattern(
    text: str,
    pattern: re.Pattern[str],
    rule_code: str,
    mode: GuardrailMode,
    *,
    validator: Any = None,
) -> tuple[str, int]:
    count = 0

    def _replace(match: re.Match[str]) -> str:
        nonlocal count
        raw = match.group(0)
        if validator is not None and not validator(raw):
            return raw
        count += 1
        if mode == "redact":
            return f"[REDACTED:{rule_code.upper()}]"
        return raw

    updated = pattern.sub(_replace, text)
    return updated, count


def evaluate_guardrail_texts(
    texts: list[str],
    *,
    mode: GuardrailMode,
    rules_json: dict[str, Any],
) -> GuardrailEvaluation:
    """Evaluate deterministic detectors without ever storing or returning raw matches."""
    if not texts:
        return GuardrailEvaluation(action_taken="none", blocked=False, texts=texts, matches=[])

    counts: dict[str, int] = {}
    transformed: list[str] = []

    max_chars_raw = rules_json.get("max_input_chars")
    max_chars = int(max_chars_raw) if isinstance(max_chars_raw, int) and max_chars_raw > 0 else 0

    blocked_terms_raw = rules_json.get("blocked_terms") or []
    blocked_terms = [
        str(term).strip()
        for term in blocked_terms_raw
        if isinstance(term, str) and term.strip()
    ]
    blocked_patterns: list[re.Pattern[str]] = [
        re.compile(re.escape(term), re.IGNORECASE) for term in blocked_terms
    ]

    detectors: list[tuple[str, re.Pattern[str], Any]] = []
    if bool(rules_json.get("secret_leak", False)):
        detectors.append(("secret_leak", _SECRET_LEAK_RE, None))
    if bool(rules_json.get("pii_ssn", False)):
        detectors.append(("pii_ssn", _SSN_RE, None))
    if bool(rules_json.get("pii_credit_card", False)):
        detectors.append(("pii_credit_card", _CARD_CANDIDATE_RE, _passes_luhn))
    if bool(rules_json.get("pii_email", False)):
        detectors.append(("pii_email", _EMAIL_RE, None))
    if bool(rules_json.get("pii_phone", False)):
        detectors.append(("pii_phone", _PHONE_RE, None))

    total_chars = sum(len(t) for t in texts)
    if max_chars > 0 and total_chars > max_chars:
        counts["max_input_chars"] = 1

    for segment in texts:
        current = segment
        for rule_code, pattern, validator in detectors:
            current, matched = _apply_pattern(
                current, pattern, rule_code, mode, validator=validator
            )
            if matched > 0:
                counts[rule_code] = counts.get(rule_code, 0) + matched

        for pat in blocked_patterns:
            current, matched = _apply_pattern(current, pat, "blocked_term", mode)
            if matched > 0:
                counts["blocked_term"] = counts.get("blocked_term", 0) + matched

        if max_chars > 0 and mode == "redact" and len(current) > max_chars:
            current = current[:max_chars]

        transformed.append(current)

    if not counts:
        return GuardrailEvaluation(
            action_taken="none",
            blocked=False,
            texts=list(texts),
            matches=[],
        )

    matches = [
        GuardrailRuleMatch(rule_code=code, match_count=count)
        for code, count in sorted(counts.items())
    ]
    blocked = mode == "block"
    final_texts = list(texts) if blocked else transformed
    return GuardrailEvaluation(
        action_taken=mode,
        blocked=blocked,
        texts=final_texts,
        matches=matches,
    )
