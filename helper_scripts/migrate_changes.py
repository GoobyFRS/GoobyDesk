#!/usr/bin/env python3
"""One-time helper: migrate change-like tickets from tickets.json to changes.json."""
from __future__ import annotations

import argparse
import hashlib
import json
from datetime import datetime

from local_handlers.local_config_loader import load_core_config
from storage.change_records import normalize_change_record
from storage.changes_store import ChangesStore
from storage.ticket_store import TicketStore


def is_change_like(ticket: dict) -> bool:
    keys = (
        "change_short_description",
        "implement_plan",
        "rollback_plan",
        "test_accept_plan",
        "change_number",
    )
    for key in keys:
        value = ticket.get(key)
        if value:
            return True

    subj = ticket.get("ticket_subject") or ticket.get("subject") or ""
    return isinstance(subj, str) and "change" in subj.lower()


def migrate(dry_run: bool = True) -> int:
    """Migrate ticket-shaped changes and normalize existing change records."""
    cfg = load_core_config()
    tstore = TicketStore(cfg["core"]["tickets_file"])
    cstore = ChangesStore(cfg["core"]["changes_file"])

    existing_raw = cstore.load_raw_strict()
    existing_normalized = [
        normalize_change_record(record) for record in existing_raw
    ]
    existing_source_references = {
        record.get("migration_source_reference")
        for record in existing_normalized
        if record.get("migration_source_reference")
    }
    existing_numbers = {
        record.get("change_number")
        for record in existing_normalized
        if record.get("change_number")
    }
    tickets = tstore.load_all_strict()
    migrated: list[dict] = []

    for ticket in tickets:
        if not is_change_like(ticket):
            continue
        source_reference = _source_reference(ticket)
        if source_reference in existing_source_references:
            continue

        new_change = normalize_change_record({
            "change_number": _next_change_number(
                existing_numbers,
            ),
            "change_short_description": (
                ticket.get("change_short_description")
                or ticket.get("ticket_subject")
                or ticket.get("subject")
                or ""
            ),
            "change_description": (
                ticket.get("change_description")
                or ticket.get("ticket_description")
                or ticket.get("ticket_body")
                or ""
            ),
            "implement_plan": ticket.get("implement_plan") or "",
            "test_accept_plan": ticket.get("test_accept_plan") or "",
            "rollback_plan": ticket.get("rollback_plan") or "",
            "planned_start_timestamp": (
                ticket.get("planned_start_timestamp")
                or ticket.get("planned_start")
                or None
            ),
            "planned_end_timestamp": (
                ticket.get("planned_end_timestamp")
                or ticket.get("planned_end")
                or None
            ),
            "requestor_id": (
                ticket.get("requestor_id")
                or ticket.get("owner")
                or ticket.get("created_by")
                or ticket.get("requestor")
                or ""
            ),
            "requestor_uuid": ticket.get("requestor_uuid") or None,
            "change_created_timestamp": (
                ticket.get("change_created_timestamp")
                or ticket.get("ticket_created_timestamp")
                or datetime.now().strftime("%Y-%m-%d %H:%M:%S")
            ),
            "change_updated_timestamp": (
                ticket.get("change_updated_timestamp")
                or ticket.get("ticket_updated_timestamp")
                or datetime.now().strftime("%Y-%m-%d %H:%M:%S")
            ),
            "change_status": ticket.get("change_status") or "submitted",
            "change_risk": ticket.get("change_risk") or None,
            "migration_source_reference": source_reference,
        })
        existing_source_references.add(source_reference)
        existing_numbers.add(new_change["change_number"])

        migrated.append(new_change)

    planned_records = existing_normalized + migrated
    _validate_unique_change_numbers(planned_records)
    normalized_count = sum(
        raw_record != normalized_record
        for raw_record, normalized_record in zip(
            existing_raw,
            existing_normalized,
        )
    )
    if dry_run:
        print(
            f"Validated {len(migrated)} new change-like tickets; "
            f"{normalized_count} existing records need normalization "
            "(dry-run)."
        )
        return len(migrated)

    if not migrated and normalized_count == 0:
        print("Changes migration is already current; no write performed.")
        return 0

    backup_path = cstore.backup() if cstore.store.exists() else None
    cstore.save_all(planned_records)

    print(
        f"Migrated {len(migrated)} change records to "
        f"{cfg['core']['changes_file']}; normalized {normalized_count} "
        f"existing records. Backup: {backup_path or 'not required'}"
    )
    return len(migrated)


def _next_change_number(existing_numbers: set[str]) -> str:
    year = datetime.now().year
    prefix = f"CHG-{year}-"
    sequences = []
    for change_number in existing_numbers:
        if not isinstance(change_number, str):
            continue
        if not change_number.startswith(prefix):
            continue
        sequence_text = change_number.rsplit("-", 1)[-1]
        if sequence_text.isdigit():
            sequences.append(int(sequence_text))
    sequence = max(sequences, default=0) + 1
    return f"{prefix}{sequence:04d}"


def _source_reference(ticket: dict) -> str:
    source_id = (
        ticket.get("ticket_number")
        or ticket.get("ticket_id")
        or ticket.get("ticket_uuid")
    )
    if source_id:
        return f"ticket:{source_id}"
    canonical_ticket = json.dumps(
        ticket,
        ensure_ascii=True,
        separators=(",", ":"),
        sort_keys=True,
    ).encode("utf-8")
    digest = hashlib.sha256(canonical_ticket).hexdigest()
    return f"ticket-sha256:{digest}"


def _validate_unique_change_numbers(records: list[dict]) -> None:
    change_numbers = [record.get("change_number") for record in records]
    if any(not change_number for change_number in change_numbers):
        raise ValueError("Every change record requires a change_number.")
    if len(set(change_numbers)) != len(change_numbers):
        raise ValueError("Changes migration found duplicate change numbers.")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(
        description="Migrate change-like tickets from tickets.json to changes.json"
    )
    parser.add_argument("--apply", action="store_true", help="Apply migration (default: dry-run)")
    args = parser.parse_args()

    try:
        migrated_count = migrate(dry_run=not args.apply)
    except (OSError, ValueError) as exc:
        parser.exit(1, f"Changes migration failed: {exc}\n")
    if not args.apply:
        print("Re-run with --apply to perform migration.")
