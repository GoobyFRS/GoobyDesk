#!/usr/bin/env python3
import csv
import hashlib
import hmac
import io
import logging
import os
import secrets
from datetime import datetime, timezone

from flask import (
    Blueprint,
    Response,
    abort,
    current_app,
    flash,
    redirect,
    render_template,
    request,
    session,
    url_for,
)

from local_handlers.auth_decorators import (
    ROLE_ITSM_TECH,
    get_current_roles,
    get_current_user,
    role_required,
)
from local_handlers.change_workflow import (
    ChangeActor,
    ChangeAuthorizationError,
    ChangeNotFoundError,
    ChangePolicyError,
    ChangeTransitionError,
    ChangeWorkflowError,
    ChangeWorkflowService,
)
from local_handlers.utils import resolve_preferred_name
from storage.changes_store import ChangeManagementStore, ChangesStore

# Blueprint
changes_module_bp = Blueprint("changes_module", __name__, url_prefix="/changes")
logger = logging.getLogger(__name__)

def _get_config():
    """Return loaded app config or fallback loader."""
    cfg = current_app.config.get("LOADED_CONFIG")
    if cfg is None:
        from local_handlers.local_config_loader import load_core_config
        cfg = load_core_config()
    return cfg


def _get_changes_store():
    """Return a ChangesStore instance from loaded config."""
    cfg = _get_config()
    return ChangesStore(cfg["core"]["changes_file"])


def _get_workflow_service():
    """Return a workflow service bound to the loaded runtime config."""
    return ChangeWorkflowService(ChangeManagementStore.from_config(_get_config()))


def _get_actor() -> ChangeActor:
    """Build an actor solely from authenticated session data."""
    return ChangeActor.create(get_current_user() or "", get_current_roles())


def _get_csrf_token() -> str:
    """Return the session CSRF token, creating it when needed."""
    csrf_token = session.get("change_csrf_token")
    if not isinstance(csrf_token, str) or not csrf_token:
        csrf_token = secrets.token_urlsafe(32)
        session["change_csrf_token"] = csrf_token
    return csrf_token


def _validate_csrf() -> None:
    """Abort a POST unless its CSRF token matches the session token."""
    submitted_token = request.form.get("csrf_token", "")
    expected_token = session.get("change_csrf_token", "")
    if not submitted_token or not expected_token:
        abort(403)
    if not hmac.compare_digest(submitted_token, expected_token):
        abort(403)


def load_changes():
    """Return change records sorted by newest first."""
    store = _get_changes_store()
    return sorted(store.load_all(), key=_change_sort_key, reverse=True)


def get_change_by_number(change_number: str) -> dict | None:
    """Return the matching change record or None if it does not exist."""
    return _get_changes_store().get_by_change_number(change_number)


def _change_sort_key(change: dict) -> datetime:
    timestamp = change.get("change_created_timestamp")
    if isinstance(timestamp, str):
        try:
            return datetime.strptime(timestamp, "%Y-%m-%d %H:%M:%S")
        except ValueError:
            return datetime.min
    return datetime.min


def _pseudonymize_actor(name: str) -> str:
    if not name:
        return "actor_unknown"
    salt = os.getenv("LOG_SALT", "")
    short_hash = hashlib.sha256((str(name) + salt).encode()).hexdigest()[:8]
    return f"actor_{short_hash}"


def _parse_datetime_local(value: str) -> str | None:
    """Parse ISO-like local datetime strings to normalized format or None."""
    value = (value or "").strip()
    if not value:
        return None

    try:
        return datetime.fromisoformat(value).strftime("%Y-%m-%d %H:%M:%S")
    except ValueError:
        return None


def _clean_optional_timestamp(form_data, field_name: str) -> str:
    """Normalize an optional timestamp field from form data."""
    raw_value = form_data.get(field_name, "").strip()
    parsed_value = _parse_datetime_local(raw_value)
    return parsed_value or raw_value


