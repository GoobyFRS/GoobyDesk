#!/usr/bin/env python3
# Local module for Chat Platform webhook notifications.
__all__ = [
    "notify_ticket_event",
    "send_ticket_notifications",
    "notify_employee_created",
    "send_employee_notifications",
    "notify_change_event",
    "send_change_notifications",
    "send_webhook",
    "log_notification_results",
]

import logging
import os
import re
from urllib.parse import urlsplit

import requests

from local_handlers.local_config_loader import get_loaded_config

# Change statuses that send an alert, with their alert titles.
CHANGE_ALERT_TITLES = {
    "submitted": "Change Submitted for Approval",
    "approved": "Change Approved",
}

DISCORD_RED = 0xFF0000
DISCORD_ORANGE = 0xFFA500
DISCORD_YELLOW = 0xFFFF00
DISCORD_GREEN = 0x00FF00
DISCORD_BLUE = 0x58B9FF
DISCORD_TICKET_COLORS = {
    "open": DISCORD_RED,
    "in-progress": DISCORD_YELLOW,
    "closed": DISCORD_GREEN,
}
DISCORD_CHANGE_COLORS = {
    "submitted": DISCORD_ORANGE,
    "approved": DISCORD_BLUE,
}

NTFY_DEFAULT_SERVER = "https://ntfy.sh"
NTFY_DEFAULT_PRIORITY = 3
NTFY_TOPIC_PATTERN = re.compile(r"[A-Za-z0-9_-]{1,64}")
NTFY_MAX_MESSAGE_LENGTH = 1000  # ntfy turns messages over 4096 bytes into attachments.


def _get_app_config():
    """Return the loaded application configuration."""
    config = get_loaded_config()
    return config if isinstance(config, dict) else {}


def _get_webhook_config():
    """Return the canonical and legacy webhook configuration layout."""
    config = _get_app_config()
    nested_config = config.get("webhooks", {})
    return nested_config if isinstance(nested_config, dict) else {}


def _get_service_config(service_name: str) -> dict:
    """Return nested service configuration, with legacy top-level fallback."""
    normalized_name = service_name.lower()
    app_config = _get_app_config()
    nested_config = _get_webhook_config()

    if normalized_name in nested_config:
        service_config = nested_config.get(normalized_name, {})
        return service_config if isinstance(service_config, dict) else {}

    legacy_config = app_config.get(normalized_name, {})
    return legacy_config if isinstance(legacy_config, dict) else {}


def is_enabled(service_name: str) -> bool:
    """Return whether a chat webhook service is enabled."""
    service_config = _get_service_config(service_name)
    enabled_value = service_config.get("enabled", False)
    if isinstance(enabled_value, str):
        return enabled_value.strip().lower() == "true"
    return enabled_value is True


def get_webhook_urls():
    """Load configured Discord, Slack, and Teams webhook URLs."""
    discord_config = _get_service_config("discord")
    slack_config = _get_service_config("slack")
    teams_config = _get_service_config("teams365")

    discord_url = discord_config.get("webhook_url")
    slack_url = slack_config.get("webhook_url")
    teams_url = teams_config.get("webhook_url")

    discord_url = discord_url.strip() if isinstance(discord_url, str) else discord_url
    slack_url = slack_url.strip() if isinstance(slack_url, str) else slack_url
    teams_url = teams_url.strip() if isinstance(teams_url, str) else teams_url

    discord_url = discord_url or None
    slack_url = slack_url or None
    teams_url = teams_url or None

    return discord_url, slack_url, teams_url


def notify_ticket_event(ticket_number: str, ticket_subject: str, ticket_status: str):
    """Send a ticket event to each enabled chat webhook service."""

    results = {}

    if is_enabled("discord"):
        results["discord"] = send_discord_notification(ticket_number, ticket_subject, ticket_status)
    else:
        logging.debug("WEBHOOK HANDLER - Discord disabled; skipping.")

    if is_enabled("slack"):
        results["slack"] = send_slack_notification(ticket_number, ticket_subject, ticket_status)
    else:
        logging.debug("WEBHOOK HANDLER - Slack disabled; skipping.")

    if is_enabled("teams365"):
        results["teams365"] = send_teams365_notification(ticket_number, ticket_subject, ticket_status)
    else:
        logging.debug("WEBHOOK HANDLER - Teams365 disabled; skipping.")

    if is_enabled("ntfy"):
        results["ntfy"] = send_ntfy_notification(ticket_number, ticket_subject, ticket_status)
    else:
        logging.debug("WEBHOOK HANDLER - ntfy disabled; skipping.")

    return results


