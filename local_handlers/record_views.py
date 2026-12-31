#!/usr/bin/env python3
"""Pure filters and display rows for ticket queues and change lists."""
from dataclasses import dataclass
from datetime import datetime, timezone

PRIORITY_RANKS = {"high": 0, "medium": 1, "low": 2, "planning": 3}
UNKNOWN_RANK = len(PRIORITY_RANKS)
PRIORITY_TONES = {"high": "danger", "medium": "warning"}
TICKET_STATUS_TONES = {"open": "success", "in-progress": "accent"}
CHANGE_STATUS_TONES = {
    "submitted": "warning",
    "in_review": "warning",
    "needs_changes": "danger",
    "rejected": "danger",
    "approved": "success",
    "scheduled": "success",
    "implementing": "info",
    "implemented": "success",
    "rolled_back": "danger",
    "closed": "accent",
}
SERVICE_STATUS_TONES = {
    "operational": "success",
    "provisioned": "success",
    "active": "success",
    "degraded": "warning",
    "degradation": "warning",
    "maintenance": "warning",
    "maint": "warning",
    "outage": "danger",
    "terminated": "danger",
    "retired": "danger",
    "failed": "danger",
    "failure": "danger",
    "error": "danger",
    "provisioning": "info",
    "provision_in_progress": "info",
    "in_progress": "info",
    "inprogress": "info",
}
CHANGE_VIEWS = ("active", "current", "upcoming", "all")
TERMINAL_CHANGE_STATUSES = {"closed", "cancelled", "rejected"}
CHANGE_STAGES = (
    "draft",
    "submitted",
    "in_review",
    "approved",
    "scheduled",
    "implementing",
    "implemented",
    "closed",
)
# Statuses outside the normal path, placed at the stage they branch from.
BRANCH_STAGES = {
    "needs_changes": "in_review",
    "rejected": "in_review",
    "rolled_back": "implementing",
}
UNSCHEDULED_SORT_VALUE = "9999"


@dataclass(frozen=True)
class TicketRow:
    """One ticket, normalized for the queue table."""

    number: str
    subject: str
    requestor: str
    request_type: str
    impact: str
    impact_rank: int
    urgency: str
    urgency_rank: int
    urgency_tone: str
    status: str
    status_tone: str
    assignee: str
    opened: str


@dataclass(frozen=True)
class ServiceRow:
    """One service, normalized for the ServiceID list."""

    uuid: str
    service_id: str
    name: str
    type_label: str
    health_label: str
    health_tone: str
    provisioning_label: str
    provisioning_tone: str
    customer_id: str


@dataclass(frozen=True)
class ChangeRow:
    """One change, normalized for the change table and preview."""

    number: str
    title: str
    status: str
    status_label: str
    status_tone: str
    risk: str
    risk_rank: int
    risk_tone: str
    is_emergency: bool
    window_start: str
    window_end: str
    window_sort: str
    implementor: str
    requestor: str


@dataclass(frozen=True)
class ChangeStage:
    """One step of the change workflow, relative to a change's status."""

    label: str
    state: str


def filter_by_queue(tickets: list[dict], queue_name: str) -> list[dict]:
    """Return open tickets belonging to the given queue."""
    return [
        ticket
        for ticket in tickets
        if (ticket.get("ticket_queue") or "support").lower() == queue_name
        and not _is_closed_ticket(ticket)
    ]


def filter_by_assignee(tickets: list[dict], username: str | None) -> list[dict]:
    """Return open tickets assigned to a technician, ignoring case."""
    expected = str(username or "").casefold()
    return [
        ticket
        for ticket in tickets
        if str(ticket.get("assigned_to") or "").casefold() == expected
        and not _is_closed_ticket(ticket)
    ]


def filter_changes(
    changes: list[dict],
    selected_view: str,
    selected_status: str | None = None,
) -> list[dict]:
    """Return changes in a dashboard view, optionally limited to one status."""
    now = datetime.now(timezone.utc)
    return [
        change
        for change in changes
        if (not selected_status or _change_status(change) == selected_status)
        and _is_in_view(change, selected_view, now)
    ]


def parse_stored_timestamp(value: object) -> datetime | None:
    """Parse a stored timestamp to UTC, treating naive values as local time."""
    if not isinstance(value, str) or not value:
        return None
    try:
        return datetime.fromisoformat(value).astimezone(timezone.utc)
    except (ValueError, OverflowError, OSError):
        return None


