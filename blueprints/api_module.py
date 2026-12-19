#!/usr/bin/env python3
import json
import logging
import hashlib
import hmac
import uuid
import os

from datetime import datetime
from flask import Blueprint, request, jsonify

import local_handlers.local_webhook_handler as local_webhook_handler
from flask import current_app
from storage.ticket_store import TicketStore

api_module_bp = Blueprint('api_module', __name__, url_prefix='/api')
logger = logging.getLogger(__name__)

def _opaque_id(value: str, prefix: str = "id") -> str:
    """Return a short opaque id for a value (redacts raw data in logs)."""
    if not value:
        return f"{prefix}_unknown"
    salt = os.getenv("LOG_SALT", "")
    short_hash = hashlib.sha256((str(value) + salt).encode()).hexdigest()[:8]
    return f"{prefix}_{short_hash}"

def _get_config():
    """Return loaded app config or fallback loader."""
    cfg = current_app.config.get("LOADED_CONFIG")
    if cfg is None:
        from local_handlers.local_config_loader import load_core_config
        cfg = load_core_config()
    return cfg

def _get_ticket_store():
    """Return a TicketStore instance from loaded config."""
    cfg = _get_config()
    return TicketStore(cfg["core"]["tickets_file"])

def _tailscale_signature_is_valid(raw_body: bytes, header_value: str | None) -> bool:
    """Verify a Tailscale webhook HMAC-SHA256 signature.

    Args:
        raw_body: Exact decoded request body bytes.
        header_value: Value of the Tailscale-Webhook-Signature header.

    Returns:
        True when the signature is present and valid; otherwise False.
    """
    webhook_secret = os.getenv("TAILSCALE_WEBHOOK_KEY")
    if not webhook_secret or not header_value:
        return False

    header_values = {}
    for component in header_value.split(","):
        key, separator, value = component.strip().partition("=")
        if separator:
            header_values[key] = value

    timestamp = header_values.get("t")
    provided_signature = header_values.get("v1")
    if not timestamp or not provided_signature:
        return False

    string_to_sign = timestamp.encode("utf-8") + b"." + raw_body
    expected_signature = hmac.new(
        webhook_secret.encode("utf-8"),
        string_to_sign,
        hashlib.sha256,
    ).hexdigest()
    return hmac.compare_digest(provided_signature, expected_signature)

def _bearer_secret_is_valid(environment_key: str) -> bool:
    """Check the request's bearer token against a secret from the environment.

    Args:
        environment_key: Name of the environment variable holding the secret.

    Returns:
        True when the secret is configured and the request presents it.
    """
    expected_secret = os.getenv(environment_key, "").strip()
    scheme, _, provided_secret = request.headers.get("Authorization", "").partition(" ")
    if not expected_secret or scheme.lower() != "bearer":
        return False
    return hmac.compare_digest(
        provided_secret.strip().encode("utf-8"),
        expected_secret.encode("utf-8"),
    )

# Status Endpoint at /api/status
@api_module_bp.route("/status", methods=["GET"])
def api_status():
    """Return a simple API status payload."""
    return jsonify({
        "is_GoobyDesk": True,
        "installed": True,
        "edition": "community",
        "license_key": None
    }), 200

