#!/usr/bin/env python3
"""Tests for user-level API keys and live RBAC authentication."""
from __future__ import annotations

import json
import multiprocessing
import os
import re
import tempfile
import threading
import unittest
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from unittest.mock import patch

from app import app
from local_handlers.api_key_auth import generate_api_key
from local_handlers.auth_decorators import (
    ROLE_ADMIN,
    ROLE_ITSM_TECH,
    resolve_employee_roles,
    roles_satisfy,
)
from storage.api_key_store import DEFAULT_MAX_ACTIVE_KEYS, ApiKeyLimitError, ApiKeyStore

CONCURRENCY_TIMEOUT_SECONDS = 60
ROTATION_ATTEMPTS = 8
RACE_ROUNDS = 20
PROCESS_JOIN_SECONDS = 60
RACE_KEY_LIMIT = 10


def build_key_record(name: str, owner: str = "employee-uuid-1") -> dict:
    """Return a valid active key record for an owner."""
    _, key_id, key_hash = generate_api_key()
    return {
        "key_id": key_id,
        "key_hash": key_hash,
        "employee_uuid": owner,
        "name": name,
        "created_at": "2026-12-12T12:00:00Z",
        "created_by_uuid": owner,
        "expires_at": "2099-12-31T23:59:59Z",
    }


def run_overlapping(operations: list, barrier_timeout: float = 30) -> list:
    """Run callables in threads released together by a barrier; return results in order."""
    barrier = threading.Barrier(len(operations), timeout=barrier_timeout)

    def run(operation):
        barrier.wait()
        return operation()

    with ThreadPoolExecutor(max_workers=len(operations)) as executor:
        futures = [executor.submit(run, operation) for operation in operations]
        return [future.result(timeout=CONCURRENCY_TIMEOUT_SECONDS) for future in futures]


def create_keys_in_process(key_path: str, owner: str, records: list, barrier) -> None:
    """Add records through a new store each time, after all workers are ready."""
    barrier.wait(timeout=PROCESS_JOIN_SECONDS)
    for record in records:
        ApiKeyStore(key_path, max_active_keys=RACE_KEY_LIMIT).add({**record, "employee_uuid": owner, "created_by_uuid": owner})


def revoke_key_in_process(key_path: str, key_id: str, barrier) -> None:
    """Revoke a key through a new store, after all workers are ready."""
    barrier.wait(timeout=PROCESS_JOIN_SECONDS)
    ApiKeyStore(key_path).revoke(key_id)


