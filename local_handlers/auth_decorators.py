#!/usr/bin/env python3
"""Centralized role-based auth decorators and helpers.
Keep small, readable, and testable.
"""
from functools import wraps
import logging
from flask import session, redirect, url_for, render_template

from local_handlers.account_status import is_login_blocked
from local_handlers.local_config_loader import get_loaded_config
from local_handlers.utils import pseudonymize_actor
from storage.employee_store import EmployeeStore

# Role constants
ROLE_ITSM_TECH = "itsm_technician"
ROLE_HR_TECH = "hr_technician"
ROLE_MANAGER = "manager"
ROLE_ADMIN = "admin"

DEFAULT_ROLES = [ROLE_ITSM_TECH, ROLE_HR_TECH, ROLE_MANAGER, ROLE_ADMIN]

logger = logging.getLogger(__name__)

def get_current_user() -> str | None:
    """Return the currently authenticated username or None."""
    return session.get("technician") or session.get("user_id")

def get_current_roles() -> list[str]:
    """Return a list of roles for the current session (never None)."""
    roles = session.get("roles")
    if not isinstance(roles, list):
        return []
    return roles

def user_has_role(role: str) -> bool:
    """Check if current session has `role`."""
    return role in get_current_roles()

def resolve_employee_roles(employee: dict) -> list[str]:
    """Resolve live RBAC roles from an employee auth record.

    Args:
        employee: Employee authentication record.

    Returns:
        A list of role names, or an empty list when none are defined.
    """
    roles = employee.get("roles")
    if isinstance(roles, list):
        return [role for role in roles if isinstance(role, str)]

    fallback_role = employee.get("user_role") or employee.get("role")
    if isinstance(fallback_role, str):
        normalized_role = fallback_role.strip().lower()
        if normalized_role:
            return [normalized_role]
    return []

def roles_satisfy(
    roles: list[str],
    required_roles: tuple[str, ...],
    require_all: bool = False,
) -> bool:
    """Return whether a set of live roles satisfies route requirements.

    This mirrors the role semantics used by ``role_required`` without
    modifying session behavior.
    """
    if ROLE_ADMIN in roles or ROLE_MANAGER in roles:
        return True
    if "*" in required_roles:
        return True
    if require_all:
        return all(required_role in roles for required_role in required_roles)
    return any(required_role in roles for required_role in required_roles)

def load_session_account() -> dict | None:
    """Return the signed-in user's current login record.

    The UUID must match too, because a deleted user's name can be reused.

    Returns:
        The record, or None when nobody is signed in, the login no longer
        exists, or the account may not be used any more.
    """
    username = get_current_user()
    if not username:
        return None
    core_config = get_loaded_config()["core"]
    lowered_username = str(username).lower()
    account = next(
        (
            employee
            for employee in EmployeeStore(core_config["employee_auth_file"]).load_all()
            if isinstance(employee, dict)
            and str(employee.get("tech_username", "")).lower() == lowered_username
            and employee.get("uuid") == session.get("employee_uuid")
        ),
        None,
    )
    if account is None or is_login_blocked(account, core_config.get("hr_file")):
        return None
    return account

def _refresh_session() -> bool:
    """Apply current account status and roles to the session.

    Returns:
        True when the user is signed in and may continue. Otherwise the
        session is cleared.
    """
    username = get_current_user()
    if not username:
        return False
    account = load_session_account()
    if account is None:
        logger.warning("Session ended (account unavailable) actor=%s", pseudonymize_actor(username))
        session.clear()
        return False
    current_roles = resolve_employee_roles(account)
    if session.get("roles") != current_roles:
        session["roles"] = current_roles
    return True

def role_required(*required_roles: str, require_all: bool = False, redirect_to_login: bool = True):
    """Decorator factory to require one or more roles.
    The login record is checked on every request, so locks, terminations, and
    role changes apply without signing in again.
    Examples:
        @role_required(ROLE_ITSM_TECH)
        @role_required(ROLE_MANAGER, ROLE_ADMIN)
    Args:
        required_roles: one or more role strings.
        require_all: when True, user must have all roles; otherwise any role suffices.
        redirect_to_login: if True unauthenticated users are redirected to `login`.
    """
    def decorator(func):
        @wraps(func)
        def wrapper(*args, **kwargs):
            if not _refresh_session():
                logger.debug("Unauthenticated access attempt to %s", getattr(func, "__name__", "<view>"))
                if redirect_to_login:
                    return redirect(url_for("login"))
                return render_template("errors/403.html"), 403

            username = get_current_user()
            roles = get_current_roles()

            # Admins and Managers bypass explicit role checks (global access)
            if ROLE_ADMIN in roles or ROLE_MANAGER in roles:
                logger.debug("RBAC bypass: user %s has elevated roles=%s; allowing access to %s", username, roles, getattr(func, '__name__', '<view>'))
                allowed = True
            # Special-case: wildcard role '*' → allow any authenticated user
            elif required_roles == ("*",) or any(required_role == "*" for required_role in required_roles):
                allowed = True
            else:
                if require_all:
                    allowed = all(required_role in roles for required_role in required_roles)
                else:
                    allowed = any(required_role in roles for required_role in required_roles)

            if not allowed:
                logger.warning("User %s lacks required role(s) %s for %s", username, required_roles, func.__name__)
                return render_template("errors/403.html"), 403

            # authorized
            logger.debug("User %s authorized for %s with roles=%s", username, func.__name__, roles)
            return func(*args, **kwargs)

        return wrapper

    return decorator
