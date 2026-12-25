#!/usr/bin/env python3
"""HR module blueprint for GoobyDesk.
Provides the HR dashboard and its supporting employee-data helpers.
"""
import logging
import secrets
import re
import uuid
import csv
import io
import json
from datetime import datetime, timedelta

from flask import (
    Blueprint,
    Response,
    after_this_request,
    flash,
    jsonify,
    redirect,
    render_template,
    request,
    session,
    url_for,
)

from local_handlers.auth_decorators import (
    ROLE_ADMIN,
    ROLE_HR_TECH,
    ROLE_ITSM_TECH,
    ROLE_MANAGER,
    get_current_roles,
    resolve_employee_roles,
    role_required,
    user_has_role,
)
from local_handlers.local_config_loader import get_loaded_config
from local_handlers.local_webhook_handler import send_employee_notifications
from local_handlers.request_transaction import request_transaction
from local_handlers.utils import hash_password, pseudonymize_actor, resolve_preferred_name
from local_handlers.validation import is_valid_email, require_fields
from storage.employee_store import EmployeeStore
from storage.hr_store import HrStore

AUTH_USERNAME_RE = re.compile(r"^[A-Za-z0-9_-]{3,32}$")
HR_ROLE_MAP = {
    "itsm_technician": {"roles": ["itsm_technician"], "role": "itsm_technician"},
    "hr_technician": {"roles": ["hr_technician"], "role": "hr_technician"},
    "manager": {"roles": ["manager"], "role": "manager"},
    "admin": {"roles": ["admin"], "role": "admin"},
}

# Access roles from least to most privileged, with their form labels.
ACCESS_ROLE_LABELS = {
    ROLE_ITSM_TECH: "ITSM Technician",
    ROLE_HR_TECH: "HR Technician",
    ROLE_MANAGER: "Manager",
    ROLE_ADMIN: "Administrator",
}
# Access roles each role may grant or take away. Other roles may assign none.
ASSIGNABLE_ROLES = {
    ROLE_HR_TECH: (ROLE_ITSM_TECH, ROLE_HR_TECH),
    ROLE_MANAGER: (ROLE_ITSM_TECH, ROLE_HR_TECH, ROLE_MANAGER),
    ROLE_ADMIN: tuple(ACCESS_ROLE_LABELS),
}

# Stands in for a damaged HR role, so that only admins may manage the account.
UNREADABLE_ROLE = "unreadable"

class RoleAssignmentError(PermissionError):
    """Raised when the current user may not assign or change an access role."""

def _get_hr_store():
    """Return an HrStore instance from loaded config."""
    cfg = get_loaded_config()
    return HrStore(cfg["core"]["hr_file"])

def _get_employee_store():
    """Return an EmployeeStore instance from loaded config."""
    cfg = get_loaded_config()
    return EmployeeStore(cfg["core"]["employee_auth_file"])

def _build_timestamp() -> str:
    """Return current UTC timestamp in ISO-like format."""
    return datetime.now().strftime("%Y-%m-%dT%H:%M:%SZ")

def _next_employee_sequence(employees: list[dict], year: int) -> int:
    """Compute next employee sequence number for given year."""
    existing_ids = [
        employee.get("employee_id", "")
        for employee in employees
        if isinstance(employee.get("employee_id", ""), str)
        and employee.get("employee_id", "").startswith(f"EMP-{year}-")
    ]
    sequence_numbers = []
    for employee_id in existing_ids:
        suffix = employee_id.rsplit("-", maxsplit=1)[-1]
        if suffix.isdigit():
            sequence_numbers.append(int(suffix))

    if not sequence_numbers:
        return 1
    return max(sequence_numbers) + 1

def _build_employment_details(form: dict, created_date: str) -> dict:
    """Construct the employment details sub-dictionary for an employee."""
    status = form.get("status") or "active"
    return {
        "hire_date": created_date,
        "termination_date": None,
        "status": status,
        "rehire_eligible": True,
        "title": form.get("title") or "",
        "business_unit": form.get("business_unit") or "",
        "department": form.get("department") or "",
        "reports_to": None,
        "employment_type": form.get("employment_type") or "full_time",
        "compensation_type": form.get("compensation_type") or "salary",
        "salary": form.get("salary") or None,
        "hourly_rate": form.get("hourly_rate") or None,
        "pay_frequency": form.get("pay_frequency") or None,
        "direct_deposit_info": form.get("direct_deposit_info") or None,
        "equity": {"notes": form.get("equity")} if form.get("equity") else {},
        "bonus_history": [],
        "raise_history": [],
        "salary_exempt": True,
        "bonus_eligible": False,
        "bonus_rate": 0.0,
        "pto_available_hours": 0,
        "pto_used_hours": 0,
    }

def _normalize_username(username: str) -> str:
    """Trim a login username before validation."""
    return username.strip()