def build_ticket_row(ticket: dict) -> TicketRow:
    """Return display values for a ticket, tolerating missing legacy fields."""
    impact = _text(ticket.get("ticket_impact")).lower()
    urgency = _text(ticket.get("ticket_urgency")).lower()
    status = _text(ticket.get("ticket_status")) or "Open"
    return TicketRow(
        number=_text(ticket.get("ticket_number")),
        subject=_text(ticket.get("ticket_subject")) or "(No Subject)",
        requestor=_text(ticket.get("requestor_name")) or "Unknown",
        request_type=_text(ticket.get("request_type")) or "Not set",
        impact=_label(impact) or "Not set",
        impact_rank=PRIORITY_RANKS.get(impact, UNKNOWN_RANK),
        urgency=_label(urgency) or "Not set",
        urgency_rank=PRIORITY_RANKS.get(urgency, UNKNOWN_RANK),
        urgency_tone=PRIORITY_TONES.get(urgency, "muted"),
        status=status[:1].upper() + status[1:],
        status_tone=TICKET_STATUS_TONES.get(status.lower(), "muted"),
        assignee=_text(ticket.get("assigned_to")),
        opened=_text(
            ticket.get("submission_date") or ticket.get("ticket_submission_date")
        ),
    )


def service_status_tone(value: object) -> str:
    """Return the tone name for a service health or provisioning status.

    Args:
        value: Stored status text; case, spaces and hyphens are ignored.

    Returns:
        ``success``, ``info``, ``warning``, ``danger`` or ``muted`` for
        anything not recognized.
    """
    key = _text(value).lower().replace("-", "_").replace(" ", "_")
    return SERVICE_STATUS_TONES.get(key, "muted")


def build_service_row(service: dict) -> ServiceRow:
    """Return display values for a service, tolerating missing fields."""
    health = _text(service.get("service_status")) or "unknown"
    provisioning = _text(service.get("provisioning_status")) or "unknown"
    return ServiceRow(
        uuid=_text(service.get("uuid")),
        service_id=_text(
            service.get("service_id") or service.get("app_id") or service.get("id")
        )
        or "N/A",
        name=_text(service.get("service_name")) or "—",
        type_label=_title(service.get("service_type")) or "—",
        health_label=_title(health),
        health_tone=service_status_tone(health),
        provisioning_label=_title(provisioning),
        provisioning_tone=service_status_tone(provisioning),
        customer_id=_text(service.get("customer_id")) or "—",
    )


def build_change_row(change: dict) -> ChangeRow:
    """Return display values for a change, tolerating missing legacy fields."""
    status = _change_status(change)
    risk = _text(change.get("change_risk")).lower() or "medium"
    start = parse_stored_timestamp(change.get("planned_start_timestamp"))
    end = parse_stored_timestamp(change.get("planned_end_timestamp"))
    return ChangeRow(
        number=_text(change.get("change_number")),
        title=_text(change.get("change_short_description")) or "(No description)",
        status=status,
        status_label=_label(status),
        status_tone=CHANGE_STATUS_TONES.get(status, "muted"),
        risk=_label(risk),
        risk_rank=PRIORITY_RANKS.get(risk, UNKNOWN_RANK),
        risk_tone=PRIORITY_TONES.get(risk, "muted"),
        is_emergency=bool(change.get("is_emergency")),
        window_start=_local_time(start),
        window_end=_local_time(end),
        window_sort=start.isoformat() if start else UNSCHEDULED_SORT_VALUE,
        implementor=_text(change.get("implementor_id")),
        requestor=_text(change.get("requestor_id")) or "Unknown",
    )


def build_change_stages(status: str) -> list[ChangeStage]:
    """Return workflow stages marked done, current, or pending for a status."""
    current_stage = BRANCH_STAGES.get(status, status)
    if current_stage not in CHANGE_STAGES:
        return [ChangeStage(_label(stage), "pending") for stage in CHANGE_STAGES]
    current_index = CHANGE_STAGES.index(current_stage)
    stages = []
    for index, stage in enumerate(CHANGE_STAGES):
        state = "pending"
        if index < current_index:
            state = "done"
        elif index == current_index:
            state = "current"
        stages.append(ChangeStage(_label(stage), state))
    return stages


def _is_in_view(change: dict, selected_view: str, now: datetime) -> bool:
    if selected_view == "all":
        return True
    status = _change_status(change)
    if status in TERMINAL_CHANGE_STATUSES:
        return False
    start = parse_stored_timestamp(change.get("planned_start_timestamp"))
    end = parse_stored_timestamp(change.get("planned_end_timestamp"))
    if selected_view == "upcoming":
        return start is not None and start > now
    if selected_view == "current":
        in_window = start is not None and end is not None and start <= now <= end
        return status == "implementing" or in_window
    return True


def _is_closed_ticket(ticket: dict) -> bool:
    return _text(ticket.get("ticket_status")).lower() == "closed"


def _change_status(change: dict) -> str:
    return _text(change.get("change_status")).lower() or "draft"


def _text(value: object) -> str:
    return "" if value is None else str(value).strip()


def _title(value: object) -> str:
    return _text(value).replace("_", " ").title()


def _label(value: str) -> str:
    return value.replace("_", " ").capitalize()


def _local_time(value: datetime | None) -> str:
    return value.astimezone().strftime("%Y-%m-%d %H:%M") if value else ""
