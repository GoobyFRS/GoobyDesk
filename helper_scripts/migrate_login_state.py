#!/usr/bin/env python3
"""Move login state out of the HR file's old "access" blocks.

State that only the HR file holds is copied to the login record. Where both
files define something different, the login record is kept and the difference is
reported. The blocks are then removed; their assignment queue moves to the
employment details. The app ignores the blocks and reports leftovers at startup.
"""
from __future__ import annotations

import argparse
import os
import sys
from dataclasses import dataclass, field
from pathlib import Path

REPOSITORY_ROOT = Path(__file__).resolve().parents[1]
if str(REPOSITORY_ROOT) not in sys.path:
    sys.path.insert(0, str(REPOSITORY_ROOT))

from local_handlers.accounts import find_by_uuid, resolve_employee_roles
from local_handlers.auth_decorators import DEFAULT_ROLES
from local_handlers.local_config_loader import load_core_config
from storage.backup import create_json_backup
from storage.employee_store import EmployeeStore
from storage.hr_store import HrStore


@dataclass
class MigrationReport:
    """What a migration changes and what a person has to decide.

    Attributes:
        changes: One line per changed login record.
        conflicts: One line per difference that was not copied.
        old_blocks: Number of HR records with an access block to remove.
    """

    changes: list[str] = field(default_factory=list)
    conflicts: list[str] = field(default_factory=list)
    old_blocks: int = 0


def _get_access_block(hr_employee: dict) -> dict:
    """Return the HR record's old login state, or an empty dict."""
    access_block = hr_employee.get("access")
    return access_block if isinstance(access_block, dict) else {}


def _copy_blocks(account: dict, access_block: dict) -> list[str]:
    """Copy a lock or disabled state in-place and return what changed."""
    copied = []
    if access_block.get("account_locked") and not account.get("account_locked"):
        account["account_locked"] = True
        copied.append("locked")
    if access_block.get("login_enabled") is False and account.get("login_enabled") is not False:
        account["login_enabled"] = False
        copied.append("disabled")
    return copied


def _describe_role(role: str) -> str:
    """Return a known role's name; other file content is never printed."""
    return next((known_role for known_role in DEFAULT_ROLES if known_role == role), "an unknown role")


def _copy_role(account: dict, access_block: dict) -> tuple[list[str], list[str]]:
    """Copy an HR-only role in-place and return the changes and conflicts."""
    hr_roles = resolve_employee_roles({"role": access_block.get("role")})
    if not hr_roles:
        return [], []
    login_roles = resolve_employee_roles(account)
    hr_role = hr_roles[0]
    if hr_role in login_roles:
        return [], []
    # An empty "roles" list is a decision to grant nothing, so it is kept.
    if login_roles or isinstance(account.get("roles"), list):
        kept_roles = ", ".join(_describe_role(role) for role in login_roles) or "no role"
        return [], [f"HR file says {_describe_role(hr_role)}, login says {kept_roles}; login kept"]
    if hr_role not in DEFAULT_ROLES:
        return [], [f"HR file has an unknown role; not copied"]
    account.update(roles=[hr_role], role=hr_role)
    return [f"role {_describe_role(hr_role)}"], []


def _migrate_accounts(accounts: list[dict], hr_employees: list[dict]) -> MigrationReport:
    """Copy HR-only login state into the accounts in-place."""
    report = MigrationReport()
    seen_uuids = set()
    for position, account in enumerate(accounts, start=1):
        employee_uuid = account.get("uuid")
        if not employee_uuid:
            report.conflicts.append(f"login record {position}: has no UUID, so no HR record can match")
            continue
        if employee_uuid in seen_uuids:
            report.conflicts.append(f"{employee_uuid}: more than one login record has this UUID")
        seen_uuids.add(employee_uuid)

        matches = [record for record in hr_employees if record.get("uuid") == employee_uuid]
        if len(matches) > 1:
            report.conflicts.append(f"{employee_uuid}: more than one HR record; the first is used")
        hr_employee = find_by_uuid(matches, employee_uuid)
        if hr_employee is None:
            continue
        if hr_employee.get("access") and not isinstance(hr_employee["access"], dict):
            report.conflicts.append(f"{employee_uuid}: HR access block is not readable")
            continue

        access_block = _get_access_block(hr_employee)
        copied_blocks = _copy_blocks(account, access_block)
        copied_role, conflicts = _copy_role(account, access_block)
        changes = copied_blocks + copied_role
        if changes:
            report.changes.append(f"{employee_uuid}: {', '.join(changes)}")
        report.conflicts.extend(f"{employee_uuid}: {conflict}" for conflict in conflicts)
    return report


