#!/usr/bin/env python3
"""Verify access-level limits and live account status with real login records."""
import json
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import patch

import bcrypt

import app as app_module
from local_handlers.api_key_auth import format_utc, generate_api_key
from storage.employee_store import EmployeeStore

PASSWORD = "correct horse battery"
PASSWORD_HASH = bcrypt.hashpw(PASSWORD.encode("utf-8"), bcrypt.gensalt(rounds=4)).decode("utf-8")
NAMES = {"first_name": "Sam", "last_name": "Lee", "email": "sam@example.test"}
ACCOUNTS = {
    "tech": "itsm_technician",
    "hr": "hr_technician",
    "manager": "manager",
    "admin": "admin",
}
# Employees with other names, so an actor never targets their own account.
TARGETS = {f"other-{name}": role for name, role in ACCOUNTS.items()}
API_PATH = "/mcp-api/v1/me"
STATUS_ERROR = "You do not have permission to change this employee"


class AccessLevelTestCase(unittest.TestCase):
    """Shared fixtures: one actor and one target account for every role."""

    def setUp(self) -> None:
        temp_dir = tempfile.TemporaryDirectory()
        self.addCleanup(temp_dir.cleanup)
        folder = Path(temp_dir.name)
        self.hr_path = folder / "hr.json"
        self.auth_path = folder / "auth.json"
        self.key_path = folder / "api_keys.json"
        self.write_accounts()
        config = {"core": {
            "hr_file": str(self.hr_path),
            "employee_auth_file": str(self.auth_path),
            "api_keys_file": str(self.key_path),
        }}
        for active_patch in (
            patch.dict(app_module.app.config, {"TESTING": True, "LOADED_CONFIG": config}),
            patch.object(app_module, "employee_store", EmployeeStore(str(self.auth_path))),
            patch.object(app_module, "verify_turnstile_token", return_value=True),
        ):
            active_patch.start()
            self.addCleanup(active_patch.stop)
        self.client = app_module.app.test_client()

    def write_accounts(self) -> None:
        """Store every account with matching HR and login roles."""
        accounts = {**ACCOUNTS, **TARGETS}
        self.write(self.hr_path, [
            {**NAMES, "uuid": name, "employee_id": name,
             "employment": {"status": "active"}, "access": {"role": role}}
            for name, role in accounts.items()
        ])
        self.write(self.auth_path, [
            {"uuid": name, "tech_username": name, "password_hash": PASSWORD_HASH,
             "roles": [role], "role": role}
            for name, role in accounts.items()
        ])

    @staticmethod
    def write(path: Path, records: list[dict]) -> None:
        path.write_text(json.dumps(records), encoding="utf-8")

    @staticmethod
    def read(path: Path) -> list[dict]:
        return json.loads(path.read_text(encoding="utf-8"))

    def stored_state(self) -> tuple[str, str]:
        """Return the raw contents of both employee files."""
        return self.hr_path.read_text(encoding="utf-8"), self.auth_path.read_text(encoding="utf-8")

    def update_record(self, path: Path, name: str, **changes) -> None:
        """Change fields of one stored record."""
        records = self.read(path)
        next(record for record in records if record["uuid"] == name).update(changes)
        self.write(path, records)

    def find(self, path: Path, name: str) -> dict | None:
        """Return one stored record, or None."""
        return next((record for record in self.read(path) if record["uuid"] == name), None)

    def log_in(self, name: str):
        """Sign in through the real login route with a clean browser."""
        self.client = app_module.app.test_client()
        return self.client.post(
            "/login", data={"tech_username_box": name, "tech_password_box": PASSWORD})

    def assert_signed_out(self, response) -> None:
        """Check the request was sent to the login page and the session ended."""
        self.assertEqual(response.status_code, 302)
        self.assertTrue(response.location.endswith("/login"))
        with self.client.session_transaction() as session:
            self.assertNotIn("technician", session)


