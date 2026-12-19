#!/usr/bin/env python3
"""Session-managed and bearer-authenticated API-key routes."""
from __future__ import annotations

import hmac
import logging
import re
import secrets
from datetime import datetime, timedelta, timezone

from flask import (
    Blueprint,
    abort,
    current_app,
    jsonify,
    make_response,
    redirect,
    render_template,
    request,
    session,
    url_for,
)

from local_handlers.api_key_auth import (
    api_key_required,
    format_utc,
    generate_api_key,
    get_api_principal,
    pseudonymize_api_actor,
)
from local_handlers.auth_decorators import (
    ROLE_ADMIN,
    role_required,
)
from storage.api_key_store import (
    DEFAULT_MAX_ACTIVE_KEYS,
    ApiKeyLimitError,
    ApiKeyStore,
)
from storage.employee_store import EmployeeStore


API_KEY_NAME_PATTERN = re.compile(r"^[A-Za-z0-9 ._-]{3,64}$")
API_KEY_LOGGER = logging.getLogger("goobydesk.api_keys")

api_keys_module_bp = Blueprint(
    "api_keys_module",
    __name__,
    url_prefix="/account",
)
logger = API_KEY_LOGGER


def _get_config() -> dict:
    """Return loaded app configuration."""
    return current_app.config.get("LOADED_CONFIG") or {}


def _get_api_key_store() -> ApiKeyStore:
    core_config = _get_config().get("core", {})
    file_path = core_config.get("api_keys_file", "./prod_data/api_keys.json")
    return ApiKeyStore(
        file_path,
        max_active_keys=_get_max_active_keys(core_config),
    )


def _get_max_active_keys(core_config: dict) -> int:
    """Return the configured per-user active-key limit.

    Accepts a positive integer or its quoted form. A missing setting uses the
    default silently; any other value uses the default and logs a warning.
    """
    if "max_api_keys_per_user" not in core_config:
        return DEFAULT_MAX_ACTIVE_KEYS
    raw_value = core_config["max_api_keys_per_user"]
    if isinstance(raw_value, str) and raw_value.strip().isascii():
        raw_value = raw_value.strip()
        raw_value = int(raw_value) if raw_value.isdigit() else raw_value
    if isinstance(raw_value, int) and not isinstance(raw_value, bool) and raw_value > 0:
        return raw_value
    logger.warning(
        "API KEY - invalid core.max_api_keys_per_user; using default=%d",
        DEFAULT_MAX_ACTIVE_KEYS,
    )
    return DEFAULT_MAX_ACTIVE_KEYS


def _get_employee_store() -> EmployeeStore:
    core_config = _get_config().get("core", {})
    file_path = core_config.get(
        "employee_auth_file",
        "./prod_data/employee_auth.json",
    )
    return EmployeeStore(file_path)


def _find_session_employee() -> dict | None:
    username = session.get("technician")
    if not isinstance(username, str) or not username:
        return None
    lowered_username = username.lower()
    for employee in _get_employee_store().load_all():
        employee_username = employee.get("tech_username")
        if (
            isinstance(employee_username, str)
            and employee_username.lower() == lowered_username
        ):
            return employee
    return None


def _get_csrf_token() -> str:
    """Create or return the API-key management CSRF token."""
    csrf_token = session.get("api_key_csrf_token")
    if not isinstance(csrf_token, str) or not csrf_token:
        csrf_token = secrets.token_urlsafe(32)
        session["api_key_csrf_token"] = csrf_token
    return csrf_token


def _validate_csrf() -> None:
    """Reject POST requests that do not prove the browser session."""
    submitted_token = request.form.get("csrf_token", "")
    expected_token = session.get("api_key_csrf_token", "")
    if not submitted_token or not expected_token:
        abort(403)
    if not hmac.compare_digest(submitted_token, expected_token):
        abort(403)


def _reject_api_authorization() -> None:
    """Prevent bearer-key authentication from managing keys."""
    if request.headers.get("Authorization"):
        abort(401)


def _utc_now() -> datetime:
    return datetime.now(timezone.utc)


def _visible_records(key_store: ApiKeyStore, employee_uuid: str | None) -> list[dict]:
    """Return active keys the session may see: all for admins, else the owner's."""
    records = key_store.load_all()
    if ROLE_ADMIN in session.get("roles", []):
        return records
    return [
        record
        for record in records
        if employee_uuid and record.get("employee_uuid") == employee_uuid
    ]


def _find_active_owned_key(
    key_store: ApiKeyStore,
    key_id: str,
    employee_uuid: str,
) -> dict | None:
    """Return an unexpired key record owned by the employee, if one exists."""
    return next(
        (
            record
            for record in key_store.load_all()
            if record.get("key_id") == key_id
            and record.get("employee_uuid") == employee_uuid
        ),
        None,
    )


@api_keys_module_bp.route("/api-keys", methods=["GET"])
@role_required("*")
def api_key_dashboard():
    """List keys owned by the current user or all keys for admins."""
    _reject_api_authorization()
    employee = _find_session_employee()
    if employee is None:
        abort(403)

    key_store = _get_api_key_store()
    records = _visible_records(key_store, employee.get("uuid"))

    response = make_response(render_template(
        "account/api_keys.html",
        api_keys=records,
        csrf_token=_get_csrf_token(),
        loggedInTech=employee.get("tech_username"),
    ))
    response.headers["Cache-Control"] = "no-store"
    return response


