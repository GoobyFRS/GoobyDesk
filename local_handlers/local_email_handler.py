#!/usr/bin/env python3
# Local module for send_email, extract_email_body, fetch_email_replies and start_email_monitor.
__all__ = ["send_email", "extract_email_body", "fetch_email_replies", "start_email_monitor"]
import os
import threading
import smtplib
import imaplib
import email
import re
import logging
import hashlib

from email.mime.text import MIMEText
from email.mime.multipart import MIMEMultipart
from email.header import decode_header, make_header
from dotenv import load_dotenv
from datetime import datetime

try:
    import fcntl
except ImportError:  # Windows has no fcntl; the monitor then runs without a lock.
    fcntl = None

from local_handlers.utils import extract_email_body

from flask import current_app
from local_handlers.local_config_loader import load_core_config
from storage.ticket_store import TicketStore

load_dotenv(".env")
EMAIL_PASSWORD = os.getenv("EMAIL_PASSWORD")
POLL_INTERVAL_SECONDS = 600
IMAP_TIMEOUT_SECONDS = 30
MONITOR_LOCK_FILENAME = ".email_monitor.lock"

def _get_config():
    """Return loaded core configuration, falling back to disk when needed.
    Returns:
        dict: Core configuration mapping.
    """
    cfg = current_app.config.get("LOADED_CONFIG")
    if cfg is None:
        cfg = load_core_config()
    return cfg

def _get_ticket_store():
    """Instantiate and return a TicketStore from current config.
    Returns:
        storage.ticket_store.TicketStore: Ticket store instance.
    """
    cfg = _get_config()
    return TicketStore(cfg["core"]["tickets_file"])

def _get_email_settings():
    """Return a normalized email settings dict from core config.
    Returns:
        dict: Keys: enabled, account, imap_server, smtp_server, smtp_port.
    """
    cfg = _get_config()
    email_cfg = cfg.get("email", {})
    return {
        "enabled": email_cfg.get("enabled", False),
        "account": email_cfg.get("account"),
        "imap_server": email_cfg.get("imap_server"),
        "smtp_server": email_cfg.get("smtp_server"),
        "smtp_port": email_cfg.get("smtp_port"),
    }

# Helper functions below.
def _redact_email(addr: str) -> str:
    if not addr:
        return "email_unknown"
    salt = os.getenv("LOG_SALT", "")
    email_hash = hashlib.sha256((str(addr) + salt).encode()).hexdigest()[:8]
    return f"email_{email_hash}"

# Helpers functions above only! Core functions below.
# Send an email if EMAIL_ENABLED is True.
def send_email(requestor_email, ticket_subject, ticket_message, html=True):
    """Send an email to requestor if email is enabled and configured.
    Args:
        requestor_email (str): Recipient email address.
        ticket_subject (str): Email subject.
        ticket_message (str): Email body.
        html (bool): Send as HTML when True.
    Returns:
        bool: True on successful send, False otherwise.
    """
    settings = _get_email_settings()
    if not settings.get("enabled"):
        logging.info("EMAIL HANDLER - Email skipped; EMAIL_ENABLED=False.")
        return False

    EMAIL_ACCOUNT = settings.get("account")
    SMTP_SERVER = settings.get("smtp_server")
    SMTP_PORT = settings.get("smtp_port")

    if not EMAIL_ACCOUNT or not EMAIL_PASSWORD or not SMTP_SERVER:
        logging.error("EMAIL HANDLER - Email configuration incomplete. Check configuration.yml and .env.")
        return False

    msg = MIMEMultipart()
    msg["Subject"] = ticket_subject
    msg["From"] = EMAIL_ACCOUNT
    msg["To"] = requestor_email
    msg.attach(MIMEText(ticket_message, "html" if html else "plain"))

    try:
        with smtplib.SMTP(SMTP_SERVER, SMTP_PORT) as server:
            server.starttls()
            server.login(EMAIL_ACCOUNT, EMAIL_PASSWORD)
            server.sendmail(EMAIL_ACCOUNT, requestor_email, msg.as_string())

        logging.info("EMAIL HANDLER - Email sent to %s", _redact_email(requestor_email))
        return True

    except Exception as e:
        logging.error("EMAIL HANDLER - Email sending failed")
        logging.debug("EMAIL HANDLER - Email send exception for %s: %s", _redact_email(requestor_email), str(e))
        return False

