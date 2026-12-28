"""Control-plane management API endpoints (/v1/admin/*)."""

from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, Query, Request, status
from sqlalchemy.ext.asyncio import AsyncSession

from modelmesh_api import repositories as repo
from modelmesh_api.auth import (
    AuthContext,
    enforce_tenant_scope,
    get_db_session,
    require_bootstrap_admin,
    require_org_admin,
)
from modelmesh_api.config import Settings
from modelmesh_api.orm import Provider
from modelmesh_api.schemas_admin import (
    ApiKeyCreate,
    ApiKeyCreatedResponse,
    ApiKeyResponse,
    BudgetCreate,
    BudgetResponse,
    ModelCreate,
    ModelResponse,
    ModelUpdate,
    OrganizationCreate,
    OrganizationResponse,
    ProviderCreate,
    ProviderResponse,
    ProviderUpdate,
    RoutingPolicyResponse,
    RoutingPolicyUpsert,
    TeamCreate,
    TeamResponse,
    UsageLedgerResponse,
)

admin_router = APIRouter(prefix="/v1/admin", tags=["admin"])


def _to_provider_response(provider: Provider) -> ProviderResponse:
    return ProviderResponse(
        id=provider.id,
        organization_id=provider.organization_id,
        name=provider.name,
        provider_type=provider.provider_type,
        base_url=provider.base_url,
        has_api_key=provider.encrypted_api_key is not None,
        config_json=provider.config_json,
        priority=provider.priority,
        status=provider.status,
        created_at=provider.created_at,
        updated_at=provider.updated_at,
    )


@admin_router.post(
    "/organizations",
    response_model=OrganizationResponse,
    status_code=status.HTTP_201_CREATED,
)
async def create_organization_endpoint(
    payload: OrganizationCreate,
    _auth: Annotated[AuthContext, Depends(require_bootstrap_admin)],
    session: Annotated[AsyncSession, Depends(get_db_session)],
) -> OrganizationResponse:
    org = await repo.create_organization(session, payload)
    return OrganizationResponse.model_validate(org)


@admin_router.get("/organizations", response_model=list[OrganizationResponse])
async def list_organizations_endpoint(
    _auth: Annotated[AuthContext, Depends(require_bootstrap_admin)],
    session: Annotated[AsyncSession, Depends(get_db_session)],
) -> list[OrganizationResponse]:
    orgs = await repo.list_organizations(session)
    return [OrganizationResponse.model_validate(o) for o in orgs]


@admin_router.get("/organizations/{org_id}", response_model=OrganizationResponse)
async def get_organization_endpoint(
    org_id: UUID,
    auth: Annotated[AuthContext, Depends(require_org_admin)],
    session: Annotated[AsyncSession, Depends(get_db_session)],
) -> OrganizationResponse:
    scoped_org_id = enforce_tenant_scope(auth, org_id)
    org = await repo.get_organization(session, scoped_org_id)
    return OrganizationResponse.model_validate(org)


@admin_router.post(
    "/organizations/{org_id}/teams",
    response_model=TeamResponse,
    status_code=status.HTTP_201_CREATED,
)
async def create_team_endpoint(
    org_id: UUID,
    payload: TeamCreate,
    auth: Annotated[AuthContext, Depends(require_org_admin)],
    session: Annotated[AsyncSession, Depends(get_db_session)],
) -> TeamResponse:
    scoped_org_id = enforce_tenant_scope(auth, org_id)
    team = await repo.create_team(session, scoped_org_id, payload)
    return TeamResponse.model_validate(team)


@admin_router.get("/organizations/{org_id}/teams", response_model=list[TeamResponse])
async def list_teams_endpoint(
    org_id: UUID,
    auth: Annotated[AuthContext, Depends(require_org_admin)],
    session: Annotated[AsyncSession, Depends(get_db_session)],
) -> list[TeamResponse]:
    scoped_org_id = enforce_tenant_scope(auth, org_id)
    teams = await repo.list_teams(session, scoped_org_id)
    return [TeamResponse.model_validate(t) for t in teams]


@admin_router.post(
    "/api-keys",
    response_model=ApiKeyCreatedResponse,
    status_code=status.HTTP_201_CREATED,
)
async def create_api_key_endpoint(
    request: Request,
    payload: ApiKeyCreate,
    auth: Annotated[AuthContext, Depends(require_org_admin)],
    session: Annotated[AsyncSession, Depends(get_db_session)],
) -> ApiKeyCreatedResponse:
    settings: Settings = request.app.state.settings
    scoped_org_id = enforce_tenant_scope(auth, payload.organization_id)
    record, raw_key = await repo.create_api_key(session, scoped_org_id, payload, settings)
    return ApiKeyCreatedResponse(
        id=record.id,
        organization_id=record.organization_id,
        team_id=record.team_id,
        name=record.name,
        key_prefix=record.key_prefix,
        scopes=record.scopes,
        status=record.status,
        rate_limit_rpm=record.rate_limit_rpm,
        rate_limit_tpm=record.rate_limit_tpm,
        expires_at=record.expires_at,
        revoked_at=record.revoked_at,
        last_used_at=record.last_used_at,
        created_at=record.created_at,
        api_key=raw_key,
    )


