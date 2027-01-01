#!/usr/bin/env python3
"""Tests for assigning tickets through the MCP API."""
from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path

from app import app
from local_handlers.api_key_auth import generate_api_key
from storage.api_key_store import ApiKeyStore

TICKET_NUMBER = "TKT-2026-0001"
EARLIER_TIMESTAMP = "2026-01-01 12:00:00"


def build_account(username: str, *roles: str, **changes) -> dict:
    """Return a login record whose UUID is derived from the username."""
    return {
        "uuid": f"uuid-{username}",
        "tech_username": username,
        "roles": list(roles),
        "account_locked": False,
        "login_enabled": True,
    } | changes


class ApiTicketAssignmentTests(unittest.TestCase):
    """Assign tickets stored in temporary files."""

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
            build_account("Bob", "itsm_technician"),
            build_account("mona", "manager"),
            build_account("adam", "admin"),
            build_account("harry", "hr_technician"),
            build_account("locked", "itsm_technician", account_locked=True),
            build_account("disabled", "itsm_technician", login_enabled=False),
            build_account("former", "itsm_technician"),
        ]), encoding="utf-8")
        hr_file.write_text(json.dumps([
            {"uuid": "uuid-former", "employment": {"status": "Terminated"}},
        ]), encoding="utf-8")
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
        self.client = app.test_client()
        self.api_key = self.create_api_key("alice")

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

    def assign(self, payload, ticket_number=TICKET_NUMBER, api_key=None):
        return self.client.post(
            f"/mcp-api/v1/tickets/{ticket_number}/assign",
            json=payload,
            headers={"Authorization": f"Bearer {api_key or self.api_key}"},
        )

    def load_tickets(self) -> list[dict]:
        return json.loads(self.ticket_file.read_text(encoding="utf-8"))

    def assert_assigned(self, response, username: str) -> dict:
        self.assertEqual(response.status_code, 200)
        ticket = response.get_json()["ticket"]
        self.assertEqual(ticket["ticket_number"], TICKET_NUMBER)
        self.assertEqual(ticket["assigned_to"], username)
        saved_ticket, other_ticket = self.load_tickets()
        self.assertEqual(saved_ticket, ticket)
        self.assertIsNone(other_ticket["assigned_to"])
        return ticket

    def assert_refused(self, response, status_code: int, tickets: list[dict]) -> None:
        self.assertEqual(response.status_code, status_code)
        self.assertIn("error", response.get_json())
        self.assertEqual(self.load_tickets(), tickets)

    def test_assigning_to_self_acknowledges_the_ticket(self) -> None:
        for assignee in (None, "alice", "ALICE"):
            with self.subTest(assignee=assignee):
                self.write_ticket()
                ticket = self.assert_assigned(self.assign({"assignee": assignee}), "alice")
                self.assertRegex(
                    ticket["ticket_acknowledged_timestamp"],
                    r"^\d{4}-\d\d-\d\d \d\d:\d\d:\d\d$",
                )

    def test_assigning_to_others_does_not_acknowledge(self) -> None:
        for assignee, username in (("bob", "Bob"), ("mona", "mona"), ("adam", "adam")):
            with self.subTest(assignee=assignee):
                self.write_ticket()
                ticket = self.assert_assigned(self.assign({"assignee": assignee}), username)
                self.assertIsNone(ticket["ticket_acknowledged_timestamp"])

    def test_reassigning_keeps_the_first_acknowledgement(self) -> None:
        for assignee, username in ((None, "alice"), ("bob", "Bob")):
            with self.subTest(assignee=assignee):
                self.write_ticket(
                    assigned_to="mona",
                    ticket_acknowledged_timestamp=EARLIER_TIMESTAMP,
                )
                ticket = self.assert_assigned(self.assign({"assignee": assignee}), username)
                self.assertEqual(ticket["ticket_acknowledged_timestamp"], EARLIER_TIMESTAMP)

    def test_manager_key_can_assign_its_owner(self) -> None:
        response = self.assign({"assignee": None}, api_key=self.create_api_key("mona"))
        self.assert_assigned(response, "mona")

    def test_unsuitable_assignees_are_refused(self) -> None:
        tickets = self.load_tickets()
        for assignee in ("nobody", "harry", "locked", "disabled", "former"):
            with self.subTest(assignee=assignee):
                self.assert_refused(self.assign({"assignee": assignee}), 422, tickets)

    def test_invalid_bodies_are_refused(self) -> None:
        tickets = self.load_tickets()
        for payload in (
            None,
            [],
            {},
            {"technician": "bob"},
            {"assignee": "bob", "ticket_status": "Closed"},
            {"assignee": ""},
            {"assignee": "ab"},
            {"assignee": "bob\n"},
            {"assignee": "x" * 33},
            {"assignee": 123},
            {"assignee": ["bob"]},
        ):
            with self.subTest(payload=payload):
                self.assert_refused(self.assign(payload), 400, tickets)

    def test_bad_ticket_numbers_are_refused(self) -> None:
        tickets = self.load_tickets()
        for ticket_number, status_code in (("TKT-2026-9999", 404), ("x" * 129, 400)):
            with self.subTest(status_code=status_code):
                response = self.assign({"assignee": None}, ticket_number=ticket_number)
                self.assert_refused(response, status_code, tickets)

    def test_key_and_role_are_required(self) -> None:
        tickets = self.load_tickets()
        response = self.client.post(
            f"/mcp-api/v1/tickets/{TICKET_NUMBER}/assign", json={"assignee": "bob"})
        self.assert_refused(response, 401, tickets)

        response = self.assign({"assignee": "bob"}, api_key=self.create_api_key("harry"))
        self.assert_refused(response, 403, tickets)


if __name__ == "__main__":
    unittest.main()