def _validate_auth_username(username: str) -> None:
    """Reject login usernames that do not match the allowed format."""
    if not AUTH_USERNAME_RE.fullmatch(username):
        raise ValueError("Login username must be 3-32 characters using letters, digits, '_' or '-'.")

def _map_hr_role_to_auth_payload(role: str) -> tuple[list[str], str]:
    """Map one HR role to auth-store roles and role."""
    normalized_role = (role or "").strip().lower()
    mapped = HR_ROLE_MAP.get(normalized_role)
    if mapped is None:
        raise ValueError("Invalid access role selected.")
    return mapped["roles"], mapped["role"]

def _get_assignable_roles() -> set[str]:
    """Return the access roles the current user may assign."""
    return {
        assignable_role
        for actor_role in get_current_roles()
        for assignable_role in ASSIGNABLE_ROLES.get(actor_role, ())
    }

def _get_requested_role(form: dict) -> str:
    """Return the normalized access role from a form, or an empty string."""
    return (form.get("role") or "").strip().lower()

def _require_assignable_role(requested_role: str, current_roles: list[str]) -> None:
    """Check that the current user may set a role on an account.

    Args:
        requested_role: Role being assigned.
        current_roles: Roles the account holds now; empty for a new account.

    Raises:
        ValueError: The requested role does not exist.
        RoleAssignmentError: The requested or a current role is above the
            current user's permitted level.
    """
    _map_hr_role_to_auth_payload(requested_role)
    if not {requested_role, *current_roles} <= _get_assignable_roles():
        logger.warning(
            "HR MODULE - Access role assignment denied actor=%s requested_role=%s",
            pseudonymize_actor(session.get("technician")), requested_role)
        raise RoleAssignmentError("You do not have permission to assign this access role.")

def _get_access_roles(employee: dict, auth_record: dict | None) -> list[str]:
    """Return an employee's roles; the auth record decides when it has any."""
    auth_roles = resolve_employee_roles(auth_record) if auth_record else []
    if auth_roles:
        return auth_roles
    access_block = employee.get("access") or {}
    if not isinstance(access_block, dict):
        return [UNREADABLE_ROLE]
    hr_role = str(access_block.get("role") or "").strip().lower()
    return [hr_role] if hr_role else []

def _can_manage_account(employee: dict, auth_record: dict | None) -> bool:
    """Return whether an employee is at or below the current user's level.

    Admins may manage every account, including those with unknown roles.
    """
    if ROLE_ADMIN in get_current_roles():
        return True
    return set(_get_access_roles(employee, auth_record)) <= _get_assignable_roles()

def _deny_account_action(action: str, employee_uuid: str) -> tuple[str, int]:
    """Log a refused account action and return the 403 page."""
    logger.warning(
        "HR MODULE - Account action denied action=%s actor=%s uuid=%s",
        action, pseudonymize_actor(session.get("technician")), employee_uuid)
    return render_template("errors/403.html"), 403

def _is_status_change(employee: dict, form: dict) -> bool:
    """Return whether the form changes the stored employment status."""
    if "status" not in form:
        return False
    current_status = employee.get("employment", {}).get("status") or "active"
    return (_clean_form_value(form, "status") or "active") != current_status

def _get_highest_role(access_roles: list[str]) -> str:
    """Return the most privileged known role, or an empty string."""
    known_roles = [role for role in ACCESS_ROLE_LABELS if role in access_roles]
    return known_roles[-1] if known_roles else ""

def _apply_role_change(employee: dict, auth_record: dict | None, form: dict) -> bool:
    """Apply the form's access role to the HR and auth records in-place.

    Args:
        employee: HR record being edited.
        auth_record: Matching login record, if the employee has one.
        form: Submitted form values.

    Returns:
        True when the access role was changed.

    Raises:
        ValueError: The requested role does not exist.
        RoleAssignmentError: The current user may not make this change.
    """
    requested_role = _get_requested_role(form)
    current_roles = _get_access_roles(employee, auth_record)
    if not requested_role or requested_role == _get_highest_role(current_roles):
        return False

    _require_assignable_role(requested_role, current_roles)
    employee.setdefault("access", {})["role"] = requested_role
    if auth_record is not None:
        auth_record["roles"], auth_record["role"] = _map_hr_role_to_auth_payload(requested_role)
        auth_record["updated"] = _build_timestamp()
    return True

def _render_employee_form(employee: dict | None = None, error: str | None = None):
    """Render the create/edit form with the access roles this user may assign."""
    assignable_roles = _get_assignable_roles()
    current_roles = []
    can_manage = True
    if employee is not None:
        auth_record = _find_auth_employee_by_uuid(_get_employee_store().load_all(), employee.get("uuid"))
        current_roles = _get_access_roles(employee, auth_record)
        can_manage = _can_manage_account(employee, auth_record)
    return render_template(
        "hr/submit_new.html",
        employee=employee,
        error=error,
        role_labels=ACCESS_ROLE_LABELS,
        assignable_roles=assignable_roles,
        current_role=_get_highest_role(current_roles),
        role_locked=not set(current_roles) <= assignable_roles,
        can_manage=can_manage,
        loggedInTech=resolve_preferred_name(session.get("technician")),
    )

