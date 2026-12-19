#!/usr/bin/env python3
"""Storage wrapper for change request records.

Encapsulates persistence concerns for change requests so callers
deal only with domain concepts (change numbers, records) rather
than file I/O. Delegates atomic writes and validation to JsonStore.
"""
from __future__ import annotations

import logging
from datetime import datetime
from pathlib import Path
from typing import Any, Callable

from local_handlers.local_config_loader import load_core_config
from storage.change_entity_stores import (
    ChangeApprovalStore,
    ChangeAuditStore,
    ChangePolicyStore,
)
from storage.change_records import normalize_change_record
from storage.json_store import DirectoryLock, JsonStore
from storage.validator import is_list

logger = logging.getLogger(__name__)


class ChangesStore:
    """Storage wrapper for change request records."""

    def __init__(self, file_path: str) -> None:
        self.store = JsonStore(
            file_path=file_path,
            default_factory=list,
            validator=is_list,
        )

    @classmethod
    def from_config(cls) -> "ChangesStore":
        config = load_core_config()
        return cls(config["core"]["changes_file"])

    def transaction(self) -> DirectoryLock:
        """Return the lock to hold while loading, changing, and saving records."""
        return self.store.lock()

    def load_all(self) -> list[dict[str, Any]]:
        """Return legacy-compatible, normalized change records."""
        records = self.store.read(default=[])
        if not isinstance(records, list):
            return []
        return [
            normalize_change_record(record)
            for record in records
            if isinstance(record, dict)
        ]

    def load_all_strict(self) -> list[dict[str, Any]]:
        """Load and normalize records without discarding malformed data."""
        records = self.load_raw_strict()
        return [normalize_change_record(record) for record in records]

    def load_raw_strict(self) -> list[dict[str, Any]]:
        """Load unmodified records without masking malformed data."""
        records = self.store.read_strict(default=[])
        if any(not isinstance(record, dict) for record in records):
            raise ValueError(
                f"Expected object records in changes file {self.store.path}."
            )
        return records

    def backup(self) -> Path:
        """Create a timestamped backup of the current changes file."""
        return self.store.backup()

    def save_all(self, records: list[dict[str, Any]]) -> None:
        """Normalize and atomically replace all change records."""
        normalized = [
            normalize_change_record(record)
            for record in records
            if isinstance(record, dict)
        ]
        self.store.write(normalized)

    def append(self, record: dict[str, Any]) -> None:
        """Normalize and append a change without replacing corrupt JSON."""
        with self.store.lock():
            records = self.load_raw_strict()
            records.append(normalize_change_record(record))
            self.store.atomic_write(records)

    def get_by_change_number(self, change_number: str) -> dict[str, Any] | None:
        return next(
            (
                record
                for record in self.load_all()
                if record.get("change_number") == change_number
            ),
            None,
        )

    def update(self, change_number: str, updater: Callable[[Any], Any]) -> bool:
        """Update a matching change and normalize the replacement."""
        def predicate(record: Any) -> bool:
            return (
                isinstance(record, dict)
                and record.get("change_number") == change_number
            )

        def normalized_updater(record: Any) -> Any:
            replacement = updater(normalize_change_record(record))
            if replacement is None:
                return None
            return normalize_change_record(replacement)

        _, updated = self.store.update(predicate, normalized_updater)
        return updated

    def delete(self, change_number: str) -> int:
        def predicate(record: Any) -> bool:
            return (
                isinstance(record, dict)
                and record.get("change_number") == change_number
            )

        _, deleted = self.store.delete(predicate)
        return deleted

    def next_change_number(self, calendar_year: int | None = None) -> str:
        current_year = calendar_year or datetime.now().year
        prefix = f"CHG-{current_year}-"
        existing_numbers = []
        for record in self.load_all_strict():
            change_number = record.get("change_number")
            if not isinstance(change_number, str) or not change_number.startswith(prefix):
                continue

            sequence_text = change_number.rsplit("-", 1)[-1]
            if sequence_text.isdigit():
                existing_numbers.append(int(sequence_text))
        next_sequence = max(existing_numbers, default=0) + 1
        return f"{prefix}{next_sequence:04d}"

    def migrate_legacy_records(self) -> int:
        """Persist normalized defaults for existing records.

        Returns:
            Number of records that gained a schema version or required field.
        """
        with self.transaction():
            raw_records = self.load_raw_strict()
            normalized_records = [
                normalize_change_record(record) for record in raw_records
            ]
            migrated_count = sum(
                raw_record != normalized_record
                for raw_record, normalized_record in zip(
                    raw_records,
                    normalized_records,
                )
            )
            if migrated_count == 0:
                return 0

            if self.store.exists():
                self.store.backup()
            self.store.write(normalized_records)
        logger.info(
            "CHANGES STORE - Normalized %s legacy records at %s",
            migrated_count,
            self.store.path,
        )
        return migrated_count


class ChangeManagementStore:
    """Composed persistence facade for all change-management entities."""

    def __init__(
        self,
        changes: ChangesStore,
        approvals: ChangeApprovalStore,
        policy: ChangePolicyStore,
        audit: ChangeAuditStore,
    ) -> None:
        self.changes = changes
        self.approvals = approvals
        self.policy = policy
        self.audit = audit

    @classmethod
    def from_config(
        cls,
        config: dict[str, Any] | None = None,
    ) -> "ChangeManagementStore":
        """Build all entity stores from core configuration."""
        loaded_config = config or load_core_config()
        core_config = loaded_config["core"]
        changes_path = Path(core_config["changes_file"])
        approvals_path = Path(
            core_config.get(
                "change_approvals_file",
                _sibling_path(changes_path, "approvals"),
            )
        )
        policy_path = Path(
            core_config.get(
                "change_policy_file",
                _sibling_path(changes_path, "policy"),
            )
        )
        audit_path = Path(
            core_config.get(
                "change_audit_file",
                _sibling_path(changes_path, "audit"),
            )
        )
        return cls(
            ChangesStore(str(changes_path)),
            ChangeApprovalStore(approvals_path),
            ChangePolicyStore(policy_path),
            ChangeAuditStore(audit_path),
        )


def _sibling_path(changes_path: Path, suffix: str) -> str:
    filename = f"{changes_path.stem}_{suffix}{changes_path.suffix}"
    return str(changes_path.with_name(filename))
