#!/usr/bin/env python3
"""Decide whether an account may currently use GoobyDesk.

Web sign-in, web sessions, and API keys all share these rules.
"""
from __future__ import annotations

import logging
from datetime import date, datetime, timezone

from storage.hr_store import HrStore

logger = logging.getLogger(__name__)


class HrDataUnavailableError(RuntimeError):
    """Raised when the HR file exists but cannot be read or parsed."""


def load_hr_employee(hr_file: str | None, employee_uuid: str | None) -> dict | None:
    """Return the HR record matching an account.

    Args:
        hr_file: Path to the HR JSON file, or None when not configured.
        employee_uuid: UUID of the account, when it has one.

    Returns:
        The HR record, or None when the file or the record does not exist.

    Raises:
        HrDataUnavailableError: The HR file exists but is damaged or unreadable.
    """
    if not hr_file:
        return None
    try:
        hr_employees = HrStore(hr_file).load_all_strict()
        if not all(isinstance(record, dict) for record in hr_employees):
            raise ValueError("HR records must be objects.")
    except (OSError, ValueError, RecursionError) as exc:
        # Log the error type only; parser messages could quote HR data.
        logger.critical(
            "ACCOUNT STATUS - HR file is damaged or unreadable; refusing access. error=%s",
            type(exc).__name__,
        )
        raise HrDataUnavailableError("The HR file cannot be read.") from exc
    if not employee_uuid:
        return None
    return next(
        (record for record in hr_employees if record.get("uuid") == employee_uuid),
        None,
    )


def is_account_locked(auth_employee: dict, hr_employee: dict | None) -> bool:
    """Return whether the login or HR record locks, disables, or ends access."""
    # Hand-edited files may hold 1 or "true", so any truthy value locks.
    if auth_employee.get("account_locked"):
        return True
    if auth_employee.get("login_enabled") is False:
        return True
    if hr_employee is None:
        return False
    access_block = hr_employee.get("access")
    if not isinstance(access_block, dict):
        return _is_employment_terminated(hr_employee)
    if access_block.get("account_locked"):
        return True
    if access_block.get("login_enabled") is False:
        return True
    return _is_employment_terminated(hr_employee)


def is_login_blocked(auth_employee: dict, hr_file: str | None) -> bool:
    """Return whether an account may not authenticate (locked, disabled, terminated).

    A missing HR file or HR record is treated as no HR restriction. A damaged
    HR file blocks every account, because terminations cannot be checked.

    Args:
        auth_employee: Record from the employee auth store.
        hr_file: Path to the HR JSON file, or None when not configured.

    Returns:
        True when the account must be refused.
    """
    try:
        hr_employee = load_hr_employee(hr_file, auth_employee.get("uuid"))
    except HrDataUnavailableError:
        return True
    return is_account_locked(auth_employee, hr_employee)


def _is_employment_terminated(hr_employee: dict) -> bool:
    """Return whether HR employment status currently blocks access."""
    employment = hr_employee.get("employment")
    if not isinstance(employment, dict):
        return False

    employment_status = employment.get("status")
    if (
        isinstance(employment_status, str)
        and employment_status.strip().lower() == "terminated"
    ):
        return True

    termination_date = employment.get("termination_date")
    if not isinstance(termination_date, str) or len(termination_date) < 10:
        return False
    try:
        termination_day = date.fromisoformat(termination_date[:10])
    except ValueError:
        return False
    return termination_day <= datetime.now(timezone.utc).date()