def _render_employee_profile(employee: dict, reset_password: str | None = None):
    """Render an employee's profile with the actions this user may take."""
    auth_record = _find_auth_employee_by_uuid(_get_employee_store().load_all(), employee.get("uuid"))
    may_reset = user_has_role(ROLE_ADMIN) or user_has_role(ROLE_MANAGER)
    return render_template(
        "hr/profile.html",
        employee=employee,
        employee_tenure=_format_tenure(employee.get("employment", {}).get("hire_date")),
        reset_password=reset_password,
        can_reset_password=(
            may_reset and auth_record is not None and _can_manage_account(employee, auth_record)),
        loggedInTech=resolve_preferred_name(session.get("technician")),
    )

def _find_auth_employee_by_uuid(employees: list[dict], employee_uuid: str) -> dict | None:
    """Return the auth record that already points at this employee UUID."""
    for employee in employees:
        if employee.get("uuid") == employee_uuid:
            return employee
    return None

def _find_auth_employee_by_username(employees: list[dict], username: str) -> dict | None:
    """Return the auth record that already uses this username."""
    lowered_username = username.lower()
    for employee in employees:
        if str(employee.get("tech_username", "")).lower() == lowered_username:
            return employee
    return None

def _derive_auth_username(employee_id: str, override_username: str | None, auth_employees: list[dict]) -> str:
    """Pick a unique login username for a new employee."""
    candidate_username = _normalize_username(override_username or employee_id)
    _validate_auth_username(candidate_username)
    if _find_auth_employee_by_username(auth_employees, candidate_username) is not None:
        raise ValueError("Login username already exists.")
    return candidate_username

def _build_employee_auth_record(employee_record: dict, auth_username: str, temporary_password: str) -> dict:
    """Build the auth-store record for a newly created employee."""
    auth_roles, auth_role = _map_hr_role_to_auth_payload(employee_record.get("access", {}).get("role", ""))
    now = _build_timestamp()
    return {
        "uuid": employee_record["uuid"],
        "tech_username": auth_username,
        "password_hash": hash_password(temporary_password),
        "roles": auth_roles,
        "role": auth_role,
        "account_locked": False,
        "must_change_password": False,
        "created": now,
        "updated": now,
    }

def _build_employee_access(form: dict, auth_username: str | None, create_login_access: bool) -> dict:
    """Build the access block stored in the HR record."""
    return {
        "role": form.get("role") or "itsm_technician",
        "assignment_queue": form.get("assignment_queue") or "support",
        "account_locked": False,
        "mfa_enabled": False,
        "last_login": None,
        "password_last_changed": None,
        "failed_login_attempts": 0,
        "login_enabled": create_login_access,
        "auth_username": auth_username,
        "provisioning_status": "pending" if create_login_access else "disabled",
    }

def _build_employee_record(form: dict, employees: list[dict]) -> tuple[dict, str]:
    now = _build_timestamp()
    current_year = datetime.now().year
    employee_sequence = _next_employee_sequence(employees, current_year)
    employee_id = f"EMP-{current_year}-{employee_sequence:04d}"

    new_record = {
        "uuid": str(uuid.uuid4()),
        "employee_id": employee_id,
        "first_name": form.get("first_name"),
        "last_name": form.get("last_name"),
        "preferred_name": form.get("preferred_name") or form.get("first_name"),
        "email": form.get("email"),
        "date_of_birth": form.get("date_of_birth"),
        "work_authorization": form.get("work_authorization"),
        "address": {
            "street": form.get("street") or None,
            "street_2": form.get("street_2") or None,
            "city": form.get("city") or None,
            "state": form.get("state") or None,
            "postal_code": form.get("postal_code") or None,
            "country": form.get("country") or None,
        },
        "phone": form.get("phone"),
        "timezone": form.get("timezone") or "UTC",
        "employment": _build_employment_details(form, now.split("T")[0]),
        "minecraft": {"username": _clean_form_value(form, "minecraft_username")},
        "discord": {"username": _clean_form_value(form, "discord_username")},
        "hr_worknotes": [],
        "access": _build_employee_access(form, None, False),
        "applications": {},
        "contact_preferences": _build_contact_preferences(form),
        "emergency_contact": _build_emergency_contact(form),
        "certifications": _split_csv_values(_clean_form_value(form, "certifications_csv")),
        "skills": _split_csv_values(_clean_form_value(form, "skills_csv")),
        "created": now,
        "created_by": resolve_preferred_name(session.get("technician")),
        "audit": {
            "creation_source": "auth_web",
            "last_modified": now,
            "last_modified_by": resolve_preferred_name(session.get("technician")),
        },
        "updated": now,
    }
    return new_record, employee_id

