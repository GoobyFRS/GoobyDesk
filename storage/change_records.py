#!/usr/bin/env python3
"""Record builders for the change-management persistence layer."""

from __future__ import annotations

import hashlib
import json
from datetime import datetime, timezone
from typing import Any
from uuid import uuid4

CHANGE_RECORD_SCHEMA_VERSION = 1
APPROVAL_RECORD_SCHEMA_VERSION = 1
POLICY_RECORD_SCHEMA_VERSION = 1
AUDIT_EVENT_SCHEMA_VERSION = 1

LEGACY_CHANGE_STATUSES = {
    "pending": "submitted",
    "open": "submitted",
    "closed": "closed",
}

DEFAULT_CHANGE_POLICY = {
    "schema_version": POLICY_RECORD_SCHEMA_VERSION,
    "policy_version": "1",
    "self_approval_allowed": False,
    "rules": [
        {
            "rule_id": "low-risk-default",
            "risk": "low",
            "service_id": None,
            "required_approvals": 1,
            "allowed_roles": ["manager", "admin"],
        },
        {
            "rule_id": "medium-risk-default",
            "risk": "medium",
            "service_id": None,
            "required_approvals": 1,
            "allowed_roles": ["manager", "admin"],
        },
        {
            "rule_id": "high-risk-default",
            "risk": "high",
            "service_id": None,
            "required_approvals": 2,
            "allowed_roles": ["manager", "admin"],
        },
    ],
    "emergency_approval_roles": ["manager", "admin"],
    "transition_roles": {
        "submit": ["itsm_technician", "manager", "admin"],
        "begin_review": ["manager", "admin"],
        "request_changes": ["manager", "admin"],
        "reject": ["manager", "admin"],
        "resubmit": ["itsm_technician", "manager", "admin"],
        "schedule": ["manager", "admin"],
        "start_implementation": [
            "itsm_technician",
            "manager",
            "admin",
        ],
        "complete_implementation": [
            "itsm_technician",
            "manager",
            "admin",
        ],
        "rollback": ["itsm_technician", "manager", "admin"],
        "close": ["manager", "admin"],
        "cancel": ["manager", "admin"],
        "edit": ["itsm_technician", "manager", "admin"],
    },
}


def utc_timestamp() -> str:
    """Return a stable UTC timestamp for new records."""
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def normalize_change_record(record: dict[str, Any]) -> dict[str, Any]:
    """Return a normalized change record without mutating the input."""
    normalized = dict(record)
    normalized.setdefault("schema_version", CHANGE_RECORD_SCHEMA_VERSION)
    normalized.setdefault("change_short_description", "")
    normalized.setdefault("change_description", "")
    normalized.setdefault("change_urgency", "normal")
    normalized.setdefault("business_impact", "")
    normalized.setdefault("technical_impact", "")
    normalized.setdefault("implement_plan", "")
    normalized.setdefault("test_accept_plan", "")
    normalized.setdefault("rollback_plan", "")
    normalized.setdefault("communication_plan", "")
    normalized.setdefault("escalation_plan", "")
    normalized.setdefault("planned_start_timestamp", None)
    normalized.setdefault("planned_end_timestamp", None)
    normalized.setdefault("requestor_id", "")
    normalized.setdefault("requestor_uuid", None)
    normalized.setdefault("implementor_id", None)
    normalized.setdefault("implementor_uuid", None)
    normalized.setdefault("impacted_service_id", None)
    normalized.setdefault("impacted_service_uuid", None)
    normalized.setdefault("change_created_timestamp", None)
    normalized.setdefault("change_updated_timestamp", None)
    normalized.setdefault("change_risk", "medium")
    normalized.setdefault("is_emergency", False)
    normalized.setdefault("material_revision", 0)
    normalized.setdefault("approval_policy_version", "1")
    normalized.setdefault("migration_source_reference", None)
    normalized["change_status"] = _normalize_change_status(
        normalized.get("change_status")
    )
    normalized["change_risk"] = _normalize_change_risk(
        normalized.get("change_risk")
    )
    return normalized