def _decode_header_text(raw_value) -> str:
    """Decode an RFC 2047 header value, falling back to the raw text.
    Args:
        raw_value: Raw header value, or None when the header is absent.
    Returns:
        str: Decoded text, or an empty string when the header is missing.
    """
    if raw_value is None:
        return ""
    try:
        return str(make_header(decode_header(str(raw_value))))
    except (LookupError, ValueError):  # Unknown charset or malformed encoding.
        return str(raw_value)

def _append_reply_note(store: TicketStore, ticket_id: str, author: str, body: str) -> bool:
    """Append one reply to a ticket's work notes in a single locked update.
    Args:
        store: Ticket store to update.
        ticket_id: Ticket number the reply belongs to.
        author: Decoded sender of the reply.
        body: Reply body text.
    Returns:
        bool: True when a ticket matched and was changed.
    """
    reply_note = {
        "author": author,
        "timestamp": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        "note": body,
    }

    def _add_note(ticket_record: dict) -> dict:
        ticket_record["ticket_worknotes"] = list(ticket_record.get("ticket_worknotes", [])) + [reply_note]
        return ticket_record

    return store.update(lambda record: record.get("ticket_number") == ticket_id, _add_note)

def _handle_message(mail, email_id, store: TicketStore) -> None:
    """Fetch one message without marking it read, save it, then mark it \\Seen.
    A save failure propagates so the message stays unseen and is retried.
    Messages that cannot be parsed, have no ticket id, no matching ticket or
    no body cannot succeed on retry, so they are marked \\Seen.
    Args:
        mail: Connected imaplib IMAP4 client with the inbox selected.
        email_id: IMAP message id.
        store: Ticket store to update.
    Raises:
        Exception: Any failure while saving the reply.
    """
    status, msg_data = mail.fetch(email_id, "(BODY.PEEK[])")
    if status != "OK":
        logging.warning("EMAIL HANDLER - IMAP fetch failed for message %s.", email_id)
        return
    raw_message = next((part[1] for part in msg_data if isinstance(part, tuple)), None)
    reply = None
    try:
        reply = _parse_reply(raw_message)
    except Exception as parse_error:
        logging.warning("EMAIL HANDLER - Skipping unparseable message %s: %s", email_id, type(parse_error).__name__)
    if reply is not None:
        ticket_id, author, body = reply
        if _append_reply_note(store, ticket_id, author, body):
            logging.info("EMAIL HANDLER - Email reply added to %s", ticket_id)
        else:
            logging.info("EMAIL HANDLER - No ticket matched %s; reply skipped.", ticket_id)
    mail.store(email_id, "+FLAGS", "\\Seen")

def _parse_reply(raw_message) -> tuple[str, str, str] | None:
    """Extract (ticket_id, author, body) from a raw message.
    Args:
        raw_message: Raw RFC822 bytes, or None.
    Returns:
        tuple | None: Reply details, or None when the message has no ticket id or body.
    Raises:
        Exception: When the message or its headers cannot be parsed.
    """
    if raw_message is None:
        return None
    msg = email.message_from_bytes(raw_message)
    ticket_match = re.search(r"TKT-\d{4}-\d+", _decode_header_text(msg["Subject"]))
    if not ticket_match:
        return None
    body = extract_email_body(msg)
    if not body:
        logging.info("EMAIL HANDLER - Skipping reply to %s with empty body.", ticket_match.group(0))
        return None
    author = _decode_header_text(msg["From"]) or "Unknown"
    return ticket_match.group(0), author, body

