#!/usr/bin/env python3
"""User-level API-key authentication for GoobyDesk HTTP endpoints."""
from __future__ import annotations

import hashlib
import hmac
import logging
import re
import secrets
from dataclasses import dataclass
from datetime import date, datetime, timezone
from functools import wraps
from typing import Callable

from flask import current_app, g, jsonify, make_response, request

from local_handlers.auth_decorators import (
    ROLE_ADMIN,
    ROLE_MANAGER,
    resolve_employee_roles,
)
from storage.api_key_store import ApiKeyStore
from storage.employee_store import EmployeeStore
from storage.hr_store import HrStore


API_KEY_PATTERN = re.compile(r"^gdk_([0-9a-f]{12})_([A-Za-z0-9_-]{43})$")
API_KEY_LOGGER = logging.getLogger("goobydesk.api_keys")


class ApiKeyAuthError(Exception):
    """Internal API-key authentication failure with a safe reason code."""

    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason


@dataclass(frozen=True)
class ApiPrincipal:
    """Identity and live authorization data derived from an API key."""

    employee_uuid: str
    username: str
    roles: tuple[str, ...]
    key_id: str
    expires_at: str


def format_utc(timestamp: datetime) -> str:
    """Format a datetime as a UTC ISO-style timestamp."""
    utc_timestamp = timestamp.astimezone(timezone.utc)
    return utc_timestamp.strftime("%Y-%m-%dT%H:%M:%SZ")


def generate_api_key() -> tuple[str, str, str]:
    """Generate a plaintext API key and return its ID and SHA-256 hash."""
    key_id = secrets.token_hex(6)
    secret = secrets.token_urlsafe(32)
    plaintext = f"gdk_{key_id}_{secret}"
    return plaintext, key_id, hash_api_key(plaintext)


def hash_api_key(plaintext: str) -> str:
    """Hash a full API key for at-rest storage."""
    return hashlib.sha256(plaintext.encode("utf-8")).hexdigest()


def pseudonymize_api_actor(identifier: str) -> str:
    """Pseudonymize an identifier for API-key audit logs."""
    import os

    salt = os.getenv("LOG_SALT", "")
    digest = hashlib.sha256(f"{identifier}{salt}".encode("utf-8")).hexdigest()[:8]
    return f"id_{digest}"


def _get_config() -> dict:
    """Return loaded app configuration."""
    return current_app.config.get("LOADED_CONFIG") or {}


def _get_api_key_store() -> ApiKeyStore:
    config = _get_config()
    core_config = config.get("core", {})
    file_path = core_config.get("api_keys_file", "./prod_data/api_keys.json")
    return ApiKeyStore(file_path)


def _get_employee_store() -> EmployeeStore:
    config = _get_config()
    core_config = config.get("core", {})
    file_path = core_config.get(
        "employee_auth_file",
        "./prod_data/employee_auth.json",
    )
    return EmployeeStore(file_path)


def _get_hr_store() -> HrStore | None:
    config = _get_config()
    core_config = config.get("core", {})
    hr_file = core_config.get("hr_file")
    if not hr_file:
        return None
    return HrStore(hr_file)


def _parse_api_key(auth_header: str | None) -> tuple[str, str]:
    if not auth_header or not auth_header.startswith("Bearer "):
        raise ApiKeyAuthError("malformed")
    plaintext = auth_header.removeprefix("Bearer ").strip()
    if len(plaintext) > 200:
        raise ApiKeyAuthError("malformed")
    match = API_KEY_PATTERN.fullmatch(plaintext)
    if match is None:
        raise ApiKeyAuthError("malformed")
    return match.group(1), plaintext


def _is_account_locked(
    auth_employee: dict,
    hr_employee: dict | None,
) -> bool:
    if auth_employee.get("account_locked") is True:
        return True
    if auth_employee.get("login_enabled") is False:
        return True
    if hr_employee is None:
        return False
    access_block = hr_employee.get("access")
    if not isinstance(access_block, dict):
        return _is_employment_terminated(hr_employee)
    if access_block.get("account_locked") is True:
        return True
    if access_block.get("login_enabled") is False:
        return True
    return _is_employment_terminated(hr_employee)


def _is_employment_terminated(hr_employee: dict) -> bool:
    """Return whether HR employment status currently invalidates API keys."""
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


def _get_hr_employee(hr_store: HrStore | None, employee_uuid: str) -> dict | None:
    if hr_store is None:
        return None
    for hr_employee in hr_store.load_all():
        if hr_employee.get("uuid") == employee_uuid:
            return hr_employee
    return None


def is_login_blocked(auth_employee: dict, hr_file: str | None) -> bool:
    """Return whether an account may not authenticate (locked, disabled, terminated).

    Applies the same rules as API keys. A missing HR file or HR record
    is treated as no HR restriction.

    Args:
        auth_employee: Record from the employee auth store.
        hr_file: Path to the HR JSON file, or None when not configured.

    Returns:
        True when the account must be refused.
    """
    hr_store = HrStore(hr_file) if hr_file else None
    employee_uuid = auth_employee.get("uuid")
    hr_employee = (
        _get_hr_employee(hr_store, employee_uuid) if employee_uuid else None
    )
    return _is_account_locked(auth_employee, hr_employee)


