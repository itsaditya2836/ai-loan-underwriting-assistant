"""FastAPI application and dependency injection.

Provides:
- get_auth_service: Returns singleton AuthService.
- get_current_user: Extracts authenticated User from Bearer token.
- require_permission: Factory dependency enforcing RBAC permission checks.
"""

from __future__ import annotations

import re
from typing import Callable

from fastapi import Depends, HTTPException, status
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer

from app.auth.models import User
from app.auth.permissions import Permission, check_permission
from app.auth.service import AuthenticationError, AuthService
from app.orchestration.service import (
    UnderwritingWorkflowService,
)
from app.orchestration.service import (
    get_workflow_service as _get_shared_workflow_service,
)
from app.orchestration.service import (
    reset_workflow_service as _reset_shared_workflow_service,
)

_SAFE_APPLICANT_ID_RE = re.compile(r"^[A-Za-z0-9._-]{1,64}$")
_SAFE_THREAD_ID_RE = re.compile(r"^[A-Za-z0-9._:-]{1,128}$")

_bearer_scheme = HTTPBearer(auto_error=False)
_auth_service: AuthService | None = None


def get_auth_service() -> AuthService:
    """Return the shared AuthService singleton."""
    global _auth_service
    if _auth_service is None:
        _auth_service = AuthService()
        _auth_service.init_tables()
    return _auth_service


def reset_auth_service() -> None:
    """Reset the cached AuthService (for testing)."""
    global _auth_service
    _auth_service = None


def get_workflow_service() -> UnderwritingWorkflowService:
    """FastAPI dependency returning the process-scoped shared workflow service."""
    return _get_shared_workflow_service()


def reset_workflow_service() -> None:
    """Shut down and clear the shared workflow service (for lifecycle/testing)."""
    _reset_shared_workflow_service()


async def get_current_user(
    credentials: HTTPAuthorizationCredentials | None = Depends(_bearer_scheme),
    auth: AuthService = Depends(get_auth_service),
) -> User:
    """Extract the authenticated user from the Authorization header.

    Raises:
        HTTPException 401: If token is missing, invalid, or user not found.
    """
    if credentials is None:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Authentication required.",
            headers={"WWW-Authenticate": "Bearer"},
        )
    try:
        user = auth.get_current_user(credentials.credentials)
    except AuthenticationError:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid or expired token.",
            headers={"WWW-Authenticate": "Bearer"},
        )
    return user


def require_permission(
    permission: Permission,
) -> Callable[..., User]:
    """FastAPI dependency factory enforcing a specific RBAC permission.

    Usage:
        @router.get("/protected")
        async def endpoint(user: User = Depends(require_permission(Permission.APPLICANT_VIEW_ALL))):
            ...
    """

    async def _check(user: User = Depends(get_current_user)) -> User:
        if not check_permission(user.role, permission):
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail=f"Permission '{permission.value}' required. Your role '{user.role.value}' does not have this permission.",
            )
        return user

    return _check


def require_any_permission(
    *permissions: Permission,
) -> Callable[..., User]:
    """FastAPI dependency factory requiring at least one of the listed permissions."""

    async def _check_any(user: User = Depends(get_current_user)) -> User:
        if any(check_permission(user.role, p) for p in permissions):
            return user
        required_names = ", ".join(p.value for p in permissions)
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail=(
                f"One of permissions [{required_names}] required. "
                f"Your role '{user.role.value}' is not authorized."
            ),
        )

    return _check_any


def sanitize_identifier(
    raw_value: str,
    *,
    field_name: str = "identifier",
    allow_colon: bool = False,
) -> str:
    """Validate and return a path-safe identifier or raise 400 Bad Request."""
    cleaned = (raw_value or "").strip()
    pattern = _SAFE_THREAD_ID_RE if allow_colon else _SAFE_APPLICANT_ID_RE
    if (
        not cleaned
        or ".." in cleaned
        or "/" in cleaned
        or "\\" in cleaned
        or not pattern.fullmatch(cleaned)
    ):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"Invalid {field_name} format.",
        )
    return cleaned


def sanitize_applicant_id(applicant_id: str) -> str:
    """Validate and return a path-safe applicant identifier or raise 400 Bad Request."""
    return sanitize_identifier(
        applicant_id, field_name="applicant identifier", allow_colon=False
    )


def sanitize_thread_id(thread_id: str) -> str:
    """Validate and return a path-safe workflow thread identifier or raise 400 Bad Request."""
    return sanitize_identifier(
        thread_id, field_name="workflow thread identifier", allow_colon=True
    )


__all__ = [
    "get_auth_service",
    "get_current_user",
    "get_workflow_service",
    "require_any_permission",
    "require_permission",
    "reset_auth_service",
    "reset_workflow_service",
    "sanitize_applicant_id",
    "sanitize_identifier",
    "sanitize_thread_id",
]
