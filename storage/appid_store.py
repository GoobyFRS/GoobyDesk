#!/usr/bin/env python3
"""AppID storage wrapper.
Reads application records, which track application dependencies and
licenses. Customer services are kept separately in ServiceIdStore.
"""
from __future__ import annotations
from typing import Any
from storage.json_store import JsonStore
from storage.validator import is_list

class AppIdStore:
    """Storage wrapper for application records."""

    def __init__(self, file_path: str) -> None:
        self.store = JsonStore(file_path=file_path, default_factory=list, validator=is_list)

    def load_all(self) -> list[dict[str, Any]]:
        """Return every application record, or an empty list without a file."""
        records = self.store.read(default=[])
        return [record for record in records if isinstance(record, dict)]
