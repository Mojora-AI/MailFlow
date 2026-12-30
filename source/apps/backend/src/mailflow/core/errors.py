"""Uniform error model.

Every failure leaves the API in the same envelope::

    {"error": {"code": "...", "message": "...", "details": [...],
               "correlation_id": "..."}}

Two rules are load bearing for security:

* a resource that belongs to a different tenant raises :class:`NotFoundError`,
  exactly like a resource that never existed - the caller cannot distinguish the
  two cases;
* messages are static, human readable strings.  Dynamic content is only ever
  added through ``details`` after passing through the redaction helpers.
"""

from __future__ import annotations

from typing import Any

from fastapi import FastAPI, Request, status
from fastapi.encoders import jsonable_encoder
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from starlette.exceptions import HTTPException as StarletteHTTPException

from mailflow.core.correlation import current_correlation_id
from mailflow.core.logging import get_logger
from mailflow.core.redaction import redact

logger = get_logger(__name__)


class AppError(Exception):
    """Base class for every error the application raises deliberately."""

    status_code: int = status.HTTP_500_INTERNAL_SERVER_ERROR
    code: str = "internal_error"
    message: str = "An unexpected error occurred."

    def __init__(
        self,
        message: str | None = None,
        *,
        code: str | None = None,
        details: list[dict[str, Any]] | None = None,
        headers: dict[str, str] | None = None,
    ) -> None:
        self.message = message or self.message
        self.code = code or self.code
        self.details = details or []
        self.headers = headers or {}
        super().__init__(self.message)

    def to_payload(self) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "code": self.code,
            "message": self.message,
            "correlation_id": current_correlation_id(),
        }
        if self.details:
            payload["details"] = redact(self.details)
        return {"error": payload}


class AuthenticationError(AppError):
    status_code = status.HTTP_401_UNAUTHORIZED
    code = "unauthenticated"
    message = "Authentication required."


class InvalidCredentialsError(AuthenticationError):
    code = "invalid_credentials"
    # Deliberately identical for unknown user, wrong password and disabled account.
    message = "Invalid email or password."


class SessionExpiredError(AuthenticationError):
    code = "session_expired"
    message = "The session has expired. Please sign in again."


class AuthorizationError(AppError):
    status_code = status.HTTP_403_FORBIDDEN
    code = "forbidden"
    message = "You are not allowed to perform this action."


class TenantContextRequiredError(AppError):
    status_code = status.HTTP_409_CONFLICT
    code = "tenant_context_required"
    message = "No active tenant is selected for this session."


class NotFoundError(AppError):
    status_code = status.HTTP_404_NOT_FOUND
    code = "not_found"
    message = "The requested resource does not exist."


class ConflictError(AppError):
    status_code = status.HTTP_409_CONFLICT
    code = "conflict"
    message = "The request conflicts with the current state of the resource."


class ValidationFailedError(AppError):
    status_code = status.HTTP_422_UNPROCESSABLE_ENTITY
    code = "validation_failed"
    message = "The request payload is invalid."


class RateLimitedError(AppError):
    status_code = status.HTTP_429_TOO_MANY_REQUESTS
    code = "rate_limited"
    message = "Too many attempts. Please try again later."


class IntegrationNotConfiguredError(AppError):
    status_code = status.HTTP_409_CONFLICT
    code = "integration_not_configured"
    message = "The Microsoft 365 integration is not configured on this installation."


class IntegrationError(AppError):
    status_code = status.HTTP_502_BAD_GATEWAY
    code = "integration_error"
    message = "The Microsoft 365 integration reported an error."


class ServiceUnavailableError(AppError):
    status_code = status.HTTP_503_SERVICE_UNAVAILABLE
    code = "service_unavailable"
    message = "A required dependency is currently unavailable."


def _response(error: AppError) -> JSONResponse:
    return JSONResponse(
        status_code=error.status_code,
        content=jsonable_encoder(error.to_payload()),
        headers=error.headers or None,
    )


def register_exception_handlers(app: FastAPI) -> None:
    @app.exception_handler(AppError)
    async def _app_error(_: Request, exc: AppError) -> JSONResponse:
        if exc.status_code >= 500:
            logger.error("application error", extra={"error_code": exc.code}, exc_info=exc)
        else:
            logger.info("handled error", extra={"error_code": exc.code})
        return _response(exc)

    @app.exception_handler(RequestValidationError)
    async def _validation_error(_: Request, exc: RequestValidationError) -> JSONResponse:
        details = [
            {
                "location": ".".join(str(part) for part in err.get("loc", ())),
                "message": err.get("msg", "invalid value"),
                "type": err.get("type", "value_error"),
            }
            for err in exc.errors()
        ]
        return _response(ValidationFailedError(details=details))

    @app.exception_handler(StarletteHTTPException)
    async def _http_error(_: Request, exc: StarletteHTTPException) -> JSONResponse:
        mapped = {
            401: AuthenticationError,
            403: AuthorizationError,
            404: NotFoundError,
            409: ConflictError,
            429: RateLimitedError,
        }.get(exc.status_code, AppError)
        error = mapped()
        error.status_code = exc.status_code
        if exc.status_code == status.HTTP_405_METHOD_NOT_ALLOWED:
            error.code = "method_not_allowed"
            error.message = "The HTTP method is not allowed for this resource."
        return _response(error)

    @app.exception_handler(Exception)
    async def _unhandled(_: Request, exc: Exception) -> JSONResponse:
        # Never surface the original text: it may contain SQL, parameters or headers.
        logger.error("unhandled exception", exc_info=exc)
        return _response(AppError())
