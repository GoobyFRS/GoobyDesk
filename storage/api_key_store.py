#!/usr/bin/env python3
"""Storage wrapper for GoobyDesk API keys."""
from __future__ import annotations

import re
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from storage.json_store import DirectoryLock, JsonStore
from storage.validator import is_list


ACTIVE_RECORD_FIELDS = frozenset({
    "key_id",
    "key_hash",
    "employee_uuid",
    "name",
    "created_at",
    "created_by_uuid",
    "expires_at",
})
KEY_ID_PATTERN = re.compile(r"^[0-9a-f]{12}$")
KEY_HASH_PATTERN = re.compile(r"^[0-9a-f]{64}$")
EXPIRY_FORMAT = "%Y-%m-%dT%H:%M:%SZ"
DEFAULT_MAX_ACTIVE_KEYS = 3


class ApiKeyLimitError(ValueError):
    """Raised when a new key would break the owner's limits; safe to show users."""


class ApiKeyStore:
    """Persist active API-key records without storing API-key secrets.

    Revoked and expired keys are removed from the file on the next write.
    Every mutation runs under the store lock and rewrites the file atomically.
    """

    def __init__(
        self,
        file_path: str | Path,
        max_active_keys: int = DEFAULT_MAX_ACTIVE_KEYS,
    ) -> None:
        """Create a store.

        Args:
            file_path: Location of the JSON key file.
            max_active_keys: Active keys one owner may hold. Only creation is
                limited; keys over the limit keep working and can be rotated
                or revoked.

        Raises:
            ValueError: The limit is not a positive integer.
        """
        if (
            isinstance(max_active_keys, bool)
            or not isinstance(max_active_keys, int)
            or max_active_keys < 1
        ):
            raise ValueError("max_active_keys must be a positive integer.")
        self.max_active_keys = max_active_keys
        self.store = JsonStore(
            file_path=file_path,
            default_factory=list,
            validator=is_list,
        )

    def transaction(self) -> DirectoryLock:
        """Return the lock to hold while changing keys together with other files."""
        return self.store.lock()

    def load_all(self) -> list[dict[str, Any]]:
        """Return copies of key records that have not expired."""
        current_time = _utc_now()
        return [
            record
            for record in self._read_records()
            if self._is_unexpired(record, current_time)
        ]

    def find_by_key_id(self, key_id: str) -> dict[str, Any] | None:
        """Return the stored record for a public key ID, if one exists."""
        for record in self._read_records():
            if record.get("key_id") == key_id:
                return record
        return None

    def add(self, record: dict[str, Any]) -> bool:
        """Persist a new active key record unless its key ID already exists.

        The owner's limits are checked under the same lock as the insert, so
        simultaneous requests cannot exceed them.

        Raises:
            ApiKeyLimitError: The owner has too many active keys, or already
                uses the name.
            ValueError: The record has unrecognized, missing, or malformed fields.
        """
        validated = _validate_record(record)
        if not self._is_unexpired(validated, _utc_now()):
            raise ValueError("API-key record must not already be expired.")
        with self.store.lock():
            records = self._read_records()
            if any(item.get("key_id") == validated["key_id"] for item in records):
                return False
            self._check_owner_limits(records, validated)
            records.append(validated)
            self._persist(records)
            return True

    def revoke(self, key_id: str) -> bool:
        """Delete the key record with the given ID. Returns True if one was removed."""
        with self.store.lock():
            records = self._read_records()
            remaining = [record for record in records if record.get("key_id") != key_id]
            if len(remaining) == len(records):
                return False
            self._persist(remaining)
            return True

    def revoke_all(self, employee_uuid: str) -> int:
        """Delete every key of one employee, including expired and revoked ones.

        Returns:
            The number of deleted key records.

        Raises:
            OSError: The key file cannot be read or written.
            ValueError: The key file is damaged, so its keys are unknown.
        """
        with self.store.lock():
            removed = sum(
                1 for record in self.store.read_strict(default=[])
                if isinstance(record, dict) and record.get("employee_uuid") == employee_uuid)
            if removed:
                self._persist([
                    record for record in self._read_records()
                    if record.get("employee_uuid") != employee_uuid])
            return removed

    def rotate(self, old_key_id: str, new_record: dict[str, Any]) -> bool:
        """Atomically replace an active key with a new active record.

        Returns False without writing when the old key is missing, expired,
        owned by a different employee, or the new key ID already exists.

        Raises:
            ValueError: The new record has unrecognized, missing, or malformed fields.
        """
        validated = _validate_record(new_record)
        current_time = _utc_now()
        if not self._is_unexpired(validated, current_time):
            raise ValueError("Replacement API-key record must not already be expired.")
        with self.store.lock():
            records = self._read_records()
            old_record = next(
                (record for record in records if record.get("key_id") == old_key_id),
                None,
            )
            if old_record is None or not self._is_unexpired(old_record, current_time):
                return False
            if old_record.get("employee_uuid") != validated["employee_uuid"]:
                return False
            if any(record.get("key_id") == validated["key_id"] for record in records):
                return False

            replacement = [record for record in records if record is not old_record]
            replacement.append(validated)
            self._persist(replacement)
            return True

    def _read_records(self) -> list[dict[str, Any]]:
        """Return stored records projected onto the active field contract.

        Legacy revoked records are dropped so they can never authenticate, and
        fields outside the active contract are not returned.
        """
        records = self.store.read(default=[])
        if not isinstance(records, list):
            return []
        return [
            {field: record[field] for field in ACTIVE_RECORD_FIELDS if field in record}
            for record in records
            if isinstance(record, dict) and not record.get("revoked_at")
        ]

    def _persist(self, records: list[dict[str, Any]]) -> None:
        """Write only unexpired records to disk. Caller must hold the lock."""
        current_time = _utc_now()
        self.store.atomic_write([
            record
            for record in records
            if self._is_unexpired(record, current_time)
        ])

    def _check_owner_limits(
        self,
        records: list[dict[str, Any]],
        new_record: dict[str, Any],
    ) -> None:
        """Raise ApiKeyLimitError when the owner may not add this key."""
        current_time = _utc_now()
        owner_records = [
            record
            for record in records
            if record.get("employee_uuid") == new_record["employee_uuid"]
            and self._is_unexpired(record, current_time)
        ]
        if len(owner_records) >= self.max_active_keys:
            raise ApiKeyLimitError(
                f"The maximum of {self.max_active_keys} active API keys has been reached."
            )
        new_name = new_record["name"].lower()
        if any(str(record.get("name") or "").lower() == new_name for record in owner_records):
            raise ApiKeyLimitError("An active API key with that name already exists.")

    @staticmethod
    def _is_unexpired(record: dict[str, Any], current_time: datetime) -> bool:
        expires_at = record.get("expires_at")
        if not isinstance(expires_at, str):
            return False
        try:
            expires_time = datetime.strptime(expires_at, EXPIRY_FORMAT).replace(
                tzinfo=timezone.utc,
            )
        except ValueError:
            return False
        return expires_time > current_time


def _utc_now() -> datetime:
    return datetime.now(timezone.utc)


def _validate_record(record: dict[str, Any]) -> dict[str, Any]:
    """Return a copy of a record that matches the active record contract.

    Raises:
        ValueError: Fields are unrecognized, missing, or malformed. Secret-bearing
            fields such as plaintext keys are rejected rather than stripped.
    """
    if set(record) != ACTIVE_RECORD_FIELDS:
        raise ValueError("API-key record fields must match the active record contract.")
    if not all(isinstance(record[field], str) and record[field] for field in ACTIVE_RECORD_FIELDS):
        raise ValueError("API-key record fields must be non-empty strings.")
    if not KEY_ID_PATTERN.fullmatch(record["key_id"]):
        raise ValueError("API-key record has an invalid key ID.")
    if not KEY_HASH_PATTERN.fullmatch(record["key_hash"]):
        raise ValueError("API-key record has an invalid key hash.")
    return dict(record)