@api_keys_module_bp.route("/api-keys", methods=["POST"])
@role_required("*")
def create_api_key():
    """Create an API key for the current user."""
    _reject_api_authorization()
    _validate_csrf()

    employee = _find_session_employee()
    if employee is None:
        abort(403)
    employee_uuid = employee.get("uuid")
    if not isinstance(employee_uuid, str) or not employee_uuid:
        return _render_create_error("This account has no employee UUID.")

    name = (request.form.get("name") or "").strip()
    if API_KEY_NAME_PATTERN.fullmatch(name) is None:
        return _render_create_error(
            "Name must be 3-64 characters using letters, numbers, spaces, dots, underscores, or hyphens."
        )

    try:
        expiry_days = int(request.form.get("expiry_days", "90"))
    except (TypeError, ValueError):
        expiry_days = 0
    if expiry_days not in (30, 90, 365):
        return _render_create_error("Expiry must be 30, 90, or 365 days.")

    key_store = _get_api_key_store()
    for _ in range(100):
        plaintext, key_id, key_hash = generate_api_key()
        created_at = format_utc(_utc_now())
        expires_at = format_utc(_utc_now() + timedelta(days=expiry_days))
        record = {
            "key_id": key_id,
            "key_hash": key_hash,
            "employee_uuid": employee_uuid,
            "name": name,
            "created_at": created_at,
            "created_by_uuid": employee_uuid,
            "expires_at": expires_at,
        }
        try:
            was_added = key_store.add(record)
        except ApiKeyLimitError as exc:
            return _render_create_error(str(exc))
        if was_added:
            break
    else:
        return _render_create_error("Could not allocate a unique API-key ID.")

    API_KEY_LOGGER.info(
        "API KEY - created actor=%s target=%s key_id=%s result=ok",
        pseudonymize_api_actor(employee_uuid),
        pseudonymize_api_actor(employee_uuid),
        key_id,
    )
    response = make_response(render_template(
        "account/api_keys.html",
        api_keys=_visible_records(key_store, employee_uuid),
        csrf_token=_get_csrf_token(),
        loggedInTech=employee.get("tech_username"),
        new_api_key=plaintext,
        new_api_key_name=name,
    ))
    response.headers["Cache-Control"] = "no-store"
    return response


def _render_create_error(message: str):
    employee = _find_session_employee()
    key_store = _get_api_key_store()
    response = make_response(render_template(
        "account/api_keys.html",
        api_keys=_visible_records(
            key_store,
            employee.get("uuid") if employee is not None else None,
        ),
        csrf_token=_get_csrf_token(),
        loggedInTech=session.get("technician"),
        error=message,
    ), 400)
    response.headers["Cache-Control"] = "no-store"
    return response


@api_keys_module_bp.route("/api-keys/<key_id>/rotate", methods=["POST"])
@role_required("*")
def rotate_api_key(key_id: str):
    """Atomically replace an owned, active key with a new one."""
    _reject_api_authorization()
    _validate_csrf()

    employee = _find_session_employee()
    if employee is None:
        abort(403)
    employee_uuid = employee.get("uuid")
    if not isinstance(employee_uuid, str) or not employee_uuid:
        abort(403)

    key_store = _get_api_key_store()
    old_record = _find_active_owned_key(key_store, key_id, employee_uuid)
    if old_record is None:
        abort(404)

    for _ in range(100):
        plaintext, new_key_id, key_hash = generate_api_key()
        now = _utc_now()
        new_record = {
            "key_id": new_key_id,
            "key_hash": key_hash,
            "employee_uuid": employee_uuid,
            "name": old_record.get("name", "API key"),
            "created_at": format_utc(now),
            "created_by_uuid": employee_uuid,
            "expires_at": format_utc(now + timedelta(days=90)),
        }
        if key_store.rotate(key_id, new_record):
            break
        if _find_active_owned_key(key_store, key_id, employee_uuid) is None:
            abort(404)
    else:
        return _render_create_error("Could not rotate the API key. Try again.")

    API_KEY_LOGGER.info(
        "API KEY - rotated actor=%s target=%s key_id=%s result=ok",
        pseudonymize_api_actor(employee_uuid),
        pseudonymize_api_actor(employee_uuid),
        key_id,
    )
    response = make_response(render_template(
        "account/api_keys.html",
        api_keys=_visible_records(key_store, employee_uuid),
        csrf_token=_get_csrf_token(),
        loggedInTech=employee.get("tech_username"),
        new_api_key=plaintext,
        new_api_key_name=new_record["name"],
    ))
    response.headers["Cache-Control"] = "no-store"
    return response


@api_keys_module_bp.route("/api-keys/<key_id>/revoke", methods=["POST"])
@role_required("*")
def revoke_api_key(key_id: str):
    """Delete an owned key, or any key when the session is admin."""
    _reject_api_authorization()
    _validate_csrf()

    employee = _find_session_employee()
    if employee is None:
        abort(403)
    employee_uuid = employee.get("uuid")
    if not isinstance(employee_uuid, str) or not employee_uuid:
        abort(403)

    key_store = _get_api_key_store()
    key_record = key_store.find_by_key_id(key_id)
    if key_record is None:
        abort(404)
    is_admin = ROLE_ADMIN in session.get("roles", [])
    if not is_admin and key_record.get("employee_uuid") != employee_uuid:
        abort(403)

    if not key_store.revoke(key_id):
        abort(404)
    API_KEY_LOGGER.info(
        "API KEY - revoked actor=%s target=%s key_id=%s result=ok",
        pseudonymize_api_actor(employee_uuid),
        pseudonymize_api_actor(key_record.get("employee_uuid", employee_uuid)),
        key_id,
    )
    return redirect(url_for("api_keys_module.api_key_dashboard"))

