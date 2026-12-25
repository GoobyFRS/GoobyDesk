#!/usr/bin/env python3
"""Verify that login state moves from the HR file without opening access."""
import io
import itertools
import json
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest.mock import patch

from helper_scripts import migrate_login_state as migration
from local_handlers.accounts import is_account_locked, resolve_employee_roles


class MigrateLoginStateTests(unittest.TestCase):
    """Run the migration against temporary data files."""

    def setUp(self) -> None:
        temp_dir = tempfile.TemporaryDirectory()
        self.addCleanup(temp_dir.cleanup)
        self.folder = Path(temp_dir.name)
        self.auth_path = self.folder / "auth.json"
        self.hr_path = self.folder / "hr.json"

    def write(self, logins: list, hr_records: list) -> None:
        """Store made-up records in the temporary folder."""
        self.auth_path.write_text(json.dumps(logins), encoding="utf-8")
        self.hr_path.write_text(json.dumps(hr_records), encoding="utf-8")

    def migrate(self, dry_run: bool = False) -> migration.MigrationReport:
        with redirect_stdout(io.StringIO()):
            return migration.migrate_login_state(self.auth_path, self.hr_path, dry_run=dry_run)

    def read_accounts(self) -> list[dict]:
        return json.loads(self.auth_path.read_text(encoding="utf-8"))

    def backups(self) -> list[Path]:
        return list(self.folder.glob("*.bak.json"))

    def test_dry_run_writes_nothing(self) -> None:
        self.write([{"uuid": "a"}], [{"uuid": "a", "access": {"account_locked": True}}])
        before = (self.auth_path.read_bytes(), self.hr_path.read_bytes())
        self.assertEqual(self.migrate(dry_run=True).changes, ["a: locked"])
        self.assertEqual((self.auth_path.read_bytes(), self.hr_path.read_bytes()), before)
        self.assertEqual(self.backups(), [])

    def test_apply_backs_up_and_runs_once(self) -> None:
        self.write(
            [{"uuid": "a", "password_hash": "x"}, {"uuid": "b", "roles": ["admin"]}],
            [{"uuid": "a", "access": {"role": "Manager", "account_locked": 1, "login_enabled": False}}],
        )
        hr_before = self.hr_path.read_bytes()
        auth_before = self.auth_path.read_bytes()
        self.assertEqual(self.migrate().changes, ["a: locked, disabled, role manager"])
        migrated = self.auth_path.read_bytes()
        self.assertEqual(self.read_accounts(), [
            {"uuid": "a", "password_hash": "x", "account_locked": True, "login_enabled": False,
             "roles": ["manager"], "role": "manager"},
            {"uuid": "b", "roles": ["admin"]},
        ])
        self.assertEqual(self.hr_path.read_bytes(), hr_before)
        self.assertEqual({path.read_bytes() for path in self.backups()}, {auth_before, hr_before})

        self.assertEqual(self.migrate().changes, [])
        self.assertEqual(self.auth_path.read_bytes(), migrated)
        self.assertEqual(len(self.backups()), 2)

    def test_no_account_is_unblocked_or_gains_a_role(self) -> None:
        locks = (None, False, True, "true")
        enabled = (None, True, False)
        role_fields = ({}, {"roles": []}, {"roles": ["itsm_technician"]}, {"role": "manager"})
        hr_roles = (None, "admin", "itsm_technician", "retired_role", ["admin"])
        accounts, hr_employees = [], []
        combinations = itertools.product(locks, enabled, role_fields, locks, enabled, hr_roles)
        for index, (lock, login, roles, hr_lock, hr_login, hr_role) in enumerate(combinations):
            accounts.append({"uuid": str(index), "account_locked": lock, "login_enabled": login, **roles})
            hr_employees.append({"uuid": str(index), "access": {
                "account_locked": hr_lock, "login_enabled": hr_login, "role": hr_role}})
        self.write(accounts, hr_employees)
        self.migrate()

        for before, after, hr_employee in zip(accounts, self.read_accounts(), hr_employees):
            with self.subTest(before=before, hr=hr_employee["access"]):
                # The login record alone must now block what either file blocked.
                self.assertEqual(is_account_locked(after, None), is_account_locked(before, hr_employee))
                self.assertLessEqual(
                    set(resolve_employee_roles(after)), set(resolve_employee_roles(before, hr_employee)))

    def test_conflicts_are_reported_and_left_alone(self) -> None:
        accounts = [
            {"uuid": "a", "roles": ["itsm_technician"]},
            {"uuid": "b", "roles": []},
            {"uuid": "c"},
            {"uuid": "d", "roles": ["admin"]},
            {"tech_username": "nouuid"},
        ]
        self.write(accounts, [
            {"uuid": "a", "access": {"role": "admin"}},
            {"uuid": "b", "access": {"role": "manager"}},
            {"uuid": "c", "access": {"role": "retired_role"}},
            {"uuid": "d", "access": "admin"},
        ])
        report = self.migrate()
        self.assertEqual(report.changes, [])
        self.assertEqual(len(report.conflicts), 5)
        for file_content in ("nouuid", "retired_role"):
            self.assertNotIn(file_content, " ".join(report.conflicts))
        self.assertEqual(self.read_accounts(), accounts)
        self.assertEqual(self.backups(), [])

    def test_damaged_or_missing_files_abort(self) -> None:
        good = '[{"uuid": "a", "access": {"account_locked": true}}]'
        for auth_text, hr_text in ((good, "{broken"), ("[null]", good), (good, None), (None, good)):
            with self.subTest(auth=auth_text, hr=hr_text):
                for path, text in ((self.auth_path, auth_text), (self.hr_path, hr_text)):
                    path.unlink(missing_ok=True)
                    if text is not None:
                        path.write_text(text, encoding="utf-8")
                with self.assertRaises((OSError, ValueError)):
                    self.migrate()
                self.assertEqual(self.backups(), [])

    def test_apply_as_another_user_is_refused(self) -> None:
        self.write([{"uuid": "a"}], [{"uuid": "a", "access": {"account_locked": True}}])
        other_user = self.auth_path.stat().st_uid + 1
        with patch.object(migration.os, "geteuid", return_value=other_user, create=True):
            with self.assertRaises(PermissionError):
                self.migrate()
        self.assertEqual(self.read_accounts(), [{"uuid": "a"}])

    def test_command_defaults_to_a_dry_run(self) -> None:
        self.write([{"uuid": "a"}], [{"uuid": "a", "access": {"account_locked": True}}])
        config = {"core": {"employee_auth_file": str(self.auth_path), "hr_file": str(self.hr_path)}}
        output = io.StringIO()
        with patch.object(migration, "load_core_config", return_value=config), \
                patch("sys.argv", ["migrate_login_state.py"]), redirect_stdout(output):
            self.assertEqual(migration.main(), 0)
        self.assertIn("Nothing was written", output.getvalue())
        self.assertEqual(self.read_accounts(), [{"uuid": "a"}])
        with patch.object(migration, "load_core_config", return_value={"core": {}}), \
                patch("sys.argv", ["migrate_login_state.py"]), redirect_stderr(io.StringIO()):
            self.assertEqual(migration.main(), 1)


if __name__ == "__main__":
    unittest.main()