def rotate_key_in_process(key_path: str, key_id: str, replacement: dict, barrier) -> None:
    """Rotate a key through a new store, after all workers are ready."""
    barrier.wait(timeout=PROCESS_JOIN_SECONDS)
    ApiKeyStore(key_path).rotate(key_id, replacement)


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

    def _build_record(
        self,
        name: str = "Test key",
        expires_at: str = "2099-12-31T23:59:59Z",
    ) -> tuple[str, dict]:
        plaintext, key_id, key_hash = generate_api_key()
        record = {
            "key_id": key_id,
            "key_hash": key_hash,
            "employee_uuid": "employee-uuid-1",
            "name": name,
            "created_at": "2026-12-12T12:00:00Z",
            "created_by_uuid": "employee-uuid-1",
            "expires_at": expires_at,
        }
        return plaintext, record

    def _create_key(
        self,
        name: str = "Test key",
        expires_at: str = "2099-12-31T23:59:59Z",
    ) -> tuple[str, dict]:
        plaintext, record = self._build_record(name, expires_at)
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

    def test_expired_and_legacy_revoked_keys_are_rejected(self) -> None:
        expired_plaintext, expired_record = self._build_record(
            name="Expired",
            expires_at="2020-01-01T00:00:00Z",
        )
        self._write_json(self.api_key_file, [expired_record])
        expired_response = self.client.get(
            "/api/v1/me",
            headers={"Authorization": f"Bearer {expired_plaintext}"},
        )
        self.assertEqual(expired_response.status_code, 401)

        legacy_plaintext, _record = self._create_key(name="Legacy")
        stored = self._read_json(self.api_key_file)
        stored[0]["revoked_at"] = "2026-12-12T12:30:00Z"
        self._write_json(self.api_key_file, stored)
        legacy_response = self.client.get(
            "/api/v1/me",
            headers={"Authorization": f"Bearer {legacy_plaintext}"},
        )
        self.assertEqual(legacy_response.status_code, 401)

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
        self.assertEqual(
            set(records[0]),
            {
                "key_id",
                "key_hash",
                "employee_uuid",
                "name",
                "created_at",
                "created_by_uuid",
                "expires_at",
            },
        )
        self.assertNotIn(records[0]["key_hash"], body)

    def test_api_key_cannot_manage_keys(self) -> None:
        plaintext, _record = self._create_key()
        response = self.client.post(
            "/account/api-keys",
            headers={"Authorization": f"Bearer {plaintext}"},
            data={"name": "MCP", "expiry_days": "90"},
        )
        self.assertIn(response.status_code, (401, 302, 403))

    def test_rotate_replaces_key_and_revoke_deletes_it(self) -> None:
        old_plaintext, record = self._create_key(name="Rotate me")
        key_id = record["key_id"]
        self._set_session()
        self.client.get("/account/api-keys")
        with self.client.session_transaction() as session:
            csrf_token = session["api_key_csrf_token"]

        rotated = self.client.post(
            f"/account/api-keys/{key_id}/rotate",
            data={"csrf_token": csrf_token},
        )
        self.assertEqual(rotated.status_code, 200)
        new_plaintext = re.search(
            r"gdk_[0-9a-f]{12}_[A-Za-z0-9_-]{43}",
            rotated.get_data(as_text=True),
        ).group(0)

        records = self._read_json(self.api_key_file)
        self.assertEqual(len(records), 1)
        self.assertNotEqual(records[0]["key_id"], key_id)
        self.assertEqual(records[0]["name"], "Rotate me")
        old_response = self.client.get(
            "/api/v1/me",
            headers={"Authorization": f"Bearer {old_plaintext}"},
        )
        self.assertEqual(old_response.status_code, 401)
        new_response = self.client.get(
            "/api/v1/me",
            headers={"Authorization": f"Bearer {new_plaintext}"},
        )
        self.assertEqual(new_response.status_code, 200)

        revoked = self.client.post(
            f"/account/api-keys/{records[0]['key_id']}/revoke",
            data={"csrf_token": csrf_token},
        )
        self.assertEqual(revoked.status_code, 302)
        self.assertEqual(self._read_json(self.api_key_file), [])
        revoked_response = self.client.get(
            "/api/v1/me",
            headers={"Authorization": f"Bearer {new_plaintext}"},
        )
        self.assertEqual(revoked_response.status_code, 401)

    def test_rotation_requires_an_active_source_key(self) -> None:
        _plaintext, expired_record = self._build_record(
            name="Expired",
            expires_at="2020-01-01T00:00:00Z",
        )
        self._write_json(self.api_key_file, [expired_record])
        _replacement_plaintext, replacement = self._build_record("Replacement")

        self.assertFalse(
            self.key_store.rotate(expired_record["key_id"], replacement)
        )
        self.assertFalse(self.key_store.rotate("0" * 12, replacement))
        self.assertEqual(
            [item["key_id"] for item in self._read_json(self.api_key_file)],
            [expired_record["key_id"]],
        )

    def test_store_rejects_secret_bearing_and_unrecognized_fields(self) -> None:
        plaintext, record = self._build_record(name="Leaky")
        record["api_key"] = plaintext
        with self.assertRaises(ValueError):
            self.key_store.add(record)
        self.assertEqual(self._read_json(self.api_key_file), [])

    def test_store_rejects_already_expired_records(self) -> None:
        _plaintext, record = self._build_record(
            name="Stale",
            expires_at="2020-01-01T00:00:00Z",
        )
        with self.assertRaises(ValueError):
            self.key_store.add(record)
        self.assertEqual(self._read_json(self.api_key_file), [])

    def test_active_key_limit_and_duplicate_names_are_enforced(self) -> None:
        self._create_key(name="First")
        self._set_session()
        self.client.get("/account/api-keys")
        with self.client.session_transaction() as session:
            csrf_token = session["api_key_csrf_token"]

        duplicate = self.client.post(
            "/account/api-keys",
            data={"name": "first", "expiry_days": "90", "csrf_token": csrf_token},
        )
        self.assertEqual(duplicate.status_code, 400)
        self.assertIn(
            "An active API key with that name already exists.",
            duplicate.get_data(as_text=True),
        )

        for index in range(DEFAULT_MAX_ACTIVE_KEYS - 1):
            self._create_key(name=f"Key {index}")
        overflow = self.client.post(
            "/account/api-keys",
            data={"name": "Overflow", "expiry_days": "90", "csrf_token": csrf_token},
        )
        self.assertEqual(overflow.status_code, 400)
        self.assertIn(
            f"maximum of {DEFAULT_MAX_ACTIVE_KEYS} active API keys",
            overflow.get_data(as_text=True),
        )
        self.assertEqual(len(self._read_json(self.api_key_file)), DEFAULT_MAX_ACTIVE_KEYS)

    def _create_while_another_request_adds(self, competing_name: str, name: str):
        """Submit a create request while another one adds a key mid-request."""
        self._set_session()
        self.client.get("/account/api-keys")
        with self.client.session_transaction() as session:
            csrf_token = session["api_key_csrf_token"]

        def add_competing_key() -> tuple[str, str, str]:
            self._create_key(name=competing_name)
            return generate_api_key()

        with patch("blueprints.api_keys_module.generate_api_key", side_effect=add_competing_key):
            return self.client.post(
                "/account/api-keys",
                data={"name": name, "expiry_days": "90", "csrf_token": csrf_token},
            )

    def _post_create(self, name: str):
        self._set_session()
        self.client.get("/account/api-keys")
        with self.client.session_transaction() as session:
            csrf_token = session["api_key_csrf_token"]
        return self.client.post(
            "/account/api-keys",
            data={"name": name, "expiry_days": "90", "csrf_token": csrf_token},
        )

    def _set_core_setting(self, value) -> None:
        self.app.config["LOADED_CONFIG"]["core"]["max_api_keys_per_user"] = value

    def test_configured_limit_changes_enforced_limit_and_message(self) -> None:
        for configured in (5, "5"):
            self._write_json(self.api_key_file, [])
            self._set_core_setting(configured)
            for index in range(5):
                self.assertEqual(self._post_create(f"Key {index}").status_code, 200)
            response = self._post_create("Overflow")
            self.assertEqual(response.status_code, 400)
            self.assertIn("maximum of 5 active API keys", response.get_data(as_text=True))
            self.assertEqual(len(self._read_json(self.api_key_file)), 5)

    def test_missing_setting_uses_default_without_warning(self) -> None:
        with self.assertNoLogs("goobydesk.api_keys", level="WARNING"):
            self._post_create("First")
        self.assertEqual(
            self.key_store.max_active_keys,
            DEFAULT_MAX_ACTIVE_KEYS,
        )

    def test_invalid_setting_uses_default_and_logs_warning(self) -> None:
        for invalid in (0, -2, True, False, "abc", "0", "-1", 2.5, [], None):
            self._write_json(self.api_key_file, [])
            self._set_core_setting(invalid)
            with self.assertLogs("goobydesk.api_keys", level="WARNING"):
                for index in range(DEFAULT_MAX_ACTIVE_KEYS):
                    self.assertEqual(self._post_create(f"Key {index}").status_code, 200)
                response = self._post_create("Overflow")
            self.assertEqual(response.status_code, 400, invalid)
            self.assertIn(
                f"maximum of {DEFAULT_MAX_ACTIVE_KEYS} active API keys",
                response.get_data(as_text=True),
            )

    def test_store_rejects_invalid_limit(self) -> None:
        for invalid in (0, -1, True, "3", 1.5):
            with self.assertRaises(ValueError):
                ApiKeyStore(self.api_key_file, max_active_keys=invalid)

    def test_over_limit_user_can_authenticate_rotate_and_revoke_but_not_create(self) -> None:
        over_limit = ApiKeyStore(self.api_key_file, max_active_keys=6)
        records = [self._build_record(f"Key {index}") for index in range(6)]
        for _, record in records:
            over_limit.add(record)
        self._set_core_setting(3)

        plaintext, first = records[0]
        self.assertEqual(
            self.app.test_client().get(
                "/api/v1/tickets",
                headers={"Authorization": f"Bearer {plaintext}"},
            ).status_code,
            200,
        )
        self.assertEqual(self._post_create("Overflow").status_code, 400)
        with self.client.session_transaction() as session:
            csrf_token = session["api_key_csrf_token"]
        rotated = self.client.post(
            f"/account/api-keys/{first['key_id']}/rotate",
            data={"csrf_token": csrf_token},
        )
        self.assertEqual(rotated.status_code, 200)
        _, second = records[1]
        revoked = self.client.post(
            f"/account/api-keys/{second['key_id']}/revoke",
            data={"csrf_token": csrf_token},
        )
        self.assertEqual(revoked.status_code, 302)
        self.assertEqual(len(self._read_json(self.api_key_file)), 5)

    def test_simultaneous_create_cannot_exceed_limit(self) -> None:
        for index in range(DEFAULT_MAX_ACTIVE_KEYS - 1):
            self._create_key(name=f"Key {index}")
        response = self._create_while_another_request_adds("Competing", "Overflow")

        self.assertEqual(response.status_code, 400)
        names = [record["name"] for record in self._read_json(self.api_key_file)]
        self.assertEqual(len(names), DEFAULT_MAX_ACTIVE_KEYS)
        self.assertNotIn("Overflow", names)

    def test_simultaneous_create_cannot_duplicate_name(self) -> None:
        response = self._create_while_another_request_adds("Backup", "backup")

        self.assertEqual(response.status_code, 400)
        names = [record["name"] for record in self._read_json(self.api_key_file)]
        self.assertEqual(names, ["Backup"])

    def test_threads_cannot_exceed_owner_limits(self) -> None:
        def try_to_add(name: str) -> bool:
            _, record = self._build_record(name=name)
            try:
                return ApiKeyStore(self.api_key_file).add(record)
            except ApiKeyLimitError:
                return False

        names = [f"Key {index}" for index in range(15)] * 2
        with ThreadPoolExecutor(max_workers=10) as executor:
            results = list(executor.map(try_to_add, names))

        stored_names = [record["name"] for record in self._read_json(self.api_key_file)]
        self.assertEqual(results.count(True), DEFAULT_MAX_ACTIVE_KEYS)
        self.assertEqual(len(stored_names), DEFAULT_MAX_ACTIVE_KEYS)
        self.assertEqual(len(set(stored_names)), DEFAULT_MAX_ACTIVE_KEYS)

    def test_limits_ignore_expired_keys_and_other_owners(self) -> None:
        _, expired = self._build_record(expires_at="2020-01-01T00:00:00Z")
        others = [
            {**self._build_record(name=f"Other {index}")[1], "employee_uuid": "employee-uuid-2"}
            for index in range(DEFAULT_MAX_ACTIVE_KEYS)
        ]
        self._write_json(self.api_key_file, [expired, *others])
        _, record = self._build_record(name="Test key")
        self.assertTrue(self.key_store.add(record))

    def test_revoke_racing_with_creates_loses_nothing(self) -> None:
        owners = [f"owner-{index}" for index in range(4)]
        victim = build_key_record("Victim")
        self.assertTrue(ApiKeyStore(self.api_key_file, max_active_keys=RACE_KEY_LIMIT).add(victim))
        created = [
            build_key_record(f"Key {index}", owner)
            for owner in owners
            for index in range(5)
        ]
        operations = [lambda: ApiKeyStore(self.api_key_file, max_active_keys=RACE_KEY_LIMIT).revoke(victim["key_id"])]
        operations += [
            (lambda record=record: ApiKeyStore(self.api_key_file, max_active_keys=RACE_KEY_LIMIT).add(record))
            for record in created
        ]
        results = run_overlapping(operations)

        self.assertTrue(results[0])
        self.assertTrue(all(results[1:]))
        stored_ids = {record["key_id"] for record in self._read_json(self.api_key_file)}
        self.assertNotIn(victim["key_id"], stored_ids)
        self.assertEqual(stored_ids, {record["key_id"] for record in created})

    def test_simultaneous_rotations_of_one_key_keep_one_replacement(self) -> None:
        original = build_key_record("Original")
        self.assertTrue(ApiKeyStore(self.api_key_file).add(original))
        replacements = [build_key_record(f"Rotated {index}") for index in range(ROTATION_ATTEMPTS)]
        results = run_overlapping([
            (lambda record=record: ApiKeyStore(self.api_key_file).rotate(original["key_id"], record))
            for record in replacements
        ])

        self.assertEqual(results.count(True), 1)
        stored_ids = [record["key_id"] for record in self._read_json(self.api_key_file)]
        winner = replacements[results.index(True)]
        self.assertEqual(stored_ids, [winner["key_id"]])

    def test_revoke_racing_with_rotate_removes_the_old_key(self) -> None:
        for _ in range(RACE_ROUNDS):
            original = build_key_record("Original")
            self._write_json(self.api_key_file, [original])
            replacement = build_key_record("Replacement")
            revoked, rotated = run_overlapping([
                lambda: ApiKeyStore(self.api_key_file).revoke(original["key_id"]),
                lambda: ApiKeyStore(self.api_key_file).rotate(original["key_id"], replacement),
            ])

            stored_ids = [record["key_id"] for record in self._read_json(self.api_key_file)]
            self.assertNotIn(original["key_id"], stored_ids)
            # One order only: revoke first (rotate fails) or rotate first (revoke finds nothing).
            self.assertNotEqual(revoked, rotated)
            self.assertEqual(stored_ids, [replacement["key_id"]] if rotated else [])

    def test_processes_create_revoke_and_rotate_without_losing_keys(self) -> None:
        context = multiprocessing.get_context("spawn")
        revoked = build_key_record("Revoked")
        rotated = build_key_record("Rotated")
        replacement = build_key_record("Replacement")
        self._write_json(self.api_key_file, [revoked, rotated])
        created = [build_key_record(f"Key {index}", "owner-a") for index in range(6)]
        created_other = [build_key_record(f"Key {index}", "owner-b") for index in range(6)]
        barrier = context.Barrier(4)
        workers = [
            context.Process(target=create_keys_in_process, args=(self.api_key_file, "owner-a", created, barrier)),
            context.Process(target=create_keys_in_process, args=(self.api_key_file, "owner-b", created_other, barrier)),
            context.Process(target=revoke_key_in_process, args=(self.api_key_file, revoked["key_id"], barrier)),
            context.Process(target=rotate_key_in_process, args=(self.api_key_file, rotated["key_id"], replacement, barrier)),
        ]
        for worker in workers:
            worker.start()
        for worker in workers:
            worker.join(timeout=PROCESS_JOIN_SECONDS)
            if worker.is_alive():
                worker.terminate()
                self.fail("Worker process did not finish in time.")
            self.assertEqual(worker.exitcode, 0)

        stored_ids = {record["key_id"] for record in self._read_json(self.api_key_file)}
        expected_ids = {record["key_id"] for record in created + created_other}
        expected_ids.add(replacement["key_id"])
        self.assertEqual(stored_ids, expected_ids)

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


if __name__ == "__main__":
    unittest.main()