def send_ticket_notifications(ticket_number: str, ticket_subject: str, ticket_status: str) -> None:
    """Notify every enabled service about a ticket and log the results.

    Never raises, so a notification problem cannot fail the caller's request.
    """
    try:
        results = notify_ticket_event(ticket_number, ticket_subject, ticket_status)
        log_notification_results(ticket_number, results)
    except Exception:
        logging.exception("WEBHOOK HANDLER - Failed to send notifications for ticket %s", ticket_number)


def notify_employee_created(employee_id: str, job_title: str, department: str) -> dict[str, bool]:
    """Send a new employee alert to each enabled chat webhook service.

    Args:
        employee_id: Human-readable ID, such as EMP-2026-0001.
        job_title: Job title, which may be empty.
        department: Department name, which may be empty.

    Returns:
        Delivery success keyed by service name, for enabled services only.
    """
    return _send_alert(
        f"New Employee: {employee_id}",
        f"Title: {job_title or 'Not set'} - Department: {department or 'Not set'}",
        DISCORD_RED,
    )


def _send_alert(title: str, message: str, discord_color: int) -> dict[str, bool]:
    """Send a titled message to each enabled chat webhook service.

    Args:
        title: Alert title.
        message: Alert text.
        discord_color: Color of the bar beside the Discord message.

    Returns:
        Delivery success keyed by service name, for enabled services only.
    """
    discord_url, slack_url, teams_url = get_webhook_urls()

    results = {}
    if is_enabled("discord"):
        payload = {
            "username": "GoobyDesk",
            "embeds": [{"title": title, "description": message, "color": discord_color}],
        }
        results["discord"] = send_webhook(discord_url, payload, "Discord")
    if is_enabled("slack"):
        payload = {
            "username": "GoobyDesk",
            "attachments": [{"title": title, "text": message, "color": "#58B9FF"}],
        }
        results["slack"] = send_webhook(slack_url, payload, "Slack")
    if is_enabled("teams365"):
        payload = {
            "@type": "MessageCard",
            "@context": "https://schema.org/extensions",
            "summary": title,
            "themeColor": "58B9FF",
            "title": title,
            "text": message,
        }
        results["teams365"] = send_webhook(teams_url, payload, "Teams365")
    if is_enabled("ntfy"):
        results["ntfy"] = _send_ntfy_message(title, message)
    return results


def send_employee_notifications(employee_id: str, job_title: str, department: str) -> None:
    """Notify every enabled service about a new employee and log the results.

    Never raises, so a notification problem cannot fail the caller's request.

    Args:
        employee_id: Human-readable ID, such as EMP-2026-0001.
        job_title: Job title, which may be empty.
        department: Department name, which may be empty.
    """
    try:
        results = notify_employee_created(employee_id, job_title, department)
        log_notification_results(employee_id, results, record_type="employee")
    except Exception:
        logging.exception("WEBHOOK HANDLER - Failed to send notifications for employee %s", employee_id)


def notify_change_event(change: dict) -> dict[str, bool]:
    """Send a change alert to each enabled chat webhook service.

    Args:
        change: Change record whose status is in CHANGE_ALERT_TITLES.

    Returns:
        Delivery success keyed by service name, for enabled services only.

    Raises:
        KeyError: The change has no number or its status has no alert.
    """
    title = f"{CHANGE_ALERT_TITLES[change['change_status']]}: {change['change_number']}"
    message = (
        f"{change.get('change_short_description') or 'No description'}"
        f" - Risk: {change.get('change_risk') or 'Not set'}"
    )
    if change.get("is_emergency"):
        message = f"EMERGENCY - {message}"
    return _send_alert(title, message, DISCORD_CHANGE_COLORS[change["change_status"]])


def send_change_notifications(change: dict) -> None:
    """Notify every enabled service about a change and log the results.

    Never raises, so a notification problem cannot fail the caller's request.

    Args:
        change: Change record whose status is in CHANGE_ALERT_TITLES.
    """
    change_number = change.get("change_number")
    try:
        results = notify_change_event(change)
        log_notification_results(change_number, results, record_type="change")
    except Exception:
        logging.exception("WEBHOOK HANDLER - Failed to send notifications for change %s", change_number)


