#!/usr/bin/env python3
"""Technician self-service profiles: API keys and password changes."""
from __future__ import annotations

import hmac
import logging
import re
import secrets
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone

from flask import (
    Blueprint,
    abort,
    current_app,
    flash,
    make_response,
    redirect,
    render_template,
    request,
    session,
    url_for,
)

from local_handlers.account_status import is_login_blocked
from local_handlers.api_key_auth import (
    format_utc,
    generate_api_key,
    pseudonymize_api_actor,
)
from local_handlers.auth_decorators import (
    ROLE_ADMIN,
    resolve_employee_roles,
    role_required,
)
from local_handlers.utils import (
    hash_password,
    resolve_preferred_name,
    verify_password,
)
from storage.api_key_store import (
    DEFAULT_MAX_ACTIVE_KEYS,
    ApiKeyLimitError,
    ApiKeyStore,
)
from storage.employee_store import EmployeeStore


API_KEY_NAME_PATTERN = re.compile(r"^[A-Za-z0-9 ._-]{3,64}$")
API_KEY_LOGGER = logging.getLogger("goobydesk.api_keys")
PROFILE_LOGGER = logging.getLogger("goobydesk.tech_profiles")
ALLOWED_EXPIRY_DAYS = (30, 90, 365)
KEY_ALLOCATION_ATTEMPTS = 100
PASSWORD_MIN_LENGTH = 12
PASSWORD_MAX_LENGTH = 48
PASSWORD_MAX_BYTES = 72
CSRF_SESSION_KEY = "profile_csrf_token"

tech_profiles_bp = Blueprint("tech_profiles", __name__)
logger = API_KEY_LOGGER


@dataclass(frozen=True)
class ProfileAccess:
    """Result of authorizing a request against one profile.

    Attributes:
        viewer: Live employee auth record of the signed-in technician.
        target: Employee auth record of the profile being accessed.
        is_owner: True when the viewer owns the profile.
        is_admin: True when the viewer currently holds the admin role.
    """

    viewer: dict
    target: dict
    is_owner: bool
    is_admin: bool

    @property
    def viewer_uuid(self) -> str:
        """Return the viewer's employee UUID."""
        return self.viewer["uuid"]

    @property
    def target_uuid(self) -> str:
        """Return the profile owner's employee UUID."""
        return self.target["uuid"]


class PasswordChangeError(Exception):
    """A password change was refused; carries a user-safe message."""

    def __init__(self, message: str, reason: str, status_code: int = 400) -> None:
        super().__init__(message)
        self.message = message
        self.reason = reason
        self.status_code = status_code


@tech_profiles_bp.after_request
def _disable_caching(response):
    """Keep profile pages, redirects, and errors out of shared caches."""
    response.headers["Cache-Control"] = "no-store"
    return response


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


def _get_hr_file() -> str | None:
    return _get_config().get("core", {}).get("hr_file")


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


def _find_employee_by_uuid(employee_uuid: str) -> dict | None:
    for employee in _get_employee_store().load_all():
        if employee.get("uuid") == employee_uuid:
            return employee
    return None


def _get_csrf_token() -> str:
    """Create or return the profile CSRF token."""
    csrf_token = session.get(CSRF_SESSION_KEY)
    if not isinstance(csrf_token, str) or not csrf_token:
        csrf_token = secrets.token_urlsafe(32)
        session[CSRF_SESSION_KEY] = csrf_token
    return csrf_token


def _validate_csrf() -> None:
    """Reject POST requests that do not prove the browser session."""
    submitted_token = request.form.get("csrf_token", "")
    expected_token = session.get(CSRF_SESSION_KEY, "")
    if not submitted_token or not isinstance(expected_token, str) or not expected_token:
        abort(403)
    # Encode first: compare_digest raises TypeError on non-ASCII str.
    submitted_bytes = submitted_token.encode("utf-8", errors="replace")
    expected_bytes = expected_token.encode("utf-8", errors="replace")
    if not hmac.compare_digest(submitted_bytes, expected_bytes):
        abort(403)


def _reject_api_authorization() -> None:
    """Prevent bearer-key authentication from managing profiles."""
    if request.headers.get("Authorization"):
        abort(401)


def _utc_now() -> datetime:
    return datetime.now(timezone.utc)


def _load_viewer() -> dict:
    """Return the live, unblocked session employee or abort with 403."""
    _reject_api_authorization()
    viewer = _find_session_employee()
    if viewer is None or is_login_blocked(viewer, _get_hr_file()):
        abort(403)
    viewer_uuid = viewer.get("uuid")
    if not isinstance(viewer_uuid, str) or not viewer_uuid:
        abort(403)
    return viewer


