#!/usr/bin/env python3
"""Tests for the public ticket form's confirmation email and notifications."""
import os
import tempfile
import unittest
from unittest.mock import patch

import app as app_module
from local_handlers import local_email_handler, local_webhook_handler
from storage.ticket_store import TicketStore

FORM_DATA = {
    "requestor_name": "Sam",
    "requestor_email": "sam@example.test",
    "ticket_subject": "Printer jam",
    "ticket_body": "It is stuck.",
}


class TicketSubmissionTests(unittest.TestCase):
    """Submit the home form with email and notifications stubbed out."""

    def setUp(self) -> None:
        temp_dir = tempfile.TemporaryDirectory()
        self.addCleanup(temp_dir.cleanup)
        self.ticket_file = os.path.join(temp_dir.name, "tickets.json")
        self.ticket_store = TicketStore(self.ticket_file)
        original_config = app_module.app.config.get("LOADED_CONFIG")
        self.addCleanup(app_module.app.config.__setitem__, "LOADED_CONFIG", original_config)
        app_module.app.config["TESTING"] = True
        self.set_email_enabled(True)
        for patcher in (
            patch.object(app_module, "ticket_store", self.ticket_store),
            patch.object(app_module, "_verify_turnstile", return_value=True),
        ):
            patcher.start()
            self.addCleanup(patcher.stop)
        self.client = app_module.app.test_client()

    def set_email_enabled(self, enabled: bool) -> None:
        app_module.app.config["LOADED_CONFIG"] = {
            "core": {"tickets_file": self.ticket_file},
            "email": {"enabled": enabled, "account": "desk@example.test", "smtp_server": "smtp.example.test"},
        }

    def submit(self):
        return self.client.post("/", data=FORM_DATA)

    def test_confirmation_email_sent_when_enabled(self) -> None:
        with patch.object(local_email_handler, "send_email", return_value=True) as send_email, \
                patch.object(local_webhook_handler, "send_ticket_notifications"):
            response = self.submit()

        self.assertEqual(response.status_code, 302)
        send_email.assert_called_once()
        recipient, subject, body = send_email.call_args.args
        self.assertEqual(recipient, "sam@example.test")
        self.assertTrue(subject.startswith("TKT-"))
        self.assertIn("Printer jam", subject)
        self.assertTrue(body)
        self.assertEqual(len(self.ticket_store.load_all()), 1)

    def test_no_email_when_disabled(self) -> None:
        self.set_email_enabled(False)
        with patch.object(local_email_handler, "send_email") as send_email, \
                patch.object(local_webhook_handler, "send_ticket_notifications"):
            response = self.submit()

        self.assertEqual(response.status_code, 302)
        send_email.assert_not_called()
        self.assertEqual(len(self.ticket_store.load_all()), 1)

    def test_email_failure_still_creates_ticket(self) -> None:
        with patch.object(local_email_handler, "send_email", side_effect=RuntimeError("smtp down")), \
                patch.object(local_webhook_handler, "send_ticket_notifications") as notify:
            response = self.submit()

        self.assertEqual(response.status_code, 302)
        self.assertEqual(len(self.ticket_store.load_all()), 1)
        notify.assert_called_once()

    def test_notification_failure_still_creates_ticket(self) -> None:
        with patch.object(local_email_handler, "send_email", return_value=True), \
                patch.object(local_webhook_handler, "notify_ticket_event", side_effect=RuntimeError("hook down")):
            response = self.submit()

        self.assertEqual(response.status_code, 302)
        self.assertEqual(len(self.ticket_store.load_all()), 1)
        with self.client.session_transaction() as session:
            flashes = session["_flashes"]
        self.assertEqual(flashes[-1][0], "success")
        self.assertIn("submitted successfully", flashes[-1][1])

    def test_notifications_receive_ticket_details(self) -> None:
        with patch.object(local_email_handler, "send_email", return_value=True), \
                patch.object(local_webhook_handler, "send_ticket_notifications") as notify:
            self.submit()

        ticket = self.ticket_store.load_all()[0]
        notify.assert_called_once_with(ticket["ticket_number"], "Printer jam", "Open")

    def test_confirmation_never_raises(self) -> None:
        with app_module.app.test_request_context("/"):
            with patch.object(local_email_handler, "render_template", side_effect=RuntimeError("bad template")):
                self.assertFalse(local_email_handler.send_ticket_confirmation({"ticket_number": "TKT-1"}))


if __name__ == "__main__":
    unittest.main()