def log_notification_results(record_id: str, results: dict, record_type: str = "ticket") -> None:
    """Log accurate aggregate results for chat webhook delivery.

    Args:
        record_id: Ticket number, employee ID, or change number.
        results: Delivery success keyed by service name.
        record_type: Record label used in the log messages.
    """
    if not results:
        logging.info(
            "No chat webhook notifications enabled for %s %s.",
            record_type,
            record_id,
        )
        return

    service_names = {
        "discord": "Discord",
        "slack": "Slack",
        "teams365": "Teams365",
    }
    successful_services = [
        service_names.get(service_name, service_name)
        for service_name, was_successful in results.items()
        if was_successful
    ]
    failed_services = [
        service_names.get(service_name, service_name)
        for service_name, was_successful in results.items()
        if not was_successful
    ]

    if successful_services:
        logging.info(
            "Webhook notifications sent successfully for %s %s: %s",
            record_type,
            record_id,
            ", ".join(successful_services),
        )
    if failed_services:
        logging.error(
            "Webhook notifications failed for %s %s: %s",
            record_type,
            record_id,
            ", ".join(failed_services),
        )


def send_webhook(url, payload, service_name, headers=None, allow_redirects=True):
    """Send an HTTP POST payload to an enabled chat webhook.

    Args:
        url: Destination URL.
        payload: JSON-serializable request body.
        service_name: Service label, which is also its configuration key.
        headers: Optional extra request headers.
        allow_redirects: Follow redirects when True; otherwise a redirect is
            a delivery failure.

    Returns:
        True when the service accepted the request; otherwise False.
    """
    enabled_service_key = service_name.lower()

    if not is_enabled(enabled_service_key):
        logging.info(f"WEBHOOK HANDLER - {service_name} disabled. Skipping.")
        return False

    if not url:
        logging.warning(f"WEBHOOK HANDLER - {service_name} webhook URL missing in configuration.yml")
        return False

    try:
        response = requests.post(
            url,
            json=payload,
            headers=headers,
            timeout=5,
            allow_redirects=allow_redirects,
        )
        response.raise_for_status()
        if not allow_redirects and response.is_redirect:
            logging.error(f"WEBHOOK HANDLER - {service_name} redirected the request; check its configured URL.")
            return False
        logging.info(f"WEBHOOK HANDLER - Successfully sent notification to {service_name}.")
        return True

    except requests.exceptions.Timeout:
        logging.error(f"WEBHOOK HANDLER - {service_name} request timed out.")
    except requests.exceptions.ConnectionError:
        logging.error(f"WEBHOOK HANDLER - Failed to connect to {service_name}.")
    except requests.exceptions.HTTPError as error:
        status_code = getattr(error.response, "status_code", None)
        if status_code is None:
            logging.error(f"WEBHOOK HANDLER - {service_name} returned an HTTP error.")
        else:
            logging.error(
                f"WEBHOOK HANDLER - {service_name} returned HTTP status {status_code}.",
            )
    except requests.exceptions.RequestException:
        logging.error(f"WEBHOOK HANDLER - {service_name} returned an unexpected request error.")

    return False


def send_discord_notification(ticket_number, ticket_subject, ticket_status):
    """Send a Discord ticket notification."""
    discord_url, _slack_url, _teams_url = get_webhook_urls()
    new_ticket_status = ticket_status.lower() == "open"
    title = (
        f"New Ticket: {ticket_number} - Subject: {ticket_subject}"
        if new_ticket_status
        else f"Ticket: {ticket_number} updated — Status: {ticket_status}"
    )
    payload = {
        "username": "GoobyDesk",
        "embeds": [
            {
                "title": title,
                "color": DISCORD_TICKET_COLORS.get(ticket_status.lower(), DISCORD_YELLOW),
            }
        ],
    }

    return send_webhook(discord_url, payload, "Discord")


def send_slack_notification(ticket_number, ticket_subject, ticket_status):
    """Send a Slack ticket notification."""
    _discord_url, slack_url, _teams_url = get_webhook_urls()

    ticket_status_new = ticket_status.lower() == "open"
    title = (
        f"New Ticket: {ticket_number} - Subject: {ticket_subject}"
        if ticket_status_new
        else f"Ticket: {ticket_number} updated — Status: {ticket_status}"
    )
    payload = {
        "username": "GoobyDesk",
        "attachments": [
            {
                "title": title,
                "color": "#58B9FF" if ticket_status_new else "#FFFF00",
            }
        ],
    }

    return send_webhook(slack_url, payload, "Slack")


