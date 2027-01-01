#!/usr/bin/env python3
"""Tests for adding notes and changing status through the MCP API."""
from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from app import app
from blueprints import mcp_connector_mod
from local_handlers.api_key_auth import generate_api_key
from storage.api_key_store import ApiKeyStore

TICKET_NUMBER = "TKT-2026-0001"
EARLIER_TIMESTAMP = "2026-01-01 12:00:00"
TIMESTAMP_PATTERN = r"^\d{4}-\d\d-\d\d \d\d:\d\d:\d\d$"


def build_account(username: str, *roles: str, **changes) -> dict:
    """Return a login record whose UUID is derived from the username."""
    return {
        "uuid": f"uuid-{username}",
        "tech_username": username,
        "roles": list(roles),
        "account_locked": False,
        "login_enabled": True,
    } | changes


class ApiTicketUpdateTests(unittest.TestCase):
    """Change tickets stored in temporary files, with notifications stubbed out."""

    def setUp(self) -> None:
        temp_directory = tempfile.TemporaryDirectory()
        self.addCleanup(temp_directory.cleanup)
        data_directory = Path(temp_directory.name)
        self.api_key_file = data_directory / "api_keys.json"
        self.ticket_file = data_directory / "tickets.json"
        employee_file = data_directory / "employee_auth.json"
        hr_file = data_directory / "hr_file.json"
        self.api_key_file.write_text("[]", encoding="utf-8")
        employee_file.write_text(json.dumps([
            build_account("alice", "itsm_technician"),
            build_account("harry", "hr_technician"),
        ]), encoding="utf-8")
        hr_file.write_text("[]", encoding="utf-8")
        self.write_ticket()

        original_config = app.config.get("LOADED_CONFIG")
        original_testing = app.config.get("TESTING")
        self.addCleanup(app.config.__setitem__, "LOADED_CONFIG", original_config)
        self.addCleanup(app.config.__setitem__, "TESTING", original_testing)
        app.config["TESTING"] = True
        app.config["LOADED_CONFIG"] = {
            "core": {
                "employee_auth_file": str(employee_file),
                "hr_file": str(hr_file),
                "api_keys_file": str(self.api_key_file),
                "tickets_file": str(self.ticket_file),
            },
        }
        self.notify = self.start_patch("send_ticket_notifications")
        self.start_patch("resolve_preferred_name", return_value="Ally")
        self.client = app.test_client()
        self.api_key = self.create_api_key("alice")

    def start_patch(self, name: str, **options):
        patcher = patch.object(mcp_connector_mod, name, **options)
        self.addCleanup(patcher.stop)
        return patcher.start()

    def write_ticket(self, **changes) -> None:
        other_ticket = {"ticket_number": "TKT-2026-0002", "assigned_to": None}
        self.ticket_file.write_text(json.dumps([
            {"ticket_number": TICKET_NUMBER, "ticket_subject": "Printer jam"} | changes,
            other_ticket,
        ]), encoding="utf-8")

    def create_api_key(self, username: str) -> str:
        plaintext, key_id, key_hash = generate_api_key()
        self.assertTrue(ApiKeyStore(self.api_key_file).add({
            "key_id": key_id,
            "key_hash": key_hash,
            "employee_uuid": f"uuid-{username}",
            "name": "Test key",
            "created_at": "2026-12-12T12:00:00Z",
            "created_by_uuid": f"uuid-{username}",
            "expires_at": "2099-12-31T23:59:59Z",
        }))
        return plaintext

    def send(self, action, payload, ticket_number=TICKET_NUMBER, api_key=None):
        return self.client.post(
            f"/mcp-api/v1/tickets/{ticket_number}/{action}",
            json=payload,
            headers={"Authorization": f"Bearer {api_key or self.api_key}"},
        )

    def load_tickets(self) -> list[dict]:
        return json.loads(self.ticket_file.read_text(encoding="utf-8"))

    def assert_saved(self, response) -> dict:
        self.assertEqual(response.status_code, 200)
        ticket = response.get_json()["ticket"]
        saved_ticket, other_ticket = self.load_tickets()
        self.assertEqual(saved_ticket, ticket)
        self.assertEqual(other_ticket, {"ticket_number": "TKT-2026-0002", "assigned_to": None})
        return ticket

    def assert_refused(self, response, status_code: int, tickets: list[dict]) -> None:
        self.assertEqual(response.status_code, status_code)
        self.assertIn("error", response.get_json())
        self.assertEqual(self.load_tickets(), tickets)
        self.notify.assert_not_called()

    def test_notes_are_appended(self) -> None:
        self.assert_saved(self.send("notes", {"note": " First\nline "}))
        ticket = self.assert_saved(self.send("notes", {"note": "x" * 8000}))

        first_note, second_note = ticket["ticket_worknotes"]
        self.assertEqual(first_note["note"], "First\nline")
        self.assertEqual(first_note["author"], "Ally")
        self.assertRegex(first_note["timestamp"], TIMESTAMP_PATTERN)
        self.assertEqual(second_note["note"], "x" * 8000)
        self.notify.assert_not_called()

    def test_closing_sets_closure_fields_and_notifies(self) -> None:
        self.write_ticket(ticket_status="open")
        ticket = self.assert_saved(self.send("status", {"status": "closed"}))

        self.assertEqual(ticket["ticket_status"], "Closed")
        self.assertEqual(ticket["closed_by"], "Ally")
        self.assertRegex(ticket["closure_date"], TIMESTAMP_PATTERN)
        self.assertEqual(ticket["ticket_resolved_timestamp"], ticket["closure_date"])
        self.notify.assert_called_once_with(TICKET_NUMBER, "Printer jam", "Closed")

    def test_reopening_clears_closure_fields(self) -> None:
        for status in ("Open", "In-Progress"):
            with self.subTest(status=status):
                self.write_ticket(
                    ticket_status="Closed",
                    closed_by="Bob",
                    closure_date=EARLIER_TIMESTAMP,
                    ticket_resolved_timestamp=EARLIER_TIMESTAMP,
                )
                ticket = self.assert_saved(self.send("status", {"status": status.upper()}))
                self.assertEqual(ticket["ticket_status"], status)
                self.assertNotIn("closed_by", ticket)
                self.assertIsNone(ticket["closure_date"])
                self.assertIsNone(ticket["ticket_resolved_timestamp"])

    def test_repeating_a_status_changes_nothing(self) -> None:
        closure = {
            "ticket_status": "closed",
            "closed_by": "Bob",
            "closure_date": EARLIER_TIMESTAMP,
            "ticket_resolved_timestamp": EARLIER_TIMESTAMP,
        }
        self.write_ticket(**closure)
        ticket = self.assert_saved(self.send("status", {"status": "Closed"}))
        self.assertEqual({field: ticket[field] for field in closure}, closure)
        self.notify.assert_not_called()

    def test_invalid_bodies_are_refused(self) -> None:
        tickets = self.load_tickets()
        for action, payload in (
            ("notes", None),
            ("notes", []),
            ("notes", {}),
            ("notes", {"note": "  "}),
            ("notes", {"note": "x" * 8001}),
            ("notes", {"note": 5}),
            ("notes", {"note": "Hi", "author": "Bob"}),
            ("status", None),
            ("status", {}),
            ("status", {"status": "Done"}),
            ("status", {"status": 5}),
            ("status", {"status": "Closed", "closed_by": "Bob"}),
        ):
            with self.subTest(action=action, payload=str(payload)[:40]):
                self.assert_refused(self.send(action, payload), 400, tickets)

    def test_ticket_number_key_and_role_are_checked(self) -> None:
        tickets = self.load_tickets()
        hr_key = self.create_api_key("harry")
        for action, payload in (("notes", {"note": "Hi"}), ("status", {"status": "Closed"})):
            with self.subTest(action=action):
                self.assert_refused(
                    self.send(action, payload, ticket_number="TKT-2026-9999"), 404, tickets)
                self.assert_refused(
                    self.send(action, payload, ticket_number="x" * 129), 400, tickets)
                self.assert_refused(self.send(action, payload, api_key="wrong"), 401, tickets)
                self.assert_refused(self.send(action, payload, api_key=hr_key), 403, tickets)


if __name__ == "__main__":
    unittest.main()
