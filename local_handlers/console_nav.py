#!/usr/bin/env python3
"""Navigation data for the technician console layout."""
import logging
from collections.abc import Callable
from dataclasses import dataclass

from flask import url_for

from local_handlers.auth_decorators import (
    ROLE_HR_TECH,
    ROLE_ITSM_TECH,
    get_current_roles,
    get_current_user,
    roles_satisfy,
)
from local_handlers.local_config_loader import get_loaded_config
from local_handlers.record_views import (
    CHANGE_VIEWS,
    filter_by_assignee,
    filter_by_queue,
    filter_changes,
)
from local_handlers.utils import resolve_preferred_name
from storage.changes_store import ChangesStore
from storage.ticket_store import TicketStore

logger = logging.getLogger(__name__)

QUEUE_NAMES = ("support", "escalation", "billing")
MODULES = (
    ("CRM", "crm_module.crm_dashboard", ROLE_ITSM_TECH),
    ("HR", "hr_module.hr_dashboard", ROLE_HR_TECH),
    ("ServiceID", "serviceid_module.serviceid_dashboard", ROLE_ITSM_TECH),
    ("AppID", "appid_module.appid_dashboard", ROLE_ITSM_TECH),
    ("Reports", "reports_module.reports_home", "*"),
)


@dataclass(frozen=True)
class NavLink:
    """One console menu link. A count of None means it is unavailable."""

    label: str
    url: str
    is_active: bool = False
    count: int | None = None


@dataclass(frozen=True)
class ConsoleNav:
    """Everything the console layout needs to draw its header and menu."""

    technician: str
    tickets: list[NavLink]
    changes: list[NavLink]
    modules: list[NavLink]


def build_console_nav(
    active: str,
    tickets: list[dict] | None = None,
    changes: list[dict] | None = None,
) -> ConsoleNav:
    """Build the console menu for the signed-in technician.

    Args:
        active: Current page key, e.g. ``queue:support`` or ``changes:active``.
        tickets: All tickets, when the route has already loaded them.
        changes: All changes, when the route has already loaded them.

    Returns:
        Menu links with live counts, limited to modules the user can open.
    """
    if tickets is None:
        tickets = _load_records("tickets_file", TicketStore)
    if changes is None:
        changes = _load_records("changes_file", ChangesStore)
    username = get_current_user()
    roles = get_current_roles()
    return ConsoleNav(
        technician=resolve_preferred_name(username or ""),
        tickets=_ticket_links(active, tickets, username),
        changes=_change_links(active, changes),
        modules=[
            NavLink(label, url_for(endpoint))
            for label, endpoint, required_role in MODULES
            if roles_satisfy(roles, (required_role,))
        ],
    )


def _load_records(
    config_key: str,
    store_factory: Callable[[str], TicketStore | ChangesStore],
) -> list[dict] | None:
    """Load records for menu counts; a failure must not break the page."""
    path = get_loaded_config().get("core", {}).get(config_key)
    if not path:
        return None
    try:
        return store_factory(path).load_all()
    except (OSError, ValueError) as exc:
        logger.warning("CONSOLE NAV - Counts unavailable for %s: %s", config_key, exc)
        return None


def _ticket_links(
    active: str,
    tickets: list[dict] | None,
    username: str | None,
) -> list[NavLink]:
    known = tickets is not None
    links = [
        NavLink(
            "My tickets",
            url_for("itsm.dashboard"),
            active == "queue:mine",
            len(filter_by_assignee(tickets, username)) if known else None,
        )
    ]
    for queue_name in QUEUE_NAMES:
        links.append(
            NavLink(
                queue_name.capitalize(),
                url_for(f"itsm.queue_{queue_name}"),
                active == f"queue:{queue_name}",
                len(filter_by_queue(tickets, queue_name)) if known else None,
            )
        )
    return links


def _change_links(active: str, changes: list[dict] | None) -> list[NavLink]:
    return [
        NavLink(
            view.capitalize(),
            url_for("changes_module.changes_home", view=view),
            active == f"changes:{view}",
            len(filter_changes(changes, view)) if changes is not None else None,
        )
        for view in CHANGE_VIEWS
    ]