def send_teams365_notification(ticket_number, ticket_subject, ticket_status):
    """Send a Microsoft Teams ticket notification."""
    _discord_url, _slack_url, teams_url = get_webhook_urls()

    is_new_ticket = ticket_status.lower() == "open"

    title = (
        f"New Ticket Created"
        if is_new_ticket
        else f"Ticket Updated"
    )

    payload = {
        "@type": "MessageCard",
        "@context": "https://schema.org/extensions",
        "summary": f"GoobyDesk Ticket {ticket_number}",
        "themeColor": "58B9FF" if is_new_ticket else "FFFF00",
        "title": title,
        "sections": [
            {
                "facts": [
                    {"name": "Ticket Number", "value": ticket_number},
                    {"name": "Subject", "value": ticket_subject},
                    {"name": "Status", "value": ticket_status},
                ],
                "markdown": True,
            }
        ],
    }

    return send_webhook(teams_url, payload, "Teams365")


def _get_ntfy_settings() -> tuple[str, str, int] | None:
    """Return the validated ntfy server URL, topic, and priority.

    Problems are logged without their values, since a topic name works like a
    password on a public server.

    Returns:
        The settings, or None when the configuration is invalid.
    """
    config = _get_service_config("ntfy")
    server_url = str(config.get("server_url") or NTFY_DEFAULT_SERVER).strip()
    topic = str(config.get("topic") or "").strip()
    priority = config.get("priority", NTFY_DEFAULT_PRIORITY)

    if not _is_server_root_url(server_url):
        logging.error("WEBHOOK HANDLER - ntfy server_url must be an http(s) server address without the topic.")
        return None
    if not NTFY_TOPIC_PATTERN.fullmatch(topic):
        logging.error("WEBHOOK HANDLER - ntfy topic must be 1-64 letters, numbers, underscores, or hyphens.")
        return None
    if type(priority) is not int or not 1 <= priority <= 5:
        logging.error("WEBHOOK HANDLER - ntfy priority must be a whole number from 1 to 5.")
        return None
    return server_url, topic, priority


def _is_server_root_url(url: str) -> bool:
    """Return whether a URL is a plain http(s) server address."""
    try:
        parts = urlsplit(url)
        has_valid_host = bool(parts.hostname) and parts.port != 0
    except ValueError:
        return False
    return (
        parts.scheme in ("http", "https")
        and has_valid_host
        and parts.username is None
        and parts.path in ("", "/")
        and not parts.query
        and not parts.fragment
    )


def send_ntfy_notification(ticket_number: str, ticket_subject: str, ticket_status: str) -> bool:
    """Send an ntfy ticket notification.

    Returns:
        True when ntfy accepted the message; otherwise False.
    """
    is_new_ticket = ticket_status.lower() == "open"
    title = f"New Ticket: {ticket_number}" if is_new_ticket else f"Ticket updated: {ticket_number}"
    message = f"Subject: {ticket_subject}" if is_new_ticket else f"Status: {ticket_status}"
    return _send_ntfy_message(title, message)


def _send_ntfy_message(title: str, message: str) -> bool:
    """Send one message to the configured ntfy topic.

    Returns:
        True when ntfy accepted the message; otherwise False.
    """
    settings = _get_ntfy_settings()
    if settings is None:
        return False
    server_url, topic, priority = settings

    headers = {}
    access_token = os.getenv("NTFY_ACCESS_TOKEN", "").strip()
    if access_token:
        if not re.fullmatch(r"[!-~]+", access_token):
            logging.error("WEBHOOK HANDLER - NTFY_ACCESS_TOKEN contains invalid characters.")
            return False
        headers["Authorization"] = f"Bearer {access_token}"

    payload = {
        "topic": topic,
        "title": title,
        "message": message[:NTFY_MAX_MESSAGE_LENGTH],
        "priority": priority,
    }
    # A followed redirect would turn the POST into a GET and look like success.
    return send_webhook(server_url, payload, "ntfy", headers=headers, allow_redirects=False)
