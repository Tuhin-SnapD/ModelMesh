"""Persisted webhook outbox, budget threshold deduplication, HMAC signing & async dispatcher."""

import asyncio
import hashlib
import hmac
import json
from datetime import UTC, datetime, timedelta
from decimal import ROUND_HALF_UP, Decimal
from typing import Any
from uuid import UUID

import httpx
import structlog
from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from modelmesh_api.config import Settings
from modelmesh_api.errors import ModelMeshError
from modelmesh_api.middleware import WEBHOOK_DELIVERIES_TOTAL
from modelmesh_api.orm import Budget, BudgetAlertState, WebhookDelivery, WebhookEndpoint
from modelmesh_api.security import SecretCipher, validate_provider_base_url

logger = structlog.get_logger(__name__)

USD_QUANTUM = Decimal("0.00000001")


def sign_webhook_payload(secret: str, timestamp: int, raw_body: bytes) -> str:
    """Compute X-ModelMesh-Signature header value: t=<ts>,v1=<hex_hmac_sha256>."""
    signed = f"{timestamp}.".encode() + raw_body
    digest = hmac.new(secret.encode("utf-8"), signed, hashlib.sha256).hexdigest()
    return f"t={timestamp},v1={digest}"


def verify_webhook_signature(secret: str, signature_header: str, raw_body: bytes) -> bool:
    """Verify an X-ModelMesh-Signature header using constant-time digest comparison."""
    parts: dict[str, str] = {}
    for item in signature_header.split(","):
        if "=" in item:
            k, v = item.strip().split("=", 1)
            parts[k] = v
    raw_ts = parts.get("t")
    sig_hex = parts.get("v1")
    if not raw_ts or not sig_hex or not raw_ts.isdigit():
        return False
    expected = sign_webhook_payload(secret, int(raw_ts), raw_body)
    expected_hex = expected.split("v1=", 1)[1]
    return hmac.compare_digest(expected_hex, sig_hex)


def _normalize_idempotency_key(raw: str) -> str:
    if len(raw) <= 128:
        return raw
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


async def enqueue_webhook_event(
    session: AsyncSession,
    *,
    organization_id: UUID,
    event_type: str,
    idempotency_source_key: str,
    payload: dict[str, Any],
    max_attempts: int = 3,
    now: datetime | None = None,
) -> list[UUID]:
    """Enqueue idempotent outbox deliveries for every enabled subscribed webhook endpoint."""
    ref = now or datetime.now(UTC)
    stmt = select(WebhookEndpoint).where(
        WebhookEndpoint.organization_id == organization_id,
        WebhookEndpoint.is_enabled.is_(True),
    )
    endpoints = list((await session.scalars(stmt)).all())
    delivery_ids: list[UUID] = []

    for endpoint in endpoints:
        subscribed = endpoint.subscribed_events or []
        if event_type not in subscribed and "*" not in subscribed:
            continue
        idem_key = _normalize_idempotency_key(
            f"{event_type}:{idempotency_source_key}:{endpoint.id}"
        )
        ins = (
            pg_insert(WebhookDelivery)
            .values(
                organization_id=organization_id,
                webhook_endpoint_id=endpoint.id,
                idempotency_key=idem_key,
                event_type=event_type,
                payload_json=payload,
                status="pending",
                attempts=0,
                max_attempts=max_attempts,
                next_attempt_at=ref,
            )
            .on_conflict_do_nothing(
                index_elements=["webhook_endpoint_id", "idempotency_key"]
            )
            .returning(WebhookDelivery.id)
        )
        created_id = await session.scalar(ins)
        if created_id is not None:
            delivery_ids.append(created_id)

    return delivery_ids


async def evaluate_budget_alerts_in_session(
    session: AsyncSession,
    *,
    organization_id: UUID,
    budgets: list[Budget],
    max_attempts: int = 3,
    now: datetime | None = None,
) -> list[str]:
    """Atomically deduplicate and enqueue budget threshold & exhaustion alerts per UTC window."""
    if not budgets:
        return []
    ref = now or datetime.now(UTC)
    triggered: list[str] = []

    for budget in budgets:
        utilized = budget.spent_usd + budget.reserved_usd
        threshold_usd = (
            budget.limit_usd * Decimal(budget.alert_threshold_pct) / Decimal("100")
        ).quantize(USD_QUANTUM, rounding=ROUND_HALF_UP)

        levels: list[tuple[str, Decimal, str]] = [
            ("threshold", threshold_usd, "budget.threshold_reached"),
            ("exhausted", budget.limit_usd, "budget.exhausted"),
        ]
        for alert_level, target_usd, event_type in levels:
            if utilized < target_usd:
                continue

            state_ins = (
                pg_insert(BudgetAlertState)
                .values(
                    budget_id=budget.id,
                    period_start=budget.period_start,
                    alert_level=alert_level,
                    triggered_at=ref,
                )
                .on_conflict_do_nothing(
                    index_elements=["budget_id", "period_start", "alert_level"]
                )
                .returning(BudgetAlertState.id)
            )
            inserted = await session.scalar(state_ins)
            if inserted is None:
                continue

            triggered.append(event_type)
            payload: dict[str, Any] = {
                "event_type": event_type,
                "organization_id": str(organization_id),
                "team_id": str(budget.team_id) if budget.team_id else None,
                "budget_id": str(budget.id),
                "scope_type": budget.scope_type,
                "period": budget.period,
                "period_start": budget.period_start.isoformat(),
                "period_end": budget.period_end.isoformat(),
                "limit_usd": str(budget.limit_usd),
                "spent_usd": str(budget.spent_usd),
                "reserved_usd": str(budget.reserved_usd),
                "alert_threshold_pct": budget.alert_threshold_pct,
                "alert_level": alert_level,
                "triggered_at": ref.isoformat(),
            }
            await enqueue_webhook_event(
                session,
                organization_id=organization_id,
                event_type=event_type,
                idempotency_source_key=f"{budget.id}:{budget.period_start.isoformat()}:{alert_level}",
                payload=payload,
                max_attempts=max_attempts,
                now=ref,
            )

    return triggered


