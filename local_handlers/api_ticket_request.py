#!/usr/bin/env python3
"""Validate ticket requests sent to the MCP API."""
from __future__ import annotations

from typing import Any

from local_handlers.accounts import USERNAME_PATTERN
from local_handlers.ticket_updates import (
    MAX_NOTE_LENGTH,
    TICKET_STATUSES,
    normalize_ticket_status,
)


# The only requestor email MCP tickets may use. Ticket text is untrusted, so this
# stops a malicious ticket from making an AI assistant email data to a stranger.
ALLOWED_REQUESTOR_EMAIL = "ai@example.org"

# Same limits and choices as the public ticket form in templates/public/index.html.
TEXT_FIELD_LENGTHS = {
    "ticket_subject": (4, 48),
    "ticket_body": (4, 512),
    "requestor_name": (2, 24),
    "requestor_email": (6, 48),
}
CHOICE_FIELDS = {
    "ticket_impact": ("low", "medium", "high"),
    "ticket_urgency": ("planning", "low", "medium", "high"),
    "request_type": ("Request", "Maintenance", "Incident", "Change", "Access"),
}
DEFAULT_TICKET_SOURCE = "mcp"
TICKET_SOURCES = (DEFAULT_TICKET_SOURCE, "discord")
REQUESTOR_FIELDS = ("requestor_name", "requestor_email")


class TicketRequestError(ValueError):
    """Raised when a request is invalid; the message is safe to show users."""


def parse_ticket_request(payload: Any) -> dict[str, str]:
    """Return validated ticket fields from a decoded JSON body.

    Args:
        payload: Decoded JSON body. Anything but an object is refused.

    Returns:
        The ticket fields, always including ``ticket_source``. Requestor fields are either both present or both absent,
        because a name without an email gets the allowed address.

    Raises:
        TicketRequestError: The body or one of its fields is invalid.
    """
    if not isinstance(payload, dict):
        raise TicketRequestError("The request body must be a JSON object.")
    if payload.keys() - TEXT_FIELD_LENGTHS.keys() - CHOICE_FIELDS.keys() - {"ticket_source"}:
        raise TicketRequestError("The request contains an unknown field.")

    if "requestor_name" in payload:
        payload = {"requestor_email": ALLOWED_REQUESTOR_EMAIL} | payload
    has_requestor = any(field in payload for field in REQUESTOR_FIELDS)
    fields = {
        field: _parse_text(payload, field)
        for field in TEXT_FIELD_LENGTHS
        if has_requestor or field not in REQUESTOR_FIELDS
    }
    if has_requestor and fields["requestor_email"] != ALLOWED_REQUESTOR_EMAIL:
        raise TicketRequestError(f"requestor_email must be {ALLOWED_REQUESTOR_EMAIL}.")
    for field, choices in CHOICE_FIELDS.items():
        if payload.get(field) not in choices:
            raise TicketRequestError(f"{field} must be one of: {', '.join(choices)}.")
        fields[field] = payload[field]
    source = payload.get("ticket_source", DEFAULT_TICKET_SOURCE)
    if source not in TICKET_SOURCES:
        raise TicketRequestError(f"ticket_source must be one of: {', '.join(TICKET_SOURCES)}.")
    fields["ticket_source"] = source
    return fields


def parse_assignment_request(payload: Any) -> str | None:
    """Return the requested assignee from a decoded JSON body.

    Args:
        payload: Decoded JSON body. It must hold ``assignee`` and nothing else.

    Returns:
        The assignee's username, or None for the API key's owner.

    Raises:
        TicketRequestError: The body or the username is invalid.
    """
    # A missing field is refused, so a mistake cannot assign the key's owner.
    if not isinstance(payload, dict) or payload.keys() != {"assignee"}:
        raise TicketRequestError("The request body must be a JSON object with only assignee.")
    assignee = payload["assignee"]
    if assignee is None:
        return None
    if not isinstance(assignee, str) or USERNAME_PATTERN.fullmatch(assignee) is None:
        raise TicketRequestError("assignee must be null or a valid username.")
    return assignee


def parse_note_request(payload: Any) -> str:
    """Return the note text from a decoded JSON body.

    Args:
        payload: Decoded JSON body. It must hold ``note`` and nothing else.

    Raises:
        TicketRequestError: The body or the note is invalid.
    """
    if not isinstance(payload, dict) or payload.keys() != {"note"}:
        raise TicketRequestError("The request body must be a JSON object with only note.")
    note = payload["note"].strip() if isinstance(payload["note"], str) else ""
    if not 1 <= len(note) <= MAX_NOTE_LENGTH:
        raise TicketRequestError(f"note must be 1-{MAX_NOTE_LENGTH} characters.")
    return note


def parse_status_request(payload: Any) -> str:
    """Return the requested ticket status from a decoded JSON body.

    Args:
        payload: Decoded JSON body. It must hold ``status`` and nothing else.

    Returns:
        One of ``TICKET_STATUSES``.

    Raises:
        TicketRequestError: The body or the status is invalid.
    """
    if not isinstance(payload, dict) or payload.keys() != {"status"}:
        raise TicketRequestError("The request body must be a JSON object with only status.")
    requested_status = payload["status"]
    status = normalize_ticket_status(requested_status) if isinstance(requested_status, str) else None
    if status is None:
        raise TicketRequestError(f"status must be one of: {', '.join(TICKET_STATUSES)}.")
    return status


def get_default_requestor(hr_employee: dict[str, Any] | None) -> dict[str, str] | None:
    """Return requestor fields for an employee, or None if their name is missing.

    The email is always the allowed address, never the employee's own.

    Args:
        hr_employee: HR record of the API key's owner, when there is one.
    """
    record = hr_employee or {}
    name = str(record.get("preferred_name") or record.get("first_name") or "").strip()
    if not name:
        return None
    return {"requestor_name": name, "requestor_email": ALLOWED_REQUESTOR_EMAIL}


def _parse_text(payload: dict[str, Any], field: str) -> str:
    minimum, maximum = TEXT_FIELD_LENGTHS[field]
    value = payload.get(field)
    text = value.strip() if isinstance(value, str) else ""
    if not minimum <= len(text) <= maximum:
        raise TicketRequestError(f"{field} must be {minimum}-{maximum} characters.")
    # Only the body may span lines. Others are used in email headers.
    printable_text = text
    if field == "ticket_body":
        printable_text = text.translate({ord(character): " " for character in "\r\n\t"})
    if not printable_text.isprintable():
        raise TicketRequestError(f"{field} contains unsupported characters.")
    return text
