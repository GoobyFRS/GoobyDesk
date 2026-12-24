#!/usr/bin/env python3
"""ServiceID storage wrapper.
Manages persistence and normalization for the customer services we provide.
Accepts either a single dict or a list of dicts and normalizes to a
list of dicts for callers.
"""
from __future__ import annotations
from typing import Any
from local_handlers.local_config_loader import load_core_config
from storage.json_store import DirectoryLock, JsonStore
from storage.validator import is_list

def resolve_serviceid_file(core_config: dict[str, Any]) -> str:
    """Return the configured ServiceID file path.

    Installations set up before AppID had its own file only have the older
    ``serviceid_appid_file`` key, so it is used when ``serviceid_file`` is unset.

    Args:
        core_config: The ``core`` section of configuration.yml.

    Raises:
        ValueError: Neither key is set.
    """
    service_file = core_config.get("serviceid_file") or core_config.get("serviceid_appid_file")
    if not service_file:
        raise ValueError("Configuration has no ServiceID file path.")
    return service_file

class ServiceIdStore:
    """Storage wrapper for ServiceID records."""

    def __init__(self, file_path: str) -> None:
        self.store = JsonStore(file_path=file_path, default_factory=list, validator=is_list)
    @classmethod
    def from_config(cls) -> "ServiceIdStore":
        config = load_core_config()
        return cls(resolve_serviceid_file(config["core"]))

    def transaction(self) -> DirectoryLock:
        """Return the lock to hold while loading, changing, and saving records."""
        return self.store.lock()

    def load_all(self) -> list[dict[str, Any]]:
        # Normalize payload to a list of dicts so callers always receive
        # an iterable collection even when the backing file contains a
        # single dict (legacy formats) or a list.
        records = self.store.read(default=[])
        if isinstance(records, dict):
            return [records]
        if isinstance(records, list):
            return [record for record in records if isinstance(record, dict)]
        return []

    def save_all(self, records: list[dict[str, Any]]) -> None:
        normalized = self._normalize_records(records)
        self.store.write(normalized)

    @staticmethod
    def _normalize_records(records: list[dict[str, Any]] | dict[str, Any]) -> list[dict[str, Any]]:
        if isinstance(records, dict):
            return [records]
        if isinstance(records, list):
            return [record for record in records if isinstance(record, dict)]
        return []
