#!/usr/bin/env python3
"""HR storage wrapper.
Thin wrapper around JsonStore for HR employee data. Keeps file
locations and validation centralized so callers can treat the
store as a simple in-memory list API.
"""
from __future__ import annotations
from typing import Any
from local_handlers.local_config_loader import load_core_config
from storage.json_store import DirectoryLock, JsonStore
from storage.validator import is_list

class HrStore:
    """Storage wrapper for HR records."""

    def __init__(self, file_path: str) -> None:
        self.store = JsonStore(file_path=file_path, default_factory=list, validator=is_list)

    @classmethod
    def from_config(cls) -> "HrStore":
        config = load_core_config()
        return cls(config["core"]["hr_file"])

    def transaction(self) -> DirectoryLock:
        """Return the lock to hold while loading, changing, and saving records."""
        return self.store.lock()

    def load_all(self) -> list[dict[str, Any]]:
        # Return normalized list of employee records.
        employees = self.store.read(default=[])
        return employees if isinstance(employees, list) else []

    def load_all_strict(self) -> list[dict[str, Any]]:
        """Return employee records without hiding a damaged file.

        Raises:
            OSError: The file cannot be read.
            ValueError: The file is not a valid JSON list.
        """
        return self.store.read_strict(default=[])

    def save_all(self, employees: list[dict[str, Any]]) -> None:
        self.store.write(employees)
