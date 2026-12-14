"""Shared FastAPI JWT bearer authentication dependency and principal model."""

import logging
from typing import Optional

import jwt
from fastapi import Depends, HTTPException, status
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from pydantic import BaseModel

from .config import get_settings

logger = logging.getLogger(__name__)

bearer_scheme = HTTPBearer(auto_error=False)

_AUTH_HEADERS = {"WWW-Authenticate": "Bearer"}


class AuthenticatedPrincipal(BaseModel):
    """Verified caller identity extracted from a signed JWT."""

    subject: str
    tenant_id: Optional[str] = None
    owner_id: str


def _unauthorized(detail: str = "Not authenticated") -> HTTPException:
    return HTTPException(
        status_code=status.HTTP_401_UNAUTHORIZED,
        detail=detail,
        headers=_AUTH_HEADERS,
    )


async def get_current_principal(
    credentials: Optional[HTTPAuthorizationCredentials] = Depends(bearer_scheme),
) -> AuthenticatedPrincipal:
    """Validate a JWT bearer token and return the authenticated principal."""
    if (
        credentials is None
        or credentials.scheme.lower() != "bearer"
        or not credentials.credentials
    ):
        raise _unauthorized("Authentication credentials were not provided")

    settings = get_settings()
    if not settings.has_complete_auth_config:
        logger.error("JWT authentication is not configured; rejecting request")
        raise _unauthorized("Authentication service is not configured")

    try:
        payload = jwt.decode(
            credentials.credentials,
            key=settings.jwt_verification_key,
            algorithms=settings.jwt_algorithms_list,
            issuer=settings.jwt_issuer,
            audience=settings.jwt_audience,
            options={
                "require": ["exp", "sub", "iss", "aud"],
                "verify_signature": True,
                "verify_exp": True,
                "verify_iss": True,
                "verify_aud": True,
            },
        )
    except jwt.ExpiredSignatureError:
        logger.warning("Rejected expired JWT bearer token")
        raise _unauthorized("Authentication token has expired")
    except jwt.PyJWTError as exc:
        logger.warning("Rejected invalid JWT bearer token (%s)", type(exc).__name__)
        raise _unauthorized("Invalid authentication token")

    subject = payload.get("sub")
    if not isinstance(subject, str) or not subject.strip():
        logger.warning("Rejected JWT missing a valid 'sub' claim")
        raise _unauthorized("Invalid authentication token")
    subject = subject.strip()

    raw_tenant = payload.get("tenant_id") or payload.get("tid")
    tenant_id: Optional[str] = None
    if isinstance(raw_tenant, str) and raw_tenant.strip():
        tenant_id = raw_tenant.strip()

    owner_id = tenant_id or subject
    return AuthenticatedPrincipal(
        subject=subject,
        tenant_id=tenant_id,
        owner_id=owner_id,
    )