def _build_change_record(form_data) -> dict:
    """Build a normalized change record from submitted form data."""
    now = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    requestor = get_current_user() or ""

    # Use store to generate a sequential change number
    store = _get_changes_store()
    change_number = store.next_change_number()

    record = {
        "change_number": change_number,
        "change_short_description": form_data.get(
            "change_short_description",
            "",
        ).strip(),
        "change_description": form_data.get("change_description", "").strip(),
        "change_urgency": form_data.get("change_urgency", "normal").strip(),
        "business_impact": form_data.get("business_impact", "").strip(),
        "technical_impact": form_data.get("technical_impact", "").strip(),
        "implement_plan": form_data.get("implement_plan", "").strip(),
        "test_accept_plan": form_data.get("test_accept_plan", "").strip(),
        "rollback_plan": form_data.get("rollback_plan", "").strip(),
        "communication_plan": form_data.get("communication_plan", "").strip(),
        "escalation_plan": form_data.get("escalation_plan", "").strip(),
        "planned_start_timestamp": _clean_optional_timestamp(
            form_data,
            "planned_start_timestamp",
        ),
        "planned_end_timestamp": _clean_optional_timestamp(
            form_data,
            "planned_end_timestamp",
        ),
        "requestor_id": requestor,
        "requestor_uuid": None,
        "implementor_id": form_data.get("implementor_id", "").strip() or None,
        "implementor_uuid": None,
        "impacted_service_id": (
            form_data.get("impacted_service_id", "").strip() or None
        ),
        "impacted_service_uuid": None,
        "change_created_timestamp": now,
        "change_updated_timestamp": now,
        "change_status": "draft",
        "change_risk": form_data.get("change_risk", "medium").strip().lower(),
        "is_emergency": form_data.get("is_emergency") == "true",
    }

    return record

# Dashboard Route
@changes_module_bp.route("/", methods=["GET"])
@role_required(ROLE_ITSM_TECH)
def changes_home():
    """Render the change dashboard."""
    all_changes = load_changes()
    changes, view, selected_status = _filter_changes_for_dashboard(all_changes)
    status_options = sorted(
        {
            str(change.get("change_status") or "draft")
            for change in all_changes
        }
    )
    summary = {
        "active": sum(
            not _is_terminal_change(change) for change in all_changes
        ),
        "upcoming": len(
            _filter_changes(all_changes, "upcoming", None)
        ),
        "current": len(
            _filter_changes(all_changes, "current", None)
        ),
        "pending_approval": sum(
            change.get("change_status") == "in_review"
            for change in all_changes
        ),
    }
    return render_template(
        "changes/changes_dashboard.html",
        changes=changes,
        summary=summary,
        selected_view=view,
        selected_status=selected_status,
        status_options=status_options,
        loggedInTech=resolve_preferred_name(session.get("technician")),
    )


def _filter_changes_for_dashboard(
    changes: list[dict],
) -> tuple[list[dict], str, str]:
    selected_view = request.args.get("view", "active").strip().lower()
    selected_status = request.args.get("status", "").strip().lower()
    if selected_view not in {"all", "active", "upcoming", "current"}:
        selected_view = "active"
    return (
        _filter_changes(changes, selected_view, selected_status),
        selected_view,
        selected_status,
    )


def _filter_changes(
    changes: list[dict],
    selected_view: str,
    selected_status: str | None,
) -> list[dict]:
    now = datetime.now().astimezone(timezone.utc)
    filtered = []
    for change in changes:
        status = str(change.get("change_status") or "draft").lower()
        if selected_status and status != selected_status:
            continue
        if (
            selected_view in {"active", "upcoming", "current"}
            and _is_terminal_change(change)
        ):
            continue
        start_timestamp = _parse_stored_timestamp(
            change.get("planned_start_timestamp")
        )
        end_timestamp = _parse_stored_timestamp(
            change.get("planned_end_timestamp")
        )
        if selected_view == "upcoming":
            if start_timestamp is None or start_timestamp <= now:
                continue
        if selected_view == "current":
            in_window = (
                start_timestamp is not None
                and end_timestamp is not None
                and start_timestamp <= now <= end_timestamp
            )
            if status != "implementing" and not in_window:
                continue
        filtered.append(change)
    return filtered


def _parse_stored_timestamp(value) -> datetime | None:
    if not isinstance(value, str) or not value:
        return None
    try:
        parsed = datetime.fromisoformat(value)
        if parsed.tzinfo is None:
            local_timezone = datetime.now().astimezone().tzinfo
            return parsed.replace(tzinfo=local_timezone).astimezone(
                timezone.utc
            )
        return parsed.astimezone(timezone.utc)
    except ValueError:
        return None


def _is_terminal_change(change: dict) -> bool:
    status = str(change.get("change_status") or "").strip().lower()
    return status in {
        "closed",
        "cancelled",
        "rejected",
    }

@changes_module_bp.route("/<change_number>", methods=["GET"])
@role_required(ROLE_ITSM_TECH)
def change_detail(change_number: str):
    """Render the change record detail page."""
    return _render_change_detail(change_number)

