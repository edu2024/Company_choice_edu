"""Company-Tools MCP Server — Entry Point.

Run with (stdio, no auth — for MCP Playground / local dev)::

    fastmcp run mcps/company_tools/server.py

Or with OAuth enabled (Streamable HTTP)::

    python -m mcps.company_tools.server

The server registers two main tools:

* ``manage_incident_ticket`` — CRUD-style incident management
* ``query_inventory`` — read-only inventory queries
"""

from __future__ import annotations

import logging
import os
import sys

# Ensure the monorepo root is on sys.path so that ``mcps`` is importable
_MONOREPO_ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
if _MONOREPO_ROOT not in sys.path:
    sys.path.insert(0, _MONOREPO_ROOT)

from fastmcp import FastMCP

from mcps.company_tools.auth import (
    build_bearer_auth_middleware,
    oauth_protected_resource_meta,
)
from mcps.company_tools.tools.incidents import (
    manage_incident_ticket,
    TOOL_NAME as INCIDENT_TOOL_NAME,
    TOOL_DESCRIPTION as INCIDENT_TOOL_DESC,
)
from mcps.company_tools.tools.inventory import (
    query_inventory,
    TOOL_NAME as INVENTORY_TOOL_NAME,
    TOOL_DESCRIPTION as INVENTORY_TOOL_DESC,
)

logger = logging.getLogger(__name__)

# ---------------------------------------------------------------------------
# FastMCP application
# ---------------------------------------------------------------------------

app = FastMCP(
    "Company Tools MCP",
    instructions=(
        "Exposes incident management and medical-inventory tools "
        "secured via OAuth 2.1 (Bearer JWT)."
    ),
    version="0.1.0",
)


# ---------------------------------------------------------------------------
# Register tools
# ---------------------------------------------------------------------------


@app.tool(
    name=INCIDENT_TOOL_NAME,
    description=INCIDENT_TOOL_DESC,
)
async def manage_incident_ticket_wrapper(input_data: dict) -> dict:
    """Wrapper that delegates to the incidents implementation."""
    return await manage_incident_ticket(input_data)


@app.tool(
    name=INVENTORY_TOOL_NAME,
    description=INVENTORY_TOOL_DESC,
)
async def query_inventory_wrapper(input_data: dict) -> dict:
    """Wrapper that delegates to the inventory implementation."""
    return await query_inventory(input_data)


# ---------------------------------------------------------------------------
# Starlette ASGI app with OAuth + HTTP routes
# ---------------------------------------------------------------------------


def create_oauth_app() -> object:
    """Create a Starlette ASGI app with the FastMCP handler + OAuth.

    Uses ``app.http_app()`` (which returns a ``StarletteWithLifespan``)
    and applies the mcpauth bearer-token middleware on top.

    Returns
    -------
    object
        A configured Starlette ASGI application with auth middleware.
    """
    from starlette.middleware import Middleware
    from starlette.responses import JSONResponse
    from starlette.routing import Route

    # Get the pre-built Starlette app from FastMCP (HTTP transport)
    starlette_app = app.http_app()

    # Add custom routes for health check and OAuth metadata
    async def health_check(request):
        return JSONResponse({
            "status": "ok",
            "service": "company-tools-mcp",
            "version": "0.1.0",
            "tools": [
                INCIDENT_TOOL_NAME,
                INVENTORY_TOOL_NAME,
            ],
        })

    async def oauth_well_known(request):
        return JSONResponse(await oauth_protected_resource_meta())

    starlette_app.add_route("/health", health_check)
    starlette_app.add_route(
        "/.well-known/oauth-protected-resource",
        oauth_well_known,
    )

    # Apply the mcpauth bearer-token middleware
    auth_middleware_class = build_bearer_auth_middleware()
    starlette_app.add_middleware(auth_middleware_class)

    return starlette_app


# ---------------------------------------------------------------------------
# Entry points
# ---------------------------------------------------------------------------


def run_server() -> None:
    """Run the MCP server with OAuth enabled on Streamable HTTP."""
    import uvicorn

    host = os.getenv("MCP_HOST", "0.0.0.0")
    port = int(os.getenv("MCP_PORT", "8001"))

    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
    )
    logger.info("Starting Company-Tools MCP server on %s:%s", host, port)

    oauth_app = create_oauth_app()
    uvicorn.run(oauth_app, host=host, port=port, reload=False)


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------

if __name__ == "__main__":
    run_server()
