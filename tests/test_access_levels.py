#!/usr/bin/env python3
"""Verify access-level limits and live account status with real login records."""
import json
import tempfile
import unittest
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import patch

import bcrypt

import app as app_module
from local_handlers.api_key_auth import format_utc, generate_api_key
from storage.api_key_store import ApiKeyStore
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
            patch.object(app_module, "verify_turnstile_token", return_value=True),
        ):
            active_patch.start()
            self.addCleanup(active_patch.stop)
        self.client = app_module.app.test_client()

    def write_accounts(self) -> None:
        """Store an HR record and a login for every account."""
        accounts = {**ACCOUNTS, **TARGETS}
        self.write(self.hr_path, [
            {**NAMES, "uuid": name, "employee_id": name,
             "employment": {"status": "active"}}
            for name in accounts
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

    def add_keys(self) -> dict[str, str]:
        """Store an active API key for three accounts and return the keys."""
        now = datetime.now(timezone.utc)
        keys, records = {}, []
        for name in ("other-tech", "other-hr", "admin"):
            keys[name], key_id, key_hash = generate_api_key()
            records.append({
                "key_id": key_id, "key_hash": key_hash, "employee_uuid": name, "name": "laptop",
                "created_at": format_utc(now), "created_by_uuid": name,
                "expires_at": format_utc(now + timedelta(days=30))})
        self.write(self.key_path, records)
        return keys

    def test_delete_removes_login_and_api_keys(self) -> None:
        self.add_keys()
        revoked = {**self.read(self.key_path)[0], "key_id": "0" * 12, "revoked_at": "2026-01-01T00:00:00Z"}
        self.write(self.key_path, [*self.read(self.key_path), revoked])
        self.log_in("hr")
        self.assertEqual(self.client.post("/hr/employee/other-tech/delete").status_code, 302)
        self.assertIsNone(self.find(self.auth_path, "other-tech"))
        self.assertIsNone(self.find(self.hr_path, "other-tech"))
        self.assertEqual(
            [record["employee_uuid"] for record in self.read(self.key_path)], ["other-hr", "admin"])

    def test_failed_key_removal_can_be_retried(self) -> None:
        keys = self.add_keys()
        self.log_in("hr")
        with patch.object(ApiKeyStore, "revoke_all", side_effect=OSError("disk full")):
            with self.assertRaises(OSError):
                self.client.post("/hr/employee/other-tech/delete")
        # The login goes first, so the remaining key no longer works.
        self.assertIsNone(self.find(self.auth_path, "other-tech"))
        self.assertIsNotNone(self.find(self.hr_path, "other-tech"))
        headers = {"Authorization": f"Bearer {keys['other-tech']}"}
        self.assertEqual(self.client.get(API_PATH, headers=headers).status_code, 401)
        self.assertEqual(self.client.post("/hr/employee/other-tech/delete").status_code, 302)
        self.assertNotIn("other-tech", self.key_path.read_text(encoding="utf-8"))

    def test_damaged_key_file_stops_the_delete(self) -> None:
        self.key_path.write_text("{broken", encoding="utf-8")
        self.log_in("hr")
        with self.assertRaises(ValueError):
            self.client.post("/hr/employee/other-tech/delete")
        self.assertIsNotNone(self.find(self.hr_path, "other-tech"))
        self.assertEqual(self.key_path.read_text(encoding="utf-8"), "{broken")

    def test_hr_pages_and_export_hold_no_password_or_key(self) -> None:
        keys = self.add_keys()
        self.log_in("admin")
        secrets_stored = [PASSWORD_HASH, *keys.values()]
        for record in self.read(self.key_path):
            secrets_stored += [record["key_id"], record["key_hash"]]
        for path in ("/hr/", "/hr/employee/admin", "/hr/employee/admin/edit", "/hr/export/csv"):
            response = self.client.get(path)
            self.assertEqual(response.status_code, 200, path)
            page = response.get_data(as_text=True)
            for secret in secrets_stored:
                with self.subTest(path=path):
                    self.assertNotIn(secret, page)
            for removed_field in ("MFA", "Last Login", "Provisioning Status", "password_hash"):
                self.assertNotIn(removed_field, page, path)

    def test_failed_delete_never_leaves_only_the_login(self) -> None:
        self.log_in("hr")
        with patch.object(EmployeeStore, "save_all", side_effect=OSError("disk full")):
            with self.assertRaises(OSError):
                self.client.post("/hr/employee/other-tech/delete")
        self.assertIsNotNone(self.find(self.hr_path, "other-tech"))
        self.assertEqual(self.client.post("/hr/employee/other-tech/delete").status_code, 302)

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


class CreateLoginTests(AccessLevelTestCase):
    """Add a login to an employee who was hired without one."""

    def setUp(self) -> None:
        super().setUp()
        self.add_employee()

    def add_employee(self, status: str = "active") -> None:
        """Store an employee without a login."""
        self.write_accounts()
        self.write(self.hr_path, [*self.read(self.hr_path), {
            **NAMES, "uuid": "new", "employee_id": "EMP-2026-0009",
            "employment": {"status": status}}])

    def create_login(self, **fields: str):
        return self.client.post("/hr/employee/new/create-login", data=fields)

    def test_new_login_works(self) -> None:
        self.log_in("hr")
        self.assertIn("/create-login", self.client.get("/hr/employee/new").get_data(as_text=True))
        with patch("local_handlers.accounts.secrets.token_urlsafe", return_value=PASSWORD):
            response = self.create_login(role="hr_technician")
        page = response.get_data(as_text=True)
        self.assertEqual(response.status_code, 200)
        self.assertIn(f"Temporary password: {PASSWORD}", page)
        self.assertNotIn("/create-login", page)
        self.assertEqual(self.find(self.auth_path, "new")["roles"], ["hr_technician"])
        self.assertTrue(self.log_in("EMP-2026-0009").location.endswith("/itsm/"))
        self.assertEqual(self.client.get("/hr/").status_code, 200)

    def test_role_limits(self) -> None:
        permitted = {
            "tech": set(),
            "hr": {"itsm_technician", "hr_technician"},
            "manager": {"itsm_technician", "hr_technician", "manager"},
            "admin": set(ACCOUNTS.values()),
        }
        for actor, permitted_roles in permitted.items():
            for role in ACCOUNTS.values():
                with self.subTest(actor=actor, role=role):
                    self.add_employee()
                    self.log_in(actor)
                    before = self.stored_state()
                    response = self.create_login(role=role)
                    if role in permitted_roles:
                        self.assertEqual(response.status_code, 200)
                        self.assertEqual(self.find(self.auth_path, "new")["roles"], [role])
                    else:
                        self.assertEqual(response.status_code, 403)
                        self.assertEqual(self.stored_state(), before)

    def test_refusals_change_nothing(self) -> None:
        cases = {
            "terminated": ({"status": "terminated"}, {}, 400),
            "above level": ({}, {"role": "admin"}, 403),
            "taken username": ({}, {"auth_username": "TECH"}, 400),
            "unknown role": ({}, {"role": "root"}, 400),
        }
        for name, (stored, submitted, expected_status) in cases.items():
            with self.subTest(case=name):
                self.add_employee(**stored)
                self.log_in("hr")
                before = self.stored_state()
                self.assertEqual(self.create_login(**submitted).status_code, expected_status)
                self.assertEqual(self.stored_state(), before)

    def test_existing_login_is_kept(self) -> None:
        self.log_in("admin")
        before = self.stored_state()
        self.assertEqual(self.client.post("/hr/employee/other-tech/create-login").status_code, 400)
        self.assertEqual(self.stored_state(), before)

    def test_failed_save_can_be_retried(self) -> None:
        self.log_in("hr")
        with patch.object(EmployeeStore, "save_all", side_effect=OSError("disk full")):
            with self.assertRaises(OSError):
                self.create_login()
        self.assertIsNone(self.find(self.auth_path, "new"))
        self.assertEqual(self.create_login().status_code, 200)

    def test_dashboard_counts_locked_logins(self) -> None:
        self.update_record(self.auth_path, "other-tech", account_locked=True)
        self.update_record(self.auth_path, "other-hr", account_locked=True)
        self.log_in("hr")
        with patch("blueprints.hr_module.render_template", return_value="page") as render:
            self.client.get("/hr/")
        self.assertEqual(render.call_args.kwargs["stats"]["locked_accounts"], 2)

    def test_profile_accepts_an_empty_access_block(self) -> None:
        self.log_in("admin")
        for access in (None, [], "admin"):
            with self.subTest(access=access):
                self.update_record(self.hr_path, "other-tech", access=access)
                for path in ("/hr/employee/other-tech", "/hr/employee/other-tech/edit", "/hr/"):
                    self.assertEqual(self.client.get(path).status_code, 200, path)


class LiveSessionTests(AccessLevelTestCase):
    """Sessions follow the stored account on every request."""

    def test_blocked_account_loses_access(self) -> None:
        def delete_login() -> None:
            self.write(self.auth_path, [
                record for record in self.read(self.auth_path) if record["uuid"] != "hr"])

        changes = {
            "deleted": delete_login,
            "locked": lambda: self.update_record(self.auth_path, "hr", account_locked=True),
            "locked by hand": lambda: self.update_record(self.auth_path, "hr", account_locked="true"),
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

    def test_reused_username_does_not_revive_a_session(self) -> None:
        self.log_in("hr")
        self.update_record(self.auth_path, "hr", uuid="next-hire", roles=["admin"])
        self.assert_signed_out(self.client.get("/hr/"))
        self.assertEqual(self.log_in("hr").status_code, 302)
        self.assertEqual(self.client.get("/hr/").status_code, 200)

    def test_actor_is_rechecked_after_waiting_for_the_lock(self) -> None:
        changes = {
            "locked": ({"account_locked": True}, 302),
            "demoted": ({"roles": ["itsm_technician"]}, 403),
        }
        for name, (fields, expected_status) in changes.items():
            for action in ("reset-password", "delete"):
                with self.subTest(change=name, action=action):
                    self.write_accounts()
                    self.log_in("manager")

                    @contextmanager
                    def change_actor_while_waiting(*_stores):
                        self.update_record(self.auth_path, "manager", **fields)
                        yield

                    with patch("blueprints.hr_module.request_transaction", change_actor_while_waiting):
                        response = self.client.post(f"/hr/employee/other-tech/{action}")
                    self.assertEqual(response.status_code, expected_status)
                    self.assertEqual(
                        self.find(self.auth_path, "other-tech")["password_hash"], PASSWORD_HASH)
                    self.assertIsNotNone(self.find(self.hr_path, "other-tech"))

    def test_malformed_login_records_do_not_break_pages(self) -> None:
        self.update_record(self.auth_path, "hr", tech_username=1001)
        self.log_in("1001")
        self.write(self.auth_path, [None, *self.read(self.auth_path)])
        self.assertEqual(self.client.get("/hr/").status_code, 200)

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
        for content in ('{"first_name": "Sam', "{}", "[null]", "\ud800", "[" * 200000):
            with self.subTest(content=content[:20]):
                self.write_accounts()
                self.log_in("tech")
                session_client = self.client
                self.hr_path.write_bytes(content.encode("utf-8", errors="surrogatepass"))
                with self.assertLogs("local_handlers.accounts", "CRITICAL") as logs:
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