@admin_router.get("/api-keys", response_model=list[ApiKeyResponse])
async def list_api_keys_endpoint(
    auth: Annotated[AuthContext, Depends(require_org_admin)],
    session: Annotated[AsyncSession, Depends(get_db_session)],
    organization_id: Annotated[UUID | None, Query()] = None,
) -> list[ApiKeyResponse]:
    scoped_org_id = enforce_tenant_scope(auth, organization_id)
    keys = await repo.list_api_keys(session, scoped_org_id)
    return [ApiKeyResponse.model_validate(k) for k in keys]


@admin_router.post("/api-keys/{key_id}/revoke", response_model=ApiKeyResponse)
async def revoke_api_key_endpoint(
    key_id: UUID,
    auth: Annotated[AuthContext, Depends(require_org_admin)],
    session: Annotated[AsyncSession, Depends(get_db_session)],
    organization_id: Annotated[UUID | None, Query()] = None,
) -> ApiKeyResponse:
    scoped_org_id = enforce_tenant_scope(auth, organization_id)
    record = await repo.revoke_api_key(session, scoped_org_id, key_id)
    return ApiKeyResponse.model_validate(record)


@admin_router.post("/api-keys/{key_id}/rotate", response_model=ApiKeyCreatedResponse)
async def rotate_api_key_endpoint(
    request: Request,
    key_id: UUID,
    auth: Annotated[AuthContext, Depends(require_org_admin)],
    session: Annotated[AsyncSession, Depends(get_db_session)],
    organization_id: Annotated[UUID | None, Query()] = None,
) -> ApiKeyCreatedResponse:
    settings: Settings = request.app.state.settings
    scoped_org_id = enforce_tenant_scope(auth, organization_id)
    record, raw_key = await repo.rotate_api_key(session, scoped_org_id, key_id, settings)
    return ApiKeyCreatedResponse(
        id=record.id,
        organization_id=record.organization_id,
        team_id=record.team_id,
        name=record.name,
        key_prefix=record.key_prefix,
        scopes=record.scopes,
        status=record.status,
        rate_limit_rpm=record.rate_limit_rpm,
        rate_limit_tpm=record.rate_limit_tpm,
        expires_at=record.expires_at,
        revoked_at=record.revoked_at,
        last_used_at=record.last_used_at,
        created_at=record.created_at,
        api_key=raw_key,
    )


@admin_router.post(
    "/providers",
    response_model=ProviderResponse,
    status_code=status.HTTP_201_CREATED,
)
async def create_provider_endpoint(
    request: Request,
    payload: ProviderCreate,
    auth: Annotated[AuthContext, Depends(require_org_admin)],
    session: Annotated[AsyncSession, Depends(get_db_session)],
) -> ProviderResponse:
    settings: Settings = request.app.state.settings
    scoped_org_id = enforce_tenant_scope(auth, payload.organization_id)
    provider = await repo.create_provider(session, scoped_org_id, payload, settings)
    return _to_provider_response(provider)


@admin_router.get("/providers", response_model=list[ProviderResponse])
async def list_providers_endpoint(
    auth: Annotated[AuthContext, Depends(require_org_admin)],
    session: Annotated[AsyncSession, Depends(get_db_session)],
    organization_id: Annotated[UUID | None, Query()] = None,
) -> list[ProviderResponse]:
    scoped_org_id = enforce_tenant_scope(auth, organization_id)
    providers = await repo.list_providers(session, scoped_org_id)
    return [_to_provider_response(p) for p in providers]


@admin_router.patch("/providers/{provider_id}", response_model=ProviderResponse)
async def update_provider_endpoint(
    request: Request,
    provider_id: UUID,
    payload: ProviderUpdate,
    auth: Annotated[AuthContext, Depends(require_org_admin)],
    session: Annotated[AsyncSession, Depends(get_db_session)],
    organization_id: Annotated[UUID | None, Query()] = None,
) -> ProviderResponse:
    settings: Settings = request.app.state.settings
    scoped_org_id = enforce_tenant_scope(auth, organization_id)
    provider = await repo.update_provider(session, scoped_org_id, provider_id, payload, settings)
    return _to_provider_response(provider)


