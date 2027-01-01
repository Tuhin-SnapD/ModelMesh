"""Decimal financial accounting, concurrency-safe budget reservations, and idempotent settlement."""

from dataclasses import dataclass
from datetime import UTC, datetime
from decimal import ROUND_HALF_UP, Decimal
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import AsyncSession

from modelmesh_api.errors import RateLimitExceededError
from modelmesh_api.orm import Budget, UsageLedger
from modelmesh_api.repositories import compute_utc_window
from modelmesh_api.webhooks import evaluate_budget_alerts_in_session

ONE_MILLION = Decimal("1000000")
USD_QUANTUM = Decimal("0.00000001")


def compute_cost_usd(
    *,
    prompt_tokens: int,
    completion_tokens: int,
    input_cost_per_1m_usd: Decimal,
    output_cost_per_1m_usd: Decimal,
) -> Decimal:
    """Compute exact Decimal USD cost rounded to 8 decimal places."""
    raw = (
        Decimal(max(0, prompt_tokens)) * input_cost_per_1m_usd
        + Decimal(max(0, completion_tokens)) * output_cost_per_1m_usd
    ) / ONE_MILLION
    return raw.quantize(USD_QUANTUM, rounding=ROUND_HALF_UP)


@dataclass(frozen=True, slots=True)
class BudgetReservation:
    budget_ids: tuple[UUID, ...]
    reserved_usd: Decimal


@dataclass(frozen=True, slots=True)
class UsageSettlementRequest:
    request_id: str
    trace_id: str | None
    organization_id: UUID
    team_id: UUID | None
    api_key_id: UUID
    provider_id: UUID | None
    model_id: UUID | None
    requested_model: str
    upstream_model: str | None
    routing_strategy: str
    is_streaming: bool
    status: str
    http_status: int
    prompt_tokens: int
    completion_tokens: int
    total_tokens: int
    cost_usd: Decimal
    usage_estimated: bool
    latency_ms: int
    ttft_ms: int | None
    failover_attempts: int
    error_code: str | None
    reserved_budget_ids: tuple[UUID, ...]
    reserved_usd: Decimal
    endpoint_type: str = "chat_completions"
    cache_hit: bool = False
    guardrail_action: str = "none"
    webhook_max_attempts: int = 3


@dataclass(frozen=True, slots=True)
class SettlementResult:
    created: bool
    ledger_id: UUID | None


async def _ensure_active_budget_windows(
    session: AsyncSession,
    *,
    organization_id: UUID,
    team_id: UUID | None,
    now: datetime,
) -> None:
    """Lazily roll over expired daily/monthly budget rules into the active UTC window."""
    for scope_type, scoped_team_id in (
        [("organization", None)] + ([("team", team_id)] if team_id is not None else [])
    ):
        for period in ("daily", "monthly"):
            active_stmt = select(Budget.id).where(
                Budget.organization_id == organization_id,
                Budget.scope_type == scope_type,
                Budget.period == period,
                Budget.period_start <= now,
                Budget.period_end > now,
            )
            if scoped_team_id is None:
                active_stmt = active_stmt.where(Budget.team_id.is_(None))
            else:
                active_stmt = active_stmt.where(Budget.team_id == scoped_team_id)

            if (await session.scalar(active_stmt)) is not None:
                continue

            latest_stmt = (
                select(Budget)
                .where(
                    Budget.organization_id == organization_id,
                    Budget.scope_type == scope_type,
                    Budget.period == period,
                    Budget.period_end <= now,
                )
                .order_by(Budget.period_end.desc())
                .limit(1)
            )
            if scoped_team_id is None:
                latest_stmt = latest_stmt.where(Budget.team_id.is_(None))
            else:
                latest_stmt = latest_stmt.where(Budget.team_id == scoped_team_id)

            template = await session.scalar(latest_stmt)
            if template is None:
                continue

            win_start, win_end = compute_utc_window(period, now)
            stmt = (
                pg_insert(Budget)
                .values(
                    organization_id=organization_id,
                    team_id=scoped_team_id,
                    scope_type=scope_type,
                    period=period,
                    period_start=win_start,
                    period_end=win_end,
                    limit_usd=template.limit_usd,
                    reserved_usd=Decimal("0"),
                    spent_usd=Decimal("0"),
                    hard_limit=template.hard_limit,
                    alert_threshold_pct=template.alert_threshold_pct,
                )
                .on_conflict_do_nothing()
            )
            await session.execute(stmt)


