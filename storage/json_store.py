#!/usr/bin/env python3
"""Generic JSON storage with atomic write support.
Uses temp-file + rename plus optional directory fsync to avoid
corruption on crashes; suitable for small JSON-backed databases.
"""

from __future__ import annotations

import json
import logging
import os
import tempfile
import threading
import time
from pathlib import Path
from typing import Any, Callable
from weakref import WeakValueDictionary

try:
    import fcntl
except ImportError:  # Windows has no fcntl; only threads are synchronized there.
    fcntl = None

JsonValidator = Callable[[Any], bool]
LOCK_TIMEOUT_SECONDS = 10.0
LOCK_RETRY_SECONDS = 0.02


class StorageCorruptionError(ValueError):
    """Raised when a write would replace a data file that cannot be parsed."""


class DirectoryLock:
    """Reentrant lock shared by every store in one data directory.

    Combines a thread lock with ``flock`` on the directory itself, so it also
    covers other worker processes and leaves no lock file behind. One lock per
    directory means multi-file updates cannot deadlock on lock order.
    """

    def __init__(self, directory: Path) -> None:
        self._directory = directory
        self._thread_lock = threading.RLock()
        self._depth = 0
        self._descriptor: int | None = None

    def __enter__(self) -> "DirectoryLock":
        deadline = time.monotonic() + LOCK_TIMEOUT_SECONDS
        if not self._thread_lock.acquire(timeout=LOCK_TIMEOUT_SECONDS):
            raise TimeoutError(f"Timed out locking {self._directory}.")
        try:
            if self._depth == 0:
                self._descriptor = self._lock_directory(deadline)
            self._depth += 1
        except BaseException:
            self._thread_lock.release()
            raise
        return self

    def __exit__(self, *_exception_details: object) -> None:
        self._depth -= 1
        if self._depth == 0 and self._descriptor is not None:
            os.close(self._descriptor)  # Closing the descriptor drops the flock.
            self._descriptor = None
        self._thread_lock.release()

    def _lock_directory(self, deadline: float) -> int | None:
        """Take the cross-process lock, or raise TimeoutError at the deadline."""
        if fcntl is None:
            return None
        self._directory.mkdir(parents=True, exist_ok=True)
        descriptor = os.open(self._directory, os.O_RDONLY)
        try:
            while time.monotonic() < deadline:
                try:
                    fcntl.flock(descriptor, fcntl.LOCK_EX | fcntl.LOCK_NB)
                    return descriptor
                except BlockingIOError:
                    time.sleep(LOCK_RETRY_SECONDS)
            raise TimeoutError(f"Timed out locking {self._directory}.")
        except BaseException:
            os.close(descriptor)
            raise


# Entries disappear once no store references the lock, so this cannot grow unbounded.
_DIRECTORY_LOCKS: WeakValueDictionary[str, DirectoryLock] = WeakValueDictionary()
_DIRECTORY_LOCKS_GUARD = threading.Lock()


def _get_directory_lock(directory: Path) -> DirectoryLock:
    """Return the lock shared by all stores using this directory."""
    resolved_directory = directory.resolve()
    lock_key = str(resolved_directory)
    with _DIRECTORY_LOCKS_GUARD:
        directory_lock = _DIRECTORY_LOCKS.get(lock_key)
        if directory_lock is None:
            directory_lock = DirectoryLock(resolved_directory)
            _DIRECTORY_LOCKS[lock_key] = directory_lock
        return directory_lock