def _append_initial_compensation_history(employee_record: dict, form: dict, created_at: str) -> None:
    """Append initial compensation notes (bonus/raise) to employee record."""
    created_date = created_at.split("T")[0]
    initial_bonus = form.get("initial_bonus")
    if initial_bonus:
        employee_record["employment"]["bonus_history"].append(
            {"date": created_date, "note": initial_bonus})

    initial_raise = form.get("initial_raise")
    if initial_raise:
        employee_record["employment"]["raise_history"].append(
            {"date": created_date, "note": initial_raise})

def _find_employee_by_uuid(employees: list[dict], employee_uuid: str) -> dict | None:
    """Find and return an employee record by its UUID, or None."""
    for employee in employees:
        if employee.get("uuid") == employee_uuid:
            return employee
    return None

def _format_tenure(hire_date: str | None) -> str:
    """Return a readable tenure string from a hire date."""
    if not hire_date:
        return "—"
    try:
        start_date = datetime.strptime(hire_date, "%Y-%m-%d").date()
    except ValueError:
        return hire_date

    today = datetime.now().date()
    if start_date > today:
        return "Starts in the future"

    total_months = (today.year - start_date.year) * 12 + today.month - start_date.month
    if today.day < start_date.day:
        total_months -= 1
    total_months = max(total_months, 0)
    years, months = divmod(total_months, 12)

    parts = []
    if years:
        parts.append(f"{years} year{'s' if years != 1 else ''}")
    if months or not parts:
        parts.append(f"{months} month{'s' if months != 1 else ''}")
    return ", ".join(parts)

def _clean_form_value(form: dict, field_name: str) -> str | None:
    """Trim a string form value and return None if empty/missing."""
    value = form.get(field_name)
    if value is None:
        return None
    cleaned = value.strip()
    return cleaned or None

def _form_bool(form: dict, field_name: str, default: bool = False) -> bool:
    """Return a checkbox-style field as a boolean."""
    value = form.get(field_name)
    if value is None:
        return default
    return str(value).strip().lower() in {"1", "true", "yes", "on"}

def _split_csv_values(value: str | None) -> list[str]:
    """Split a comma-separated field into a normalized list."""
    if not value:
        return []
    return [item.strip() for item in value.split(",") if item.strip()]

def _get_certification_name(certification: dict | str) -> str:
    """Return the display name of a certification stored as a string or object."""
    if isinstance(certification, dict):
        return str(certification.get("name") or "Unnamed certification")
    return str(certification)

def _merge_certifications(existing: list | None, names: list[str]) -> list:
    """Return certifications for the submitted names, keeping stored objects.

    The form only edits names, so details such as expiry dates are carried over
    from the existing record.
    """
    existing_by_name = {
        _get_certification_name(certification): certification
        for certification in existing or []
    }
    return [existing_by_name.get(name, name) for name in names]

def _build_contact_preferences(form: dict) -> dict:
    """Build the contact preference block for an employee record."""
    return {
        "preferred_contact": _clean_form_value(form, "preferred_contact") or "email",
        "maintenance_notifications": _form_bool(form, "maintenance_notifications", True),
    }

def _build_emergency_contact(form: dict) -> dict:
    """Build the emergency contact block for an employee record."""
    return {
        "name": _clean_form_value(form, "emergency_contact_name"),
        "relationship": _clean_form_value(form, "emergency_contact_relationship"),
        "phone": _clean_form_value(form, "emergency_contact_phone"),
    }

