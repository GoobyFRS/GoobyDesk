#!/usr/bin/env python3
"""Login accounts: lookups, status and role rules, and every change.

This is the only module that writes the employee auth file. Callers decide
whether the current user may make a change; these functions carry it out.
All functions that read files need an active Flask app context.
"""
from __future__ import annotations

import logging
import re
import secrets
from datetime import date, datetime, timezone

from local_handlers.local_config_loader import get_loaded_config
from local_handlers.utils import hash_password, pseudonymize_actor, verify_password
from storage.employee_store import EmployeeStore
from storage.hr_store import HrStore

USERNAME_PATTERN = re.compile(r"^[A-Za-z0-9_-]{3,32}$")
TEMPORARY_PASSWORD_BYTES = 9  # Gives 12 URL-safe characters.

logger = logging.getLogger(__name__)


class HrDataUnavailableError(RuntimeError):
    """Raised when the HR file exists but cannot be read or parsed."""


class LoginRefusedError(Exception):
    """A sign-in was refused.

    Attributes:
        reason: Cause for the server log. Do not show it to the user.
        username: Stored username, or the submitted one when none matched.
    """

    def __init__(self, reason: str, username: str) -> None:
        super().__init__(reason)
        self.reason = reason
        self.username = username


class PasswordChangeError(Exception):
    """A password change was refused; carries a user-safe message."""

    def __init__(self, message: str, reason: str, status_code: int = 400) -> None:
        super().__init__(message)
        self.message = message
        self.reason = reason
        self.status_code = status_code


# Lookups

def get_account_store() -> EmployeeStore:
    """Return the configured login store. Outside this module, only lock it."""
    return EmployeeStore(get_loaded_config()["core"]["employee_auth_file"])


def find_by_username(accounts: list[dict], username: str) -> dict | None:
    """Return the account with this username, ignoring case."""
    if not username:
        return None
    lowered_username = str(username).lower()
    return next(
        (
            account
            for account in accounts
            if isinstance(account, dict)
            and str(account.get("tech_username", "")).lower() == lowered_username
        ),
        None,
    )


def find_by_uuid(accounts: list[dict], employee_uuid: str | None) -> dict | None:
    """Return the account with this UUID, or None when no UUID is given."""
    if not employee_uuid:
        return None
    return next(
        (
            account
            for account in accounts
            if isinstance(account, dict) and account.get("uuid") == employee_uuid
        ),
        None,
    )


def get_account(employee_uuid: str | None) -> dict | None:
    """Return the stored account of an employee, if there is one."""
    return find_by_uuid(get_account_store().load_all(), employee_uuid)


def list_accounts() -> list[dict]:
    """Return every stored account."""
    return [account for account in get_account_store().load_all() if isinstance(account, dict)]


def get_account_by_username(username: str) -> dict | None:
    """Return the stored account with this username, ignoring case."""
    return find_by_username(get_account_store().load_all(), username)


# Status and role rules

def load_hr_employee(employee_uuid: str | None) -> dict | None:
    """Return the HR record matching an account.

    Args:
        employee_uuid: UUID of the account, when it has one.

    Returns:
        The HR record, or None when the file or the record does not exist.

    Raises:
        HrDataUnavailableError: The HR file exists but is damaged or unreadable.
    """
    hr_file = get_loaded_config()["core"].get("hr_file")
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
    return find_by_uuid(hr_employees, employee_uuid)


def get_access_block(hr_employee: dict) -> dict:
    """Return the HR record's old login state, or an empty dict.

    New records hold none, but stored locks are still honored.
    """
    access_block = hr_employee.get("access")
    return access_block if isinstance(access_block, dict) else {}


def is_account_locked(account: dict, hr_employee: dict | None) -> bool:
    """Return whether the login or HR record locks, disables, or ends access."""
    if _is_access_refused(account):
        return True
    if hr_employee is None:
        return False
    if _is_access_refused(get_access_block(hr_employee)):
        return True
    return _is_employment_terminated(hr_employee)