async def reserve_budget(
    session: AsyncSession,
    *,
    organization_id: UUID,
    team_id: UUID | None,
    estimated_cost_usd: Decimal,
    now: datetime | None = None,
) -> BudgetReservation:
    """Atomically reserve estimated spend across active org and team budgets."""
    ref = now or datetime.now(UTC)
    reserve_amount = estimated_cost_usd.quantize(USD_QUANTUM, rounding=ROUND_HALF_UP)

    await _ensure_active_budget_windows(
        session,
        organization_id=organization_id,
        team_id=team_id,
        now=ref,
    )

    stmt = (
        select(Budget)
        .where(
            Budget.organization_id == organization_id,
            Budget.period_start <= ref,
            Budget.period_end > ref,
        )
        .order_by(Budget.id.asc())
        .with_for_update()
    )
    if team_id is None:
        stmt = stmt.where(Budget.team_id.is_(None))
    else:
        stmt = stmt.where(Budget.team_id.is_(None) | (Budget.team_id == team_id))

    budgets = list((await session.scalars(stmt)).all())
    if not budgets:
        await session.commit()
        return BudgetReservation(budget_ids=(), reserved_usd=Decimal("0"))

    for budget in budgets:
        if budget.hard_limit:
            projected = budget.spent_usd + budget.reserved_usd + reserve_amount
            if (budget.spent_usd + budget.reserved_usd) >= budget.limit_usd or (
                reserve_amount > Decimal("0") and projected > budget.limit_usd
            ):
                await session.rollback()
                retry_sec = max(1, int((budget.period_end - ref).total_seconds()))
                raise RateLimitExceededError(
                    f"{budget.scope_type.capitalize()} {budget.period} budget exceeded.",
                    code="budget_exceeded",
                    retry_after_seconds=retry_sec,
                )

    budget_ids: list[UUID] = []
    for budget in budgets:
        budget.reserved_usd = (budget.reserved_usd + reserve_amount).quantize(
            USD_QUANTUM, rounding=ROUND_HALF_UP
        )
        budget_ids.append(budget.id)

    await session.commit()
    return BudgetReservation(budget_ids=tuple(budget_ids), reserved_usd=reserve_amount)


async def settle_usage(
    session: AsyncSession,
    payload: UsageSettlementRequest,
) -> SettlementResult:
    """Idempotently record usage_ledger and settle budget reservations in one transaction."""
    cost = payload.cost_usd.quantize(USD_QUANTUM, rounding=ROUND_HALF_UP)
    reserved = payload.reserved_usd.quantize(USD_QUANTUM, rounding=ROUND_HALF_UP)

    insert_stmt = (
        pg_insert(UsageLedger)
        .values(
            request_id=payload.request_id,
            trace_id=payload.trace_id,
            organization_id=payload.organization_id,
            team_id=payload.team_id,
            api_key_id=payload.api_key_id,
            provider_id=payload.provider_id,
            model_id=payload.model_id,
            requested_model=payload.requested_model,
            upstream_model=payload.upstream_model,
            routing_strategy=payload.routing_strategy,
            endpoint_type=payload.endpoint_type,
            is_streaming=payload.is_streaming,
            cache_hit=payload.cache_hit,
            guardrail_action=payload.guardrail_action,
            status=payload.status,
            http_status=payload.http_status,
            prompt_tokens=max(0, payload.prompt_tokens),
            completion_tokens=max(0, payload.completion_tokens),
            total_tokens=max(0, payload.total_tokens),
            cost_usd=cost,
            usage_estimated=payload.usage_estimated,
            latency_ms=max(0, payload.latency_ms),
            ttft_ms=payload.ttft_ms,
            failover_attempts=max(0, payload.failover_attempts),
            error_code=payload.error_code,
        )
        .on_conflict_do_nothing(index_elements=["request_id"])
        .returning(UsageLedger.id)
    )

    inserted_id = await session.scalar(insert_stmt)
    if inserted_id is None:
        await session.rollback()
        return SettlementResult(created=False, ledger_id=None)

    if payload.reserved_budget_ids:
        budget_stmt = (
            select(Budget)
            .where(
                Budget.id.in_(payload.reserved_budget_ids),
                Budget.organization_id == payload.organization_id,
            )
            .order_by(Budget.id.asc())
            .with_for_update()
        )
        budgets = list((await session.scalars(budget_stmt)).all())
        for budget in budgets:
            new_reserved = max(Decimal("0"), budget.reserved_usd - reserved)
            budget.reserved_usd = new_reserved.quantize(USD_QUANTUM, rounding=ROUND_HALF_UP)
            budget.spent_usd = (budget.spent_usd + cost).quantize(
                USD_QUANTUM, rounding=ROUND_HALF_UP
            )
        await evaluate_budget_alerts_in_session(
            session,
            organization_id=payload.organization_id,
            budgets=budgets,
            max_attempts=payload.webhook_max_attempts,
        )

    await session.commit()
    return SettlementResult(created=True, ledger_id=inserted_id)