def _update_employee_record(employee: dict, form: dict) -> None:
    """Apply cleaned form values to an employee record in-place."""
    now = _build_timestamp()
    address = employee.setdefault("address", {})
    employment = employee.setdefault("employment", {})
    minecraft = employee.setdefault("minecraft", {})
    discord = employee.setdefault("discord", {})
    contact_preferences = employee.setdefault("contact_preferences", {})
    emergency_contact = employee.setdefault("emergency_contact", {})

    first_name = _clean_form_value(form, "first_name")
    last_name = _clean_form_value(form, "last_name")
    preferred_name = _clean_form_value(form, "preferred_name")
    email = _clean_form_value(form, "email")

    employee["first_name"] = first_name
    employee["last_name"] = last_name
    employee["preferred_name"] = preferred_name or first_name
    employee["email"] = email
    employee["date_of_birth"] = _clean_form_value(form, "date_of_birth")
    employee["work_authorization"] = _clean_form_value(form, "work_authorization")
    employee["phone"] = _clean_form_value(form, "phone")
    employee["timezone"] = _clean_form_value(form, "timezone") or "UTC"

    address["street"] = _clean_form_value(form, "street")
    address["street_2"] = _clean_form_value(form, "street_2")
    address["city"] = _clean_form_value(form, "city")
    address["state"] = _clean_form_value(form, "state")
    address["postal_code"] = _clean_form_value(form, "postal_code")
    address["country"] = _clean_form_value(form, "country")

    minecraft["username"] = _clean_form_value(form, "minecraft_username")
    discord["username"] = _clean_form_value(form, "discord_username")
    # The edit form does not show every field; keep stored values it did not send.
    if "preferred_contact" in form:
        contact_preferences.update(_build_contact_preferences(form))
    emergency_contact["name"] = _clean_form_value(form, "emergency_contact_name")
    emergency_contact["relationship"] = _clean_form_value(form, "emergency_contact_relationship")
    emergency_contact["phone"] = _clean_form_value(form, "emergency_contact_phone")

    employment["title"] = _clean_form_value(form, "title") or ""
    employment["business_unit"] = _clean_form_value(form, "business_unit") or ""
    employment["department"] = _clean_form_value(form, "department") or ""
    # The status field is not submitted when this user may not change it.
    if "status" in form or not employment.get("status"):
        employment["status"] = _clean_form_value(form, "status") or "active"
    employment["employment_type"] = _clean_form_value(form, "employment_type") or "full_time"
    employment["compensation_type"] = _clean_form_value(form, "compensation_type") or "salary"
    employment["salary"] = _clean_form_value(form, "salary")
    employment["hourly_rate"] = _clean_form_value(form, "hourly_rate")
    employment["pay_frequency"] = _clean_form_value(form, "pay_frequency")
    employment["direct_deposit_info"] = _clean_form_value(form, "direct_deposit_info")
    employment["salary_exempt"] = _form_bool(form, "salary_exempt", True)
    employment["bonus_eligible"] = _form_bool(form, "bonus_eligible", False)
    employment["bonus_rate"] = _clean_form_value(form, "bonus_rate") or 0.0
    employment["pto_available_hours"] = _clean_form_value(form, "pto_available_hours") or 0
    employment["pto_used_hours"] = _clean_form_value(form, "pto_used_hours") or 0
    employment["reports_to"] = _clean_form_value(form, "reports_to")

    if "equity" in form:
        equity_notes = _clean_form_value(form, "equity")
        employment["equity"] = {"notes": equity_notes} if equity_notes else {}
    if "certifications_csv" in form:
        employee["certifications"] = _merge_certifications(
            employee.get("certifications"),
            _split_csv_values(_clean_form_value(form, "certifications_csv")),
        )
    if "skills_csv" in form:
        employee["skills"] = _split_csv_values(_clean_form_value(form, "skills_csv"))
    employee["updated"] = now
    audit = employee.setdefault("audit", {})
    audit["last_modified"] = now
    audit["last_modified_by"] = resolve_preferred_name(session.get("technician"))

def _provision_employee_login_access(
    employee_record: dict,
    auth_employees: list[dict],
    override_username: str | None,
) -> tuple[dict, str]:
    """Create the auth-store record and one-time password for an employee."""
    if _find_auth_employee_by_uuid(auth_employees, employee_record["uuid"]) is not None:
        raise ValueError("Auth record already exists for this employee.")
    auth_username = _derive_auth_username(employee_record["employee_id"], override_username, auth_employees)
    temporary_password = secrets.token_urlsafe(9)
    auth_record = _build_employee_auth_record(employee_record, auth_username, temporary_password)

    access_block = employee_record.setdefault("access", {})
    access_block["auth_username"] = auth_username
    access_block["login_enabled"] = True
    access_block["provisioning_status"] = "pending"
    access_block["account_locked"] = False

    return auth_record, temporary_password

hr_module_bp = Blueprint("hr_module", __name__, url_prefix="/hr")
logger = logging.getLogger(__name__)

CERT_EXPIRY_WARNING_DAYS = 90  # Certifications expiring within this window are flagged.

# NOTE: HR routes should require HR technician role; use `@role_required(ROLE_HR_TECH)`
# Write handlers repeat the check inside their transaction, because the user may
# have been locked or demoted while the request waited for its body or the lock.

def load_hr_employees() -> list[dict]:
    """Load the employee roster from the HR JSON database.
    Returns:
        A list of employee records.
    Raises:
        SystemExit: If the HR database file cannot be found. This
            mirrors the fail-fast behavior used for other core data
            files.
    """
    store = _get_hr_store()
    return store.load_all()

def _is_cert_expiring(expires: str | None, within_days: int) -> bool:
    """Check whether a certification expiry date falls within a window.
    Args:
        expires: An ISO ``YYYY-MM-DD`` date string, or None.
        within_days: How many days out from today counts as "soon".
    Returns:
        True if the certification expires between now and the given
        number of days from now. Malformed or missing dates are
        treated as not expiring, with a warning logged for the former.
    """
    if not expires:
        return False
    try:
        expiry_date = datetime.strptime(expires, "%Y-%m-%d")
    except ValueError:
        logger.warning("HR MODULE - Unparseable certification expiry date provided; expires=%s", expires)
        return False
    return datetime.now() <= expiry_date <= datetime.now() + timedelta(days=within_days)

