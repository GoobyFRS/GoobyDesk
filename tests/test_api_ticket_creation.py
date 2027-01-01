#!/usr/bin/env python3
"""Tests for creating tickets through the MCP API."""
from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from app import app
from blueprints import mcp_connector_mod
from local_handlers import local_email_handler, local_webhook_handler
from local_handlers.api_key_auth import generate_api_key
from storage.api_key_store import ApiKeyStore

ENDPOINT = "/mcp-api/v1/tickets"
OWNER_UUID = "employee-uuid-1"
TICKET_REQUEST = {
    "ticket_subject": "Printer jam",
    "ticket_body": "It is stuck.\nPlease help.",
    "ticket_impact": "low",
    "ticket_urgency": "medium",
    "request_type": "Incident",
}


class ApiTicketCreationTests(unittest.TestCase):
    """Post tickets with email and notifications stubbed out."""

    def setUp(self) -> None:
        temp_directory = tempfile.TemporaryDirectory()
        self.addCleanup(temp_directory.cleanup)
        data_directory = Path(temp_directory.name)
        self.employee_file = data_directory / "employee_auth.json"
        self.hr_file = data_directory / "hr_file.json"
        self.api_key_file = data_directory / "api_keys.json"
        self.ticket_file = data_directory / "tickets.json"
        self.api_key_file.write_text("[]", encoding="utf-8")
        self.ticket_file.write_text("[]", encoding="utf-8")
        self.write_owner()

        original_config = app.config.get("LOADED_CONFIG")
        original_testing = app.config.get("TESTING")
        self.addCleanup(app.config.__setitem__, "LOADED_CONFIG", original_config)
        self.addCleanup(app.config.__setitem__, "TESTING", original_testing)
        app.config["TESTING"] = True
        app.config["LOADED_CONFIG"] = {
            "core": {
                "employee_auth_file": str(self.employee_file),
                "hr_file": str(self.hr_file),
                "api_keys_file": str(self.api_key_file),
                "tickets_file": str(self.ticket_file),
            },
            "email": {"enabled": True, "account": "desk@example.test"},
        }

        self.send_email = self.start_patch(local_email_handler, "send_email", return_value=True)
        self.notify = self.start_patch(local_webhook_handler, "notify_ticket_event", return_value={})
        self.start_patch(mcp_connector_mod, "resolve_preferred_name", return_value="Ally")
        self.client = app.test_client()
        self.api_key = self.create_api_key()

    def start_patch(self, target, name, **options):
        patcher = patch.object(target, name, **options)
        self.addCleanup(patcher.stop)
        return patcher.start()

    def write_owner(self, roles=("itsm_technician",), **hr_changes) -> None:
        self.employee_file.write_text(json.dumps([{
            "uuid": OWNER_UUID,
            "tech_username": "alice",
            "roles": list(roles),
            "account_locked": False,
            "login_enabled": True,
        }]), encoding="utf-8")
        hr_record = {
            "uuid": OWNER_UUID,
            "first_name": "Alice",
            "preferred_name": "Ally",
            "email": "alice@example.test",
            "access": {"account_locked": False, "login_enabled": True},
        }
        self.hr_file.write_text(json.dumps([hr_record | hr_changes]), encoding="utf-8")

    def create_api_key(self) -> str:
        plaintext, key_id, key_hash = generate_api_key()
        self.assertTrue(ApiKeyStore(self.api_key_file).add({
            "key_id": key_id,
            "key_hash": key_hash,
            "employee_uuid": OWNER_UUID,
            "name": "Test key",
            "created_at": "2026-12-12T12:00:00Z",
            "created_by_uuid": OWNER_UUID,
            "expires_at": "2099-12-31T23:59:59Z",
        }))
        return plaintext

    def submit(self, payload=None, **changes):
        return self.client.post(
            ENDPOINT,
            json=TICKET_REQUEST | changes if payload is None else payload,
            headers={"Authorization": f"Bearer {self.api_key}"},
        )

    def load_tickets(self) -> list[dict]:
        return json.loads(self.ticket_file.read_text(encoding="utf-8"))

    def assert_nothing_created(self) -> None:
        self.assertEqual(self.load_tickets(), [])
        self.send_email.assert_not_called()
        self.notify.assert_not_called()

    def test_creates_ticket_for_key_owner(self) -> None:
        response = self.submit()

        self.assertEqual(response.status_code, 201)
        ticket = response.get_json()["ticket"]
        self.assertEqual(self.load_tickets(), [ticket])
        expected = TICKET_REQUEST | {
            "requestor_name": "Ally",
            "requestor_email": "ai@example.org",
            "created_by": "Ally",
            "ticket_source": "mcp",
            "ticket_status": "open",
        }
        self.assertEqual({field: ticket[field] for field in expected}, expected)
        self.assertRegex(ticket["ticket_number"], r"^TKT-\d{4}-0001$")
        self.send_email.assert_called_once()
        self.assertEqual(self.send_email.call_args.args[0], "ai@example.org")
        self.notify.assert_called_once_with(ticket["ticket_number"], "Printer jam", "Open")

    def test_ticket_source_can_be_discord(self) -> None:
        response = self.submit(ticket_source="discord")
        self.assertEqual(response.status_code, 201)
        self.assertEqual(response.get_json()["ticket"]["ticket_source"], "discord")

    def test_unknown_ticket_source_is_refused(self) -> None:
        for source in ("web", "", None, 5, ["mcp"]):
            with self.subTest(source=source):
                self.assertEqual(self.submit(ticket_source=source).status_code, 400)
        self.assert_nothing_created()

    def test_creates_ticket_for_someone_else(self) -> None:
        for email_field in ({}, {"requestor_email": "ai@example.org"}):
            with self.subTest(email_field=email_field):
                response = self.submit(requestor_name="Sam", **email_field)

                self.assertEqual(response.status_code, 201)
                ticket = response.get_json()["ticket"]
                self.assertEqual(ticket["requestor_name"], "Sam")
                self.assertEqual(ticket["requestor_email"], "ai@example.org")
                self.assertEqual(ticket["created_by"], "Ally")
                self.assertEqual(self.send_email.call_args.args[0], "ai@example.org")

    def test_incomplete_owner_profile_needs_a_requestor(self) -> None:
        self.write_owner(preferred_name="", first_name="")
        self.assertEqual(self.submit().status_code, 422)
        self.assert_nothing_created()

        response = self.submit(requestor_name="Sam", requestor_email="ai@example.org")
        self.assertEqual(response.status_code, 201)

    def test_owner_email_is_not_needed(self) -> None:
        self.write_owner(email=None)
        self.assertEqual(self.submit().status_code, 201)

    def test_other_requestor_emails_are_refused(self) -> None:
        for email in (
            "sam@example.test",
            "alice@example.test",
            "ai@example.org.evil.test",
            "ai@example.org,sam@example.test",
            "x<ai@example.org>",
        ):
            with self.subTest(email=email):
                response = self.submit(requestor_name="Sam", requestor_email=email)
                self.assertEqual(response.status_code, 400)
        self.assert_nothing_created()

    def test_invalid_fields_are_refused(self) -> None:
        for changes in (
            {"ticket_subject": "abc"},
            {"ticket_subject": "x" * 49},
            {"ticket_subject": "Printer\r\nBcc: other@example.test"},
            {"ticket_subject": 12345},
            {"ticket_body": "    "},
            {"ticket_body": "x" * 513},
            {"ticket_body": "null \x00 byte"},
            {"ticket_impact": "extreme"},
            {"ticket_urgency": None},
            {"request_type": ["Incident"]},
            {"requestor_name": "S"},
            {"requestor_name": "Sam", "requestor_email": None},
            {"requestor_email": "ai@example.org"},
            {"requestor_name": "Sam", "requestor_email": "not-an-email"},
            {"ticket_status": "closed"},
        ):
            with self.subTest(changes=changes):
                response = self.submit(**changes)
                self.assertEqual(response.status_code, 400)
                self.assertTrue(response.get_json()["error"])
        self.assert_nothing_created()

    def test_missing_fields_and_other_bodies_are_refused(self) -> None:
        for field in TICKET_REQUEST:
            with self.subTest(missing=field):
                payload = {key: value for key, value in TICKET_REQUEST.items() if key != field}
                self.assertEqual(self.submit(payload).status_code, 400)
        self.assertEqual(self.submit([TICKET_REQUEST]).status_code, 400)
        form_response = self.client.post(
            ENDPOINT, data=TICKET_REQUEST, headers={"Authorization": f"Bearer {self.api_key}"})
        self.assertEqual(form_response.status_code, 400)
        self.assert_nothing_created()

    def test_key_and_role_are_required(self) -> None:
        with self.client.session_transaction() as session:
            session["technician"] = "alice"
            session["roles"] = ["itsm_technician"]
        self.assertEqual(self.client.post(ENDPOINT, json=TICKET_REQUEST).status_code, 401)

        self.write_owner(roles=["hr_technician"])
        self.assertEqual(self.submit().status_code, 403)
        self.assert_nothing_created()

    def test_delivery_failures_still_create_the_ticket(self) -> None:
        self.send_email.side_effect = RuntimeError("smtp down")
        self.notify.side_effect = RuntimeError("hook down")

        self.assertEqual(self.submit().status_code, 201)
        self.assertEqual(len(self.load_tickets()), 1)

    def test_creation_is_logged_without_private_details(self) -> None:
        with self.assertLogs(level="DEBUG") as logs:
            response = self.submit()

        output = "\n".join(logs.output)
        self.assertIn(response.get_json()["ticket"]["ticket_number"], output)
        for private_text in (self.api_key, "Ally", "alice", "Printer jam", "It is stuck"):
            self.assertNotIn(private_text, output)


if __name__ == "__main__":
    unittest.main()