def _authorize(profile_uuid: str, owner_only: bool = False) -> ProfileAccess:
    """Authorize the request against one profile, aborting when refused.

    Args:
        profile_uuid: UUID taken from the URL.
        owner_only: Refuse admins who are not the profile owner (403).

    Returns:
        The access decision for the profile.
    """
    viewer = _load_viewer()
    is_admin = ROLE_ADMIN in resolve_employee_roles(viewer)
    if profile_uuid == viewer["uuid"]:
        return ProfileAccess(viewer, viewer, is_owner=True, is_admin=is_admin)
    if not is_admin:
        abort(404)
    target = _find_employee_by_uuid(profile_uuid)
    if target is None:
        abort(404)
    if owner_only:
        abort(403)
    return ProfileAccess(viewer, target, is_owner=False, is_admin=True)


def _profile_keys(key_store: ApiKeyStore, profile_uuid: str) -> list[dict]:
    """Return the keys that belong to the profile."""
    return [
        record
        for record in key_store.load_all()
        if record.get("employee_uuid") == profile_uuid
    ]


def _render_profile(
    access: ProfileAccess,
    status_code: int = 200,
    **extra: str,
):
    """Render the profile page for an authorized request."""
    target_username = access.target.get("tech_username", "")
    response = make_response(render_template(
        "tech_profiles/profile.html",
        profile_uuid=access.target_uuid,
        profile_username=target_username,
        profile_name=resolve_preferred_name(target_username),
        profile_roles=resolve_employee_roles(access.target),
        is_owner=access.is_owner,
        api_keys=_profile_keys(_get_api_key_store(), access.target_uuid),
        csrf_token=_get_csrf_token(),
        loggedInTech=resolve_preferred_name(access.viewer.get("tech_username", "")),
        **extra,
    ), status_code)
    return response


def _redirect_to_profile(profile_uuid: str):
    return redirect(url_for("tech_profiles.view_profile", uuid=profile_uuid))


@tech_profiles_bp.route("/profile", methods=["GET"])
@role_required("*")
def my_profile():
    """Redirect to the signed-in technician's own profile."""
    viewer = _load_viewer()
    return _redirect_to_profile(viewer["uuid"])


@tech_profiles_bp.route("/profile/<uuid>", methods=["GET"])
@role_required("*")
def view_profile(uuid: str):
    """Show a profile to its owner, or to an admin."""
    access = _authorize(uuid)
    return _render_profile(access)


def _validate_new_password(
    new_password: str,
    confirm_password: str,
) -> None:
    """Raise PasswordChangeError unless the new password meets the rules."""
    if not PASSWORD_MIN_LENGTH <= len(new_password) <= PASSWORD_MAX_LENGTH:
        raise PasswordChangeError(
            f"New password must be {PASSWORD_MIN_LENGTH} to "
            f"{PASSWORD_MAX_LENGTH} characters.",
            "length",
        )
    if len(new_password.encode("utf-8", errors="replace")) > PASSWORD_MAX_BYTES:
        raise PasswordChangeError(
            f"New password must be at most {PASSWORD_MAX_BYTES} bytes "
            "when encoded; use fewer non-ASCII characters.",
            "bytes",
        )
    if "\x00" in new_password:
        raise PasswordChangeError("New password contains invalid characters.", "invalid")
    if new_password != confirm_password:
        raise PasswordChangeError("New password and confirmation do not match.", "mismatch")


def _store_new_password(
    access: ProfileAccess,
    current_password: str,
    new_password: str,
    new_hash: str,
) -> None:
    """Verify the current password and save the new hash under the store lock.

    Raises:
        PasswordChangeError: The change was refused; nothing was saved.
    """
    employee_store = _get_employee_store()
    username = access.target.get("tech_username")
    with employee_store.transaction():
        employees = employee_store.load_all()
        record = next(
            (
                employee
                for employee in employees
                if employee.get("uuid") == access.target_uuid
                and employee.get("tech_username") == username
            ),
            None,
        )
        if record is None or is_login_blocked(record, _get_hr_file()):
            raise PasswordChangeError("Account unavailable.", "account", 403)
        stored_hash = record.get("password_hash")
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
        record["password_hash"] = new_hash
        record.pop("tech_authcode", None)
        record["must_change_password"] = False
        record["password_changed_at"] = format_utc(_utc_now())
        employee_store.save_all(employees)


def _log_password_event(access: ProfileAccess, level: int, result: str) -> None:
    PROFILE_LOGGER.log(
        level,
        "TECH PROFILE - password change actor=%s result=%s",
        pseudonymize_api_actor(access.viewer_uuid),
        result,
    )