@api_module_bp.route("/tailscale", methods=["POST"])
def tailscale_webhook():
    """Ingest Tailscale webhook and create a support ticket."""
    try:
        raw_body = request.get_data(cache=True)
        signature_header = request.headers.get("Tailscale-Webhook-Signature")
        if not _tailscale_signature_is_valid(raw_body, signature_header):
            logger.warning("API INGEST - Tailscale webhook rejected: missing or invalid signature.")
            return jsonify({"error": "Unauthorized"}), 401

        payload = request.get_json(silent=True)
        if not payload:
            logger.warning("API INGEST - Tailscale webhook sent an empty payload.")
            return jsonify({"error": "Empty payload"}), 400

        # Avoid logging raw webhook payloads; keep full body only in ticket message.
        formatted_ts_webhook_body = json.dumps(payload, indent=4)

        requestor_name = "Tailscale"
        cfg = _get_config()
        requestor_email = cfg.get("email", {}).get("tailscale_notify_email")
        ticket_subject = "Tailscale Notification"
        ticket_body = formatted_ts_webhook_body
        ticket_impact = "Medium"
        ticket_urgency = "Medium"
        request_type = "Change"

        ticket_fields = {
            "requestor_name": requestor_name,
            "requestor_email": requestor_email,
            "ticket_subject": ticket_subject,
            "ticket_body": ticket_body,
            "request_type": request_type,
            "ticket_impact": ticket_impact,
            "ticket_urgency": ticket_urgency,
            "ticket_status": "Open",
            "submission_date": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
            "ticket_notes": []
        }

        new_ticket = _get_ticket_store().create(
            lambda new_number: {"ticket_number": new_number, **ticket_fields}
        )
        ticket_number = new_ticket["ticket_number"]
        logger.info("API INGEST - Tailscale Notification created; ticket_number=%s", ticket_number)

        try:
            notification_results = local_webhook_handler.notify_ticket_event(
                ticket_number=ticket_number,
                ticket_status="Open",
                ticket_subject=ticket_subject
                )
            local_webhook_handler.log_notification_results(ticket_number, notification_results)
        except Exception:
            logger.exception("API INGEST - Failed to send ticket status notifications for %s", ticket_number)

        return jsonify({"status": "success", "ticket": ticket_number}), 200

    except Exception:
        cid = uuid.uuid4().hex[:8]
        logger.exception("API INGEST - Tailscale webhook processing failed; correlation_id=%s", cid)
        return jsonify({"error": "Internal server error"}), 500

@api_module_bp.route("/uptime-kuma", methods=["POST"])
def uptime_kuma_webhook():
    """Ingest Uptime Kuma webhooks and create tickets for DOWN/PENDING."""
    try:
        if not _bearer_secret_is_valid("UPTIME_KUMA_WEBHOOK_KEY"):
            logger.warning("API INGEST - Uptime Kuma webhook rejected: missing or invalid secret.")
            return jsonify({"error": "Unauthorized"}), 401

        if not request.is_json:
            logger.warning("API INGEST - Uptime-Kuma webhook sent invalid content type.")
            return jsonify({"error": "Invalid content type"}), 400
        payload = request.json
        # Uptime Kuma's "Test" button sends null for both objects.
        heartbeat = payload.get("heartbeat") or {}
        monitor = payload.get("monitor") or {}
        logger.info("API INGEST - Uptime Kuma webhook received; source=%s", _opaque_id(monitor.get("name")))

        status = heartbeat.get("status")
        monitor_name = monitor.get("name", "Unknown Monitor")
        monitor_url = monitor.get("url", "Unknown URL")
        message = heartbeat.get("msg", payload.get("msg", "No message"))

        status_text = {
            0: "DOWN",
            1: "UP",
            2: "PENDING",
            3: "MAINTENANCE"
        }.get(status, "UNKNOWN")

        if status not in [0, 2]:
            logger.info("API INGEST - Skipping ticket creation for monitor=%s (status=%s)", _opaque_id(monitor_name, "monitor"), status_text)
            return jsonify({"status": "ignored", "reason": f"status {status_text} not tracked"}), 200

        if status == 0:
            ticket_subject = f"Uptime Kuma Alert - {monitor_name} is DOWN"
            ticket_impact = "High"
            ticket_urgency = "High"
            request_type = "Incident"
        elif status == 2:
            ticket_subject = f"Uptime Kuma Alert - {monitor_name} is PENDING"
            ticket_impact = "Medium"
            ticket_urgency = "Medium"
            request_type = "Incident"

        # Keep full payload in ticket body only; do not log it directly.
        ticket_body = json.dumps(payload, indent=4)

        ticket_fields = {
            "requestor_name": "Uptime Kuma",
            "requestor_email": "noreply@uptimekuma.example.org",
            "ticket_subject": ticket_subject,
            "ticket_body": ticket_body,
            "request_type": request_type,
            "ticket_impact": ticket_impact,
            "ticket_urgency": ticket_urgency,
            "ticket_status": "Open",
            "submission_date": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
            "ticket_notes": []
        }

        new_ticket = _get_ticket_store().create(
            lambda new_number: {"ticket_number": new_number, **ticket_fields}
        )
        ticket_number = new_ticket["ticket_number"]

        logger.info("API INGEST - Uptime-Kuma Notification %s created (status=%s)", ticket_number, status_text)

        try:
            notification_results = local_webhook_handler.notify_ticket_event(
                ticket_number=ticket_number,
                ticket_status="Open",
                ticket_subject=ticket_subject
            )
            local_webhook_handler.log_notification_results(ticket_number, notification_results)
        except Exception:
            logger.exception("API INGEST - Failed to send ticket status notifications for %s", ticket_number)

        return jsonify({"status": "success", "ticket": ticket_number}), 200

    except Exception:
        cid = uuid.uuid4().hex[:8]
        logger.exception("API INGEST - Uptime Kuma webhook processing failed; correlation_id=%s", cid)
        return jsonify({"error": "Internal server error"}), 500
