#!/usr/bin/env python3
"""MCP connector: API to read tickets and changes, create tickets, and identify keys."""
from __future__ import annotations

import logging
from typing import Any

from flask import Blueprint, current_app, jsonify, request

from local_handlers.accounts import load_hr_employee
from local_handlers.api_key_auth import (
    api_key_required,
    get_api_principal,
    pseudonymize_api_actor,
)
from local_handlers.api_ticket_request import (
    TicketRequestError,
    get_default_requestor,
    parse_ticket_request,
)
from local_handlers.auth_decorators import ROLE_ITSM_TECH
from local_handlers.local_email_handler import send_ticket_confirmation
from local_handlers.local_webhook_handler import send_ticket_notifications
from local_handlers.ticket_builder import build_ticket_record
from local_handlers.utils import resolve_preferred_name
from storage.changes_store import ChangesStore
from storage.ticket_store import TicketStore


DEFAULT_LIMIT = 50
MAX_LIMIT = 100
MAX_FILTER_LENGTH = 64
MAX_IDENTIFIER_LENGTH = 128
TICKET_SOURCE = "mcp"

logger = logging.getLogger("goobydesk.api_keys")

mcp_connector_mod_bp = Blueprint("mcp_mod", __name__, url_prefix="/mcp-api/v1/")


def _get_core_config() -> dict[str, Any]:
    """Return configured core file paths."""
    loaded_config = current_app.config.get("LOADED_CONFIG") or {}
    core_config = loaded_config.get("core")
    return core_config if isinstance(core_config, dict) else {}


def _get_ticket_store() -> TicketStore:
    """Create the ticket store configured for this application."""
    file_path = _get_core_config().get(
        "tickets_file",
        "./prod_data/tickets.json",
    )
    return TicketStore(file_path)


def _get_changes_store() -> ChangesStore:
    """Create the change store configured for this application."""
    file_path = _get_core_config().get(
        "changes_file",
        "./prod_data/changes.json",
    )
    return ChangesStore(file_path)


def _parse_limit() -> int | None:
    """Return a valid bounded list limit, or ``None`` for invalid input."""
    raw_limit = request.args.get("limit", str(DEFAULT_LIMIT))
    try:
        limit = int(raw_limit)
    except (TypeError, ValueError):
        return None
    if not 1 <= limit <= MAX_LIMIT:
        return None
    return limit


def _parse_offset() -> int | None:
    """Return a valid list offset, or ``None`` for invalid input."""
    raw_offset = request.args.get("offset", "0")
    try:
        offset = int(raw_offset)
    except (TypeError, ValueError):
        return None
    return offset if offset >= 0 else None


def _parse_status() -> tuple[str | None, bool]:
    """Return a normalized status filter and whether it is valid."""
    status = request.args.get("status")
    if status is None:
        return None, True
    normalized_status = status.strip()
    if (
        not normalized_status
        or len(normalized_status) > MAX_FILTER_LENGTH
        or any(not character.isprintable() for character in normalized_status)
    ):
        return None, False
    return normalized_status.casefold(), True


def _filter_records(
    records: list[dict[str, Any]],
    status: str | None,
    status_field: str,
) -> list[dict[str, Any]]:
    if status is None:
        return records
    return [
        record
        for record in records
        if str(record.get(status_field, "")).casefold() == status
    ]


def _select_page(
    records: list[dict[str, Any]],
    limit: int,
    offset: int,
) -> list[dict[str, Any]]:
    """Return one page of records, most recently added first.

    Stores append new records, so reverse storage order is newest first.
    """
    newest_first = records[::-1]
    return newest_first[offset:offset + limit]


def _valid_identifier(identifier: str) -> bool:
    return (
        bool(identifier)
        and identifier == identifier.strip()
        and len(identifier) <= MAX_IDENTIFIER_LENGTH
        and all(character.isprintable() for character in identifier)
    )


def _invalid_list_query():
    return jsonify({
        "error": (
            "status must be 1-64 printable characters, limit must be "
            "an integer between 1 and 100, and offset must be an integer "
            "of 0 or greater"
        )
    }), 400


