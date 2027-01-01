"""Normalized OpenAI-compatible HTTP error hierarchy and FastAPI handlers."""

from fastapi import FastAPI, HTTPException, Request, status
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from structlog.contextvars import get_contextvars


class ModelMeshError(Exception):
    """Base application error serialized into the standard OpenAI-style error envelope."""

    def __init__(
        self,
        message: str,
        *,
        status_code: int,
        error_type: str,
        code: str,
        param: str | None = None,
        headers: dict[str, str] | None = None,
    ) -> None:
        super().__init__(message)
        self.message = message
        self.status_code = status_code
        self.error_type = error_type
        self.code = code
        self.param = param
        self.headers = headers or {}


class BadRequestError(ModelMeshError):
    def __init__(
        self,
        message: str,
        *,
        code: str = "invalid_request",
        param: str | None = None,
    ) -> None:
        super().__init__(
            message,
            status_code=status.HTTP_400_BAD_REQUEST,
            error_type="invalid_request_error",
            code=code,
            param=param,
        )


class GuardrailViolationError(BadRequestError):
    def __init__(
        self,
        message: str = "Request blocked by active guardrail policy.",
        *,
        rule_codes: list[str] | None = None,
    ) -> None:
        detail = (
            f"{message} Triggered rules: {', '.join(rule_codes)}."
            if rule_codes
            else message
        )
        super().__init__(detail, code="guardrail_violation", param="input")


class AuthenticationError(ModelMeshError):
    def __init__(
        self,
        message: str = "Invalid or missing API key.",
        *,
        code: str = "invalid_api_key",
    ) -> None:
        super().__init__(
            message,
            status_code=status.HTTP_401_UNAUTHORIZED,
            error_type="authentication_error",
            code=code,
            headers={"WWW-Authenticate": "Bearer"},
        )


class ForbiddenError(ModelMeshError):
    def __init__(
        self,
        message: str = "Insufficient permissions for this resource.",
        *,
        code: str = "insufficient_scope",
    ) -> None:
        super().__init__(
            message,
            status_code=status.HTTP_403_FORBIDDEN,
            error_type="permission_error",
            code=code,
        )


class NotFoundError(ModelMeshError):
    def __init__(
        self,
        message: str = "Requested resource was not found.",
        *,
        code: str = "resource_not_found",
    ) -> None:
        super().__init__(
            message,
            status_code=status.HTTP_404_NOT_FOUND,
            error_type="not_found_error",
            code=code,
        )


class ConflictError(ModelMeshError):
    def __init__(
        self,
        message: str = "Resource already exists.",
        *,
        code: str = "resource_conflict",
    ) -> None:
        super().__init__(
            message,
            status_code=status.HTTP_409_CONFLICT,
            error_type="conflict_error",
            code=code,
        )


class RateLimitExceededError(ModelMeshError):
    def __init__(
        self,
        message: str = "Rate limit exceeded.",
        *,
        code: str = "rate_limit_exceeded",
        retry_after_seconds: int = 1,
        headers: dict[str, str] | None = None,
    ) -> None:
        merged_headers = {"Retry-After": str(max(1, retry_after_seconds))}
        if headers:
            merged_headers.update(headers)
        super().__init__(
            message,
            status_code=status.HTTP_429_TOO_MANY_REQUESTS,
            error_type="rate_limit_error",
            code=code,
            headers=merged_headers,
        )


class UpstreamProviderError(ModelMeshError):
    def __init__(
        self,
        message: str = "Upstream provider request failed.",
        *,
        status_code: int = status.HTTP_502_BAD_GATEWAY,
        error_type: str = "upstream_error",
        code: str = "provider_error",
    ) -> None:
        super().__init__(
            message,
            status_code=status_code,
            error_type=error_type,
            code=code,
        )


class ServiceUnavailableError(ModelMeshError):
    def __init__(
        self,
        message: str = "Service temporarily unavailable.",
        *,
        code: str = "service_unavailable",
    ) -> None:
        super().__init__(
            message,
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            error_type="service_unavailable_error",
            code=code,
        )


def _current_request_id(request: Request) -> str | None:
    ctx_id = get_contextvars().get("request_id")
    if isinstance(ctx_id, str) and ctx_id:
        return ctx_id
    header_id = request.headers.get("x-request-id")
    return header_id.strip() if header_id else None


def build_error_payload(
    *,
    message: str,
    error_type: str,
    code: str,
    param: str | None = None,
    request_id: str | None = None,
) -> dict[str, object]:
    return {
        "error": {
            "message": message,
            "type": error_type,
            "param": param,
            "code": code,
            "request_id": request_id,
        }
    }


def register_exception_handlers(app: FastAPI) -> None:
    """Attach standardized OpenAI-compatible error handlers to the FastAPI app."""

    @app.exception_handler(ModelMeshError)
    async def handle_modelmesh_error(request: Request, exc: ModelMeshError) -> JSONResponse:
        return JSONResponse(
            status_code=exc.status_code,
            headers=exc.headers,
            content=build_error_payload(
                message=exc.message,
                error_type=exc.error_type,
                code=exc.code,
                param=exc.param,
                request_id=_current_request_id(request),
            ),
        )

    @app.exception_handler(RequestValidationError)
    async def handle_validation_error(
        request: Request, exc: RequestValidationError
    ) -> JSONResponse:
        first = exc.errors()[0] if exc.errors() else {}
        loc = first.get("loc", ())
        param = ".".join(str(part) for part in loc if part != "body") or None
        msg = str(first.get("msg", "Request validation failed."))
        return JSONResponse(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            content=build_error_payload(
                message=msg,
                error_type="invalid_request_error",
                code="validation_error",
                param=param,
                request_id=_current_request_id(request),
            ),
        )

    @app.exception_handler(HTTPException)
    async def handle_http_exception(request: Request, exc: HTTPException) -> JSONResponse:
        return JSONResponse(
            status_code=exc.status_code,
            headers=dict(exc.headers) if exc.headers else None,
            content=build_error_payload(
                message=str(exc.detail),
                error_type="invalid_request_error",
                code="http_error",
                request_id=_current_request_id(request),
            ),
        )
