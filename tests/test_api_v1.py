#!/usr/bin/env python3
"""Tests for authenticated, read-only GoobyDesk API v1 endpoints."""
from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path

from app import app
from local_handlers.api_key_auth import generate_api_key
from storage.api_key_store import ApiKeyStore


class ApiV1ReadTests(unittest.TestCase):
    """Exercise read-only ticket and change endpoints."""

    def setUp(self) -> None:
        self.temp_directory = tempfile.TemporaryDirectory()
        self.data_directory = Path(self.temp_directory.name)
        self.employee_file = self.data_directory / "employee_auth.json"
        self.hr_file = self.data_directory / "hr_file.json"
        self.api_key_file = self.data_directory / "api_keys.json"
        self.ticket_file = self.data_directory / "tickets.json"
        self.change_file = self.data_directory / "changes.json"

        self._write_json(
            self.employee_file,
            [{
                "uuid": "employee-uuid-1",
                "tech_username": "alice",
                "roles": ["itsm_technician"],
                "account_locked": False,
                "login_enabled": True,
            }],
        )
        self._write_json(
            self.hr_file,
            [{
                "uuid": "employee-uuid-1",
                "access": {
                    "role": "itsm_technician",
                    "account_locked": False,
                    "login_enabled": True,
                },
            }],
        )
        self._write_json(self.api_key_file, [])
        self._write_json(
            self.ticket_file,
            [
                {
                    "ticket_number": "TKT-2026-0001",
                    "ticket_subject": "First ticket",
                    "ticket_status": "Open",
                },
                {
                    "ticket_number": "TKT-2026-0002",
                    "ticket_subject": "Second ticket",
                    "ticket_status": "Closed",
                },
            ],
        )
        self._write_json(
            self.change_file,
            [
                {
                    "change_number": "CHG-2026-0001",
                    "change_short_description": "First change",
                    "change_status": "pending",
                },
                {
                    "change_number": "CHG-2026-0002",
                    "change_short_description": "Second change",
                    "change_status": "approved",
                },
            ],
        )

        self.original_testing = app.config.get("TESTING")
        self.original_secret_key = app.secret_key
        self.original_loaded_config = app.config.get("LOADED_CONFIG")
        app.config["TESTING"] = True
        app.secret_key = "test-api-v1-secret"
        app.config["LOADED_CONFIG"] = {
            "core": {
                "employee_auth_file": str(self.employee_file),
                "hr_file": str(self.hr_file),
                "api_keys_file": str(self.api_key_file),
                "tickets_file": str(self.ticket_file),
                "changes_file": str(self.change_file),
            }
        }
        self.client = app.test_client()
        self.api_key = self._create_api_key()
        self.auth_headers = {"Authorization": f"Bearer {self.api_key}"}

    def tearDown(self) -> None:
        app.config["TESTING"] = self.original_testing
        app.secret_key = self.original_secret_key
        app.config["LOADED_CONFIG"] = self.original_loaded_config
        self.temp_directory.cleanup()

    @staticmethod
    def _write_json(path: Path, payload: object) -> None:
        path.write_text(json.dumps(payload), encoding="utf-8")

    def _create_api_key(self, roles: list[str] | None = None) -> str:
        if roles is not None:
            employees = json.loads(
                self.employee_file.read_text(encoding="utf-8"),
            )
            employees[0]["roles"] = roles
            self._write_json(self.employee_file, employees)

        plaintext, key_id, key_hash = generate_api_key()
        key_store = ApiKeyStore(self.api_key_file)
        key_store.add({
            "key_id": key_id,
            "key_hash": key_hash,
            "employee_uuid": "employee-uuid-1",
            "name": f"Test key {key_id}",
            "created_at": "2026-12-12T12:00:00Z",
            "created_by_uuid": "employee-uuid-1",
            "expires_at": "2099-12-31T23:59:59Z",
        })
        return plaintext

    def test_lists_tickets_with_status_filter_and_limit(self) -> None:
        response = self.client.get(
            "/mcp-api/v1/tickets?status=OPEN&limit=1",
            headers=self.auth_headers,
        )

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.headers["Cache-Control"], "no-store")
        self.assertEqual(response.get_json(), {
            "tickets": [{
                "ticket_number": "TKT-2026-0001",
                "ticket_subject": "First ticket",
                "ticket_status": "Open",
                "ticket_notes": [],
                "ticket_worknotes": [],
                "ticket_resolution_notes": [],
                "ticket_queue": "support",
                "assigned_to": None,
                "ticket_acknowledged_timestamp": None,
            }],
            "count": 1,
            "total": 1,
            "limit": 1,
            "offset": 0,
        })

    def test_lists_and_gets_changes(self) -> None:
        listing = self.client.get(
            "/mcp-api/v1/changes?status=APPROVED",
            headers=self.auth_headers,
        )
        detail = self.client.get(
            "/mcp-api/v1/changes/CHG-2026-0002",
            headers=self.auth_headers,
        )

        self.assertEqual(listing.status_code, 200)
        self.assertEqual(listing.get_json()["count"], 1)
        self.assertEqual(
            listing.get_json()["changes"][0]["change_number"],
            "CHG-2026-0002",
        )
        self.assertEqual(detail.status_code, 200)
        self.assertEqual(
            detail.get_json()["change"]["change_status"],
            "approved",
        )

    def test_gets_ticket_and_handles_unknown_number(self) -> None:
        found = self.client.get(
            "/mcp-api/v1/tickets/TKT-2026-0001",
            headers=self.auth_headers,
        )
        missing = self.client.get(
            "/mcp-api/v1/tickets/TKT-2026-9999",
            headers=self.auth_headers,
        )

        self.assertEqual(found.status_code, 200)
        self.assertEqual(
            found.get_json()["ticket"]["ticket_subject"],
            "First ticket",
        )
        self.assertEqual(missing.status_code, 404)
        self.assertEqual(missing.get_json(), {"error": "Ticket not found"})

    def test_invalid_limits_and_status_filters_are_rejected(self) -> None:
        for query in ("limit=abc", "limit=0", "limit=101", "status=%20"):
            with self.subTest(query=query):
                response = self.client.get(
                    f"/mcp-api/v1/tickets?{query}",
                    headers=self.auth_headers,
                )
                self.assertEqual(response.status_code, 400)

    def _write_numbered_records(self, record_count: int) -> None:
        """Store tickets and changes in creation order, alternating status."""
        sequences = range(1, record_count + 1)
        self._write_json(self.ticket_file, [
            {
                "ticket_number": f"TKT-2026-{sequence:04d}",
                "ticket_status": "Open" if sequence % 2 else "Closed",
            }
            for sequence in sequences
        ])
        self._write_json(self.change_file, [
            {
                "change_number": f"CHG-2026-{sequence:04d}",
                "change_status": "approved" if sequence % 2 else "draft",
            }
            for sequence in sequences
        ])

    def _get_page(self, collection: str, query: str) -> dict:
        response = self.client.get(
            f"/mcp-api/v1/{collection}?{query}",
            headers=self.auth_headers,
        )
        self.assertEqual(response.status_code, 200)
        return response.get_json()

    def test_paging_returns_every_record_once_newest_first(self) -> None:
        self._write_numbered_records(250)
        original_tickets = self.ticket_file.read_bytes()
        original_changes = self.change_file.read_bytes()

        for collection, number_field, prefix in (
            ("tickets", "ticket_number", "TKT"),
            ("changes", "change_number", "CHG"),
        ):
            with self.subTest(collection=collection):
                returned_numbers = []
                for offset in (0, 100, 200):
                    page = self._get_page(
                        collection,
                        f"limit=100&offset={offset}",
                    )
                    self.assertEqual(page["total"], 250)
                    self.assertEqual(page["offset"], offset)
                    returned_numbers.extend(
                        record[number_field] for record in page[collection]
                    )
                self.assertEqual(returned_numbers, [
                    f"{prefix}-2026-{sequence:04d}"
                    for sequence in range(250, 0, -1)
                ])

        self.assertEqual(self.ticket_file.read_bytes(), original_tickets)
        self.assertEqual(self.change_file.read_bytes(), original_changes)

    def test_offset_applies_after_status_filter(self) -> None:
        self._write_numbered_records(10)

        for collection, number_field, status, expected_number in (
            ("tickets", "ticket_number", "open", "TKT-2026-0007"),
            ("changes", "change_number", "approved", "CHG-2026-0007"),
        ):
            with self.subTest(collection=collection):
                page = self._get_page(
                    collection,
                    f"status={status}&limit=1&offset=1",
                )
                self.assertEqual(page["total"], 5)
                self.assertEqual(page["count"], 1)
                self.assertEqual(
                    page[collection][0][number_field],
                    expected_number,
                )

    def test_offset_defaults_to_zero_and_past_end_is_empty(self) -> None:
        for collection in ("tickets", "changes"):
            with self.subTest(collection=collection):
                self.assertEqual(
                    self._get_page(collection, "limit=1"),
                    self._get_page(collection, "limit=1&offset=0"),
                )
                for offset in (2, 1000):
                    page = self._get_page(collection, f"offset={offset}")
                    self.assertEqual(page[collection], [])
                    self.assertEqual(page["count"], 0)
                    self.assertEqual(page["total"], 2)

    def test_invalid_offsets_are_rejected(self) -> None:
        for collection in ("tickets", "changes"):
            for offset in ("-1", "abc", "1.5", ""):
                with self.subTest(collection=collection, offset=offset):
                    response = self.client.get(
                        f"/mcp-api/v1/{collection}?offset={offset}",
                        headers=self.auth_headers,
                    )
                    self.assertEqual(response.status_code, 400)
                    self.assertIn("offset", response.get_json()["error"])

    def test_authentication_and_role_requirements_are_enforced(self) -> None:
        missing_key = self.client.get("/mcp-api/v1/tickets")
        self.assertEqual(missing_key.status_code, 401)
        self.assertEqual(
            missing_key.get_json(),
            {"error": "Unauthorized"},
        )

        insufficient_role_key = self._create_api_key(
            roles=["hr_technician"],
        )
        forbidden = self.client.get(
            "/mcp-api/v1/changes",
            headers={"Authorization": f"Bearer {insufficient_role_key}"},
        )
        self.assertEqual(forbidden.status_code, 403)
        self.assertEqual(forbidden.get_json(), {"error": "Forbidden"})

    def test_session_only_requests_are_rejected(self) -> None:
        with self.client.session_transaction() as session:
            session["technician"] = "alice"
            session["roles"] = ["itsm_technician"]

        response = self.client.get("/mcp-api/v1/tickets")

        self.assertEqual(response.status_code, 401)
        self.assertEqual(response.get_json(), {"error": "Unauthorized"})

    def test_authentication_logs_do_not_include_plaintext_api_keys(self) -> None:
        presented_secret = f"{self.api_key.rsplit('_', 1)[0]}_{'B' * 43}"

        with self.assertLogs("goobydesk.api_keys", level="WARNING") as logs:
            response = self.client.get(
                "/mcp-api/v1/tickets",
                headers={"Authorization": f"Bearer {presented_secret}"},
            )

        self.assertEqual(response.status_code, 401)
        self.assertNotIn(presented_secret, "\n".join(logs.output))

    def test_read_requests_do_not_modify_ticket_or_change_files(self) -> None:
        original_tickets = self.ticket_file.read_bytes()
        original_changes = self.change_file.read_bytes()

        for endpoint in (
            "/mcp-api/v1/tickets",
            "/mcp-api/v1/tickets/TKT-2026-0001",
            "/mcp-api/v1/changes",
            "/mcp-api/v1/changes/CHG-2026-0001",
        ):
            response = self.client.get(endpoint, headers=self.auth_headers)
            self.assertEqual(response.status_code, 200)

        self.assertEqual(self.ticket_file.read_bytes(), original_tickets)
        self.assertEqual(self.change_file.read_bytes(), original_changes)

    def test_retired_api_v1_urls_return_not_found(self) -> None:
        for endpoint in (
            "/api/v1/tickets",
            "/api/v1/tickets/TKT-2026-0001",
            "/api/v1/changes",
            "/api/v1/changes/CHG-2026-0001",
            "/api/v1/me",
        ):
            with self.subTest(endpoint=endpoint):
                response = self.client.get(endpoint, headers=self.auth_headers)
                self.assertEqual(response.status_code, 404)


if __name__ == "__main__":
    unittest.main()