"""
@api_module_bp.route("/goobyddns", methods=["POST"])
def goobyddns_webhook():

new_ticket = {
            "ticket_number": ticket_number,
            "requestor_name": "GoobyDDNS",
            "requestor_email": "noreply@goobyddns.example.org",
            "ticket_subject": ticket_subject,
            "ticket_body": ticket_body,
            "request_type": request_type,
            "ticket_impact": Low,
            "ticket_urgency": Low,
            "ticket_status": "Open",
            "submission_date": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
            "ticket_notes": []
        }
"""
@api_module_bp.route("/librenms", methods=["POST"])
def librenms_webhook():
    """Ingest LibreNMS alert-transport webhooks and open a ticket.
    Expects LibreNMS's default JSON alert transport payload. Only
    newly-triggered alerts (state == 1) create a ticket; recoveries
    and acknowledgements are logged and ignored.
    Returns:
        JSON confirmation with the created ticket number on success,
        an "ignored" status for untracked states, or 400/500 on failure.
    """
    try:
        if not _bearer_secret_is_valid("LIBRENMS_WEBHOOK_KEY"):
            logger.warning("API INGEST - LibreNMS webhook rejected: missing or invalid secret.")
            return jsonify({"error": "Unauthorized"}), 401

        if not request.is_json:
            logger.warning("API INGEST - LibreNMS webhook sent invalid content type.")
            return jsonify({"error": "Invalid content type"}), 400

        payload = request.json
        if not payload:
            logger.warning("API INGEST - LibreNMS webhook sent an empty payload.")
            return jsonify({"error": "Empty payload"}), 400

        logger.info("API INGEST - LibreNMS webhook received; source=%s", _opaque_id(payload.get("hostname")))

        state = payload.get("state")
        hostname = payload.get("hostname", "Unknown Host")
        title = payload.get("title", "LibreNMS Alert")
        severity = str(payload.get("severity", "")).lower()

        if state != 1:
            logger.info("API INGEST - Skipping ticket creation for host=%s (state=%s)", _opaque_id(hostname, "host"), state)
            return jsonify({"status": "ignored", "reason": f"state {state} not tracked"}), 200

        ticket_impact, ticket_urgency = "Medium", "Medium"
        if severity == "critical": 
            ticket_impact, ticket_urgency = "High", "High"
        ticket_subject = f"LibreNMS Alert - {hostname}: {title}"
        # Keep full payload in ticket body only; do not log it directly.
        ticket_body = json.dumps(payload, indent=4)

        ticket_fields = {
            "requestor_name": "LibreNMS",
            "requestor_email": _get_config().get("email", {}).get("librenms_notify_email"),
            "ticket_subject": ticket_subject,
            "ticket_body": ticket_body,
            "request_type": "Incident",
            "ticket_impact": ticket_impact,
            "ticket_urgency": ticket_urgency,
            "ticket_status": "Open",
            "submission_date": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
            "ticket_notes": []
        }

        new_ticket = _get_ticket_store().create(
            lambda new_number: {"ticket_number": new_number, **ticket_fields}
        )
        ticket_number = new_ticket["ticket_number"]

        logger.info("API INGEST - LibreNMS Notification %s created (severity=%s)", ticket_number, severity or 'unknown')

        try:
            notification_results = local_webhook_handler.notify_ticket_event(
                ticket_number=ticket_number,
                ticket_status="Open",
                ticket_subject=ticket_subject
            )
            local_webhook_handler.log_notification_results(ticket_number, notification_results)
        except Exception:
            logger.exception("API INGEST - Failed to send ticket status notifications for %s", ticket_number)

        return jsonify({"status": "success", "ticket": ticket_number}), 200

    except Exception:
        cid = uuid.uuid4().hex[:8]
        logger.exception("API INGEST - LibreNMS webhook processing failed; correlation_id=%s", cid)
        return jsonify({"error": "Internal server error"}), 500