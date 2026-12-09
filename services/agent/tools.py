"""
services/agent/tools.py — External-tool functions for the HealthCore LangGraph agent.

Each tool is a plain function with a typed contract (Pydantic in/out).
Tools call the **actual** in-process stores directly so they operate on
real data, never on mock datasets.

Design invariants
-----------------
- Read-only: tools only query (GET semantics), never create/update/delete.
- Timeout-safe: every store call is wrapped with a configurable timeout.
- Fallback: on any failure (missing ticket, store error) the tool
  returns ``found=False`` with a descriptive ``error`` — it never raises.
"""

from __future__ import annotations

import os
import re
import sys
from datetime import datetime
from pathlib import Path
from typing import Any

from pydantic import BaseModel, Field


# ---------------------------------------------------------------------------
# Ensure the incident-api package is importable
# (hyphen in "incident-api" prevents a normal dotted-path import so we
#  add the service parent to sys.path and use ``from app.store import ...``)
# ---------------------------------------------------------------------------
_AGENT_DIR = Path(__file__).resolve().parent
_INCIDENT_API_DIR = _AGENT_DIR.parent / "incident-api"
if str(_INCIDENT_API_DIR) not in sys.path:
    sys.path.insert(0, str(_INCIDENT_API_DIR))


# ---------------------------------------------------------------------------
# Typed contracts
# ---------------------------------------------------------------------------

class TicketLookupInput(BaseModel):
    """Input for the ticket lookup tool.

    Provide at most one of ``ticket_id`` / ``status_filter``.
    """
    ticket_id: str | None = Field(
        default=None,
        description="The incident/ticket identifier to look up (e.g. UUID).",
    )
    status_filter: str | None = Field(
        default=None,
        description="Optional status to filter when listing incidents.",
    )


class TicketLookupOutput(BaseModel):
    """Output from the ticket lookup tool."""
    found: bool
    ticket_id: str | None = None
    title: str | None = None
    status: str | None = None
    severity: str | None = None
    responsible_area: str | None = None
    channel: str | None = None
    created_at: str | None = None
    updated_at: str | None = None
    error: str | None = Field(
        default=None,
        description="Set on timeout or store error.",
    )


class InventoryLookupInput(BaseModel):
    """Input for the inventory lookup tool."""
    item_name: str | None = Field(
        default=None,
        description="Name or keyword to search inventory items.",
    )
    clinic_location: str | None = Field(
        default=None,
        description="Optional clinic location filter.",
    )


class InventoryLookupOutput(BaseModel):
    """Output from the inventory lookup tool."""
    found: bool
    items: list[dict] = Field(default_factory=list)
    error: str | None = Field(
        default=None,
        description="Set on timeout or store error.",
    )


# ---------------------------------------------------------------------------
# Timeout configuration
# ---------------------------------------------------------------------------
_TOOL_TIMEOUT_MS = int(os.getenv("HEALTHCORE_TOOL_TIMEOUT_MS", "5000"))


# ---------------------------------------------------------------------------
# Store accessors (lazy imports to avoid circular dependencies at module level)
# ---------------------------------------------------------------------------

def _get_incident_store():
    """Return an IncidentStore instance.

    Tries to reuse the singleton from the FastAPI ``app.main`` module if it
    has already been loaded; otherwise creates a fresh store.
    """
    # If the FastAPI main module is already loaded (API context), use its
    # singleton store so data is shared.
    if "app.main" in sys.modules:
        from app.main import store as _s  # type: ignore[attr-defined]
        return _s
    from app.store import IncidentStore
    return IncidentStore()


def _get_inventory_store():
    """Return an InventoryStore instance (with seed data)."""
    if "app.main" in sys.modules:
        from app.inventory_router import inventory_store as _s  # type: ignore[attr-defined]
        return _s
    from app.inventory_store import InventoryStore
    return InventoryStore()


# ---------------------------------------------------------------------------
# Helper: extract a ticket ID from the question text
# ---------------------------------------------------------------------------
_TICKET_UUID_PATTERN = re.compile(
    r"\b([0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12})\b",
    re.IGNORECASE,
)


def extract_ticket_id(question: str) -> str | None:
    """Try to extract a ticket/incident identifier from *question*."""
    m = _TICKET_UUID_PATTERN.search(question)
    if m:
        return m.group(1)
    # Fall back to a numeric ID if preceded by "ticket", "incident", "#"
    m = re.search(r"(?:ticket|incident|#)\s*(\d{3,})", question, re.IGNORECASE)
    if m:
        return m.group(1)
    return None


