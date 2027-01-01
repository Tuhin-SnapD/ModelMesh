"""Tenant-isolated database repositories for control-plane entities."""

import secrets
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
    GuardrailEvent,
    GuardrailPolicy,
    ModelCatalog,
    Organization,
    Provider,
    RoutingPolicy,
    Team,
    UsageLedger,
    WebhookDelivery,
    WebhookEndpoint,
)
from modelmesh_api.schemas_admin import (
    ApiKeyCreate,
    BudgetCreate,
    GuardrailPolicyCreate,
    GuardrailPolicyUpdate,
    ModelCreate,
    ModelUpdate,
    OrganizationCreate,
    ProviderCreate,
    ProviderUpdate,
    RoutingPolicyUpsert,
    TeamCreate,
    WebhookEndpointCreate,
    WebhookEndpointUpdate,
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
        existing.cache_enabled = payload.cache_enabled
        existing.cache_ttl_seconds = payload.cache_ttl_seconds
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
        cache_enabled=payload.cache_enabled,
        cache_ttl_seconds=payload.cache_ttl_seconds,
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


async def create_guardrail_policy(
    session: AsyncSession,
    organization_id: UUID,
    payload: GuardrailPolicyCreate,
) -> GuardrailPolicy:
    await get_organization(session, organization_id)
    await _assert_team_in_org(session, organization_id, payload.team_id)
    policy = GuardrailPolicy(
        organization_id=organization_id,
        team_id=payload.team_id,
        name=payload.name,
        mode=payload.mode,
        apply_to_output=payload.apply_to_output,
        rules_json=payload.rules_json,
        is_active=payload.is_active,
    )
    session.add(policy)
    await _commit_or_conflict(
        session, "An active guardrail policy already exists for this tenant scope."
    )
    await session.refresh(policy)
    return policy


async def list_guardrail_policies(
    session: AsyncSession, organization_id: UUID
) -> list[GuardrailPolicy]:
    stmt = (
        select(GuardrailPolicy)
        .where(GuardrailPolicy.organization_id == organization_id)
        .order_by(GuardrailPolicy.created_at.desc())
    )
    return list((await session.scalars(stmt)).all())


async def update_guardrail_policy(
    session: AsyncSession,
    organization_id: UUID,
    policy_id: UUID,
    payload: GuardrailPolicyUpdate,
) -> GuardrailPolicy:
    stmt = select(GuardrailPolicy).where(
        GuardrailPolicy.id == policy_id,
        GuardrailPolicy.organization_id == organization_id,
    )
    policy = await session.scalar(stmt)
    if policy is None:
        raise NotFoundError("Guardrail policy not found.")
    if payload.name is not None:
        policy.name = payload.name
    if payload.mode is not None:
        policy.mode = payload.mode
    if payload.apply_to_output is not None:
        policy.apply_to_output = payload.apply_to_output
    if payload.rules_json is not None:
        policy.rules_json = payload.rules_json
    if payload.is_active is not None:
        policy.is_active = payload.is_active
    await _commit_or_conflict(session, "Active guardrail policy conflict for this scope.")
    await session.refresh(policy)
    return policy


async def delete_guardrail_policy(
    session: AsyncSession,
    organization_id: UUID,
    policy_id: UUID,
) -> None:
    stmt = select(GuardrailPolicy).where(
        GuardrailPolicy.id == policy_id,
        GuardrailPolicy.organization_id == organization_id,
    )
    policy = await session.scalar(stmt)
    if policy is None:
        raise NotFoundError("Guardrail policy not found.")
    await session.delete(policy)
    await session.commit()


async def resolve_effective_guardrail_policy(
    session: AsyncSession,
    organization_id: UUID,
    team_id: UUID | None,
) -> GuardrailPolicy | None:
    stmt = select(GuardrailPolicy).where(
        GuardrailPolicy.organization_id == organization_id,
        GuardrailPolicy.is_active.is_(True),
    )
    policies = list((await session.scalars(stmt)).all())
    if team_id is not None:
        for p in policies:
            if p.team_id == team_id:
                return p
    for p in policies:
        if p.team_id is None:
            return p
    return None


async def list_guardrail_events(
    session: AsyncSession,
    organization_id: UUID,
    *,
    limit: int = 100,
    offset: int = 0,
) -> list[GuardrailEvent]:
    stmt = (
        select(GuardrailEvent)
        .where(GuardrailEvent.organization_id == organization_id)
        .order_by(GuardrailEvent.created_at.desc())
        .limit(limit)
        .offset(offset)
    )
    return list((await session.scalars(stmt)).all())


async def create_webhook_endpoint(
    session: AsyncSession,
    organization_id: UUID,
    payload: WebhookEndpointCreate,
    settings: Settings,
) -> tuple[WebhookEndpoint, str]:
    await get_organization(session, organization_id)
    clean_url = validate_provider_base_url(
        payload.url, allow_private=settings.allow_private_provider_urls
    )
    raw_secret = payload.secret or f"whsec_{secrets.token_urlsafe(24)}"
    encrypted_secret = SecretCipher(settings.encryption_key).encrypt(raw_secret)
    endpoint = WebhookEndpoint(
        organization_id=organization_id,
        name=payload.name,
        url=clean_url,
        encrypted_secret=encrypted_secret,
        subscribed_events=list(payload.subscribed_events),
        is_enabled=payload.is_enabled,
    )
    session.add(endpoint)
    await _commit_or_conflict(session, "Webhook endpoint name already exists in organization.")
    await session.refresh(endpoint)
    return endpoint, raw_secret


async def list_webhook_endpoints(
    session: AsyncSession, organization_id: UUID
) -> list[WebhookEndpoint]:
    stmt = (
        select(WebhookEndpoint)
        .where(WebhookEndpoint.organization_id == organization_id)
        .order_by(WebhookEndpoint.created_at.desc())
    )
    return list((await session.scalars(stmt)).all())


async def get_webhook_endpoint(
    session: AsyncSession, organization_id: UUID, webhook_id: UUID
) -> WebhookEndpoint:
    stmt = select(WebhookEndpoint).where(
        WebhookEndpoint.id == webhook_id,
        WebhookEndpoint.organization_id == organization_id,
    )
    endpoint = await session.scalar(stmt)
    if endpoint is None:
        raise NotFoundError("Webhook endpoint not found.")
    return endpoint


async def update_webhook_endpoint(
    session: AsyncSession,
    organization_id: UUID,
    webhook_id: UUID,
    payload: WebhookEndpointUpdate,
    settings: Settings,
) -> WebhookEndpoint:
    endpoint = await get_webhook_endpoint(session, organization_id, webhook_id)
    if payload.url is not None:
        endpoint.url = validate_provider_base_url(
            payload.url, allow_private=settings.allow_private_provider_urls
        )
    if payload.secret is not None:
        endpoint.encrypted_secret = SecretCipher(settings.encryption_key).encrypt(payload.secret)
    if payload.subscribed_events is not None:
        endpoint.subscribed_events = list(payload.subscribed_events)
    if payload.is_enabled is not None:
        endpoint.is_enabled = payload.is_enabled
    await _commit_or_conflict(session, "Webhook endpoint update conflict.")
    await session.refresh(endpoint)
    return endpoint


async def delete_webhook_endpoint(
    session: AsyncSession,
    organization_id: UUID,
    webhook_id: UUID,
) -> None:
    endpoint = await get_webhook_endpoint(session, organization_id, webhook_id)
    await session.delete(endpoint)
    await session.commit()


async def list_webhook_deliveries(
    session: AsyncSession,
    organization_id: UUID,
    *,
    limit: int = 100,
    offset: int = 0,
) -> list[WebhookDelivery]:
    stmt = (
        select(WebhookDelivery)
        .where(WebhookDelivery.organization_id == organization_id)
        .order_by(WebhookDelivery.created_at.desc())
        .limit(limit)
        .offset(offset)
    )
    return list((await session.scalars(stmt)).all())
