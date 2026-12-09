"""OAuth 2.1 resource-server configuration via mcpauth.

Uses mcpauth (MCP Auth) as a resource server to validate bearer JWTs
issued by an OIDC-compliant authorisation server.  The middleware is
applied to the FastMCP ``StreamableHTTP`` app and also mounted on the
``/.well-known/oauth-protected-resource`` metadata path (RFC 8417).
"""

from __future__ import annotations

import json
import logging
import os
from contextvars import ContextVar
from typing import Any, Optional

import httpx
from mcpauth import MCPAuth
from mcpauth.config import AuthServerConfig
from mcpauth.middleware.create_bearer_auth import (
    BearerAuthConfig,
    create_bearer_auth,
)
from mcpauth.types import AuthInfo, VerifyAccessTokenFunction
from starlette.middleware.base import BaseHTTPMiddleware

logger = logging.getLogger(__name__)

# ---------------------------------------------------------------------------
# Env-based configuration
# ---------------------------------------------------------------------------

OIDC_ISSUER_URL = os.getenv(
    "MCP_OIDC_ISSUER",
    "https://auth.company-tools.example.com",
)
MCP_AUDIENCE = os.getenv("MCP_AUDIENCE", "https://api.company-tools.example.com")
REQUIRED_SCOPES_STR = os.getenv(
    "MCP_REQUIRED_SCOPES",
    "incidents:read incidents:write inventory:read",
)
REQUIRED_SCOPES: list[str] = REQUIRED_SCOPES_STR.split()

# ---------------------------------------------------------------------------
# Token verification
# ---------------------------------------------------------------------------

# Context variable used by mcpauth to expose AuthInfo to downstream handlers.
# This must match the one used in the middleware.
auth_context_var: ContextVar[Optional[AuthInfo]] = ContextVar(
    "mcp_auth_context", default=None
)


async def _verify_access_token(token: str) -> AuthInfo:
    """Verify a bearer JWT and return the associated ``AuthInfo``.

    **This is a stub implementation.**  In production you would:

    1.  Fetch the OIDC issuer's JWKS and validate the JWT signature,
        expiry, issuer, and audience.
    2.  Return an ``AuthInfo`` with the claims extracted from the token.

    The current implementation always returns a valid AuthInfo for
    any non-empty token, which is suitable for testing but **not secure**.

    Parameters
    ----------
    token : str
        The raw bearer token (JWT) from the ``Authorization`` header.

    Returns
    -------
    AuthInfo
        Parsed authentication information.
    """
    # TODO: Replace with real JWT verification against the OIDC issuer's JWKS.
    # For now we accept any token and derive a fake AuthInfo.
    logger.warning(
        "Using stub verify_access_token \u2014 NO real JWT validation performed!"
    )

    # In a real implementation you would decode and validate the JWT here.
    # For the stub we just record the token and mark it as valid.
    return AuthInfo(
        token=token,
        issuer=OIDC_ISSUER_URL,
        client_id="stub-client",
        scopes=REQUIRED_SCOPES,
        subject="stub-user",
        audience=MCP_AUDIENCE,
        claims={"sub": "stub-user", "iss": OIDC_ISSUER_URL},
    )


# Expose as the type expected by mcpauth
verify_access_token: VerifyAccessTokenFunction = _verify_access_token  # type: ignore[assignment]


# ---------------------------------------------------------------------------
# Middleware factory
# ---------------------------------------------------------------------------


def build_bearer_auth_middleware() -> type[BaseHTTPMiddleware]:
    """Build the mcpauth Bearer-auth Starlette middleware.

    The middleware will:

    *   Extract the bearer token from the ``Authorization`` header.
    *   Call ``verify_access_token`` to validate it.
    *   Check the token's issuer against the expected issuer.
    *   Check the token's audience against the configured audience.
    *   Verify that all required scopes are present.
    *   Store the ``AuthInfo`` in the context variable for downstream
        handlers.
    *   Return ``401`` / ``403`` responses on failure.

    Returns
    -------
    type[BaseHTTPMiddleware]
        A middleware class ready to be applied to a Starlette/FastAPI app.
    """
    config = BearerAuthConfig(
        issuer=OIDC_ISSUER_URL,
        audience=MCP_AUDIENCE,
        required_scopes=REQUIRED_SCOPES,
        show_error_details=True,  # Useful during development
    )

    middleware_class = create_bearer_auth(
        verify_access_token=verify_access_token,
        config=config,
        context_var=auth_context_var,
    )
    return middleware_class


# ---------------------------------------------------------------------------
# OAuth-protected-resource metadata (RFC 8417)
# ---------------------------------------------------------------------------


def oauth_protected_resource_meta() -> dict[str, Any]:
    """Return the ``/.well-known/oauth-protected-resource`` document.

    This document (RFC 8417) describes this MCP server's OAuth-protected
    resource, including the required scopes and bearer-token formats.
    """
    return {
        "resource": "company-tools-mcp",
        "audience": MCP_AUDIENCE,
        "scopes_required": REQUIRED_SCOPES,
        "bearer_token_formats": ["jwt"],
        "description": (
            "Company Tools MCP \u2013 incident management and read-only inventory "
            "access. Tokens must include at least one of the required scopes."
        ),
    }
