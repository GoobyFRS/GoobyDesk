#!/usr/bin/env python3
"""Persistence for change approvals, policies, and audit events."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from storage.change_records import (
    build_approval_record,
    build_audit_event,
    calculate_audit_event_hash,
    normalize_approval_record,
    normalize_policy_record,
)
from storage.json_store import JsonStore
from storage.validator import is_dict, is_list


class ChangeApprovalStore:
    """Append-only storage wrapper for change approval decisions."""

    def __init__(self, file_path: str | Path) -> None:
        self._store = JsonStore(
            file_path=file_path,
            default_factory=list,
            validator=is_list,
        )
        self.path = self._store.path

    def load_all(self) -> list[dict[str, Any]]:
        """Return all valid approval records in append order."""
        records = _read_strict_list(self._store)
        return [
            normalize_approval_record(record)
            for record in records
            if isinstance(record, dict)
        ]

    def for_change(self, change_number: str) -> list[dict[str, Any]]:
        """Return approval history for one change."""
        return [
            record
            for record in self.load_all()
            if record.get("change_number") == change_number
        ]

    def append(
        self,
        change_number: str,
        approver_id: str,
        decision: str,
        **kwargs: Any,
    ) -> dict[str, Any]:
        """Append a decision without modifying prior approval history."""
        approval = build_approval_record(
            change_number,
            approver_id,
            decision,
            **kwargs,
        )
        with self._store.lock():
            records = _read_strict_list(self._store)
            records.append(approval)
            self._store.atomic_write(records)
        return approval


class ChangePolicyStore:
    """Storage wrapper for configurable change authorization policy."""

    def __init__(self, file_path: str | Path) -> None:
        self._store = JsonStore(
            file_path=file_path,
            default_factory=dict,
            validator=is_dict,
        )
        self.path = self._store.path

    def load(self) -> dict[str, Any]:
        """Return the persisted policy merged with safe defaults."""
        record = _read_strict_policy(self._store)
        return normalize_policy_record(record)

    def save(self, policy: dict[str, Any]) -> dict[str, Any]:
        """Normalize and atomically persist an authorization policy."""
        normalized = normalize_policy_record(policy)
        self._store.write(normalized)
        return normalized


class ChangeAuditStore:
    """Append-only, hash-chained storage for change audit events."""

    def __init__(self, file_path: str | Path) -> None:
        self._store = JsonStore(
            file_path=file_path,
            default_factory=list,
            validator=is_list,
        )
        self.path = self._store.path

    def load_all(self) -> list[dict[str, Any]]:
        """Return audit events in append order."""
        return _read_strict_list(self._store)

    def for_change(self, change_number: str) -> list[dict[str, Any]]:
        """Return audit history for one change."""
        return [
            event
            for event in self.load_all()
            if event.get("change_number") == change_number
        ]

    def append(
        self,
        change_number: str,
        actor_id: str,
        action: str,
        **kwargs: Any,
    ) -> dict[str, Any]:
        """Append an event linked to the current end of the hash chain."""
        with self._store.lock():
            events = _read_strict_list(self._store)
            if not self._events_have_valid_chain(events):
                raise ValueError(
                    "Cannot append to an invalid change audit history."
                )
            previous_hash = (
                events[-1].get("event_hash") if events else None
            )
            event = build_audit_event(
                change_number,
                actor_id,
                action,
                previous_event_hash=previous_hash,
                **kwargs,
            )
            events.append(event)
            self._store.atomic_write(events)
        return event

    def verify_integrity(self) -> bool:
        """Return whether every event hash and chain link is valid."""
        try:
            events = _read_strict_list(self._store)
        except ValueError:
            return False
        return self._events_have_valid_chain(events)

    @staticmethod
    def _events_have_valid_chain(events: list[dict[str, Any]]) -> bool:
        previous_hash = None
        for event in events:
            if event.get("previous_event_hash") != previous_hash:
                return False
            if event.get("event_hash") != calculate_audit_event_hash(event):
                return False
            previous_hash = event.get("event_hash")
        return True


def _read_strict_list(store: JsonStore) -> list[dict[str, Any]]:
    if not store.path.exists():
        return []
    payload = _read_strict_json(store)
    if not isinstance(payload, list):
        raise ValueError(f"Expected a JSON list at {store.path}.")
    if any(not isinstance(record, dict) for record in payload):
        raise ValueError(f"Expected object records in {store.path}.")
    return payload


def _read_strict_policy(store: JsonStore) -> dict[str, Any]:
    if not store.path.exists():
        return {}
    payload = _read_strict_json(store)
    if not isinstance(payload, dict):
        raise ValueError(f"Expected a JSON object at {store.path}.")
    return payload


def _read_strict_json(store: JsonStore) -> Any:
    try:
        with store.path.open("r", encoding="utf-8") as source_file:
            return json.load(source_file)
    except json.JSONDecodeError as exc:
        raise ValueError(f"Invalid JSON in {store.path}.") from exc
