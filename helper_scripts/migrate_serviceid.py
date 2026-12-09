#!/usr/bin/env python3
"""Safely normalize ServiceID JSON records to schema version 2."""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any

REPOSITORY_ROOT = Path(__file__).resolve().parents[1]
if str(REPOSITORY_ROOT) not in sys.path:
    sys.path.insert(0, str(REPOSITORY_ROOT))

from local_handlers.local_config_loader import load_core_config
from local_handlers.serviceid_schema import normalize_service_record
from storage.backup import create_json_backup
from storage.json_store import JsonStore


def _load_payload(path: Path) -> list[dict[str, Any]]:
    """Load a legacy list or single-record object without swallowing errors."""
    with path.open("r", encoding="utf-8") as source_file:
        payload = json.load(source_file)

    if isinstance(payload, dict):
        return [payload]
    if isinstance(payload, list):
        records = []
        for index, record in enumerate(payload):
            if not isinstance(record, dict):
                raise TypeError(
                    f"Record {index + 1} must be a JSON object."
                )
            records.append(record)
        return records
    raise TypeError("ServiceID file must contain a list or object.")


def _changed_keys(
    original: dict[str, Any],
    normalized: dict[str, Any],
) -> list[str]:
    """Return changed top-level keys without exposing their values."""
    keys = sorted(set(original) | set(normalized))
    return [key for key in keys if original.get(key) != normalized.get(key)]


def _normalize_all(
    records: list[dict[str, Any]],
) -> tuple[list[dict[str, Any]], list[tuple[str, list[str]]]]:
    """Normalize every record and return details for dry-run reporting."""
    normalized_records = []
    changes = []
    for index, record in enumerate(records):
        normalized = normalize_service_record(record)
        changed_keys = _changed_keys(record, normalized)
        identifier = str(
            normalized.get("service_id")
            or normalized.get("uuid")
            or f"record-{index + 1}"
        )
        normalized_records.append(normalized)
        if changed_keys:
            changes.append((identifier, changed_keys))
    return normalized_records, changes


def _configured_path() -> Path:
    """Return the configured ServiceID/AppID JSON path."""
    core = load_core_config()["core"]
    configured = (
        core.get("serviceid_file")
        or core.get("serviceid_appid_file")
    )
    if not configured:
        raise ValueError("Configuration has no ServiceID file path.")
    return Path(configured)


def migrate_serviceid(path: str | Path, dry_run: bool = True) -> int:
    """Normalize a ServiceID file, optionally backing up before writing.

    Args:
        path: JSON file containing one ServiceID object or a list.
        dry_run: Whether to report changes without writing.

    Returns:
        The number of records that changed.

    Raises:
        OSError: If the source cannot be read or written.
        TypeError: If the payload contains a non-record value.
        ValueError: If normalization fails.
        json.JSONDecodeError: If the source is invalid JSON.
    """
    source_path = Path(path)
    records = _load_payload(source_path)
    normalized_records, changes = _normalize_all(records)
    for identifier, changed_keys in changes:
        print(f"{identifier}: {', '.join(changed_keys)}")

    if dry_run:
        print(f"{len(changes)} record(s) require migration (dry-run).")
        return len(changes)

    if not changes:
        print("ServiceID records are already schema v2; no write needed.")
        return 0

    backup_path = create_json_backup(source_path)
    print(f"Backup created: {backup_path}")
    JsonStore(source_path).write(normalized_records)
    print(
        f"Migrated {len(changes)} record(s) in {source_path}."
    )
    return len(changes)


def _build_parser() -> argparse.ArgumentParser:
    """Build the command-line parser."""
    parser = argparse.ArgumentParser(
        description="Normalize GoobyDesk ServiceID records to schema v2."
    )
    parser.add_argument(
        "--path",
        type=Path,
        help="ServiceID JSON path (defaults to configuration.yml).",
    )
    parser.add_argument(
        "--apply",
        action="store_true",
        help="Write normalized records after creating a backup.",
    )
    return parser


def main() -> int:
    """Run the migration command."""
    args = _build_parser().parse_args()
    try:
        source_path = args.path or _configured_path()
        changed_count = migrate_serviceid(
            source_path,
            dry_run=not args.apply,
        )
    except (OSError, TypeError, ValueError, json.JSONDecodeError) as exc:
        print(f"Migration aborted: {exc}", file=sys.stderr)
        return 1

    if not args.apply and changed_count:
        print("Re-run with --apply after reviewing the dry-run output.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