def _resolve_live_roles(
    auth_employee: dict,
    hr_employee: dict | None,
) -> list[str]:
    if isinstance(auth_employee.get("roles"), list):
        return resolve_employee_roles(auth_employee)
    fallback_role = auth_employee.get("user_role") or auth_employee.get("role")
    if isinstance(fallback_role, str) and fallback_role.strip():
        return resolve_employee_roles(auth_employee)
    if hr_employee is None:
        return []
    access_block = hr_employee.get("access")
    if not isinstance(access_block, dict):
        return []
    role = access_block.get("role")
    if isinstance(role, str) and role:
        return [role.strip().lower()]
    return []


def authenticate_api_key(auth_header: str | None) -> ApiPrincipal:
    """Authenticate a bearer API key and return its live user principal."""
    key_id, plaintext = _parse_api_key(auth_header)
    key_store = _get_api_key_store()
    key_record = key_store.find_by_key_id(key_id)
    presented_hash = hash_api_key(plaintext)

    if key_record is None:
        hmac.compare_digest(presented_hash, "0" * 64)
        raise ApiKeyAuthError("unknown_key")

    stored_hash = key_record.get("key_hash")
    if not isinstance(stored_hash, str):
        hmac.compare_digest(presented_hash, "0" * 64)
        raise ApiKeyAuthError("bad_secret")
    if not hmac.compare_digest(presented_hash, stored_hash):
        raise ApiKeyAuthError("bad_secret")

    expires_at = key_record.get("expires_at")
    if not isinstance(expires_at, str):
        raise ApiKeyAuthError("expired")
    try:
        expires_time = datetime.strptime(
            expires_at,
            "%Y-%m-%dT%H:%M:%SZ",
        ).replace(tzinfo=timezone.utc)
    except ValueError as exc:
        raise ApiKeyAuthError("expired") from exc
    if expires_time <= datetime.now(timezone.utc):
        raise ApiKeyAuthError("expired")

    employee_uuid = key_record.get("employee_uuid")
    if not isinstance(employee_uuid, str) or not employee_uuid:
        raise ApiKeyAuthError("user_missing")

    auth_employee = None
    employee_store = _get_employee_store()
    for employee in employee_store.load_all():
        if employee.get("uuid") == employee_uuid:
            auth_employee = employee
            break
    if auth_employee is None:
        raise ApiKeyAuthError("user_missing")

    hr_employee = _get_hr_employee(_get_hr_store(), employee_uuid)
    if _is_account_locked(auth_employee, hr_employee):
        raise ApiKeyAuthError("user_disabled")

    roles = tuple(_resolve_live_roles(auth_employee, hr_employee))
    username = auth_employee.get("tech_username")
    if not isinstance(username, str) or not username:
        raise ApiKeyAuthError("user_missing")

    return ApiPrincipal(
        employee_uuid=employee_uuid,
        username=username,
        roles=roles,
        key_id=key_id,
        expires_at=expires_at,
    )


def get_api_principal() -> ApiPrincipal | None:
    """Return the API principal attached to the current request."""
    principal = getattr(g, "api_principal", None)
    if isinstance(principal, ApiPrincipal):
        return principal
    return None


def api_key_required(
    *required_roles: str,
    require_all: bool = False,
) -> Callable:
    """Require a valid API key and live RBAC role authorization."""
    def decorator(func: Callable) -> Callable:
        @wraps(func)
        def wrapper(*args, **kwargs):
            auth_header = request.headers.get("Authorization")
            try:
                principal = authenticate_api_key(auth_header)
            except ApiKeyAuthError as exc:
                API_KEY_LOGGER.warning(
                    "API KEY - auth_failed actor=unknown key_id=unknown "
                    "reason=%s ip=%s",
                    exc.reason,
                    request.remote_addr or "unknown",
                )
                response = jsonify({"error": "Unauthorized"})
                response.status_code = 401
                response.headers["WWW-Authenticate"] = 'Bearer realm="GoobyDesk"'
                response.headers["Cache-Control"] = "no-store"
                return response

            g.api_principal = principal
            principal_roles = list(principal.roles)
            allowed = False
            if ROLE_ADMIN in principal_roles or ROLE_MANAGER in principal_roles:
                allowed = True
            elif "*" in required_roles:
                allowed = True
            elif require_all:
                allowed = all(role in principal_roles for role in required_roles)
            else:
                allowed = any(role in principal_roles for role in required_roles)

            if not allowed:
                API_KEY_LOGGER.warning(
                    "API KEY - forbidden actor=%s key_id=%s reason=insufficient_role ip=%s",
                    pseudonymize_api_actor(principal.employee_uuid),
                    principal.key_id,
                    request.remote_addr or "unknown",
                )
                response = jsonify({"error": "Forbidden"})
                response.status_code = 403
                response.headers["Cache-Control"] = "no-store"
                return response

            API_KEY_LOGGER.debug(
                "API KEY - auth_ok actor=%s key_id=%s result=ok",
                pseudonymize_api_actor(principal.employee_uuid),
                principal.key_id,
            )
            response = make_response(func(*args, **kwargs))
            response.headers["Cache-Control"] = "no-store"
            return response

        return wrapper

    return decorator