@tech_profiles_bp.route("/profile/<uuid>/password", methods=["POST"])
@role_required("*")
def change_password(uuid: str):
    """Change the owner's password after verifying the current one."""
    access = _authorize(uuid, owner_only=True)
    _validate_csrf()

    current_password = request.form.get("current_password", "")
    new_password = request.form.get("new_password", "")
    confirm_password = request.form.get("confirm_password", "")
    try:
        _validate_new_password(new_password, confirm_password)
        if not current_password:
            raise PasswordChangeError("Current password is incorrect.", "current")
        _store_new_password(
            access,
            current_password,
            new_password,
            hash_password(new_password),
        )
    except PasswordChangeError as exc:
        _log_password_event(access, logging.WARNING, f"refused:{exc.reason}")
        if exc.status_code == 403:
            abort(403)
        return _render_profile(access, exc.status_code, error=exc.message)

    _log_password_event(access, logging.INFO, "ok")
    flash("Password changed.", "success")
    return _redirect_to_profile(access.target_uuid)


def _validate_key_form() -> tuple[str, int]:
    """Return the validated key name and expiry, or raise ValueError."""
    name = (request.form.get("name") or "").strip()
    if API_KEY_NAME_PATTERN.fullmatch(name) is None:
        raise ValueError(
            "Name must be 3-64 characters using letters, numbers, spaces, dots, underscores, or hyphens."
        )
    try:
        expiry_days = int(request.form.get("expiry_days", "90"))
    except (TypeError, ValueError):
        expiry_days = 0
    if expiry_days not in ALLOWED_EXPIRY_DAYS:
        raise ValueError("Expiry must be 30, 90, or 365 days.")
    return name, expiry_days


@tech_profiles_bp.route("/profile/<uuid>/api-keys", methods=["POST"])
@role_required("*")
def create_api_key(uuid: str):
    """Create an API key for the profile owner."""
    access = _authorize(uuid, owner_only=True)
    _validate_csrf()

    try:
        name, expiry_days = _validate_key_form()
    except ValueError as exc:
        return _render_profile(access, 400, error=str(exc))

    employee_uuid = access.target_uuid
    key_store = _get_api_key_store()
    for _ in range(KEY_ALLOCATION_ATTEMPTS):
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
            return _render_profile(access, 400, error=str(exc))
        if was_added:
            break
    else:
        return _render_profile(access, 400, error="Could not allocate a unique API-key ID.")

    API_KEY_LOGGER.info(
        "API KEY - created actor=%s target=%s key_id=%s result=ok",
        pseudonymize_api_actor(employee_uuid),
        pseudonymize_api_actor(employee_uuid),
        key_id,
    )
    return _render_profile(access, new_api_key=plaintext, new_api_key_name=name)


def _find_active_owned_key(
    key_store: ApiKeyStore,
    key_id: str,
    employee_uuid: str,
) -> dict | None:
    """Return a key record owned by the employee, if one exists."""
    return next(
        (
            record
            for record in key_store.load_all()
            if record.get("key_id") == key_id
            and record.get("employee_uuid") == employee_uuid
        ),
        None,
    )


@tech_profiles_bp.route("/profile/<uuid>/api-keys/<key_id>/rotate", methods=["POST"])
@role_required("*")
def rotate_api_key(uuid: str, key_id: str):
    """Atomically replace an owned, active key with a new one."""
    access = _authorize(uuid, owner_only=True)
    _validate_csrf()

    employee_uuid = access.target_uuid
    key_store = _get_api_key_store()
    old_record = _find_active_owned_key(key_store, key_id, employee_uuid)
    if old_record is None:
        abort(404)

    for _ in range(KEY_ALLOCATION_ATTEMPTS):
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
        return _render_profile(access, 400, error="Could not rotate the API key. Try again.")

    API_KEY_LOGGER.info(
        "API KEY - rotated actor=%s target=%s key_id=%s result=ok",
        pseudonymize_api_actor(employee_uuid),
        pseudonymize_api_actor(employee_uuid),
        key_id,
    )
    return _render_profile(
        access,
        new_api_key=plaintext,
        new_api_key_name=new_record["name"],
    )


@tech_profiles_bp.route("/profile/<uuid>/api-keys/<key_id>/revoke", methods=["POST"])
@role_required("*")
def revoke_api_key(uuid: str, key_id: str):
    """Delete a key belonging to the profile, as its owner or an admin."""
    access = _authorize(uuid)
    _validate_csrf()

    key_store = _get_api_key_store()
    key_record = _find_active_owned_key(key_store, key_id, access.target_uuid)
    if key_record is None:
        abort(404)
    if not key_store.revoke(key_id):
        abort(404)
    API_KEY_LOGGER.info(
        "API KEY - revoked actor=%s target=%s key_id=%s result=ok",
        pseudonymize_api_actor(access.viewer_uuid),
        pseudonymize_api_actor(access.target_uuid),
        key_id,
    )
    return _redirect_to_profile(access.target_uuid)
