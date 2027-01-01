#!/usr/bin/env python3
"""Change ticket records the same way in the web console and the MCP API."""
from __future__ import annotations

from datetime import datetime
from typing import Any

TICKET_STATUSES = ("Open", "In-Progress", "Closed")
MAX_NOTE_LENGTH = 8000
TIMESTAMP_FORMAT = "%Y-%m-%d %H:%M:%S"


def normalize_ticket_status(status: str) -> str | None:
    """Return the matching ticket status, ignoring case, or None if there is none."""
    return next(
        (choice for choice in TICKET_STATUSES if choice.lower() == status.lower()),
        None,
    )


def apply_ticket_status(
    record: dict[str, Any],
    canonical_status: str,
    technician_name: str,
) -> dict[str, Any]:
    """Set a ticket's status and keep its closure fields consistent.

    Args:
        record: Ticket to change in place.
        canonical_status: One of ``TICKET_STATUSES``.
        technician_name: Display name of whoever changed the status.

    Returns:
        The same record.
    """
    record.setdefault("ticket_subject", "No Subject Provided")
    record["ticket_status"] = canonical_status

    if canonical_status == "Closed":
        resolved_timestamp = datetime.now().strftime(TIMESTAMP_FORMAT)
        record["closed_by"] = technician_name
        record["closure_date"] = resolved_timestamp
        record["ticket_resolved_timestamp"] = resolved_timestamp
        return record

    record.pop("closed_by", None)
    record["closure_date"] = None
    record["ticket_resolved_timestamp"] = None
    return record


def build_worknote(author: str | None, note: str) -> dict[str, str]:
    """Return a worknote stamped with the current time."""
    return {
        "author": author or "unknown",
        "timestamp": datetime.now().strftime(TIMESTAMP_FORMAT),
        "note": note,
    }