class WebhookDispatcher:
    """Bounded concurrent webhook outbox dispatcher with exponential backoff."""

    def __init__(self, settings: Settings, http_client: httpx.AsyncClient) -> None:
        self._settings = settings
        self._http_client = http_client
        self._semaphore = asyncio.Semaphore(settings.webhook_max_concurrency)

    async def _send_single(
        self,
        delivery_id: UUID,
        endpoint_url: str,
        encrypted_secret: str,
        event_type: str,
        payload_json: dict[str, Any],
        now_epoch: int,
    ) -> tuple[UUID, bool, bool, int | None, str | None]:
        """Execute one bounded HTTP POST delivery; returns (id, ok, retryable, status, error)."""
        async with self._semaphore:
            try:
                validate_provider_base_url(
                    endpoint_url,
                    allow_private=self._settings.allow_private_provider_urls,
                )
                secret = SecretCipher(self._settings.encryption_key).decrypt(encrypted_secret)
            except ModelMeshError as exc:
                return delivery_id, False, False, None, exc.message[:250]

            raw_body = json.dumps(
                payload_json, separators=(",", ":"), sort_keys=True
            ).encode("utf-8")
            signature = sign_webhook_payload(secret, now_epoch, raw_body)
            headers = {
                "Content-Type": "application/json",
                "X-ModelMesh-Event": event_type,
                "X-ModelMesh-Delivery-ID": str(delivery_id),
                "X-ModelMesh-Timestamp": str(now_epoch),
                "X-ModelMesh-Signature": signature,
            }
            try:
                resp = await self._http_client.post(
                    endpoint_url,
                    content=raw_body,
                    headers=headers,
                    timeout=self._settings.webhook_timeout_seconds,
                    follow_redirects=False,
                )
            except httpx.HTTPError as exc:
                return delivery_id, False, True, None, type(exc).__name__[:250]

            if 200 <= resp.status_code < 300:
                return delivery_id, True, False, resp.status_code, None
            if resp.status_code == 429 or resp.status_code >= 500:
                return delivery_id, False, True, resp.status_code, f"HTTP {resp.status_code}"
            return delivery_id, False, False, resp.status_code, f"HTTP {resp.status_code}"

    async def dispatch_due_deliveries(
        self,
        session_factory: async_sessionmaker[AsyncSession],
        *,
        batch_size: int = 25,
        now: datetime | None = None,
    ) -> int:
        """Fetch due pending deliveries, send with bounded concurrency, and persist outcomes."""
        ref = now or datetime.now(UTC)
        now_epoch = int(ref.timestamp())

        async with session_factory() as session:
            stmt = (
                select(WebhookDelivery, WebhookEndpoint)
                .join(
                    WebhookEndpoint,
                    WebhookDelivery.webhook_endpoint_id == WebhookEndpoint.id,
                )
                .where(
                    WebhookDelivery.status == "pending",
                    (
                        WebhookDelivery.next_attempt_at.is_(None)
                        | (WebhookDelivery.next_attempt_at <= ref)
                    ),
                )
                .order_by(
                    WebhookDelivery.next_attempt_at.asc().nullsfirst(),
                    WebhookDelivery.created_at.asc(),
                )
                .limit(batch_size)
            )
            rows = (await session.execute(stmt)).all()
            if not rows:
                return 0

            tasks = [
                self._send_single(
                    delivery.id,
                    endpoint.url,
                    endpoint.encrypted_secret,
                    delivery.event_type,
                    delivery.payload_json,
                    now_epoch,
                )
                for delivery, endpoint in rows
            ]
            results = await asyncio.gather(*tasks)
            by_id = {delivery.id: delivery for delivery, _ in rows}

            processed = 0
            for delivery_id, ok, retryable, http_status, last_error in results:
                delivery = by_id[delivery_id]
                delivery.attempts += 1
                delivery.http_status = http_status
                delivery.last_error = last_error
                delivery.updated_at = ref

                if ok:
                    delivery.status = "succeeded"
                    delivery.delivered_at = ref
                    delivery.next_attempt_at = None
                    WEBHOOK_DELIVERIES_TOTAL.labels(
                        event_type=delivery.event_type, status="succeeded"
                    ).inc()
                elif retryable and delivery.attempts < delivery.max_attempts:
                    delay = self._settings.webhook_retry_base_seconds * (
                        2 ** max(0, delivery.attempts - 1)
                    )
                    delivery.status = "pending"
                    delivery.next_attempt_at = ref + timedelta(seconds=delay)
                    WEBHOOK_DELIVERIES_TOTAL.labels(
                        event_type=delivery.event_type, status="retry_scheduled"
                    ).inc()
                else:
                    delivery.status = "failed"
                    delivery.next_attempt_at = None
                    WEBHOOK_DELIVERIES_TOTAL.labels(
                        event_type=delivery.event_type, status="failed"
                    ).inc()
                processed += 1

            await session.commit()
            return processed