# Submit New Change Route
@changes_module_bp.route("/submit-new", methods=["GET", "POST"])
@role_required(ROLE_ITSM_TECH)
def submit_new() -> str:
    """Create a new change request."""
    if request.method == "GET":
        return render_template(
            "changes/submit_new.html",
            loggedInTech=resolve_preferred_name(session.get("technician")),
            csrf_token=_get_csrf_token(),
        )

    _validate_csrf()

    required_fields = {
        "change_short_description": "Short description is required.",
        "implement_plan": "Implement plan is required.",
        "test_accept_plan": "Test plan is required.",
        "rollback_plan": "Rollback plan is required.",
        "planned_start_timestamp": "Planned start date/time is required.",
        "planned_end_timestamp": "Planned end date/time is required.",
    }

    errors = []
    for field_name, message in required_fields.items():
        if not request.form.get(field_name, "").strip():
            errors.append(message)

    start_value = request.form.get("planned_start_timestamp", "").strip()
    end_value = request.form.get("planned_end_timestamp", "").strip()
    start_timestamp = _parse_datetime_local(start_value)
    end_timestamp = _parse_datetime_local(end_value)
    if start_value and not start_timestamp:
        errors.append("Planned start date/time must be valid.")
    if end_value and not end_timestamp:
        errors.append("Planned end date/time must be valid.")
    if start_timestamp and end_timestamp and end_timestamp <= start_timestamp:
        errors.append("Planned end date/time must be after the start date/time.")

    if errors:
        return render_template(
            "changes/submit_new.html",error=" ".join(errors),
            loggedInTech=resolve_preferred_name(session.get("technician")),
            form_values=request.form,
            csrf_token=_get_csrf_token(),
        ), 400

    try:
        new_change = _build_change_record(request.form)
        workflow = _get_workflow_service()
        actor = _get_actor()
        workflow.create_draft(new_change, actor)
        workflow.submit(new_change["change_number"], actor)
    except (OSError, ValueError) as exc:
        logger.error("CHANGES MODULE - Storage preflight failed: %s", exc)
        return render_template(
            "changes/submit_new.html",
            error="Change storage is invalid; no record was written.",
            loggedInTech=resolve_preferred_name(session.get("technician")),
            form_values=request.form,
            csrf_token=_get_csrf_token(),
        ), 503
    except ChangeWorkflowError as exc:
        logger.warning(
            "CHANGES MODULE - Creation failed for %s: %s",
            new_change["change_number"],
            exc,
        )
        return render_template(
            "changes/submit_new.html",
            error=str(exc),
            loggedInTech=resolve_preferred_name(session.get("technician")),
            form_values=request.form,
            csrf_token=_get_csrf_token(),
        ), 409
    actor = _pseudonymize_actor(resolve_preferred_name(session.get("technician")))
    logger.info(
        "CHANGES MODULE - Created change %s actor=%s",
        new_change["change_number"],
        actor,
    )
    return redirect(url_for(
        "changes_module.change_detail",
        change_number=new_change["change_number"],
    ))

def _render_change_detail(
    change_number: str,
    workflow_error: str | None = None,
    status_code: int = 200,
):
    """Render a detail page with workflow data needed by the UI."""
    workflow = _get_workflow_service()
    change = workflow.store.changes.get_by_change_number(change_number)
    if change is None:
        return render_template("errors/404.html"), 404
    actor = _get_actor()
    return render_template(
        "changes/change_detail.html",
        change=change,
        approvals=workflow.store.approvals.for_change(change_number),
        audit_events=workflow.store.audit.for_change(change_number),
        audit_integrity=workflow.store.audit.verify_integrity(),
        available_actions=workflow.available_actions(change, actor),
        csrf_token=_get_csrf_token(),
        workflow_error=workflow_error,
        loggedInTech=resolve_preferred_name(session.get("technician")),
    ), status_code