def build_hr_stats(employees: list[dict]) -> dict:
    """Compute summary statistics for the HR dashboard.
    Args:
        employees: The full employee roster.
    Returns:
        A dictionary of aggregate counts consumed by the dashboard
        template's stat cards.
    """
    active_employees = sum( 1 for emp in employees if emp.get("employment", {}).get("status") == "active" )
    locked_accounts = sum( 1 for emp in employees if emp.get("access", {}).get("account_locked"))
    expiring_certs = sum( 1 for emp in employees
        for cert in emp.get("certifications") or []
        # Certifications entered through the form are plain names without an expiry.
        if isinstance(cert, dict) and _is_cert_expiring(cert.get("expires"), CERT_EXPIRY_WARNING_DAYS))
    return {
        "total_employees": len(employees),
        "active_employees": active_employees,
        "locked_accounts": locked_accounts,
        "expiring_certs": expiring_certs,
    }

def _serialize_employee_value(value):
    """Convert nested employee data to CSV-safe values."""
    if value is None:
        return ""
    if isinstance(value, (dict, list)):
        return json.dumps(value, ensure_ascii=False, sort_keys=True)
    return value

# Dashboard Route
@hr_module_bp.route("/", methods=["GET"])
@role_required(ROLE_HR_TECH)
def hr_dashboard():
    """Render the HR dashboard listing active employees and summary stats.
    Returns:
        The rendered HR dashboard template.
    """
    show_all = request.args.get("show_all") == "1"
    employees = load_hr_employees()
    stats = build_hr_stats(employees)
    active_employees_list = [
        employee for employee in employees
        if employee.get("employment", {}).get("status") == "active"
    ]
    displayed_employees = employees if show_all else active_employees_list
    return render_template(
        "hr/hr_dashboard.html",
        employees=displayed_employees,
        stats=stats,
        loggedInTech=resolve_preferred_name(session.get("technician")),
        show_all=show_all,)

# View Employee Details Route
@hr_module_bp.route("/employee/<uuid>", methods=["GET"])
@role_required(ROLE_HR_TECH)
def employee_profile(uuid: str):
    """Render a single employee's profile page.
    Args:
        uuid: The employee's unique identifier.
    Returns:
        The rendered employee profile page, or a 404 error page if no
        employee matches the given uuid.
    Note:
        The profile template itself hasn't been built yet, so this
        currently falls back to under_construction.html once the
        employee is found. Swap in "hr/employee_profile.html" when
        that template exists.
    """
    employees = load_hr_employees()
    employee = _find_employee_by_uuid(employees, uuid)
    if employee is None:
        return render_template("errors/404.html"), 404
    return _render_employee_profile(employee)

@hr_module_bp.route("/employee/<uuid>/edit", methods=["GET", "POST"])
@role_required(ROLE_HR_TECH)
def edit_employee(uuid: str):
    """Render and process edits for an existing employee record."""
    with request_transaction(_get_hr_store(), _get_employee_store()):
        return _edit_employee(uuid)


@role_required(ROLE_HR_TECH)
def _edit_employee(uuid: str):
    """Render and process edits for an existing employee record."""
    store = _get_hr_store()
    employees = store.load_all()
    employee = _find_employee_by_uuid(employees, uuid)
    if employee is None:
        return render_template("errors/404.html"), 404

    if request.method == "GET":
        return _render_employee_form(employee)

    form = {key: value for key, value in request.form.items()}
    ok, _missing = require_fields(form, ["first_name", "last_name", "email"])
    if not ok or not is_valid_email(form.get("email")):
        return _render_employee_form(employee, "First Name, Last Name, and a valid Email are required."), 400

    auth_store = _get_employee_store()
    auth_employees = auth_store.load_all()
    auth_record = _find_auth_employee_by_uuid(auth_employees, employee["uuid"])
    if _is_status_change(employee, form) and not _can_manage_account(employee, auth_record):
        logger.warning(
            "HR MODULE - Account action denied action=status_change actor=%s uuid=%s",
            pseudonymize_actor(session.get("technician")), employee["uuid"])
        return _render_employee_form(
            employee, "You do not have permission to change this employee's status."), 403
    try:
        role_changed = _apply_role_change(employee, auth_record, form)
    except RoleAssignmentError as exc:
        return _render_employee_form(employee, str(exc)), 403
    except ValueError as exc:
        return _render_employee_form(employee, str(exc)), 400

    _update_employee_record(employee, form)
    if role_changed and auth_record is not None:
        auth_store.save_all(auth_employees)
    store.save_all(employees)
    if role_changed:
        logger.warning(
            "HR MODULE - Access role changed actor=%s uuid=%s",
            pseudonymize_actor(session.get("technician")), uuid)
    flash(f"Employee {employee.get('employee_id', uuid)} updated.", "success")
    return redirect(url_for("hr_module.employee_profile", uuid=employee["uuid"]))


