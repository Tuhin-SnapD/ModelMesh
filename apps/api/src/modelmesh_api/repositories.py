"""Tenant-isolated database repositories for control-plane entities."""

from datetime import UTC, datetime, timedelta
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import joinedload

from modelmesh_api.config import Settings
from modelmesh_api.errors import BadRequestError, ConflictError, NotFoundError
from modelmesh_api.orm import (
    ApiKey,
    Budget,
    ModelCatalog,
    Organization,
    Provider,
    RoutingPolicy,
    Team,
    UsageLedger,
)
from modelmesh_api.schemas_admin import (
    ApiKeyCreate,
    BudgetCreate,
    ModelCreate,
    ModelUpdate,
    OrganizationCreate,
    ProviderCreate,
    ProviderUpdate,
    RoutingPolicyUpsert,
    TeamCreate,
)
from modelmesh_api.security import SecretCipher, generate_api_key, validate_provider_base_url


def compute_utc_window(period: str, now: datetime | None = None) -> tuple[datetime, datetime]:
    """Compute aligned UTC [period_start, period_end) bounds for daily or monthly budgets."""
    ref = (now or datetime.now(UTC)).astimezone(UTC)
    if period == "daily":
        start = ref.replace(hour=0, minute=0, second=0, microsecond=0)
        return start, start + timedelta(days=1)
    start = ref.replace(day=1, hour=0, minute=0, second=0, microsecond=0)
    if start.month == 12:
        end = start.replace(year=start.year + 1, month=1)
    else:
        end = start.replace(month=start.month + 1)
    return start, end


async def _commit_or_conflict(session: AsyncSession, message: str) -> None:
    try:
        await session.commit()
    except IntegrityError as exc:
        await session.rollback()
        raise ConflictError(message) from exc


async def create_organization(session: AsyncSession, payload: OrganizationCreate) -> Organization:
    org = Organization(
        name=payload.name,
        slug=payload.slug,
        default_rpm=payload.default_rpm,
        default_tpm=payload.default_tpm,
    )
    session.add(org)
    await _commit_or_conflict(session, "Organization slug already exists.")
    await session.refresh(org)
    return org


async def get_organization(session: AsyncSession, organization_id: UUID) -> Organization:
    org = await session.get(Organization, organization_id)
    if org is None:
        raise NotFoundError("Organization not found.")
    return org


async def list_organizations(session: AsyncSession) -> list[Organization]:
    stmt = select(Organization).order_by(Organization.created_at.desc())
    return list((await session.scalars(stmt)).all())


async def create_team(
    session: AsyncSession, organization_id: UUID, payload: TeamCreate
) -> Team:
    await get_organization(session, organization_id)
    team = Team(
        organization_id=organization_id,
        name=payload.name,
        slug=payload.slug,
    )
    session.add(team)
    await _commit_or_conflict(session, "Team slug already exists in organization.")
    await session.refresh(team)
    return team


async def list_teams(session: AsyncSession, organization_id: UUID) -> list[Team]:
    stmt = (
        select(Team)
        .where(Team.organization_id == organization_id)
        .order_by(Team.created_at.asc())
    )
    return list((await session.scalars(stmt)).all())


async def _assert_team_in_org(
    session: AsyncSession, organization_id: UUID, team_id: UUID | None
) -> None:
    if team_id is None:
        return
    stmt = select(Team.id).where(Team.id == team_id, Team.organization_id == organization_id)
    if (await session.scalar(stmt)) is None:
        raise NotFoundError("Team not found in organization.")


async def create_api_key(
    session: AsyncSession,
    organization_id: UUID,
    payload: ApiKeyCreate,
    settings: Settings,
) -> tuple[ApiKey, str]:
    await get_organization(session, organization_id)
    await _assert_team_in_org(session, organization_id, payload.team_id)

    raw_key, key_prefix, key_hash = generate_api_key(settings.api_key_pepper)
    record = ApiKey(
        organization_id=organization_id,
        team_id=payload.team_id,
        name=payload.name,
        key_prefix=key_prefix,
        key_hash=key_hash,
        scopes=list(dict.fromkeys(payload.scopes)),
        rate_limit_rpm=payload.rate_limit_rpm,
        rate_limit_tpm=payload.rate_limit_tpm,
        expires_at=payload.expires_at,
    )
    session.add(record)
    await _commit_or_conflict(session, "API key creation conflict.")
    await session.refresh(record)
    return record, raw_key