def _run_workflow_action(change_number: str, action: str):
    """Execute one authorized workflow action and render its result."""
    _validate_csrf()
    workflow = _get_workflow_service()
    actor = _get_actor()
    reason = request.form.get("reason", "").strip()
    actions = {
        "submit": lambda: workflow.submit(change_number, actor),
        "begin-review": lambda: workflow.begin_review(change_number, actor),
        "request-changes": lambda: workflow.request_changes(
            change_number,
            actor,
            reason,
        ),
        "approve": lambda: workflow.approve(
            change_number,
            actor,
            reason,
        ),
        "reject": lambda: workflow.reject(change_number, actor, reason),
        "resubmit": lambda: workflow.resubmit(change_number, actor),
        "authorize-emergency": lambda: workflow.authorize_emergency(
            change_number,
            actor,
            reason,
        ),
        "schedule": lambda: workflow.schedule(change_number, actor),
        "start-implementation": lambda: workflow.start_implementation(
            change_number,
            actor,
        ),
        "complete-implementation": lambda: workflow.complete_implementation(
            change_number,
            actor,
        ),
        "rollback": lambda: workflow.rollback(
            change_number,
            actor,
            reason,
        ),
        "close": lambda: workflow.close(change_number, actor, reason),
        "cancel": lambda: workflow.cancel(change_number, actor, reason),
        "edit": lambda: workflow.edit_change(
            change_number,
            actor,
            _workflow_edit_updates(),
        ),
    }
    operation = actions.get(action)
    if operation is None:
        abort(404)

    try:
        updated = operation()
    except (ChangeNotFoundError, ChangeAuthorizationError) as exc:
        status_code = 404 if isinstance(exc, ChangeNotFoundError) else 403
        logger.warning(
            "CHANGES MODULE - Action denied action=%s change=%s actor=%s",
            action,
            change_number,
            _pseudonymize_actor(actor.actor_id),
        )
        return _render_change_detail(change_number, str(exc), status_code)
    except ChangeTransitionError as exc:
        return _render_change_detail(change_number, str(exc), 409)
    except ChangePolicyError as exc:
        logger.error(
            "CHANGES MODULE - Policy failure action=%s change=%s: %s",
            action,
            change_number,
            exc,
        )
        return _render_change_detail(change_number, str(exc), 503)
    except (OSError, ValueError) as exc:
        logger.error(
            "CHANGES MODULE - Storage failure action=%s change=%s: %s",
            action,
            change_number,
            exc,
        )
        return render_template("errors/500.html"), 503
    except ChangeWorkflowError as exc:
        return _render_change_detail(change_number, str(exc), 400)

    logger.info(
        "CHANGES MODULE - Workflow action=%s change=%s actor=%s",
        action,
        change_number,
        _pseudonymize_actor(actor.actor_id),
    )
    flash(
        f"Change {change_number} updated to {updated['change_status']}.",
        "success",
    )
    return redirect(url_for(
        "changes_module.change_detail",
        change_number=change_number,
    ))


def _workflow_edit_updates() -> dict[str, str | bool | None]:
    """Extract only fields the workflow service permits users to edit."""
    editable_fields = {
        "change_short_description",
        "change_description",
        "change_urgency",
        "business_impact",
        "technical_impact",
        "implement_plan",
        "test_accept_plan",
        "rollback_plan",
        "communication_plan",
        "escalation_plan",
        "change_risk",
        "impacted_service_id",
        "is_emergency",
    }
    updates = {}
    for field_name in editable_fields:
        if field_name not in request.form:
            continue
        value = request.form.get(field_name, "").strip()
        if field_name == "is_emergency":
            updates[field_name] = request.form.get(field_name) == "true"
        else:
            updates[field_name] = value or None
    for timestamp_field in (
        "planned_start_timestamp",
        "planned_end_timestamp",
    ):
        if timestamp_field in request.form:
            updates[timestamp_field] = _clean_optional_timestamp(
                request.form,
                timestamp_field,
            )
    return updates


@changes_module_bp.route(
    "/<change_number>/actions/<action>",
    methods=["POST"],
)
@role_required(ROLE_ITSM_TECH)
def perform_workflow_action(change_number: str, action: str):
    """Execute an authenticated change workflow action."""
    return _run_workflow_action(change_number, action)

# Export open change tickets as CSV.
@changes_module_bp.route("/export/csv", methods=["GET"])
@role_required(ROLE_ITSM_TECH)
def export_changes_csv():
    """Export change records as CSV."""
    exported_changes, _, _ = _filter_changes_for_dashboard(load_changes())

    output = io.StringIO()
    writer = csv.writer(output)

    # CSV Header
    writer.writerow([
        "Change Number",
        "Short Description",
        "Status",
        "Requestor",
        "Created",
        "Start",
        "End",
    ])

    for change in exported_changes:
        values = [
            change.get("change_number"),
            change.get("change_short_description"),
            change.get("change_status"),
            change.get("requestor_id"),
            change.get("change_created_timestamp"),
            change.get("planned_start_timestamp"),
            change.get("planned_end_timestamp"),
        ]
        writer.writerow([_safe_csv_value(value) for value in values])

    output.seek(0)

    logger.info(
        "CHANGES MODULE - Exported %s change tickets to CSV",
        len(exported_changes),
    )

    return Response(
        output.getvalue(),
        mimetype="text/csv",
        headers={
            "Content-Disposition": "attachment; filename=changes.csv"
        },
    )


def _safe_csv_value(value) -> str:
    """Return a spreadsheet-safe text value for CSV export."""
    text = "" if value is None else str(value)
    trimmed = text.lstrip("\t\r\n ")
    if trimmed.startswith(("=", "+", "-", "@")):
        return f"'{text}"
    return text
