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

import app as app_module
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
        self.assertEqual(json.loads(self.hr_path.read_text(encoding="utf-8")), [{"uuid": "a"}])
        self.assertEqual({path.read_bytes() for path in self.backups()}, {auth_before, hr_before})

        repeated = self.migrate()
        self.assertEqual((repeated.changes, repeated.conflicts, repeated.old_blocks), ([], [], 0))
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
                old_block = hr_employee["access"]
                was_blocked = is_account_locked(before, None) or is_account_locked(old_block, None)
                self.assertEqual(is_account_locked(after, None), was_blocked)
                previous_roles = resolve_employee_roles(before)
                if not previous_roles and "roles" not in before:
                    previous_roles = resolve_employee_roles({"role": old_block["role"]})
                self.assertLessEqual(set(resolve_employee_roles(after)), set(previous_roles))
        self.assertNotIn("access", self.hr_path.read_text(encoding="utf-8"))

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
        self.assertEqual(report.old_blocks, 4)

    def test_queue_moves_and_other_hr_data_is_kept(self) -> None:
        block = {"assignment_queue": "network", "mfa_enabled": False}
        self.write([{"uuid": "a"}], [
            {"uuid": "a", "first_name": "Sam", "employment": {"status": "active"}, "access": block},
            {"uuid": "b", "employment": {"assignment_queue": "support"}, "access": block},
            {"uuid": "c", "access": None},
            {"uuid": "d", "first_name": "Lee"},
        ])
        self.assertEqual(self.migrate().old_blocks, 3)
        self.assertEqual(json.loads(self.hr_path.read_text(encoding="utf-8")), [
            {"uuid": "a", "first_name": "Sam",
             "employment": {"status": "active", "assignment_queue": "network"}},
            {"uuid": "b", "employment": {"assignment_queue": "support"}},
            {"uuid": "c"},
            {"uuid": "d", "first_name": "Lee"},
        ])

    def test_lock_without_a_login_is_reported(self) -> None:
        self.write([], [{"uuid": "a", "access": {"account_locked": True}}])
        report = self.migrate(dry_run=True)
        self.assertEqual((report.changes, len(report.conflicts), report.old_blocks), ([], 1, 1))

    def test_failed_login_save_keeps_the_old_blocks(self) -> None:
        self.write([{"uuid": "a"}], [{"uuid": "a", "access": {"account_locked": True}}])
        with patch.object(migration.EmployeeStore, "save_all", side_effect=OSError("disk full")):
            with self.assertRaises(OSError):
                self.migrate()
        self.assertIn("account_locked", self.hr_path.read_text(encoding="utf-8"))

    def test_startup_reports_unmigrated_data(self) -> None:
        core_config = {"employee_auth_file": str(self.auth_path), "hr_file": str(self.hr_path)}
        cases = (
            ({"account_locked": True}, "CRITICAL", "a: locked"),
            ({"role": "manager"}, "CRITICAL", "a: role manager"),
            ({"assignment_queue": "support"}, "WARNING", "1 HR record(s)"),
        )
        for access_block, level, expected in cases:
            with self.subTest(access=access_block):
                self.write([{"uuid": "a"}], [{"uuid": "a", "access": access_block}])
                before = (self.auth_path.read_bytes(), self.hr_path.read_bytes())
                with self.assertLogs(level="WARNING") as logs:
                    app_module.report_unmigrated_login_state(core_config)
                self.assertEqual([record.levelname for record in logs.records], [level])
                self.assertIn(expected, logs.output[0])
                self.assertEqual((self.auth_path.read_bytes(), self.hr_path.read_bytes()), before)

        self.migrate()
        with self.assertNoLogs(level="WARNING"):
            app_module.report_unmigrated_login_state(core_config)
        self.hr_path.write_text("{broken", encoding="utf-8")
        with self.assertLogs(level="CRITICAL"):
            app_module.report_unmigrated_login_state(core_config)
        self.hr_path.unlink()
        with self.assertNoLogs(level="WARNING"):
            app_module.report_unmigrated_login_state(core_config)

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