def is_login_blocked(account: dict) -> bool:
    """Return whether an account may not authenticate (locked, disabled, terminated).

    A missing HR file or HR record is treated as no HR restriction. A damaged
    HR file blocks every account, because terminations cannot be checked.
    """
    try:
        hr_employee = load_hr_employee(account.get("uuid"))
    except HrDataUnavailableError:
        return True
    return is_account_locked(account, hr_employee)


def describe_login(account: dict, hr_employee: dict) -> dict:
    """Return the login details that HR pages show, without secrets."""
    access_block = get_access_block(hr_employee)
    return {
        "username": account.get("tech_username"),
        "roles": resolve_employee_roles(account, hr_employee),
        "is_locked": bool(account.get("account_locked") or access_block.get("account_locked")),
        "is_enabled": False not in (account.get("login_enabled"), access_block.get("login_enabled")),
    }


def _is_access_refused(record: dict) -> bool:
    """Return whether a login record or HR access block refuses access."""
    # Hand-edited files may hold 1 or "true", so any truthy value locks.
    return bool(record.get("account_locked")) or record.get("login_enabled") is False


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


def resolve_employee_roles(account: dict, hr_employee: dict | None = None) -> list[str]:
    """Return the roles of an account.

    Args:
        account: Login record. Its ``roles`` list decides, even when empty.
        hr_employee: HR record whose role applies when the account defines none.

    Returns:
        A list of role names, or an empty list when none are defined.
    """
    roles = account.get("roles")
    if isinstance(roles, list):
        return [role for role in roles if isinstance(role, str)]

    hr_role = get_access_block(hr_employee or {}).get("role")
    for role in (account.get("user_role") or account.get("role"), hr_role):
        if isinstance(role, str) and role.strip():
            return [role.strip().lower()]
    return []


# Sign-in

def authenticate(username: str, password: str) -> dict:
    """Return the account for valid credentials.

    A legacy plaintext password is replaced with a hash on success.

    Raises:
        LoginRefusedError: The credentials are wrong or the account is blocked.
    """
    account = get_account_by_username(username)
    if account is None:
        raise LoginRefusedError("user not found", username)

    stored_username = account["tech_username"]
    if _is_access_refused(account):
        raise LoginRefusedError("account disabled", stored_username)

    has_legacy_password = "tech_authcode" in account
    if has_legacy_password:
        is_correct = password == account["tech_authcode"]
    else:
        stored_hash = account.get("password_hash")
        is_correct = bool(stored_hash) and verify_password(password, stored_hash)
    if not is_correct:
        raise LoginRefusedError("bad password", stored_username)
    if is_login_blocked(account):
        raise LoginRefusedError("account status", stored_username)

    if has_legacy_password:
        _migrate_legacy_password(account.get("uuid"), stored_username, password)
    return account


def _migrate_legacy_password(employee_uuid: str | None, username: str, password: str) -> None:
    """Replace a verified legacy plaintext password with a bcrypt hash."""
    password_hash = hash_password(password)
    store = get_account_store()
    with store.transaction():
        accounts = store.load_all()
        account = find_by_username(accounts, username)
        if account is None or account.get("uuid") != employee_uuid:
            return
        # Skip if an administrator reset the password in the meantime.
        if account.get("tech_authcode") != password:
            return
        _set_password_hash(account, password_hash)
        store.save_all(accounts)
    logger.info("ACCOUNTS - Legacy password replaced actor=%s", pseudonymize_actor(username))


# Changes

def check_new_username(username: str) -> str:
    """Return a trimmed username that is valid and unused.

    Raises:
        ValueError: The username is malformed or taken; safe to show users.
    """
    trimmed_username = username.strip()
    if not USERNAME_PATTERN.fullmatch(trimmed_username):
        raise ValueError("Login username must be 3-32 characters using letters, digits, '_' or '-'.")
    if get_account_by_username(trimmed_username) is not None:
        raise ValueError("Login username already exists.")
    return trimmed_username


