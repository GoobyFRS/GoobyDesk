#!/usr/bin/env python3
# Local module for Chat Platform webhook notifications.
__all__ = [
    "notify_ticket_event",
    "send_webhook",
    "log_notification_results",
]

import logging

import requests
from flask import current_app

from local_handlers.local_config_loader import load_core_config


def _get_app_config():
    """Return the loaded application configuration."""
    config = current_app.config.get("LOADED_CONFIG")
    if config is None:
        config = load_core_config()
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

    return results


def log_notification_results(ticket_number: str, results: dict) -> None:
    """Log accurate aggregate results for chat webhook delivery."""
    if not results:
        logging.info(
            "No chat webhook notifications enabled for ticket %s.",
            ticket_number,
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
            "Webhook notifications sent successfully for ticket %s: %s",
            ticket_number,
            ", ".join(successful_services),
        )
    if failed_services:
        logging.error(
            "Webhook notifications failed for ticket %s: %s",
            ticket_number,
            ", ".join(failed_services),
        )


def send_webhook(url, payload, service_name):
    """Send an HTTP POST payload to an enabled chat webhook."""
    enabled_service_key = service_name.lower()

    if not is_enabled(enabled_service_key):
        logging.info(f"WEBHOOK HANDLER - {service_name} disabled. Skipping.")
        return False

    if not url:
        logging.warning(f"WEBHOOK HANDLER - {service_name} webhook URL missing in configuration.yml")
        return False

    try:
        response = requests.post(url, json=payload, timeout=5)
        response.raise_for_status()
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
                "color": 0x58B9FF if new_ticket_status else 0xFFFF00,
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
