#!/usr/bin/env python3
"""Tests for login canonical identity, account status checks, and rendering."""
import json
import os
import tempfile
import unittest
from unittest.mock import patch

import app as app_module
from local_handlers.utils import hash_password, verify_password
from storage.employee_store import EmployeeStore

PASSWORD = "correct horse"


class LoginTests(unittest.TestCase):
    """Exercise the /login route against temporary auth and HR files."""

    def setUp(self) -> None:
        self.temp_dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp_dir.cleanup)
        self.auth_path = os.path.join(self.temp_dir.name, "auth.json")
        self.hr_path = os.path.join(self.temp_dir.name, "hr.json")
        self.write_json(self.hr_path, [])

        store_patch = patch.object(
            app_module, "employee_store", EmployeeStore(self.auth_path)
        )
        store_patch.start()
        self.addCleanup(store_patch.stop)

        flask_app = app_module.app
        self.original_config = flask_app.config.get("LOADED_CONFIG")
        self.original_testing = flask_app.config.get("TESTING")
        flask_app.config["LOADED_CONFIG"] = {"core": {"hr_file": self.hr_path}}
        flask_app.config["TESTING"] = True
        self.addCleanup(self.restore_config)
        self.client = flask_app.test_client()

    def restore_config(self) -> None:
        flask_app = app_module.app
        flask_app.config["LOADED_CONFIG"] = self.original_config
        flask_app.config["TESTING"] = self.original_testing

    @staticmethod
    def write_json(path: str, data: list) -> None:
        with open(path, "w", encoding="utf-8") as handle:
            json.dump(data, handle)

    def add_employee(self, **overrides) -> dict:
        record = {
            "uuid": "uuid-1",
            "tech_username": "Alice",
            "password_hash": hash_password(PASSWORD),
            "roles": ["itsm_technician"],
        }
        record.update(overrides)
        self.write_json(self.auth_path, [record])
        return record

    def add_hr(self, **hr_fields) -> None:
        self.write_json(self.hr_path, [{"uuid": "uuid-1", **hr_fields}])

    def post_login(self, username: str = "alice", password: str = PASSWORD):
        return self.client.post(
            "/login",
            data={"tech_username_box": username, "tech_password_box": password},
        )

    def session_technician(self):
        with self.client.session_transaction() as session:
            return session.get("technician")

    def assert_refused(self, response) -> None:
        self.assertEqual(response.status_code, 200)
        self.assertIn(b"Invalid credentials.", response.data)
        self.assertIsNone(self.session_technician())

    def test_canonical_username_stored_for_case_variant(self) -> None:
        self.add_employee()
        response = self.post_login("ALICE")
        self.assertEqual(response.status_code, 302)
        self.assertEqual(self.session_technician(), "Alice")

    def test_legacy_password_path_stores_canonical_name(self) -> None:
        self.add_employee(password_hash=None, tech_authcode=PASSWORD)
        response = self.post_login("aLiCe")
        self.assertEqual(response.status_code, 302)
        self.assertEqual(self.session_technician(), "Alice")
        stored = EmployeeStore(self.auth_path).load_all()[0]
        self.assertNotIn("tech_authcode", stored)
        self.assertTrue(verify_password(PASSWORD, stored["password_hash"]))

    def test_terminated_status_refused(self) -> None:
        self.add_employee()
        self.add_hr(employment={"status": "Terminated"})
        self.assert_refused(self.post_login())

    def test_past_termination_date_refused(self) -> None:
        self.add_employee()
        self.add_hr(employment={"termination_date": "2020-01-01"})
        self.assert_refused(self.post_login())

    def test_hr_access_lock_refused(self) -> None:
        self.add_employee()
        self.add_hr(access={"account_locked": True})
        self.assert_refused(self.post_login())

    def test_locked_account_refused(self) -> None:
        self.add_employee(account_locked=True)
        self.assert_refused(self.post_login())

    def test_refused_legacy_account_is_not_migrated(self) -> None:
        self.add_employee(password_hash=None, tech_authcode=PASSWORD)
        self.add_hr(employment={"status": "terminated"})
        self.assert_refused(self.post_login())
        stored = EmployeeStore(self.auth_path).load_all()[0]
        self.assertEqual(stored["tech_authcode"], PASSWORD)

    def test_no_hr_record_allowed(self) -> None:
        self.add_employee(uuid="uuid-without-hr")
        self.assertEqual(self.post_login().status_code, 302)

    def test_hr_access_block_without_login_enabled_allowed(self) -> None:
        self.add_employee()
        self.add_hr(access={}, employment={"status": "active"})
        self.assertEqual(self.post_login().status_code, 302)

    def test_debug_routes_removed(self) -> None:
        self.assertEqual(self.client.get("/debug/routes").status_code, 404)

    def test_failed_login_shows_error_and_keeps_widget(self) -> None:
        self.add_employee()
        with patch.object(app_module, "CAPTCHA_ENABLED", True), patch.object(
            app_module, "get_turnstile_site_key", return_value="site-key-123"
        ), patch.object(app_module, "verify_turnstile_token", return_value=True):
            response = self.post_login(password="wrong")
        self.assertEqual(response.status_code, 200)
        self.assertIn(b'role="alert"', response.data)
        self.assertIn(b"Invalid credentials.", response.data)
        self.assertIn(b'data-sitekey="site-key-123"', response.data)

    def test_captcha_failure_flash_rendered(self) -> None:
        self.add_employee()
        with patch.object(app_module, "CAPTCHA_ENABLED", True), patch.object(
            app_module, "get_turnstile_site_key", return_value="site-key-123"
        ), patch.object(app_module, "verify_turnstile_token", return_value=False):
            response = self.post_login()
        self.assertIn(b"CAPTCHA verification failed", response.data)
        self.assertIn(b'data-sitekey="site-key-123"', response.data)
        self.assertIsNone(self.session_technician())


if __name__ == "__main__":
    unittest.main()