def fetch_email_replies() -> None:
    """Run one poll: append unread IMAP replies to ticket work notes.
    Must run inside a Flask app context. Each message is handled
    independently; a failing message is logged and left unseen so the
    next poll retries it. Always logs out of IMAP.
    """
    settings = _get_email_settings()
    if not settings.get("enabled"):
        logging.debug("EMAIL HANDLER - Skipping IMAP fetch; EMAIL_ENABLED=False.")
        return
    logging.debug("EMAIL HANDLER - Checking IMAP for new email replies.")

    store = _get_ticket_store()
    mail = None
    try:
        mail = imaplib.IMAP4_SSL(settings.get("imap_server"), timeout=IMAP_TIMEOUT_SECONDS)
        mail.login(settings.get("account"), EMAIL_PASSWORD)
        mail.select("inbox")
        status, messages = mail.search(None, "UNSEEN")
        if status != "OK":
            logging.error("EMAIL HANDLER - IMAP search failed.")
            return
        for email_id in messages[0].split():
            try:
                _handle_message(mail, email_id, store)
            except Exception as message_error:
                logging.error("EMAIL HANDLER - Failed handling message %s; left unseen.", email_id)
                logging.debug("EMAIL HANDLER - Message exception: %s", str(message_error))
    except Exception as imap_error:
        logging.error("EMAIL HANDLER - IMAP error interacting with server")
        logging.debug("EMAIL HANDLER - IMAP exception: %s", str(imap_error))
    finally:
        if mail is not None:
            try:
                mail.logout()
            except Exception:
                logging.debug("EMAIL HANDLER - IMAP logout failed.")

def acquire_monitor_lock(lock_path: str):
    """Try to take the exclusive email monitor lock without blocking.
    Args:
        lock_path: Path of the lock file.
    Returns:
        file object | None: Open handle holding the lock (keep it referenced
        and close it to release), or None when another process holds it.
        Without fcntl (Windows) the handle is returned unlocked.
    """
    handle = open(lock_path, "a")
    if fcntl is None:
        return handle
    try:
        fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        handle.close()
        return None
    return handle

def poll_once(app) -> None:
    """Run a single poll inside an app context, logging any exception.
    Args:
        app: Flask application.
    """
    try:
        with app.app_context():
            fetch_email_replies()
    except Exception as poll_error:
        logging.error("EMAIL HANDLER - Email poll failed; will retry next interval.")
        logging.debug("EMAIL HANDLER - Poll exception: %s", str(poll_error))

def _lock_path_for(app) -> str:
    """Return the monitor lock path, next to the configured tickets file."""
    with app.app_context():
        tickets_file = _get_config()["core"]["tickets_file"]
    return os.path.join(os.path.dirname(os.path.abspath(tickets_file)), MONITOR_LOCK_FILENAME)

def run_email_monitor(app, stop_event: threading.Event, interval_seconds: int = POLL_INTERVAL_SECONDS) -> None:
    """Poll the mailbox until stop_event is set; only the lock holder polls.
    Workers that do not hold the lock retry it every interval, so another
    worker takes over if the holder dies. The lock handle lives in this
    function's scope for the life of the loop.
    Args:
        app: Flask application.
        stop_event: Set to end the loop.
        interval_seconds: Seconds between polls.
    """
    lock_handle = None
    try:
        while not stop_event.is_set():
            try:
                if lock_handle is None:
                    lock_handle = acquire_monitor_lock(_lock_path_for(app))
                if lock_handle is not None:
                    poll_once(app)
            except Exception as loop_error:
                logging.error("EMAIL HANDLER - Email monitor iteration failed.")
                logging.debug("EMAIL HANDLER - Monitor exception: %s", str(loop_error))
            stop_event.wait(interval_seconds)
    finally:
        if lock_handle is not None:
            lock_handle.close()

def start_email_monitor(app) -> threading.Thread:
    """Start the background mailbox monitor as a daemon thread.
    Args:
        app: Flask application whose context each poll runs in.
    Returns:
        threading.Thread: The started thread.
    """
    monitor_thread = threading.Thread(
        target=run_email_monitor,
        args=(app, threading.Event()),
        name="email-monitor",
        daemon=True,
    )
    monitor_thread.start()
    return monitor_thread