def create_account(employee_uuid: str, username: str, role: str) -> str:
    """Create a login for an employee.

    Args:
        employee_uuid: UUID of the HR record the login belongs to.
        username: Login name.
        role: Access role, already checked by the caller.

    Returns:
        The temporary password. It is not stored and cannot be shown again.

    Raises:
        ValueError: The username is unusable or the employee has a login.
    """
    temporary_password = secrets.token_urlsafe(TEMPORARY_PASSWORD_BYTES)
    store = get_account_store()
    with store.transaction():
        unused_username = check_new_username(username)
        accounts = store.load_all()
        if find_by_uuid(accounts, employee_uuid) is not None:
            raise ValueError("Auth record already exists for this employee.")
        now = _utc_timestamp()
        accounts.append({
            "uuid": employee_uuid,
            "tech_username": unused_username,
            "password_hash": hash_password(temporary_password),
            "roles": [role],
            "role": role,
            "account_locked": False,
            "must_change_password": False,
            "created": now,
            "updated": now,
        })
        store.save_all(accounts)
    return temporary_password


def set_role(employee_uuid: str, role: str) -> bool:
    """Replace an account's roles with one role already checked by the caller.

    Returns:
        False when the employee has no login.
    """
    store = get_account_store()
    with store.transaction():
        accounts = store.load_all()
        account = find_by_uuid(accounts, employee_uuid)
        if account is None:
            return False
        account.update(roles=[role], role=role, updated=_utc_timestamp())
        store.save_all(accounts)
    return True


def reset_password(employee_uuid: str) -> str | None:
    """Set a random password.

    Returns:
        The new password, or None when the employee has no login.
    """
    new_password = secrets.token_urlsafe(TEMPORARY_PASSWORD_BYTES)
    store = get_account_store()
    with store.transaction():
        accounts = store.load_all()
        account = find_by_uuid(accounts, employee_uuid)
        if account is None:
            return None
        _set_password_hash(account, hash_password(new_password))
        account["password_reset_at"] = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        store.save_all(accounts)
    return new_password


def change_password(
    employee_uuid: str,
    username: str,
    current_password: str,
    new_password: str,
) -> None:
    """Change a password after verifying the current one.

    The caller checks the new password against the password rules.

    Raises:
        PasswordChangeError: The change was refused; nothing was saved.
    """
    new_hash = hash_password(new_password)  # Slow, so done before locking.
    store = get_account_store()
    with store.transaction():
        accounts = store.load_all()
        account = find_by_uuid(accounts, employee_uuid)
        if (
            account is None
            or account.get("tech_username") != username
            or is_login_blocked(account)
        ):
            raise PasswordChangeError("Account unavailable.", "account", 403)
        stored_hash = account.get("password_hash")
        if (
            not isinstance(stored_hash, str)
            or not stored_hash
            or not verify_password(current_password, stored_hash)
        ):
            raise PasswordChangeError("Current password is incorrect.", "current")
        if new_password == current_password:
            raise PasswordChangeError(
                "New password must differ from the current password.",
                "same",
            )
        _set_password_hash(account, new_hash)
        account["must_change_password"] = False
        account["password_changed_at"] = _utc_timestamp()
        store.save_all(accounts)


def delete_account(employee_uuid: str) -> bool:
    """Delete an employee's login. Returns False when there was none."""
    store = get_account_store()
    with store.transaction():
        accounts = store.load_all()
        if find_by_uuid(accounts, employee_uuid) is None:
            return False
        store.save_all([
            account
            for account in accounts
            if not isinstance(account, dict) or account.get("uuid") != employee_uuid
        ])
    return True


def _set_password_hash(account: dict, password_hash: str) -> None:
    """Store a new hash and drop any legacy plaintext password."""
    account["password_hash"] = password_hash
    account.pop("tech_authcode", None)


def _utc_timestamp() -> str:
    """Return the current UTC time in the format used by login records."""
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
