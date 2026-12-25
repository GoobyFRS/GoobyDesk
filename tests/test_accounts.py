#!/usr/bin/env python3
"""Verify the login account rules and writes."""
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from app import app
from local_handlers import accounts
from local_handlers.utils import verify_password
from storage.employee_store import EmployeeStore


class AccountTests(unittest.TestCase):
    """Use the accounts module against temporary data files."""

    def setUp(self) -> None:
        temp_dir = tempfile.TemporaryDirectory()
        self.addCleanup(temp_dir.cleanup)
        self.auth_path = Path(temp_dir.name) / "auth.json"
        self.hr_path = Path(temp_dir.name) / "hr.json"
        self.hr_path.write_text("[]", encoding="utf-8")
        self.write([{"uuid": "uuid-1", "tech_username": "Alice", "roles": ["admin"]}])
        config = {"core": {"employee_auth_file": str(self.auth_path), "hr_file": str(self.hr_path)}}
        config_patch = patch.dict(app.config, {"TESTING": True, "LOADED_CONFIG": config})
        config_patch.start()
        self.addCleanup(config_patch.stop)
        app_context = app.app_context()
        app_context.push()
        self.addCleanup(app_context.pop)

    def write(self, records: list) -> None:
        self.auth_path.write_text(json.dumps(records), encoding="utf-8")

    def read(self) -> list:
        return json.loads(self.auth_path.read_text(encoding="utf-8"))

    def test_lookups_skip_malformed_and_unnamed_records(self) -> None:
        self.write([None, "text", {"password_hash": "x"}, *self.read()])
        self.assertEqual(accounts.get_account_by_username("aLICE")["uuid"], "uuid-1")
        self.assertEqual(accounts.get_account("uuid-1")["tech_username"], "Alice")
        for missing in ("", None):
            self.assertIsNone(accounts.get_account_by_username(missing))
            self.assertIsNone(accounts.get_account(missing))

    def test_role_resolution(self) -> None:
        hr_admin = {"access": {"role": " Admin "}}
        cases = (
            ({"roles": ["manager", 7]}, None, ["manager"]),
            ({"roles": [], "role": "admin"}, hr_admin, []),
            ({"user_role": " Manager ", "role": "admin"}, None, ["manager"]),
            ({"role": "itsm_technician"}, hr_admin, ["itsm_technician"]),
            ({}, hr_admin, ["admin"]),
            ({}, {"access": "admin"}, []),
            ({}, {"access": {"role": ["admin"]}}, []),
            ({}, None, []),
        )
        for account, hr_employee, expected in cases:
            with self.subTest(account=account, hr_employee=hr_employee):
                self.assertEqual(accounts.resolve_employee_roles(account, hr_employee), expected)

    def test_create_stores_only_the_hash(self) -> None:
        temporary_password = accounts.create_account("uuid-2", " bob ", "hr_technician")
        created = self.read()[-1]
        self.assertEqual(created["tech_username"], "bob")
        self.assertEqual((created["roles"], created["role"]), (["hr_technician"], "hr_technician"))
        self.assertTrue(verify_password(temporary_password, created["password_hash"]))
        self.assertNotIn(temporary_password, self.auth_path.read_text(encoding="utf-8"))

    def test_create_refuses_conflicts(self) -> None:
        before = self.read()
        for employee_uuid, username in (("uuid-2", "ALICE"), ("uuid-1", "bob"), ("uuid-2", "a b")):
            with self.subTest(uuid=employee_uuid, username=username):
                with self.assertRaises(ValueError):
                    accounts.create_account(employee_uuid, username, "itsm_technician")
                self.assertEqual(self.read(), before)

    def test_changes_to_a_missing_account_write_nothing(self) -> None:
        with patch.object(EmployeeStore, "save_all") as save_all:
            self.assertFalse(accounts.set_role("uuid-9", "admin"))
            self.assertIsNone(accounts.reset_password("uuid-9"))
            self.assertFalse(accounts.delete_account("uuid-9"))
        save_all.assert_not_called()

    def test_failed_login_creation_removes_the_new_employee(self) -> None:
        client = app.test_client()
        with client.session_transaction() as session:
            session.update(technician="Alice", employee_uuid="uuid-1")
        form = {
            "first_name": "Sam", "last_name": "Lee", "email": "sam@example.test",
            "create_login_access": "on", "auth_username": "sam",
        }
        with patch.object(EmployeeStore, "save_all", side_effect=OSError("disk full")):
            response = client.post("/hr/employee/submit-new", data=form)
        self.assertEqual(response.status_code, 500)
        self.assertEqual(json.loads(self.hr_path.read_text(encoding="utf-8")), [])
        self.assertEqual(len(self.read()), 1)


if __name__ == "__main__":
    unittest.main()
