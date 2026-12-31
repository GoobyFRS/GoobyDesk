#!/usr/bin/env python3
import logging
from flask import Blueprint, render_template, request
from local_handlers.console_nav import build_console_nav
from local_handlers.auth_decorators import ROLE_ITSM_TECH, role_required
from local_handlers.local_config_loader import get_loaded_config
from storage.appid_store import AppIdStore

appid_module_bp = Blueprint('appid_module', __name__, url_prefix='/appid')

logger = logging.getLogger(__name__)


def _load_appids() -> list[dict]:
    """Return application records, or an empty list when no file is configured."""
    appid_file = get_loaded_config()["core"].get("appid_file")
    if not appid_file:
        logger.warning("APPID MODULE - core.appid_file is not configured; showing no records")
        return []
    return AppIdStore(appid_file).load_all()


def _is_retired_appid(record: dict) -> bool:
    """Return whether an application record should be hidden by default."""
    status = str(record.get("app_status") or record.get("status") or "").lower()
    return status in {"retired", "terminated", "decommissioned"}


def _render_not_implemented():
    """Render the placeholder until the AppID record workflows exist."""
    return render_template(
        "under_construction.html", nav=build_console_nav("module:appid")
    )


@appid_module_bp.route("/", methods=["GET"])
@role_required(ROLE_ITSM_TECH)
def appid_dashboard():
    """Render the AppID dashboard."""
    show_all = request.args.get("show_all") == "1"
    appids = _load_appids()
    displayed_appids = appids if show_all else [
        record for record in appids if not _is_retired_appid(record)
    ]
    logger.info(
        "APPID MODULE - Dashboard loaded total_appids=%s visible_appids=%s show_all=%s",
        len(appids),
        len(displayed_appids),
        show_all,
    )
    return render_template(
        "appid/appid_dashboard.html",
        appids=displayed_appids,
        nav=build_console_nav("module:appid"),
        show_all=show_all,
    )


@role_required(ROLE_ITSM_TECH)
def _appid_placeholder(**_route_values: str):
    """Render the under-construction page for unimplemented AppID workflows."""
    return _render_not_implemented()


# (rule, endpoint, methods) for AppID workflows that are not implemented yet.
PLACEHOLDER_ROUTES = (
    ("/submit-new", "submit_new", ["GET", "POST"]),
    ("/<appid_uuid>", "view_appid", ["GET"]),
    ("/<appid_uuid>/edit", "edit_appid", ["GET", "POST"]),
    ("/<appid_uuid>/delete", "delete_appid", ["POST"]),
    ("/export", "export_appids", ["GET"]),
    ("/import", "import_appids", ["GET", "POST"]),
    ("/search", "search_appids", ["GET"]),
    ("/bulk-update", "bulk_update_appids", ["POST"]),
)


def _register_placeholder_routes() -> None:
    """Register every placeholder route on the AppID blueprint."""
    for rule, endpoint, methods in PLACEHOLDER_ROUTES:
        appid_module_bp.add_url_rule(
            rule, endpoint=endpoint, view_func=_appid_placeholder, methods=methods
        )


_register_placeholder_routes()