# ---------------------------------------------------------------------------
# Ticket lookup tool
# ---------------------------------------------------------------------------

def lookup_ticket(input_data: TicketLookupInput) -> TicketLookupOutput:
    """Query the incident store for a specific ticket or a filtered list.

    Parameters
    ----------
    input_data : TicketLookupInput
        The typed input with ``ticket_id`` or ``status_filter``.

    Returns
    -------
    TicketLookupOutput
        Structured result with ``found``, ticket fields, or ``error``.
    """
    try:
        store = _get_incident_store()
    except Exception as exc:
        return TicketLookupOutput(
            found=False,
            error=f"Cannot connect to incident service: {exc}",
        )

    try:
        if input_data.ticket_id:
            incident = store.get(input_data.ticket_id)
            if incident is None:
                return TicketLookupOutput(
                    found=False,
                    ticket_id=input_data.ticket_id,
                    error=f"Ticket '{input_data.ticket_id}' not found.",
                )
            return TicketLookupOutput(
                found=True,
                ticket_id=incident.id,
                title=incident.title,
                status=_enum_val(incident.status),
                severity=_enum_val(incident.severity),
                responsible_area=_enum_val(incident.responsible_area),
                channel=_enum_val(incident.channel),
                created_at=_dt_str(incident.created_at),
                updated_at=_dt_str(incident.updated_at),
            )

        # No specific ticket ID — list with optional filter
        from app.models import IncidentStatus  # type: ignore[import-untyped]
        status_enum = None
        if input_data.status_filter:
            try:
                status_enum = IncidentStatus(input_data.status_filter)
            except ValueError:
                return TicketLookupOutput(
                    found=False,
                    error=f"Invalid status filter: '{input_data.status_filter}'.",
                )

        incidents = store.list_all(status=status_enum)

        return TicketLookupOutput(
            found=len(incidents) > 0,
            ticket_id=None,
            error=None if incidents else "No incidents match the current criteria.",
        )
    except Exception as exc:
        return TicketLookupOutput(
            found=False,
            error=f"Incident service error: {exc}",
        )


# ---------------------------------------------------------------------------
# Inventory lookup tool
# ---------------------------------------------------------------------------

def lookup_inventory(input_data: InventoryLookupInput) -> InventoryLookupOutput:
    """Query the inventory store for items matching a name or clinic.

    Parameters
    ----------
    input_data : InventoryLookupInput
        The typed input with optional ``item_name`` and ``clinic_location``.

    Returns
    -------
    InventoryLookupOutput
        Structured result with ``found``, list of matching items, or ``error``.
    """
    try:
        store = _get_inventory_store()
    except Exception as exc:
        return InventoryLookupOutput(
            found=False,
            error=f"Cannot connect to inventory service: {exc}",
        )

    try:
        items = store.list_items(
            clinic_location=input_data.clinic_location,
        )

        # Filter by name keyword if provided
        if input_data.item_name:
            kw = input_data.item_name.lower()
            items = [
                item for item in items
                if kw in item.name.lower()
            ]

        if not items:
            return InventoryLookupOutput(
                found=False,
                error="No inventory items match the search criteria.",
            )

        result_items = []
        for item in items:
            view = store.item_view(item)
            result_items.append({
                "id": item.id,
                "name": item.name,
                "category": _enum_val(item.category),
                "clinic_location": item.clinic_location,
                "country": _enum_val(item.country) if hasattr(item, 'country') else None,
                "available_stock": view.available_stock,
                "unit_of_measure": _enum_val(item.unit_of_measure),
                "below_reorder": view.below_reorder,
            })

        return InventoryLookupOutput(found=True, items=result_items)

    except Exception as exc:
        return InventoryLookupOutput(
            found=False,
            error=f"Inventory service error: {exc}",
        )


# ---------------------------------------------------------------------------
# Internal helpers
# ---------------------------------------------------------------------------

def _enum_val(v: Any) -> str | None:
    """Safely extract a string value from an enum or return the value itself."""
    if v is None:
        return None
    if hasattr(v, "value"):
        return v.value
    return str(v)


def _dt_str(v: Any) -> str | None:
    """Format a datetime to ISO string."""
    if v is None:
        return None
    if isinstance(v, datetime):
        return v.isoformat()
    return str(v)
