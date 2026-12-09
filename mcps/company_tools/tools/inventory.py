"""MCP tool for read-only inventory queries.

Provides the single ``query_inventory`` tool that wraps the incident-api
inventory REST endpoints as a **read-only** interface.  Any attempt to
pass a write-oriented action will be rejected with the standard
``INVENTORY_WRITE_FORBIDDEN`` error code.
"""

from __future__ import annotations

import logging
import os
import time
from typing import Any, Literal

import httpx
from pydantic import BaseModel, Field

from ..logging import log_invocation

logger = logging.getLogger(__name__)

# ---------------------------------------------------------------------------
# HTTP client helpers
# ---------------------------------------------------------------------------

API_BASE_URL = os.getenv(
    "INCIDENT_API_BASE_URL",
    "http://localhost:8000",
)

_client: httpx.AsyncClient | None = None


async def _get_client() -> httpx.AsyncClient:
    global _client
    if _client is None:
        _client = httpx.AsyncClient(base_url=API_BASE_URL, timeout=15.0)
    return _client


# ---------------------------------------------------------------------------
# Write actions that are explicitly forbidden
# ---------------------------------------------------------------------------

_FORBIDDEN_ACTIONS: frozenset[str] = frozenset(
    {
        "create",
        "add",
        "insert",
        "update",
        "patch",
        "delete",
        "remove",
        "set",
        "write",
        "post",
        "put",
    }
)

INVENTORY_WRITE_FORBIDDEN_RESPONSE: dict[str, Any] = {
    "error": True,
    "error_code": "INVENTORY_WRITE_FORBIDDEN",
    "message": (
        "Inventory tool is read-only. Write operations are not permitted "
        "on this MCP server."
    ),
    "tool": "query_inventory",
}
"""Standard response returned when a user/agent attempts a write operation."""


# ---------------------------------------------------------------------------
# Input schema
# ---------------------------------------------------------------------------

QUERY_INVENTORY_ACTION = Literal[
    "list_items",
    "get_item",
    "list_lots",
    "list_movements",
]


class QueryInventoryInput(BaseModel):
    """Input schema for ``query_inventory``."""

    action: QUERY_INVENTORY_ACTION = Field(
        ...,
        description=(
            "Read-only action to perform. "
            "``list_items`` – list inventory items (optionally filtered by "
            "``category`` or ``clinic_id``); "
            "``get_item`` – get details of a single item by ``item_id``; "
            "``list_lots`` – list lots for a given ``item_id``; "
            "``list_movements`` – list inventory movements for a given "
            "``item_id`` or ``lot_id``."
        ),
    )
    item_id: str | None = Field(
        None,
        description=(
            "Inventory item identifier.  Required for ``get_item`` and "
            "``list_lots``."
        ),
    )
    lot_id: str | None = Field(
        None,
        description="Lot identifier (used with ``list_movements``).",
    )
    category: str | None = Field(
        None,
        description=(
            "Filter by item category.  One of ``ppe``, ``medical_consumables``, "
            "``otc_medication``, ``clinical_equipment``."
        ),
    )
    clinic_id: str | None = Field(
        None,
        description="Filter by clinic identifier.",
    )


# ---------------------------------------------------------------------------
# Tool implementation
# ---------------------------------------------------------------------------

# Tool-level metadata for discovery / documentation
TOOL_NAME = "query_inventory"
TOOL_DESCRIPTION = (
    "Query the medical inventory in read-only mode.  You can list "
    "items (optionally filtered by category or clinic), get details of "
    "a single item, list lots for an item, or list inventory movements.  "
    "This tool does NOT accept any write or mutate actions — any attempt "
    "to use a write-related action will return an "
    "``INVENTORY_WRITE_FORBIDDEN`` error."
)


