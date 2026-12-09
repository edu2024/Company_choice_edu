"""MCP tool for incident-ticket management.

Provides the single ``manage_incident_ticket`` tool that wraps the
incident-api REST endpoints so that AI agents can create, update the
status of, and read the status of incident tickets.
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
# Input schema
# ---------------------------------------------------------------------------

MANAGE_TICKET_ACTION = Literal["create", "update_status", "get_status"]
"""Supported actions for the ``manage_incident_ticket`` tool."""


class ManageIncidentTicketInput(BaseModel):
    """Input schema for ``manage_incident_ticket``."""

    action: MANAGE_TICKET_ACTION = Field(
        ...,
        description=(
            "Action to perform. "
            "``create`` – create a new incident ticket; "
            "``update_status`` – change the status of an existing ticket; "
            "``get_status`` – retrieve the current status of a ticket."
        ),
    )
    ticket_id: str | None = Field(
        None,
        description=(
            "Ticket / incident identifier.  Required for ``update_status`` "
            "and ``get_status``; ignored for ``create``."
        ),
    )
    title: str | None = Field(
        None,
        description="Incident title (required for ``action='create'``).",
    )
    description: str | None = Field(
        None,
        description="Incident description (required for ``action='create'``).",
    )
    incident_type: str | None = Field(
        None,
        description=(
            "Type of incident. Required for ``action='create'``. "
            "One of ``hardware``, ``software``, ``network``, ``security``, "
            "``access``, ``other``."
        ),
    )
    severity: str | None = Field(
        None,
        description=(
            "Severity level. Required for ``action='create'``. "
            "One of ``critical``, ``high``, ``medium``, ``low``."
        ),
    )
    responsible_area: str | None = Field(
        None,
        description=(
            "Area responsible for the incident. Required for "
            "``action='create'``.  One of ``it``, ``facilities``, "
            "``administration``, ``medical``, ``other``."
        ),
    )
    reported_by: str | None = Field(
        None,
        description="Name or identifier of the person reporting the incident.",
    )
    new_status: str | None = Field(
        None,
        description=(
            "New status value.  Required for ``action='update_status'``. "
            "One of ``open``, ``in_progress``, ``resolved``, ``closed``."
        ),
    )
    changed_by: str | None = Field(
        None,
        description=(
            "Person performing the update.  Required for "
            "``action='update_status'``."
        ),
    )


# ---------------------------------------------------------------------------
# Tool implementation
# ---------------------------------------------------------------------------

# Tool-level metadata for discovery / documentation
TOOL_NAME = "manage_incident_ticket"
TOOL_DESCRIPTION = (
    "Create a new incident ticket, update its status, or retrieve its "
    "current status.  Use this tool when the user needs to report an "
    "incident, check the status of an existing ticket, or progress a "
    "ticket through its workflow."
)


async def manage_incident_ticket(input_data: dict[str, Any]) -> dict[str, Any]:
    """Execute the ``manage_incident_ticket`` tool logic.

    Parameters
    ----------
    input_data : dict[str, Any]
        The parsed tool input, conforming to ``ManageIncidentTicketInput``.

    Returns
    -------
    dict[str, Any]
        A result dictionary with either an ``ok`` payload or an ``error``
        structure including the ``error_code``.
    """
    t0 = time.perf_counter()
    client = await _get_client()

    try:
        parsed = ManageIncidentTicketInput(**input_data)
    except Exception as exc:
        return _validation_error(str(exc))

    action = parsed.action
    logger.info("manage_incident_ticket action=%s ticket_id=%s", action, parsed.ticket_id)

    try:
        if action == "create":
            result = await _create_ticket(client, parsed)
        elif action == "update_status":
            result = await _update_status(client, parsed)
        elif action == "get_status":
            result = await _get_status(client, parsed)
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
        logger.exception("Unexpected error in manage_incident_ticket")
        result = {
            "error": True,
            "error_code": "INTERNAL_ERROR",
            "message": str(exc),
        }

    duration_ms = round((time.perf_counter() - t0) * 1000)
    log_invocation(
        tool="manage_incident_ticket",
        action=action,
        ticket_id=parsed.ticket_id,
        success=not result.get("error", False),
        duration_ms=duration_ms,
    )
    return result


# ---------------------------------------------------------------------------
# Internal action handlers
# ---------------------------------------------------------------------------


async def _create_ticket(
    client: httpx.AsyncClient,
    params: ManageIncidentTicketInput,
) -> dict[str, Any]:
    """POST /incidents to create a new ticket."""
    body: dict[str, Any] = {
        "title": params.title or "",
        "description": params.description or "",
        "incident_type": (params.incident_type or "").lower(),
        "severity": (params.severity or "").lower(),
        "responsible_area": (params.responsible_area or "").lower(),
        "reported_by": params.reported_by or "unknown",
    }

    resp = await client.post("/incidents", json=body)
    resp.raise_for_status()
    data = resp.json()

    return {
        "ok": True,
        "incident": data,
        "message": f"Incident {data['id']} created successfully.",
    }


async def _update_status(
    client: httpx.AsyncClient,
    params: ManageIncidentTicketInput,
) -> dict[str, Any]:
    """PATCH /incidents/{id}/status to update a ticket's status."""
    if not params.ticket_id:
        return _validation_error("ticket_id is required for action='update_status'")
    if not params.new_status:
        return _validation_error("new_status is required for action='update_status'")
    if not params.changed_by:
        return _validation_error("changed_by is required for action='update_status'")

    body: dict[str, str] = {
        "status": params.new_status.lower(),
        "changed_by": params.changed_by,
    }

    resp = await client.patch(f"/incidents/{params.ticket_id}/status", json=body)
    resp.raise_for_status()
    data = resp.json()

    return {
        "ok": True,
        "incident": data,
        "message": f"Incident {params.ticket_id} status updated to '{params.new_status}'.",
    }


async def _get_status(
    client: httpx.AsyncClient,
    params: ManageIncidentTicketInput,
) -> dict[str, Any]:
    """GET /incidents/{id} to retrieve ticket details."""
    if not params.ticket_id:
        return _validation_error("ticket_id is required for action='get_status'")

    resp = await client.get(f"/incidents/{params.ticket_id}")
    resp.raise_for_status()
    data = resp.json()

    return {
        "ok": True,
        "incident": data,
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