class AccessLevelTests(AccessLevelTestCase):
    """Reset, delete, and status changes respect the actor's level."""

    def test_password_reset_limits(self) -> None:
        permitted = {
            "tech": set(),
            "hr": set(),
            "manager": {"other-tech", "other-hr", "other-manager"},
            "admin": set(TARGETS),
        }
        for actor, permitted_targets in permitted.items():
            for target in TARGETS:
                with self.subTest(actor=actor, target=target):
                    self.write_accounts()
                    self.log_in(actor)
                    before = self.stored_state()
                    response = self.client.post(f"/hr/employee/{target}/reset-password")
                    if target in permitted_targets:
                        self.assertEqual(response.status_code, 200)
                        self.assertNotEqual(self.find(self.auth_path, target)["password_hash"], PASSWORD_HASH)
                    else:
                        self.assertEqual(response.status_code, 403)
                        self.assertEqual(self.stored_state(), before)

    def test_reset_button_matches_permission(self) -> None:
        cases = (
            ("admin", "other-admin", True),
            ("manager", "other-manager", True),
            ("manager", "other-admin", False),
            ("hr", "other-tech", False),
        )
        for actor, target, is_shown in cases:
            with self.subTest(actor=actor, target=target):
                self.log_in(actor)
                page = self.client.get(f"/hr/employee/{target}").get_data(as_text=True)
                self.assertEqual("/reset-password" in page, is_shown)

    def test_login_role_decides_reset_when_records_differ(self) -> None:
        self.update_record(self.hr_path, "other-admin", access={"role": "itsm_technician"})
        self.log_in("manager")
        self.assertEqual(self.client.post("/hr/employee/other-admin/reset-password").status_code, 403)

    def test_admin_can_manage_unknown_role(self) -> None:
        self.update_record(self.auth_path, "other-tech", roles=["retired_role"])
        self.log_in("manager")
        self.assertEqual(self.client.post("/hr/employee/other-tech/reset-password").status_code, 403)
        self.log_in("admin")
        self.assertEqual(self.client.post("/hr/employee/other-tech/reset-password").status_code, 200)

    def test_delete_limits(self) -> None:
        permitted = {
            "hr": {"other-tech", "other-hr"},
            "manager": {"other-tech", "other-hr", "other-manager"},
            "admin": set(TARGETS),
        }
        for actor, permitted_targets in permitted.items():
            for target in TARGETS:
                with self.subTest(actor=actor, target=target):
                    self.write_accounts()
                    self.log_in(actor)
                    before = self.stored_state()
                    response = self.client.post(f"/hr/employee/{target}/delete")
                    if target in permitted_targets:
                        self.assertEqual(response.status_code, 302)
                        self.assertIsNone(self.find(self.hr_path, target))
                        self.assertIsNone(self.find(self.auth_path, target))
                    else:
                        self.assertEqual(response.status_code, 403)
                        self.assertEqual(self.stored_state(), before)

    def test_status_change_above_level_is_refused(self) -> None:
        self.log_in("hr")
        before = self.stored_state()
        response = self.client.post(
            "/hr/employee/other-admin/edit", data={**NAMES, "title": "Lead", "status": "terminated"})
        self.assertEqual(response.status_code, 403)
        self.assertIn(STATUS_ERROR, response.get_data(as_text=True))
        self.assertEqual(self.stored_state(), before)

    def test_status_change_within_level_is_saved(self) -> None:
        self.log_in("hr")
        response = self.client.post(
            "/hr/employee/other-tech/edit", data={**NAMES, "status": "terminated"})
        self.assertEqual(response.status_code, 302)
        self.assertEqual(self.find(self.hr_path, "other-tech")["employment"]["status"], "terminated")

    def test_other_fields_stay_editable_above_level(self) -> None:
        self.update_record(self.hr_path, "other-admin", employment={"status": "leave"})
        self.log_in("hr")
        page = self.client.get("/hr/employee/other-admin/edit").get_data(as_text=True)
        self.assertRegex(page, r'<select id="status" name="status" disabled')
        self.assertNotIn("/hr/employee/other-admin/delete", page)
        # Browsers do not submit disabled fields.
        response = self.client.post("/hr/employee/other-admin/edit", data={**NAMES, "title": "Lead"})
        self.assertEqual(response.status_code, 302)
        employment = self.find(self.hr_path, "other-admin")["employment"]
        self.assertEqual((employment["title"], employment["status"]), ("Lead", "leave"))