async def list_api_keys(session: AsyncSession, organization_id: UUID) -> list[ApiKey]:
    stmt = (
        select(ApiKey)
        .where(ApiKey.organization_id == organization_id)
        .order_by(ApiKey.created_at.desc())
    )
    return list((await session.scalars(stmt)).all())


async def revoke_api_key(
    session: AsyncSession, organization_id: UUID, key_id: UUID
) -> ApiKey:
    stmt = select(ApiKey).where(ApiKey.id == key_id, ApiKey.organization_id == organization_id)
    record = await session.scalar(stmt)
    if record is None:
        raise NotFoundError("API key not found.")
    if record.status != "revoked":
        record.status = "revoked"
        record.revoked_at = datetime.now(UTC)
        await session.commit()
        await session.refresh(record)
    return record


async def rotate_api_key(
    session: AsyncSession,
    organization_id: UUID,
    key_id: UUID,
    settings: Settings,
) -> tuple[ApiKey, str]:
    stmt = select(ApiKey).where(ApiKey.id == key_id, ApiKey.organization_id == organization_id)
    old = await session.scalar(stmt)
    if old is None:
        raise NotFoundError("API key not found.")

    now = datetime.now(UTC)
    old.status = "revoked"
    old.revoked_at = now

    raw_key, key_prefix, key_hash = generate_api_key(settings.api_key_pepper)
    replacement = ApiKey(
        organization_id=organization_id,
        team_id=old.team_id,
        name=old.name,
        key_prefix=key_prefix,
        key_hash=key_hash,
        scopes=list(old.scopes),
        rate_limit_rpm=old.rate_limit_rpm,
        rate_limit_tpm=old.rate_limit_tpm,
        expires_at=old.expires_at,
    )
    session.add(replacement)
    await _commit_or_conflict(session, "API key rotation conflict.")
    await session.refresh(replacement)
    return replacement, raw_key


async def create_provider(
    session: AsyncSession,
    organization_id: UUID,
    payload: ProviderCreate,
    settings: Settings,
) -> Provider:
    await get_organization(session, organization_id)
    validated_url = validate_provider_base_url(
        payload.base_url,
        allow_private=settings.allow_private_provider_urls,
    )
    encrypted_key: str | None = None
    if payload.api_key is not None:
        encrypted_key = SecretCipher(settings.encryption_key).encrypt(payload.api_key)
    elif payload.provider_type != "ollama":
        raise BadRequestError(
            "api_key is required for OpenAI and Anthropic providers.",
            code="missing_provider_api_key",
            param="api_key",
        )

    provider = Provider(
        organization_id=organization_id,
        name=payload.name,
        provider_type=payload.provider_type,
        base_url=validated_url,
        encrypted_api_key=encrypted_key,
        config_json=payload.config_json,
        priority=payload.priority,
    )
    session.add(provider)
    await _commit_or_conflict(session, "Provider name already exists in organization.")
    await session.refresh(provider)
    return provider


async def list_providers(session: AsyncSession, organization_id: UUID) -> list[Provider]:
    stmt = (
        select(Provider)
        .where(Provider.organization_id == organization_id)
        .order_by(Provider.priority.asc(), Provider.name.asc())
    )
    return list((await session.scalars(stmt)).all())


async def update_provider(
    session: AsyncSession,
    organization_id: UUID,
    provider_id: UUID,
    payload: ProviderUpdate,
    settings: Settings,
) -> Provider:
    stmt = select(Provider).where(
        Provider.id == provider_id,
        Provider.organization_id == organization_id,
    )
    provider = await session.scalar(stmt)
    if provider is None:
        raise NotFoundError("Provider not found.")

    if payload.base_url is not None:
        provider.base_url = validate_provider_base_url(
            payload.base_url,
            allow_private=settings.allow_private_provider_urls,
        )
    if payload.api_key is not None:
        provider.encrypted_api_key = SecretCipher(settings.encryption_key).encrypt(payload.api_key)
    if payload.config_json is not None:
        provider.config_json = payload.config_json
    if payload.priority is not None:
        provider.priority = payload.priority
    if payload.status is not None:
        provider.status = payload.status

    await _commit_or_conflict(session, "Provider update conflict.")
    await session.refresh(provider)
    return provider


