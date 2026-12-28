"""Authentication context resolution and authorization dependencies."""

import hmac
from collections.abc import AsyncIterator
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Annotated, Literal
from uuid import UUID

from fastapi import Depends, Header, Request
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from modelmesh_api.config import Settings
from modelmesh_api.db import DatabaseManager
from modelmesh_api.errors import AuthenticationError, ForbiddenError
from modelmesh_api.orm import ApiKey, Organization, Team
from modelmesh_api.security import KEY_PREFIX_TAG, hash_api_key

SCOPE_INFERENCE = "inference:execute"
SCOPE_ORG_ADMIN = "org:admin"


@dataclass(frozen=True, slots=True)
class AuthContext:
    """Immutable authenticated principal derived from Bearer credentials."""

    auth_kind: Literal["bootstrap_admin", "api_key"]
    organization_id: UUID | None
    team_id: UUID | None
    api_key_id: UUID | None
    scopes: frozenset[str]

    def has_scope(self, scope: str) -> bool:
        return self.auth_kind == "bootstrap_admin" or scope in self.scopes


async def get_db_session(request: Request) -> AsyncIterator[AsyncSession]:
    """Yield an async database session from the app DatabaseManager."""
    db: DatabaseManager = request.app.state.db
    async with db.session_factory() as session:
        yield session


def _extract_bearer_token(authorization: str | None) -> str:
    if not authorization:
        raise AuthenticationError("Missing Authorization header.")
    parts = authorization.split(" ", 1)
    if len(parts) != 2 or parts[0].lower() != "bearer" or not parts[1].strip():
        raise AuthenticationError("Authorization header must use Bearer scheme.")
    return parts[1].strip()


async def resolve_auth_context(
    request: Request,
    session: Annotated[AsyncSession, Depends(get_db_session)],
    authorization: Annotated[str | None, Header()] = None,
) -> AuthContext:
    """Authenticate either bootstrap platform admin token or tenant API key."""
    settings: Settings = request.app.state.settings
    token = _extract_bearer_token(authorization)

    if settings.bootstrap_admin_token and hmac.compare_digest(
        token, settings.bootstrap_admin_token
    ):
        return AuthContext(
            auth_kind="bootstrap_admin",
            organization_id=None,
            team_id=None,
            api_key_id=None,
            scopes=frozenset({"platform:admin", SCOPE_ORG_ADMIN}),
        )

    if not token.startswith(KEY_PREFIX_TAG):
        raise AuthenticationError("Invalid API key format.")

    key_hash = hash_api_key(token, settings.api_key_pepper)
    stmt = (
        select(ApiKey, Organization, Team)
        .join(Organization, ApiKey.organization_id == Organization.id)
        .outerjoin(Team, ApiKey.team_id == Team.id)
        .where(ApiKey.key_hash == key_hash)
    )
    row = (await session.execute(stmt)).first()
    if row is None:
        raise AuthenticationError("Invalid API key.")

    api_key, org, team = row
    now = datetime.now(UTC)

    if api_key.status != "active" or api_key.revoked_at is not None:
        raise AuthenticationError("API key has been revoked.")
    if api_key.expires_at is not None and api_key.expires_at <= now:
        raise AuthenticationError("API key has expired.")
    if org.status != "active":
        raise ForbiddenError("Organization is suspended.", code="tenant_suspended")
    if team is not None and team.status != "active":
        raise ForbiddenError("Team is suspended.", code="tenant_suspended")

    return AuthContext(
        auth_kind="api_key",
        organization_id=api_key.organization_id,
        team_id=api_key.team_id,
        api_key_id=api_key.id,
        scopes=frozenset(api_key.scopes),
    )


async def require_bootstrap_admin(
    auth: Annotated[AuthContext, Depends(resolve_auth_context)],
) -> AuthContext:
    """Require platform-level bootstrap administrator authentication."""
    if auth.auth_kind != "bootstrap_admin":
        raise ForbiddenError("Platform administrator privileges required.")
    return auth


async def require_org_admin(
    auth: Annotated[AuthContext, Depends(resolve_auth_context)],
) -> AuthContext:
    """Require either platform admin or tenant org:admin API key."""
    if auth.auth_kind == "bootstrap_admin":
        return auth
    if SCOPE_ORG_ADMIN not in auth.scopes or auth.organization_id is None:
        raise ForbiddenError("Organization administrator scope required.")
    return auth


async def require_inference_auth(
    auth: Annotated[AuthContext, Depends(resolve_auth_context)],
) -> AuthContext:
    """Require an active tenant API key with inference:execute scope."""
    if auth.auth_kind != "api_key" or auth.organization_id is None or auth.api_key_id is None:
        raise AuthenticationError("Tenant API key required for inference endpoints.")
    if SCOPE_INFERENCE not in auth.scopes:
        raise ForbiddenError("API key lacks inference:execute scope.")
    return auth


def enforce_tenant_scope(auth: AuthContext, requested_org_id: UUID | None) -> UUID:
    """Resolve the authoritative organization_id and reject cross-tenant requests."""
    if auth.auth_kind == "bootstrap_admin":
        if requested_org_id is None:
            raise ForbiddenError("organization_id must be specified by platform administrator.")
        return requested_org_id
    assert auth.organization_id is not None
    if requested_org_id is not None and requested_org_id != auth.organization_id:
        raise ForbiddenError(
            "Cross-organization access is forbidden.",
            code="cross_tenant_forbidden",
        )
    return auth.organization_id