class LiveSessionTests(AccessLevelTestCase):
    """Sessions follow the stored account on every request."""

    def test_blocked_account_loses_access(self) -> None:
        def delete_login() -> None:
            self.write(self.auth_path, [
                record for record in self.read(self.auth_path) if record["uuid"] != "hr"])

        changes = {
            "deleted": delete_login,
            "locked": lambda: self.update_record(self.auth_path, "hr", account_locked=True),
            "disabled": lambda: self.update_record(self.auth_path, "hr", login_enabled=False),
            "terminated": lambda: self.update_record(
                self.hr_path, "hr", employment={"status": "terminated"}),
        }
        for name, apply_change in changes.items():
            with self.subTest(change=name):
                self.write_accounts()
                self.log_in("hr")
                self.assertEqual(self.client.get("/hr/").status_code, 200)
                apply_change()
                self.assert_signed_out(self.client.get("/hr/"))

    def test_role_change_applies_on_next_request(self) -> None:
        self.log_in("hr")
        self.update_record(self.auth_path, "hr", roles=["itsm_technician"])
        self.assertEqual(self.client.get("/hr/").status_code, 403)
        self.update_record(self.auth_path, "hr", roles=["hr_technician"])
        self.assertEqual(self.client.get("/hr/").status_code, 200)


class HrFileTests(AccessLevelTestCase):
    """A damaged HR file refuses access; a missing one does not."""

    def add_api_key(self) -> dict[str, str]:
        """Store an API key and return its request headers."""
        plaintext, key_id, key_hash = generate_api_key()
        now = datetime.now(timezone.utc)
        self.write(self.key_path, [{
            "key_id": key_id, "key_hash": key_hash, "employee_uuid": "tech", "name": "Test key",
            "created_at": format_utc(now), "created_by_uuid": "tech",
            "expires_at": format_utc(now + timedelta(days=1)),
        }])
        return {"Authorization": f"Bearer {plaintext}"}

    def test_damaged_file_refuses_login_session_and_api_key(self) -> None:
        headers = self.add_api_key()
        for content in ('{"first_name": "Sam', "{}", "\ud800"):
            with self.subTest(content=content):
                self.write_accounts()
                self.log_in("tech")
                session_client = self.client
                self.hr_path.write_bytes(content.encode("utf-8", errors="surrogatepass"))
                with self.assertLogs("local_handlers.account_status", "CRITICAL") as logs:
                    self.assertIn(b"Invalid credentials.", self.log_in("tech").data)
                    self.assertEqual(self.client.get(API_PATH, headers=headers).status_code, 401)
                    self.client = session_client
                    self.assert_signed_out(self.client.get("/profile"))
                self.assertEqual(len(logs.output), 3)
                self.assertNotIn("Sam", "".join(logs.output))

    def test_missing_file_or_record_keeps_access(self) -> None:
        headers = self.add_api_key()
        self.write(self.hr_path, [])
        for is_missing in (False, True):
            with self.subTest(file_missing=is_missing):
                if is_missing:
                    self.hr_path.unlink()
                self.assertTrue(self.log_in("tech").location.endswith("/itsm/"))
                self.assertEqual(self.client.get("/profile/tech").status_code, 200)
                self.assertEqual(self.client.get(API_PATH, headers=headers).status_code, 200)


if __name__ == "__main__":
    unittest.main()