@admin_router.post(
    "/models",
    response_model=ModelResponse,
    status_code=status.HTTP_201_CREATED,
)
async def create_model_endpoint(
    payload: ModelCreate,
    auth: Annotated[AuthContext, Depends(require_org_admin)],
    session: Annotated[AsyncSession, Depends(get_db_session)],
) -> ModelResponse:
    scoped_org_id = enforce_tenant_scope(auth, payload.organization_id)
    model = await repo.create_model(session, scoped_org_id, payload)
    return ModelResponse.model_validate(model)


@admin_router.get("/models", response_model=list[ModelResponse])
async def list_models_endpoint(
    auth: Annotated[AuthContext, Depends(require_org_admin)],
    session: Annotated[AsyncSession, Depends(get_db_session)],
    organization_id: Annotated[UUID | None, Query()] = None,
) -> list[ModelResponse]:
    scoped_org_id = enforce_tenant_scope(auth, organization_id)
    models = await repo.list_models(session, scoped_org_id)
    return [ModelResponse.model_validate(m) for m in models]


@admin_router.patch("/models/{model_id}", response_model=ModelResponse)
async def update_model_endpoint(
    model_id: UUID,
    payload: ModelUpdate,
    auth: Annotated[AuthContext, Depends(require_org_admin)],
    session: Annotated[AsyncSession, Depends(get_db_session)],
    organization_id: Annotated[UUID | None, Query()] = None,
) -> ModelResponse:
    scoped_org_id = enforce_tenant_scope(auth, organization_id)
    model = await repo.update_model(session, scoped_org_id, model_id, payload)
    return ModelResponse.model_validate(model)


@admin_router.post(
    "/routing-policies",
    response_model=RoutingPolicyResponse,
    status_code=status.HTTP_201_CREATED,
)
async def upsert_routing_policy_endpoint(
    payload: RoutingPolicyUpsert,
    auth: Annotated[AuthContext, Depends(require_org_admin)],
    session: Annotated[AsyncSession, Depends(get_db_session)],
) -> RoutingPolicyResponse:
    scoped_org_id = enforce_tenant_scope(auth, payload.organization_id)
    policy = await repo.upsert_routing_policy(session, scoped_org_id, payload)
    return RoutingPolicyResponse.model_validate(policy)


@admin_router.get("/routing-policies", response_model=list[RoutingPolicyResponse])
async def list_routing_policies_endpoint(
    auth: Annotated[AuthContext, Depends(require_org_admin)],
    session: Annotated[AsyncSession, Depends(get_db_session)],
    organization_id: Annotated[UUID | None, Query()] = None,
) -> list[RoutingPolicyResponse]:
    scoped_org_id = enforce_tenant_scope(auth, organization_id)
    policies = await repo.list_routing_policies(session, scoped_org_id)
    return [RoutingPolicyResponse.model_validate(p) for p in policies]


@admin_router.post(
    "/budgets",
    response_model=BudgetResponse,
    status_code=status.HTTP_201_CREATED,
)
async def create_budget_endpoint(
    payload: BudgetCreate,
    auth: Annotated[AuthContext, Depends(require_org_admin)],
    session: Annotated[AsyncSession, Depends(get_db_session)],
) -> BudgetResponse:
    scoped_org_id = enforce_tenant_scope(auth, payload.organization_id)
    budget = await repo.create_budget(session, scoped_org_id, payload)
    return BudgetResponse.model_validate(budget)


@admin_router.get("/budgets", response_model=list[BudgetResponse])
async def list_budgets_endpoint(
    auth: Annotated[AuthContext, Depends(require_org_admin)],
    session: Annotated[AsyncSession, Depends(get_db_session)],
    organization_id: Annotated[UUID | None, Query()] = None,
) -> list[BudgetResponse]:
    scoped_org_id = enforce_tenant_scope(auth, organization_id)
    budgets = await repo.list_budgets(session, scoped_org_id)
    return [BudgetResponse.model_validate(b) for b in budgets]


@admin_router.get("/usage", response_model=list[UsageLedgerResponse])
async def list_usage_endpoint(
    auth: Annotated[AuthContext, Depends(require_org_admin)],
    session: Annotated[AsyncSession, Depends(get_db_session)],
    organization_id: Annotated[UUID | None, Query()] = None,
    team_id: Annotated[UUID | None, Query()] = None,
    limit: Annotated[int, Query(ge=1, le=500)] = 100,
    offset: Annotated[int, Query(ge=0)] = 0,
) -> list[UsageLedgerResponse]:
    scoped_org_id = enforce_tenant_scope(auth, organization_id)
    rows = await repo.list_usage_ledger(
        session,
        scoped_org_id,
        team_id=team_id,
        limit=limit,
        offset=offset,
    )
    return [UsageLedgerResponse.model_validate(row) for row in rows]