async def create_model(
    session: AsyncSession, organization_id: UUID, payload: ModelCreate
) -> ModelCatalog:
    stmt = select(Provider.id).where(
        Provider.id == payload.provider_id,
        Provider.organization_id == organization_id,
    )
    if (await session.scalar(stmt)) is None:
        raise NotFoundError("Provider not found in organization.")

    model = ModelCatalog(
        organization_id=organization_id,
        provider_id=payload.provider_id,
        public_model=payload.public_model,
        upstream_model=payload.upstream_model,
        capabilities=payload.capabilities,
        input_cost_per_1m_usd=payload.input_cost_per_1m_usd,
        output_cost_per_1m_usd=payload.output_cost_per_1m_usd,
        weight=payload.weight,
        is_enabled=payload.is_enabled,
    )
    session.add(model)
    await _commit_or_conflict(session, "Model mapping already exists for provider.")
    await session.refresh(model)
    return model


async def list_models(session: AsyncSession, organization_id: UUID) -> list[ModelCatalog]:
    stmt = (
        select(ModelCatalog)
        .where(ModelCatalog.organization_id == organization_id)
        .order_by(ModelCatalog.public_model.asc(), ModelCatalog.created_at.asc())
    )
    return list((await session.scalars(stmt)).all())


async def update_model(
    session: AsyncSession,
    organization_id: UUID,
    model_id: UUID,
    payload: ModelUpdate,
) -> ModelCatalog:
    stmt = select(ModelCatalog).where(
        ModelCatalog.id == model_id,
        ModelCatalog.organization_id == organization_id,
    )
    model = await session.scalar(stmt)
    if model is None:
        raise NotFoundError("Model not found.")

    if payload.upstream_model is not None:
        model.upstream_model = payload.upstream_model
    if payload.capabilities is not None:
        model.capabilities = payload.capabilities
    if payload.input_cost_per_1m_usd is not None:
        model.input_cost_per_1m_usd = payload.input_cost_per_1m_usd
    if payload.output_cost_per_1m_usd is not None:
        model.output_cost_per_1m_usd = payload.output_cost_per_1m_usd
    if payload.weight is not None:
        model.weight = payload.weight
    if payload.is_enabled is not None:
        model.is_enabled = payload.is_enabled

    await _commit_or_conflict(session, "Model update conflict.")
    await session.refresh(model)
    return model


async def list_enabled_models_with_providers(
    session: AsyncSession,
    organization_id: UUID,
    public_model: str | None = None,
) -> list[tuple[ModelCatalog, Provider]]:
    stmt = (
        select(ModelCatalog, Provider)
        .join(Provider, ModelCatalog.provider_id == Provider.id)
        .where(
            ModelCatalog.organization_id == organization_id,
            Provider.organization_id == organization_id,
            ModelCatalog.is_enabled.is_(True),
            Provider.status == "active",
        )
        .options(joinedload(ModelCatalog.provider))
        .order_by(Provider.priority.asc(), ModelCatalog.weight.desc())
    )
    if public_model is not None:
        stmt = stmt.where(ModelCatalog.public_model == public_model)
    rows = (await session.execute(stmt)).all()
    return [(row[0], row[1]) for row in rows]