async def query_inventory(input_data: dict[str, Any]) -> dict[str, Any]:
    """Execute the ``query_inventory`` tool logic.

    Parameters
    ----------
    input_data : dict[str, Any]
        The parsed tool input, conforming to ``QueryInventoryInput``.

    Returns
    -------
    dict[str, Any]
        A result dictionary with either an ``ok`` payload or an error
        structure including the ``error_code``.
    """
    t0 = time.perf_counter()

    # --- Reject any write-intending input up front --------------------------
    _detect_and_reject_write(input_data)

    try:
        parsed = QueryInventoryInput(**input_data)
    except Exception as exc:
        return _validation_error(str(exc))

    action = parsed.action
    logger.info("query_inventory action=%s item_id=%s", action, parsed.item_id)

    client = await _get_client()

    try:
        if action == "list_items":
            result = await _list_items(client, parsed)
        elif action == "get_item":
            result = await _get_item(client, parsed)
        elif action == "list_lots":
            result = await _list_lots(client, parsed)
        elif action == "list_movements":
            result = await _list_movements(client, parsed)
        else:
            result = _validation_error(f"Unknown action: {action}")
    except httpx.HTTPStatusError as exc:
        result = _http_error(exc)
    except httpx.RequestError as exc:
        result = {
            "error": True,
            "error_code": "CONNECTION_ERROR",
            "message": f"Could not reach the incident API: {exc}",
        }
    except Exception as exc:
        logger.exception("Unexpected error in query_inventory")
        result = {
            "error": True,
            "error_code": "INTERNAL_ERROR",
            "message": str(exc),
        }

    duration_ms = round((time.perf_counter() - t0) * 1000)
    log_invocation(
        tool="query_inventory",
        action=action,
        item_id=parsed.item_id,
        success=not result.get("error", False),
        duration_ms=duration_ms,
    )
    return result


# ---------------------------------------------------------------------------
# Write-guard helper
# ---------------------------------------------------------------------------


def _detect_and_reject_write(input_data: dict[str, Any]) -> None:
    """Raise immediately if the input looks like a write operation.

    This inspects both the ``action`` field and any field names that
    match write-related keywords.
    """
    # Check the action field
    raw_action = input_data.get("action", "")
    if isinstance(raw_action, str) and raw_action.lower() in _FORBIDDEN_ACTIONS:
        raise WriteForbiddenError()

    # Check if any key hints at a write operation
    for key in input_data:
        if any(forbidden in key.lower() for forbidden in ("create", "update", "delete", "write", "patch", "put")):
            raise WriteForbiddenError()


class WriteForbiddenError(Exception):
    """Raised when a write operation is attempted on the read-only tool."""


# ---------------------------------------------------------------------------
# Internal action handlers
# ---------------------------------------------------------------------------


async def _list_items(
    client: httpx.AsyncClient,
    params: QueryInventoryInput,
) -> dict[str, Any]:
    """GET /inventory/items with optional query params."""
    query_params: dict[str, str] = {}
    if params.category:
        query_params["category"] = params.category
    if params.clinic_id:
        query_params["clinic_id"] = params.clinic_id

    resp = await client.get("/inventory/items", params=query_params)
    resp.raise_for_status()
    data = resp.json()

    return {
        "ok": True,
        "items": data,
        "count": len(data),
    }


async def _get_item(
    client: httpx.AsyncClient,
    params: QueryInventoryInput,
) -> dict[str, Any]:
    """GET /inventory/items/{item_id}."""
    if not params.item_id:
        return _validation_error("item_id is required for action='get_item'")

    resp = await client.get(f"/inventory/items/{params.item_id}")
    resp.raise_for_status()
    data = resp.json()

    return {
        "ok": True,
        "item": data,
    }


async def _list_lots(
    client: httpx.AsyncClient,
    params: QueryInventoryInput,
) -> dict[str, Any]:
    """GET /inventory/items/{item_id}/lots."""
    if not params.item_id:
        return _validation_error("item_id is required for action='list_lots'")

    resp = await client.get(f"/inventory/items/{params.item_id}/lots")
    resp.raise_for_status()
    data = resp.json()

    return {
        "ok": True,
        "lots": data,
        "count": len(data),
    }


async def _list_movements(
    client: httpx.AsyncClient,
    params: QueryInventoryInput,
) -> dict[str, Any]:
    """GET /inventory/movements with optional query params."""
    query_params: dict[str, str] = {}
    if params.item_id:
        query_params["item_id"] = params.item_id
    if params.lot_id:
        query_params["lot_id"] = params.lot_id

    resp = await client.get("/inventory/movements", params=query_params)
    resp.raise_for_status()
    data = resp.json()

    return {
        "ok": True,
        "movements": data,
        "count": len(data),
    }


# ---------------------------------------------------------------------------
# Error helpers
# ---------------------------------------------------------------------------


def _validation_error(detail: str) -> dict[str, Any]:
    return {
        "error": True,
        "error_code": "VALIDATION_ERROR",
        "message": detail,
    }


def _http_error(exc: httpx.HTTPStatusError) -> dict[str, Any]:
    try:
        detail = exc.response.json()
    except Exception:
        detail = exc.response.text

    return {
        "error": True,
        "error_code": f"HTTP_{exc.response.status_code}",
        "message": str(detail),
        "status_code": exc.response.status_code,
    }
