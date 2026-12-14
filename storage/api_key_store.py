#!/usr/bin/env python3
"""Storage wrapper for GoobyDesk API keys."""
from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from storage.json_store import JsonStore
from storage.validator import is_list


class ApiKeyStore:
    """Persist API-key metadata without storing API-key secrets."""

    def __init__(self, file_path: str | Path) -> None:
        self.store = JsonStore(
            file_path=file_path,
            default_factory=list,
            validator=is_list,
        )

    def load_all(self) -> list[dict[str, Any]]:
        """Load API-key records."""
        records = self.store.read(default=[])
        return records if isinstance(records, list) else []

    def find_by_key_id(self, key_id: str) -> dict[str, Any] | None:
        """Find an API-key record by public key ID."""
        for record in self.load_all():
            if record.get("key_id") == key_id:
                return dict(record)
        return None

    def count_active_for(self, employee_uuid: str) -> int:
        """Count non-expired, non-revoked keys owned by an employee."""
        active_count = 0
        current_time = datetime.now(timezone.utc)
        for record in self.load_all():
            if record.get("employee_uuid") != employee_uuid:
                continue
            if record.get("revoked_at"):
                continue
            if self._is_expired(record, current_time):
                continue
            active_count += 1
        return active_count

    def add(self, record: dict[str, Any]) -> bool:
        """Append a key record unless the public key ID already exists."""
        with self.store.lock():
            records = self.store.read(default=[])
            if not isinstance(records, list):
                records = []
            if any(item.get("key_id") == record.get("key_id") for item in records):
                return False
            records.append(record)
            self.store.atomic_write(records)
            return True

    def revoke(
        self,
        key_id: str,
        revoked_by_uuid: str,
        revoked_at: str,
    ) -> dict[str, Any] | None:
        """Revoke a key record, if it exists."""
        with self.store.lock():
            records = self.store.read(default=[])
            if not isinstance(records, list):
                return None
            for record in records:
                if record.get("key_id") != key_id:
                    continue
                if not record.get("revoked_at"):
                    record["revoked_at"] = revoked_at
                    record["revoked_by_uuid"] = revoked_by_uuid
                    self.store.atomic_write(records)
                return dict(record)
        return None

    def rotate(
        self,
        old_key_id: str,
        new_record: dict[str, Any],
        revoked_at: str,
        revoked_by_uuid: str,
    ) -> dict[str, Any] | None:
        """Atomically add a replacement record and revoke the old record."""
        with self.store.lock():
            records = self.store.read(default=[])
            if not isinstance(records, list):
                records = []
            old_record = next(
                (
                    record
                    for record in records
                    if record.get("key_id") == old_key_id
                ),
                None,
            )
            if old_record is None:
                return None
            if any(record.get("key_id") == new_record.get("key_id") for record in records):
                return None

            old_record["revoked_at"] = revoked_at
            old_record["revoked_by_uuid"] = revoked_by_uuid
            old_record["rotated_to"] = new_record["key_id"]
            new_record["rotated_from"] = old_key_id
            records.append(new_record)
            self.store.atomic_write(records)
            return dict(old_record)

    def touch_last_used(self, key_id: str, timestamp: str) -> bool:
        """Update last-used metadata at most once per five-minute window."""
        with self.store.lock():
            records = self.store.read(default=[])
            if not isinstance(records, list):
                return False
            for record in records:
                if record.get("key_id") != key_id:
                    continue
                previous_value = record.get("last_used_at")
                if previous_value and not self._touch_is_due(previous_value, timestamp):
                    return False
                record["last_used_at"] = timestamp
                self.store.atomic_write(records)
                return True
        return False

    @staticmethod
    def _is_expired(record: dict[str, Any], current_time: datetime) -> bool:
        expires_at = record.get("expires_at")
        if not isinstance(expires_at, str):
            return True
        try:
            expires_time = datetime.strptime(
                expires_at,
                "%Y-%m-%dT%H:%M:%SZ",
            ).replace(tzinfo=timezone.utc)
        except ValueError:
            return True
        return expires_time <= current_time

    @staticmethod
    def _touch_is_due(previous_value: str, timestamp: str) -> bool:
        try:
            previous_time = datetime.strptime(
                previous_value,
                "%Y-%m-%dT%H:%M:%SZ",
            ).replace(tzinfo=timezone.utc)
            current_time = datetime.strptime(
                timestamp,
                "%Y-%m-%dT%H:%M:%SZ",
            ).replace(tzinfo=timezone.utc)
        except (TypeError, ValueError):
            return True
        return (current_time - previous_time).total_seconds() >= 300