@mcp_connector_mod_bp.route("/tickets", methods=["GET"])
@api_key_required(ROLE_ITSM_TECH)
def list_tickets():
    """List a page of tickets, newest first, optionally filtered by status."""
    limit = _parse_limit()
    offset = _parse_offset()
    status, status_is_valid = _parse_status()
    if limit is None or offset is None or not status_is_valid:
        return _invalid_list_query()

    records = _filter_records(
        _get_ticket_store().load_all(),
        status,
        "ticket_status",
    )
    selected_records = _select_page(records, limit, offset)
    return jsonify({
        "tickets": selected_records,
        "count": len(selected_records),
        "total": len(records),
        "limit": limit,
        "offset": offset,
    })


@mcp_connector_mod_bp.route("/tickets", methods=["POST"])
@api_key_required(ROLE_ITSM_TECH)
def create_ticket():
    """Create a ticket, requested by the key's owner unless the body names someone."""
    principal = get_api_principal()
    if principal is None:
        return jsonify({"error": "Unauthorized"}), 401
    try:
        fields = parse_ticket_request(request.get_json(silent=True))
    except TicketRequestError as error:
        return jsonify({"error": str(error)}), 400

    if "requestor_email" not in fields:
        requestor = get_default_requestor(load_hr_employee(principal.employee_uuid))
        if requestor is None:
            return jsonify({
                "error": "The key owner's HR profile needs a name and a valid email."
            }), 422
        fields |= requestor

    created_by = resolve_preferred_name(principal.username)
    ticket = _get_ticket_store().create(
        lambda ticket_number: build_ticket_record(
            fields, ticket_number, source=TICKET_SOURCE, technician=created_by))
    ticket_number = ticket["ticket_number"]
    logger.info(
        "API KEY - ticket_created actor=%s key_id=%s ticket=%s",
        pseudonymize_api_actor(principal.employee_uuid),
        principal.key_id,
        ticket_number,
    )

    # Neither call raises, so a delivery problem cannot fail the request.
    send_ticket_confirmation(ticket)
    send_ticket_notifications(ticket_number, ticket["ticket_subject"], "Open")
    return jsonify({"ticket": ticket}), 201


@mcp_connector_mod_bp.route("/tickets/<ticket_number>", methods=["GET"])
@api_key_required(ROLE_ITSM_TECH)
def get_ticket(ticket_number: str):
    """Return one ticket by its ticket number."""
    if not _valid_identifier(ticket_number):
        return jsonify({"error": "Invalid ticket number"}), 400

    ticket = next(
        (
            record
            for record in _get_ticket_store().load_all()
            if record.get("ticket_number") == ticket_number
        ),
        None,
    )
    if ticket is None:
        return jsonify({"error": "Ticket not found"}), 404
    return jsonify({"ticket": ticket})


@mcp_connector_mod_bp.route("/changes", methods=["GET"])
@api_key_required(ROLE_ITSM_TECH)
def list_changes():
    """List a page of changes, newest first, optionally filtered by status."""
    limit = _parse_limit()
    offset = _parse_offset()
    status, status_is_valid = _parse_status()
    if limit is None or offset is None or not status_is_valid:
        return _invalid_list_query()

    records = _filter_records(
        _get_changes_store().load_all(),
        status,
        "change_status",
    )
    selected_records = _select_page(records, limit, offset)
    return jsonify({
        "changes": selected_records,
        "count": len(selected_records),
        "total": len(records),
        "limit": limit,
        "offset": offset,
    })


@mcp_connector_mod_bp.route("/changes/<change_number>", methods=["GET"])
@api_key_required(ROLE_ITSM_TECH)
def get_change(change_number: str):
    """Return one change request by its change number."""
    if not _valid_identifier(change_number):
        return jsonify({"error": "Invalid change number"}), 400

    change = _get_changes_store().get_by_change_number(change_number)
    if change is None:
        return jsonify({"error": "Change not found"}), 404
    return jsonify({"change": change})


@mcp_connector_mod_bp.route("/me", methods=["GET"])
@api_key_required("*")
def get_me():
    """Return the live identity and roles represented by an API key."""
    principal = get_api_principal()
    if principal is None:
        return jsonify({"error": "Unauthorized"}), 401
    return jsonify({
        "username": principal.username,
        "employee_uuid": principal.employee_uuid,
        "roles": list(principal.roles),
        "key_id": principal.key_id,
        "expires_at": principal.expires_at,
    }), 200