async def upsert_routing_policy(
    session: AsyncSession, organization_id: UUID, payload: RoutingPolicyUpsert
) -> RoutingPolicy:
    await get_organization(session, organization_id)
    await _assert_team_in_org(session, organization_id, payload.team_id)

    stmt = select(RoutingPolicy).where(
        RoutingPolicy.organization_id == organization_id,
        RoutingPolicy.model_pattern == payload.model_pattern,
        RoutingPolicy.is_active.is_(True),
    )
    if payload.team_id is None:
        stmt = stmt.where(RoutingPolicy.team_id.is_(None))
    else:
        stmt = stmt.where(RoutingPolicy.team_id == payload.team_id)

    existing = await session.scalar(stmt)
    if existing is not None:
        existing.name = payload.name
        existing.strategy = payload.strategy
        existing.fallback_enabled = payload.fallback_enabled
        existing.max_failover_attempts = payload.max_failover_attempts
        existing.weights_json = payload.weights_json
        await _commit_or_conflict(session, "Routing policy conflict.")
        await session.refresh(existing)
        return existing

    policy = RoutingPolicy(
        organization_id=organization_id,
        team_id=payload.team_id,
        name=payload.name,
        model_pattern=payload.model_pattern,
        strategy=payload.strategy,
        fallback_enabled=payload.fallback_enabled,
        max_failover_attempts=payload.max_failover_attempts,
        weights_json=payload.weights_json,
    )
    session.add(policy)
    await _commit_or_conflict(session, "Routing policy conflict.")
    await session.refresh(policy)
    return policy


async def list_routing_policies(
    session: AsyncSession, organization_id: UUID
) -> list[RoutingPolicy]:
    stmt = (
        select(RoutingPolicy)
        .where(RoutingPolicy.organization_id == organization_id)
        .order_by(RoutingPolicy.created_at.desc())
    )
    return list((await session.scalars(stmt)).all())


async def resolve_effective_routing_policy(
    session: AsyncSession,
    organization_id: UUID,
    team_id: UUID | None,
    requested_model: str,
) -> RoutingPolicy | None:
    stmt = select(RoutingPolicy).where(
        RoutingPolicy.organization_id == organization_id,
        RoutingPolicy.is_active.is_(True),
        RoutingPolicy.model_pattern.in_([requested_model, "*"]),
    )
    policies = list((await session.scalars(stmt)).all())
    if not policies:
        return None

    def _rank(policy: RoutingPolicy) -> int:
        if team_id is not None and policy.team_id == team_id and policy.model_pattern != "*":
            return 0
        if team_id is not None and policy.team_id == team_id and policy.model_pattern == "*":
            return 1
        if policy.team_id is None and policy.model_pattern != "*":
            return 2
        return 3

    filtered = [
        p
        for p in policies
        if p.team_id is None or (team_id is not None and p.team_id == team_id)
    ]
    if not filtered:
        return None
    filtered.sort(key=_rank)
    return filtered[0]


async def create_budget(
    session: AsyncSession, organization_id: UUID, payload: BudgetCreate
) -> Budget:
    await get_organization(session, organization_id)
    await _assert_team_in_org(session, organization_id, payload.team_id)

    if payload.period_start is not None and payload.period_end is not None:
        p_start, p_end = payload.period_start, payload.period_end
    else:
        p_start, p_end = compute_utc_window(payload.period)

    budget = Budget(
        organization_id=organization_id,
        team_id=payload.team_id,
        scope_type=payload.scope_type,
        period=payload.period,
        period_start=p_start,
        period_end=p_end,
        limit_usd=payload.limit_usd,
        hard_limit=payload.hard_limit,
        alert_threshold_pct=payload.alert_threshold_pct,
    )
    session.add(budget)
    await _commit_or_conflict(session, "Budget already exists for this scope and period window.")
    await session.refresh(budget)
    return budget


async def list_budgets(session: AsyncSession, organization_id: UUID) -> list[Budget]:
    stmt = (
        select(Budget)
        .where(Budget.organization_id == organization_id)
        .order_by(Budget.period_start.desc())
    )
    return list((await session.scalars(stmt)).all())


async def list_usage_ledger(
    session: AsyncSession,
    organization_id: UUID,
    *,
    team_id: UUID | None = None,
    limit: int = 100,
    offset: int = 0,
) -> list[UsageLedger]:
    stmt = select(UsageLedger).where(UsageLedger.organization_id == organization_id)
    if team_id is not None:
        stmt = stmt.where(UsageLedger.team_id == team_id)
    stmt = stmt.order_by(UsageLedger.created_at.desc()).limit(limit).offset(offset)
    return list((await session.scalars(stmt)).all())