def build_approval_record(
    change_number: str,
    approver_id: str,
    decision: str,
    *,
    approver_uuid: str | None = None,
    reason: str = "",
    policy_version: str = "1",
    material_revision: int = 0,
    is_emergency: bool = False,
    approver_roles: list[str] | None = None,
) -> dict[str, Any]:
    """Build a normalized approval decision record.

    Args:
        change_number: Change request receiving the decision.
        approver_id: Authenticated actor's stable display or login identifier.
        decision: Approval decision, such as ``approved`` or ``rejected``.
        approver_uuid: Optional stable identifier for the approver.
        reason: Required context for rejection and optional approval notes.
        policy_version: Policy version applied to this decision.
        material_revision: Change content revision receiving the decision.
        is_emergency: Whether this is an emergency authorization.
        approver_roles: Roles held by the approver at decision time.

    Returns:
        A JSON-serializable approval record.
    """
    return normalize_approval_record(
        {
            "approval_id": str(uuid4()),
            "change_number": change_number,
            "approver_id": approver_id,
            "approver_uuid": approver_uuid,
            "decision": decision,
            "reason": reason.strip(),
            "policy_version": policy_version,
            "material_revision": int(material_revision),
            "is_emergency": bool(is_emergency),
            "approver_roles": list(approver_roles or []),
            "decided_at": utc_timestamp(),
        }
    )


def normalize_approval_record(record: dict[str, Any]) -> dict[str, Any]:
    """Return a normalized approval record without mutating the input."""
    normalized = dict(record)
    normalized.setdefault("schema_version", APPROVAL_RECORD_SCHEMA_VERSION)
    normalized.setdefault("approval_id", str(uuid4()))
    normalized.setdefault("change_number", "")
    normalized.setdefault("approver_id", "")
    normalized.setdefault("approver_uuid", None)
    normalized.setdefault("decision", "")
    normalized.setdefault("reason", "")
    normalized.setdefault("policy_version", "1")
    normalized.setdefault("material_revision", 0)
    normalized.setdefault("is_emergency", False)
    normalized.setdefault("approver_roles", [])
    normalized.setdefault("decided_at", None)
    return normalized


def normalize_policy_record(record: dict[str, Any] | None) -> dict[str, Any]:
    """Merge a persisted policy with defaults without mutating either."""
    normalized = _copy_default_policy()
    if record:
        configured_transitions = record.get("transition_roles")
        normalized.update(record)
        if isinstance(configured_transitions, dict):
            merged_transitions = dict(
                _copy_default_policy().get("transition_roles", {})
            )
            merged_transitions.update(configured_transitions)
            normalized["transition_roles"] = merged_transitions

    normalized["schema_version"] = POLICY_RECORD_SCHEMA_VERSION
    return normalized


def build_audit_event(
    change_number: str,
    actor_id: str,
    action: str,
    *,
    before: dict[str, Any] | None = None,
    after: dict[str, Any] | None = None,
    reason: str = "",
    previous_event_hash: str | None = None,
) -> dict[str, Any]:
    """Build and seal an audit event.

    Args:
        change_number: Change request affected by the event.
        actor_id: Authenticated actor responsible for the action.
        action: Stable event action name.
        before: Relevant state before the action.
        after: Relevant state after the action.
        reason: Optional reason or authorization context.
        previous_event_hash: Hash of the preceding audit event.

    Returns:
        A JSON-serializable, hash-sealed audit event.
    """
    event = {
        "schema_version": AUDIT_EVENT_SCHEMA_VERSION,
        "event_id": str(uuid4()),
        "change_number": change_number,
        "actor_id": actor_id,
        "action": action,
        "occurred_at": utc_timestamp(),
        "before": before,
        "after": after,
        "reason": reason.strip(),
        "previous_event_hash": previous_event_hash,
    }
    event["event_hash"] = calculate_audit_event_hash(event)
    return event


def calculate_audit_event_hash(event: dict[str, Any]) -> str:
    """Calculate the canonical SHA-256 hash for an audit event."""
    unsigned_event = {
        key: value for key, value in event.items() if key != "event_hash"
    }
    encoded_event = json.dumps(
        unsigned_event,
        ensure_ascii=True,
        separators=(",", ":"),
        sort_keys=True,
    ).encode("utf-8")
    return hashlib.sha256(encoded_event).hexdigest()


def _normalize_change_status(status: Any) -> str:
    if not isinstance(status, str) or not status.strip():
        return "draft"
    normalized = status.strip().lower()
    return LEGACY_CHANGE_STATUSES.get(normalized, normalized)


def _normalize_change_risk(risk: Any) -> str:
    if not isinstance(risk, str) or not risk.strip():
        return "medium"
    return risk.strip().lower()


def _copy_default_policy() -> dict[str, Any]:
    return json.loads(json.dumps(DEFAULT_CHANGE_POLICY))