@hr_module_bp.route("/employee/<uuid>/delete", methods=["POST"])
@role_required(ROLE_HR_TECH)
def delete_employee(uuid: str):
    """Delete an employee record and remove any matching auth record."""
    with request_transaction(_get_hr_store(), _get_employee_store()):
        return _delete_employee(uuid)


@role_required(ROLE_HR_TECH)
def _delete_employee(uuid: str):
    """Delete an employee record and remove any matching auth record."""
    actor = resolve_preferred_name(session.get("technician"))
    store = _get_hr_store()
    auth_store = _get_employee_store()
    employees = store.load_all()
    employee = _find_employee_by_uuid(employees, uuid)
    if employee is None:
        logger.warning("HR MODULE - Employee delete lookup failed actor=%s uuid=%s", pseudonymize_actor(actor), uuid)
        return render_template("errors/404.html"), 404

    auth_records = auth_store.load_all()
    if not _can_manage_account(employee, _find_auth_employee_by_uuid(auth_records, uuid)):
        return _deny_account_action("delete", employee["uuid"])

    # Remove the login first: if a save fails, no login outlives its HR record.
    filtered_auth_records = [record for record in auth_records if record.get("uuid") != uuid]
    if len(filtered_auth_records) != len(auth_records):
        auth_store.save_all(filtered_auth_records)
    store.save_all([record for record in employees if record.get("uuid") != uuid])

    logger.info("HR MODULE - Employee deleted actor=%s employee_id=%s uuid=%s", pseudonymize_actor(actor), employee.get("employee_id"), uuid)
    return redirect(url_for("hr_module.hr_dashboard"))

@hr_module_bp.route("/employee/<uuid>/reset-password", methods=["POST"])
@role_required(ROLE_MANAGER, ROLE_ADMIN)
def reset_employee_password(uuid: str):
    """Reset a password and show it once.

    Admins may reset any account; managers only those at or below their level.
    """
    with request_transaction(_get_hr_store(), _get_employee_store()):
        return _reset_employee_password(uuid)


@role_required(ROLE_MANAGER, ROLE_ADMIN)
def _reset_employee_password(uuid: str):
    """Reset an employee's password and render the new one once."""
    store = _get_employee_store()
    employees = store.load_all()
    auth_record = _find_auth_employee_by_uuid(employees, uuid)
    employee = _find_employee_by_uuid(load_hr_employees(), uuid)
    if auth_record is None or employee is None:
        return render_template("errors/404.html"), 404
    if not _can_manage_account(employee, auth_record):
        return _deny_account_action("password_reset", employee["uuid"])

    # Generate a short-lived one-time password to show to the admin
    new_password = secrets.token_urlsafe(9)  # ~12 chars, URL-safe
    # Hash the password for storage
    hashed = hash_password(new_password)

    # Update the login record
    auth_record["password_hash"] = hashed
    if "tech_authcode" in auth_record:
        del auth_record["tech_authcode"]
    auth_record["password_reset_at"] = datetime.now().strftime("%Y-%m-%d %H:%M:%S")

    store.save_all(employees)
    actor = pseudonymize_actor(resolve_preferred_name(session.get("technician")))
    logger.warning(
        "HR MODULE - Password reset performed; actor=%s target_employee_id=%s",
        actor, employee.get("employee_id"))

    # Show password once to admin via template variable and flash
    flash("Password reset successful - show it once below.", "success")
    return _render_employee_profile(employee, reset_password=new_password)

@hr_module_bp.route("/employee/<uuid>/append_note", methods=["POST"])
@role_required(ROLE_HR_TECH)
def add_employee_note(uuid: str):
    """Append a worknote to an employee record."""
    with request_transaction(_get_hr_store()):
        return _add_employee_note(uuid)


@role_required(ROLE_HR_TECH)
def _add_employee_note(uuid: str):
    # Restrict: only HR technicians or Administrators may add HR notes.
    roles = session.get("roles", [])
    if not (ROLE_HR_TECH in roles or ROLE_ADMIN in roles):
        return ("", 403)

    note_content = (request.form.get("note_content") or "").strip()
    if not note_content:
        return ("", 400)

    store = _get_hr_store()
    employees = store.load_all()
    found = False
    note_record = {
        "created_by": resolve_preferred_name(session.get("technician")) or "unknown",
        "date": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        "note": note_content,
    }

    for emp in employees:
        if emp.get("uuid") == uuid:
            emp.setdefault("hr_worknotes", [])
            emp["hr_worknotes"].append(note_record)
            found = True
            break

    if not found:
        return ("Employee not found.", 404)

    store.save_all(employees)
    return jsonify({"message": "Note added successfully.", "note": note_record}), 200

# Create New Employee Route
@hr_module_bp.route("/employee/submit-new", methods=["GET", "POST"])
@role_required(ROLE_HR_TECH)
def new_employee():
    """Render the creation form or create an employee."""
    with request_transaction(_get_hr_store(), _get_employee_store()):
        return _new_employee()