class JsonStore:
    """Generic JSON file store with atomic write semantics.
    Args:
        file_path: Path to the JSON file.
        default_factory: Factory returning default JSON object when file is
            missing or malformed.
        validator: Optional validator for top-level JSON payload.
    """

    def __init__(
        self,
        file_path: str | Path,
        default_factory: Callable[[], Any] | None = None,
        validator: JsonValidator | None = None,
    ) -> None:
        self.path = Path(file_path)
        self._default_factory = default_factory or list
        self._validator = validator
        self._lock = _get_directory_lock(self.path.parent)

    def lock(self) -> DirectoryLock:
        """Return the lock to hold across a read-modify-write sequence.

        Reentrant, and shared by all stores in the same directory across
        threads and worker processes. Do not hold it during network calls.
        """
        return self._lock

    def exists(self) -> bool:
        """Return True if the storage file exists."""
        return self.path.exists()

    def read(self, default: Any | None = None) -> Any:
        """Read JSON payload from disk.
        Returns default_factory output when file is missing or malformed.
        """
        fallback = self._make_default(default)

        if not self.path.exists():
            return fallback

        try:
            with self.path.open("r", encoding="utf-8") as source_file:
                data = json.load(source_file)
        except json.JSONDecodeError:
            logging.warning("JSON STORE - Invalid JSON at %s. Using default.", self.path)
            return fallback
        except OSError as exc:
            logging.error("JSON STORE - Failed reading %s: %s", self.path, exc)
            return fallback

        if self._validator and not self._validator(data):
            logging.warning("JSON STORE - Validation failed at %s. Using default.", self.path)
            return fallback

        return data

    def read_strict(self, default: Any | None = None) -> Any:
        """Read JSON without replacing malformed data with a fallback.

        Args:
            default: Value returned only when the file does not exist.

        Returns:
            The validated JSON payload.

        Raises:
            OSError: The file cannot be read.
            json.JSONDecodeError: The file contains invalid JSON.
            ValueError: The top-level payload fails the configured validator.
        """
        if not self.path.exists():
            return self._make_default(default)

        with self.path.open("r", encoding="utf-8") as source_file:
            data = json.load(source_file)

        if self._validator and not self._validator(data):
            raise ValueError(f"JSON validation failed for {self.path}.")
        return data

    def write(self, data: Any) -> None:
        """Write JSON payload atomically."""
        self.atomic_write(data)

    def atomic_write(self, data: Any) -> None:
        """Atomically persist JSON payload using temp file + replace.

        Raises:
            StorageCorruptionError: The existing file is damaged. It is left
                unchanged so it can be repaired or restored from backup.
            OSError: The file cannot be read or written.
            TimeoutError: The directory lock could not be acquired.
        """
        self.path.parent.mkdir(parents=True, exist_ok=True)

        with self._lock:
            self._refuse_damaged_file()
            tmp_path: Path | None = None
            try:
                with tempfile.NamedTemporaryFile(
                    mode="w",
                    encoding="utf-8",
                    dir=str(self.path.parent),
                    prefix=f"{self.path.name}.",
                    suffix=".tmp",
                    delete=False,
                ) as tmp_file:
                    json.dump(data, tmp_file, indent=4)
                    tmp_file.flush()
                    os.fsync(tmp_file.fileno())
                    tmp_path = Path(tmp_file.name)

                os.replace(tmp_path, self.path)

                if os.name != "nt":
                    try:
                        dir_fd = os.open(self.path.parent, os.O_RDONLY)
                        try:
                            os.fsync(dir_fd)
                        finally:
                            os.close(dir_fd)
                    except OSError:
                        logging.debug("JSON STORE - Directory fsync skipped for %s", self.path)
            finally:
                if tmp_path and tmp_path.exists():
                    try:
                        tmp_path.unlink()
                    except OSError:
                        logging.debug("JSON STORE - Could not clean temp file %s", tmp_path)

    def append(self, item: Any) -> list[Any]:
        """Append item to list-backed JSON file and persist."""
        with self._lock:
            data = self._read_list_for_update()
            data.append(item)
            self.atomic_write(data)
            return data

    def update(
        self,
        predicate: Callable[[Any], bool],
        updater: Callable[[Any], Any],
    ) -> tuple[list[Any], bool]:
        """Update the first list item matching predicate.
        Returns updated list and whether a record was changed.
        """
        with self._lock:
            data = self._read_list_for_update()

            for index, record in enumerate(data):
                if predicate(record):
                    replacement = updater(record)
                    data[index] = replacement if replacement is not None else record
                    self.atomic_write(data)
                    return data, True

            return data, False

    def delete(self, predicate: Callable[[Any], bool]) -> tuple[list[Any], int]:
        """Delete all list items matching predicate.
        Returns updated list and number of deleted records.
        """
        with self._lock:
            data = self._read_list_for_update()

            updated = [item for item in data if not predicate(item)]
            removed = len(data) - len(updated)

            if removed:
                self.atomic_write(updated)

            return updated, removed

    def validate(self) -> bool:
        """Validate current JSON payload against configured validator."""
        if not self._validator:
            return True
        data = self.read()
        return self._validator(data)

    def backup(self) -> Path:
        """Create a timestamped backup file and return its path."""
        from storage.backup import create_json_backup

        return create_json_backup(self.path)

    def _refuse_damaged_file(self) -> None:
        """Raise when the current file exists but is not a valid payload."""
        try:
            self.read_strict()
        except ValueError as exc:
            logging.error("JSON STORE - Refusing to overwrite damaged file %s", self.path)
            raise StorageCorruptionError(
                f"{self.path} is damaged; refusing to overwrite it."
            ) from exc

    def _read_list_for_update(self) -> list[Any]:
        """Return the stored list, refusing damaged or non-list files."""
        self._refuse_damaged_file()
        data = self.read_strict(default=[])
        if not isinstance(data, list):
            raise StorageCorruptionError(f"Expected a JSON list at {self.path}.")
        return data

    def _make_default(self, default: Any | None) -> Any:
        if default is not None:
            return default
        return self._default_factory()