def _remove_access_blocks(hr_employees: list[dict], login_uuids: set[str], report: MigrationReport) -> None:
    """Remove every access block in-place, keeping its assignment queue."""
    for hr_employee in hr_employees:
        if "access" not in hr_employee:
            continue
        access_block = _get_access_block(hr_employee)
        employee_uuid = hr_employee.get("uuid")
        if access_block.get("account_locked") and employee_uuid not in login_uuids:
            report.conflicts.append(
                f"{employee_uuid}: HR file locks an employee without a login; a new login would not be locked")

        employment = hr_employee.get("employment") or {}
        queue = access_block.get("assignment_queue")
        if queue and not isinstance(employment, dict):
            report.conflicts.append(f"{employee_uuid}: employment details are not readable; queue not moved")
        elif queue:
            employment.setdefault("assignment_queue", queue)
            hr_employee["employment"] = employment
        del hr_employee["access"]
        report.old_blocks += 1


def _migrate_records(accounts: list[dict], hr_employees: list[dict]) -> MigrationReport:
    """Move login state to the accounts and clean the HR records, in-place."""
    report = _migrate_accounts(accounts, hr_employees)
    login_uuids = {account["uuid"] for account in accounts if account.get("uuid")}
    _remove_access_blocks(hr_employees, login_uuids, report)
    return report


def _load_records(store: EmployeeStore | HrStore, label: str) -> list[dict]:
    """Return a store's records, refusing missing and malformed files."""
    if not store.store.exists():
        raise FileNotFoundError(f"The {label} file does not exist: {store.store.path}")
    records = store.store.read_strict()
    if not all(isinstance(record, dict) for record in records):
        raise ValueError(f"The {label} file contains an entry that is not an object.")
    return records


def _require_file_owner(path: Path) -> None:
    """Refuse to replace a file as another user, who would then own it."""
    if hasattr(os, "geteuid") and os.geteuid() != path.stat().st_uid:
        raise PermissionError(f"Run this as the owner of {path}, usually the service account.")


def migrate_login_state(auth_path: str | Path, hr_path: str | Path, dry_run: bool = True) -> MigrationReport:
    """Move role, lock, and disabled state from the HR file to the login records.

    Args:
        auth_path: Employee auth JSON file.
        hr_path: HR JSON file, whose access blocks are removed.
        dry_run: Whether to report changes without writing.

    Returns:
        The changes and conflicts found.

    Raises:
        OSError: A file is missing, or cannot be read or written.
        ValueError: A file is damaged.
        TimeoutError: The storage lock could not be acquired.
    """
    auth_store = EmployeeStore(str(auth_path))
    hr_store = HrStore(str(hr_path))
    if dry_run:
        return _migrate_records(
            _load_records(auth_store, "employee auth"), _load_records(hr_store, "HR"))

    # The running app takes the same locks, so it does not need to be stopped.
    with hr_store.transaction(), auth_store.transaction():
        accounts = _load_records(auth_store, "employee auth")
        hr_employees = _load_records(hr_store, "HR")
        report = _migrate_records(accounts, hr_employees)
        if report.changes or report.old_blocks:
            paths = (auth_store.store.path, hr_store.store.path)
            for path in paths:
                _require_file_owner(path)
            for path in paths:
                print(f"Backup created: {create_json_backup(path)}")
            # Logins first, so a failure cannot drop a lock that was not copied.
            auth_store.save_all(accounts)
            hr_store.save_all(hr_employees)
    return report


def _print_report(report: MigrationReport, is_applied: bool) -> None:
    """Print a report. Accounts are named by UUID only."""
    for change in report.changes:
        print(f"{'COPIED' if is_applied else 'WOULD COPY'} {change}")
    for conflict in report.conflicts:
        print(f"REVIEW {conflict}")
    print(
        f"{len(report.changes)} login(s) {'changed' if is_applied else 'to change'}, "
        f"{report.old_blocks} old HR access block(s) {'removed' if is_applied else 'to remove'}, "
        f"{len(report.conflicts)} item(s) to review.")


def main() -> int:
    """Run the migration command."""
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument(
        "--apply", action="store_true",
        help="Write both files after backing them up.")
    args = parser.parse_args()
    try:
        core_config = load_core_config()["core"]
        report = migrate_login_state(
            core_config["employee_auth_file"], core_config["hr_file"], dry_run=not args.apply)
    except KeyError as exc:
        print(f"Migration aborted: missing configuration key {exc}", file=sys.stderr)
        return 1
    except (OSError, ValueError) as exc:
        print(f"Migration aborted: {exc}", file=sys.stderr)
        return 1

    _print_report(report, args.apply)
    if (report.changes or report.old_blocks) and not args.apply:
        print("Nothing was written. Re-run with --apply after reviewing this output.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