def _notify_after_request(employee_record: dict) -> None:
    """Queue the new employee alert until the storage locks are released."""
    employment = employee_record["employment"]

    @after_this_request
    def send_alert(response: Response) -> Response:
        # Names and contact details stay out of third-party chat services.
        send_employee_notifications(
            employee_record["employee_id"], employment.get("title"), employment.get("department"))
        return response


@role_required(ROLE_HR_TECH)
def _new_employee():
    """Render form to create a new employee and handle submissions.
    GET: render the `hr/submit_new.html` form.
    POST: validate input, append record to HR store, redirect to profile.
    """
    if request.method == "GET":
        return _render_employee_form()

    form = {key: value for key, value in request.form.items()}
    ok, _missing = require_fields(form, ["first_name", "last_name", "email"])
    if not ok or not is_valid_email(form.get("email")):
        return _render_employee_form(error="First Name, Last Name, and a valid Email are required."), 400

    form["role"] = _get_requested_role(form) or ROLE_ITSM_TECH
    try:
        _require_assignable_role(form["role"], [])
    except RoleAssignmentError as exc:
        return _render_employee_form(error=str(exc)), 403
    except ValueError as exc:
        return _render_employee_form(error=str(exc)), 400

    create_login_access = request.form.get("create_login_access") == "on"
    auth_username_override = _clean_form_value(form, "auth_username")

    hr_store = _get_hr_store()
    auth_store = _get_employee_store()

    employees = hr_store.load_all()
    auth_employees = auth_store.load_all()
    new_record, employee_id = _build_employee_record(form, employees)
    # If an initial worknote was provided on creation, append it to the record.
    initial_note = _clean_form_value(form, "hr_worknotes")
    if initial_note:
        new_record.setdefault("hr_worknotes", [])
        new_record["hr_worknotes"].append({
            "created_by": resolve_preferred_name(session.get("technician")) or "unknown",
            "date": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
            "note": initial_note,
        })
    temporary_password = None
    auth_record = None

    if create_login_access:
        try:
            auth_record, temporary_password = _provision_employee_login_access(
                new_record,
                auth_employees,
                auth_username_override,)
        except ValueError as exc:
            return _render_employee_form(error=str(exc)), 400
    else:
        new_record["access"]["login_enabled"] = False
        new_record["access"]["provisioning_status"] = "disabled"

    # Persist
    employees.append(new_record)
    _append_initial_compensation_history(new_record, form, new_record["created"])
    hr_store.save_all(employees)

    if auth_record is not None:
        try:
            auth_employees.append(auth_record)
            auth_store.save_all(auth_employees)
            new_record["access"]["provisioning_status"] = "complete"
            hr_store.save_all(employees)
        except Exception:
            logger.exception("HR MODULE - Login provisioning failed; rolling back HR record.")
            employees = [employee for employee in employees if employee.get("uuid") != new_record["uuid"]]
            hr_store.save_all(employees)
            return _render_employee_form(error="The employee was not created because login provisioning failed."), 500

    _notify_after_request(new_record)

    if temporary_password is not None:
        flash(f"Temporary password: {temporary_password}", "success")
    else:
        flash(f"Employee {employee_id} created.", "success")

    return _render_employee_profile(new_record)

@hr_module_bp.route("/export/csv", methods=["GET"])
@role_required(ROLE_HR_TECH)
def export_employees_csv():
    """Export all employee records to a timestamped CSV file."""
    employees = load_hr_employees()
    timestamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    filename = f"employees_{timestamp}.csv"

    fieldnames = [
        "employee_id",
        "uuid",
        "first_name",
        "last_name",
        "preferred_name",
        "email",
        "phone",
        "timezone",
        "created",
        "updated",
    ]

    for employee in employees:
        for key, value in employee.items():
            if isinstance(value, dict):
                for nested_key in value.keys():
                    nested_name = f"{key}.{nested_key}"
                    if nested_name not in fieldnames:
                        fieldnames.append(nested_name)
            elif key not in fieldnames:
                fieldnames.append(key)

    output = io.StringIO()
    writer = csv.DictWriter(output, fieldnames=fieldnames)
    writer.writeheader()

    for employee in employees:
        row = {}
        for key, value in employee.items():
            if isinstance(value, dict):
                for nested_key, nested_value in value.items():
                    row[f"{key}.{nested_key}"] = _serialize_employee_value(nested_value)
            else:
                row[key] = _serialize_employee_value(value)
        writer.writerow({field: row.get(field, "") for field in fieldnames})

    output.seek(0)
    logger.info(
        "HR MODULE - Exported %s employee records to CSV actor=%s",
        len(employees),
        pseudonymize_actor(resolve_preferred_name(session.get("technician"))),
    )

    return Response(
        output.getvalue(),
        mimetype="text/csv",
        headers={"Content-Disposition": f"attachment; filename={filename}"},
    )
