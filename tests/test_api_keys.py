#!/usr/bin/env python3
"""Tests for user-level API keys and live RBAC authentication."""
from __future__ import annotations

import json
import os
import tempfile
import unittest
from datetime import datetime, timezone

from app import app
from local_handlers.api_key_auth import generate_api_key
from local_handlers.auth_decorators import (
    ROLE_ADMIN,
    ROLE_ITSM_TECH,
    resolve_employee_roles,
    roles_satisfy,
)
from storage.api_key_store import ApiKeyStore


class ApiKeyTests(unittest.TestCase):
    """Exercise API-key storage, authentication, and management."""

    def setUp(self) -> None:
        self.temp_directory = tempfile.TemporaryDirectory()
        self.employee_file = os.path.join(
            self.temp_directory.name,
            "employee_auth.json",
        )
        self.hr_file = os.path.join(
            self.temp_directory.name,
            "hr_file.json",
        )
        self.api_key_file = os.path.join(
            self.temp_directory.name,
            "api_keys.json",
        )
        self.ticket_file = os.path.join(
            self.temp_directory.name,
            "tickets.json",
        )
        self._write_json(self.employee_file, [
            {
                "uuid": "employee-uuid-1",
                "tech_username": "alice",
                "password_hash": "unused",
                "roles": ["itsm_technician"],
                "role": "itsm_technician",
                "account_locked": False,
                "login_enabled": True,
            }
        ])
        self._write_json(self.hr_file, [
            {
                "uuid": "employee-uuid-1",
                "access": {
                    "role": "itsm_technician",
                    "account_locked": False,
                    "login_enabled": True,
                },
            }
        ])
        self._write_json(self.api_key_file, [])
        self._write_json(self.ticket_file, [])

        self.app = app
        self.app.config["TESTING"] = True
        self.app.config["SERVER_NAME"] = "localhost.test"
        self.app.secret_key = "test-api-key-secret"
        self.app.config["LOADED_CONFIG"] = {
            "core": {
                "employee_auth_file": self.employee_file,
                "hr_file": self.hr_file,
                "api_keys_file": self.api_key_file,
                "tickets_file": self.ticket_file,
            }
        }
        self.client = self.app.test_client()
        self.key_store = ApiKeyStore(self.api_key_file)

    def tearDown(self) -> None:
        self.temp_directory.cleanup()

    def _write_json(self, path: str, payload) -> None:
        with open(path, "w", encoding="utf-8") as handle:
            json.dump(payload, handle)

    def _read_json(self, path: str):
        with open(path, "r", encoding="utf-8") as handle:
            return json.load(handle)

    def _set_session(self, username: str = "alice", roles=None) -> None:
        if roles is None:
            roles = [ROLE_ITSM_TECH]
        with self.client.session_transaction() as session:
            session["technician"] = username
            session["roles"] = roles

    def _create_key(
        self,
        name: str = "Test key",
        expires_at: str | None = None,
        revoked: bool = False,
    ) -> tuple[str, dict]:
        plaintext, key_id, key_hash = generate_api_key()
        if expires_at is None:
            expires_at = "2099-12-31T23:59:59Z"
        record = {
            "key_id": key_id,
            "key_hash": key_hash,
            "employee_uuid": "employee-uuid-1",
            "name": name,
            "allowed_roles": None,
            "created_at": "2026-12-12T12:00:00Z",
            "created_by_uuid": "employee-uuid-1",
            "expires_at": expires_at,
            "last_used_at": None,
            "revoked_at": "2026-12-12T12:30:00Z" if revoked else None,
            "revoked_by_uuid": "employee-uuid-1" if revoked else None,
            "rotated_from": None,
            "rotated_to": None,
        }
        self.key_store.add(record)
        return plaintext, record

    def test_generated_key_format_and_hash_storage(self) -> None:
        plaintext, key_id, key_hash = generate_api_key()
        self.assertRegex(
            plaintext,
            r"^gdk_[0-9a-f]{12}_[A-Za-z0-9_-]{43}$",
        )
        self.assertRegex(key_hash, r"^[0-9a-f]{64}$")

        stored_plaintext, record = self._create_key()
        stored_records = self._read_json(self.api_key_file)
        serialized = json.dumps(stored_records)
        self.assertNotIn(stored_plaintext, serialized)
        self.assertEqual(record["key_hash"], stored_records[0]["key_hash"])

    def test_valid_key_returns_live_identity_and_roles(self) -> None:
        plaintext, _record = self._create_key()
        response = self.client.get(
            "/api/v1/me",
            headers={"Authorization": f"Bearer {plaintext}"},
        )
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.headers["Cache-Control"], "no-store")
        payload = response.get_json()
        self.assertEqual(payload["username"], "alice")
        self.assertEqual(payload["employee_uuid"], "employee-uuid-1")
        self.assertEqual(payload["roles"], ["itsm_technician"])

    def test_invalid_key_failures_share_public_response(self) -> None:
        plaintext, _record = self._create_key()
        headers = {"Authorization": f"Bearer {plaintext}"}
        valid_key_id = plaintext.split("_")[1]
        malformed_headers = (
            {},
            {"Authorization": "Basic secret"},
            {"Authorization": "Bearer malformed"},
            {"Authorization": f"Bearer gdk_{valid_key_id}_{'A' * 43}"},
        )

        for request_headers in malformed_headers:
            response = self.client.get(
                "/api/v1/me",
                headers=request_headers,
            )
            self.assertEqual(response.status_code, 401)
            self.assertEqual(response.get_json(), {"error": "Unauthorized"})
            self.assertIn("Bearer", response.headers["WWW-Authenticate"])

        wrong_secret = plaintext.rsplit("_", 1)[0] + "_"
        wrong_secret += "B" * 43
        response = self.client.get(
            "/api/v1/me",
            headers={"Authorization": f"Bearer {wrong_secret}"},
        )
        self.assertEqual(response.status_code, 401)
        self.assertEqual(response.get_json(), {"error": "Unauthorized"})

    def test_expired_and_revoked_keys_are_rejected(self) -> None:
        expired_plaintext, _record = self._create_key(
            name="Expired",
            expires_at="2020-01-01T00:00:00Z",
        )
        expired_response = self.client.get(
            "/api/v1/me",
            headers={"Authorization": f"Bearer {expired_plaintext}"},
        )
        self.assertEqual(expired_response.status_code, 401)

        revoked_plaintext, _record = self._create_key(
            name="Revoked",
            revoked=True,
        )
        revoked_response = self.client.get(
            "/api/v1/me",
            headers={"Authorization": f"Bearer {revoked_plaintext}"},
        )
        self.assertEqual(revoked_response.status_code, 401)

    def test_account_lock_from_auth_or_hr_record_is_enforced(self) -> None:
        plaintext, _record = self._create_key()

        employees = self._read_json(self.employee_file)
        employees[0]["account_locked"] = True
        self._write_json(self.employee_file, employees)
        auth_locked_response = self.client.get(
            "/api/v1/me",
            headers={"Authorization": f"Bearer {plaintext}"},
        )
        self.assertEqual(auth_locked_response.status_code, 401)

        employees[0]["account_locked"] = False
        self._write_json(self.employee_file, employees)
        hr_records = self._read_json(self.hr_file)
        hr_records[0]["access"]["login_enabled"] = False
        self._write_json(self.hr_file, hr_records)
        hr_disabled_response = self.client.get(
            "/api/v1/me",
            headers={"Authorization": f"Bearer {plaintext}"},
        )
        self.assertEqual(hr_disabled_response.status_code, 401)

    def test_terminated_employees_cannot_use_api_keys_after_rehire(self) -> None:
        plaintext, _record = self._create_key()
        hr_records = self._read_json(self.hr_file)
        hr_records[0]["employment"] = {
            "status": "terminated",
            "termination_date": None,
        }
        self._write_json(self.hr_file, hr_records)

        terminated_response = self.client.get(
            "/api/v1/me",
            headers={"Authorization": f"Bearer {plaintext}"},
        )
        self.assertEqual(terminated_response.status_code, 401)

        hr_records[0]["employment"] = {
            "status": "active",
            "termination_date": None,
        }
        self._write_json(self.hr_file, hr_records)
        rehire_response = self.client.get(
            "/api/v1/me",
            headers={"Authorization": f"Bearer {plaintext}"},
        )
        self.assertEqual(rehire_response.status_code, 200)

    def test_api_keys_respect_effective_employment_termination_date(self) -> None:
        plaintext, _record = self._create_key()
        hr_records = self._read_json(self.hr_file)
        hr_records[0]["employment"] = {
            "status": "active",
            "termination_date": "2099-12-31",
        }
        self._write_json(self.hr_file, hr_records)

        future_response = self.client.get(
            "/api/v1/me",
            headers={"Authorization": f"Bearer {plaintext}"},
        )
        self.assertEqual(future_response.status_code, 200)

        today = datetime.now(timezone.utc).date().isoformat()
        hr_records[0]["employment"]["termination_date"] = today
        self._write_json(self.hr_file, hr_records)
        current_response = self.client.get(
            "/api/v1/me",
            headers={"Authorization": f"Bearer {plaintext}"},
        )
        self.assertEqual(current_response.status_code, 401)

    def test_role_changes_are_read_live(self) -> None:
        plaintext, _record = self._create_key()
        employees = self._read_json(self.employee_file)
        employees[0]["roles"] = ["admin"]
        employees[0]["role"] = "admin"
        self._write_json(self.employee_file, employees)

        response = self.client.get(
            "/api/v1/me",
            headers={"Authorization": f"Bearer {plaintext}"},
        )
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.get_json()["roles"], ["admin"])

    def test_api_keys_link_is_in_main_navigation_not_queue_navigation(self) -> None:
        self._set_session()
        dashboard_response = self.client.get("/itsm/")
        self.assertEqual(dashboard_response.status_code, 200)
        dashboard_body = dashboard_response.get_data(as_text=True)
        self.assertIn("Reports</a> | <a", dashboard_body)
        self.assertIn("API Keys</a>", dashboard_body)

        queue_response = self.client.get("/itsm/queue/support")
        self.assertEqual(queue_response.status_code, 200)
        queue_body = queue_response.get_data(as_text=True)
        queue_navigation = queue_body.split("<nav class=\"queue-links\">", 1)[1].split(
            "</nav>",
            1,
        )[0]
        self.assertNotIn("API Keys", queue_navigation)
        self.assertIn("Reports</a> | <a", queue_body)
        self.assertIn("API Keys</a>", queue_body)

    def test_management_create_requires_session_and_csrf(self) -> None:
        unauthorized = self.client.post(
            "/account/api-keys",
            data={"name": "MCP", "expiry_days": "90"},
        )
        self.assertEqual(unauthorized.status_code, 302)

        self._set_session()
        page = self.client.get("/account/api-keys")
        self.assertEqual(page.status_code, 200)
        with self.client.session_transaction() as session:
            csrf_token = session["api_key_csrf_token"]

        missing_csrf = self.client.post(
            "/account/api-keys",
            data={"name": "MCP", "expiry_days": "90"},
        )
        self.assertEqual(missing_csrf.status_code, 403)

        created = self.client.post(
            "/account/api-keys",
            data={
                "name": "MCP",
                "expiry_days": "90",
                "csrf_token": csrf_token,
            },
        )
        self.assertEqual(created.status_code, 200)
        body = created.get_data(as_text=True)
        self.assertRegex(body, r"gdk_[0-9a-f]{12}_[A-Za-z0-9_-]{43}")

        records = self._read_json(self.api_key_file)
        self.assertEqual(len(records), 1)
        self.assertNotIn(records[0]["key_hash"], body)

    def test_api_key_cannot_manage_keys(self) -> None:
        plaintext, _record = self._create_key()
        response = self.client.post(
            "/account/api-keys",
            headers={"Authorization": f"Bearer {plaintext}"},
            data={"name": "MCP", "expiry_days": "90"},
        )
        self.assertIn(response.status_code, (401, 302, 403))

    def test_revoke_and_rotate_change_key_status(self) -> None:
        plaintext, record = self._create_key(name="Rotate me")
        key_id = record["key_id"]
        self._set_session()
        page = self.client.get("/account/api-keys")
        self.assertEqual(page.status_code, 200)
        with self.client.session_transaction() as session:
            csrf_token = session["api_key_csrf_token"]

        rotated = self.client.post(
            f"/account/api-keys/{key_id}/rotate",
            data={"csrf_token": csrf_token},
        )
        self.assertEqual(rotated.status_code, 200)
        body = rotated.get_data(as_text=True)
        self.assertRegex(body, r"gdk_[0-9a-f]{12}_[A-Za-z0-9_-]{43}")

        records = self._read_json(self.api_key_file)
        old_record = next(
            item for item in records if item["key_id"] == key_id
        )
        self.assertIsNotNone(old_record["revoked_at"])

        new_record = next(
            item for item in records if item["key_id"] != key_id
        )
        revoked = self.client.post(
            f"/account/api-keys/{new_record['key_id']}/revoke",
            data={"csrf_token": csrf_token},
        )
        self.assertEqual(revoked.status_code, 302)
        records = self._read_json(self.api_key_file)
        revoked_record = next(
            item
            for item in records
            if item["key_id"] == new_record["key_id"]
        )
        self.assertIsNotNone(revoked_record["revoked_at"])

    def test_role_helpers_preserve_session_role_semantics(self) -> None:
        employee = {"roles": ["itsm_technician"], "role": "itsm_technician"}
        self.assertEqual(resolve_employee_roles(employee), ["itsm_technician"])
        self.assertTrue(
            roles_satisfy(["admin"], ("itsm_technician",), require_all=False)
        )
        self.assertTrue(roles_satisfy(["itsm_technician"], ("*",)))
        self.assertFalse(
            roles_satisfy(
                ["itsm_technician"],
                ("hr_technician",),
                require_all=False,
            )
        )

    def test_last_used_update_is_throttled(self) -> None:
        plaintext, record = self._create_key()
        key_id = record["key_id"]
        self.assertTrue(
            self.key_store.touch_last_used(key_id, "2026-12-12T12:00:00Z")
        )
        self.assertFalse(
            self.key_store.touch_last_used(key_id, "2026-12-12T12:04:59Z")
        )
        self.assertTrue(
            self.key_store.touch_last_used(key_id, "2026-12-12T12:05:01Z")
        )


if __name__ == "__main__":
    unittest.main()
