#!/usr/bin/env python3
"""Verify HR access-role limits, certifications, and the password reset page."""
import json
import re
import tempfile
import threading
import unittest
from datetime import datetime, timedelta
from pathlib import Path
from unittest.mock import patch

from app import app
from local_handlers.utils import verify_password
from storage.hr_store import HrStore
from tests.session_accounts import trust_session_roles

ALL_ROLES = ["itsm_technician", "hr_technician", "manager", "admin"]
NAMES = {"first_name": "Sam", "last_name": "Lee", "email": "sam@example.test"}


class HrAccessTests(unittest.TestCase):
    """Drive the HR routes against temporary data files."""

    def setUp(self) -> None:
        trust_session_roles(self)
        temp_dir = tempfile.TemporaryDirectory()
        self.addCleanup(temp_dir.cleanup)
        self.hr_path = Path(temp_dir.name) / "hr.json"
        self.auth_path = Path(temp_dir.name) / "auth.json"
        self.write_employee("itsm_technician")
        config = {"core": {"hr_file": str(self.hr_path), "employee_auth_file": str(self.auth_path)}}
        config_patch = patch.dict(app.config, {"TESTING": True, "LOADED_CONFIG": config})
        config_patch.start()
        self.addCleanup(config_patch.stop)
        self.client = app.test_client()

    def write_employee(self, role: str, certifications: list | None = None, has_login: bool = True) -> None:
        """Store one employee, with a matching login unless disabled."""
        employee = {
            **NAMES, "uuid": "emp-1", "employee_id": "EMP-2026-0001",
            "employment": {"status": "active", "title": "Field Engineer"},
            "certifications": certifications or [],
        }
        login = {"uuid": "emp-1", "tech_username": "sam", "password_hash": "old", "roles": [role], "role": role}
        self.hr_path.write_text(json.dumps([employee]), encoding="utf-8")
        self.auth_path.write_text(json.dumps([login] if has_login else []), encoding="utf-8")

    def sign_in(self, role: str) -> None:
        """Start a session with one role."""
        with self.client.session_transaction() as session:
            session["technician"] = "actor"
            session["roles"] = [role]

    def read(self, path: Path) -> list[dict]:
        """Return stored records."""
        return json.loads(path.read_text(encoding="utf-8"))

    def edit(self, **fields: str):
        """Submit the edit form."""
        return self.client.post("/hr/employee/emp-1/edit", data={**NAMES, **fields})

    def test_creation_enforces_role_limits(self) -> None:
        permitted = {"hr_technician": ALL_ROLES[:2], "manager": ALL_ROLES[:3], "admin": ALL_ROLES}
        for actor_role, permitted_roles in permitted.items():
            self.sign_in(actor_role)
            for role in ALL_ROLES:
                for login_access in ("on", ""):
                    with self.subTest(actor=actor_role, role=role, login=login_access):
                        before = (self.read(self.hr_path), self.read(self.auth_path))
                        response = self.client.post(
                            "/hr/employee/submit-new",
                            data={**NAMES, "role": role, "create_login_access": login_access},
                        )
                        if role in permitted_roles:
                            self.assertEqual(response.status_code, 200)
                            created = self.read(self.hr_path)[-1]
                            self.assertNotIn("access", created)
                            self.assertEqual(created["employment"]["assignment_queue"], "support")
                            if login_access:
                                self.assertEqual(self.read(self.auth_path)[-1]["roles"], [role])
                        else:
                            self.assertEqual(response.status_code, 403)
                            self.assertEqual((self.read(self.hr_path), self.read(self.auth_path)), before)

    def test_creation_sends_alert_after_locks_release(self) -> None:
        self.sign_in("admin")
        lock_was_free = []

        def try_lock(*_args) -> None:
            def acquire() -> None:
                with HrStore(str(self.hr_path)).transaction():
                    lock_was_free.append(True)

            # Locks may be re-entrant per thread, so check from another one.
            worker = threading.Thread(target=acquire, daemon=True)
            worker.start()
            worker.join(timeout=2)

        with patch("blueprints.hr_module.send_employee_notifications", side_effect=try_lock) as notify:
            response = self.client.post(
                "/hr/employee/submit-new", data={**NAMES, "title": "Engineer", "department": "IT"})
        self.assertEqual(response.status_code, 200)
        notify.assert_called_once_with(self.read(self.hr_path)[-1]["employee_id"], "Engineer", "IT")
        self.assertEqual(lock_was_free, [True])

    def test_only_successful_creation_sends_alert(self) -> None:
        self.sign_in("admin")
        with patch("blueprints.hr_module.send_employee_notifications") as notify:
            self.client.get("/hr/employee/submit-new")
            self.client.post("/hr/employee/submit-new", data={**NAMES, "role": "root"})
            self.edit(title="Engineer")
        notify.assert_not_called()

    def test_alert_failure_does_not_fail_creation(self) -> None:
        self.sign_in("admin")
        with patch("local_handlers.local_webhook_handler.notify_employee_created", side_effect=RuntimeError("hook down")):
            response = self.client.post("/hr/employee/submit-new", data=NAMES)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(len(self.read(self.hr_path)), 2)

    def test_unknown_role_is_rejected(self) -> None:
        self.sign_in("admin")
        self.assertEqual(
            self.client.post("/hr/employee/submit-new", data={**NAMES, "role": "root"}).status_code, 400
        )
        self.assertEqual(self.edit(role="root").status_code, 400)

    def test_editing_role_updates_login(self) -> None:
        self.sign_in("hr_technician")
        self.assertEqual(self.edit(role="hr_technician").status_code, 302)
        self.assertNotIn("access", self.read(self.hr_path)[0])
        self.sign_in("admin")
        page = self.client.get("/hr/employee/emp-1").get_data(as_text=True)
        self.assertIn("hr_technician", page)
        self.assertNotIn("itsm_technician", page)
        login = self.read(self.auth_path)[0]
        self.assertEqual((login["roles"], login["role"]), (["hr_technician"], "hr_technician"))
        self.assertEqual(login["password_hash"], "old")

    def test_editing_saves_the_assignment_queue(self) -> None:
        self.sign_in("hr_technician")
        cases = (
            ({"assignment_queue": " network "}, "network"),
            ({"title": "Lead"}, "network"),
            ({"assignment_queue": " "}, "support"),
        )
        for fields, expected in cases:
            with self.subTest(fields=fields):
                self.assertEqual(self.edit(**fields).status_code, 302)
                self.assertEqual(self.read(self.hr_path)[0]["employment"]["assignment_queue"], expected)
                page = self.client.get("/hr/employee/emp-1/edit").get_data(as_text=True)
                self.assertIn(f'name="assignment_queue" value="{expected}"', page)

    def test_role_needs_a_login(self) -> None:
        self.write_employee("itsm_technician", has_login=False)
        self.sign_in("admin")
        page = self.client.get("/hr/employee/emp-1/edit").get_data(as_text=True)
        self.assertRegex(page, r'<select id="role" name="role" disabled')
        self.assertEqual(self.edit(title="Lead").status_code, 302)
        self.assertEqual(self.edit(role="manager").status_code, 400)

    def test_editing_cannot_promote_or_demote_above_limit(self) -> None:
        for current_role, requested_role in (("itsm_technician", "admin"), ("admin", "itsm_technician")):
            with self.subTest(current=current_role):
                self.write_employee(current_role)
                self.sign_in("hr_technician")
                response = self.edit(role=requested_role, title="Changed")
                self.assertEqual(response.status_code, 403)
                self.assertEqual(self.read(self.auth_path)[0]["roles"], [current_role])
                self.assertEqual(self.read(self.hr_path)[0]["employment"]["title"], "Field Engineer")

    def test_other_fields_stay_editable_for_higher_roles(self) -> None:
        self.write_employee("admin")
        self.sign_in("hr_technician")
        page = self.client.get("/hr/employee/emp-1/edit").get_data(as_text=True)
        self.assertRegex(page, r'<select id="role" name="role" disabled')
        self.assertEqual(self.edit(title="Lead").status_code, 302)
        self.assertEqual(self.read(self.hr_path)[0]["employment"]["title"], "Lead")
        self.assertEqual(self.read(self.auth_path)[0]["roles"], ["admin"])

    def test_form_offers_only_assignable_roles(self) -> None:
        self.sign_in("hr_technician")
        page = self.client.get("/hr/employee/submit-new").get_data(as_text=True)
        select = re.search(r'<select id="role".*?</select>', page, re.S).group(0)
        self.assertEqual(re.findall(r'value="(\w+)"', select), ALL_ROLES[:2])

    def test_dashboard_accepts_string_and_object_certifications(self) -> None:
        expires = (datetime.now() + timedelta(days=10)).strftime("%Y-%m-%d")
        self.write_employee("itsm_technician", ["A+", {"name": "CCNA", "expires": expires}])
        self.sign_in("hr_technician")
        with patch("blueprints.hr_module.render_template", return_value="page") as render:
            self.assertEqual(self.client.get("/hr/").status_code, 200)
        self.assertEqual(render.call_args.kwargs["stats"]["expiring_certs"], 1)
        self.assertEqual(self.client.get("/hr/").status_code, 200)

    def test_editing_keeps_certification_details(self) -> None:
        certification = {"name": "CCNA", "expires": "2030-01-01"}
        self.write_employee("itsm_technician", ["A+", certification])
        self.sign_in("hr_technician")
        self.edit(title="Lead")
        self.assertEqual(self.read(self.hr_path)[0]["certifications"], ["A+", certification])
        self.edit(certifications_csv="CCNA, Net+")
        self.assertEqual(self.read(self.hr_path)[0]["certifications"], [certification, "Net+"])

    def test_password_reset_shows_profile_and_updates_login(self) -> None:
        self.sign_in("admin")
        response = self.client.post("/hr/employee/emp-1/reset-password")
        page = response.get_data(as_text=True)
        self.assertEqual(response.status_code, 200)
        self.assertIn("Field Engineer", page)
        self.assertIn("EMP-2026-0001", page)
        with patch("local_handlers.accounts.secrets.token_urlsafe", return_value="temporary-pw"):
            self.client.post("/hr/employee/emp-1/reset-password")
        self.assertTrue(verify_password("temporary-pw", self.read(self.auth_path)[0]["password_hash"]))
        self.assertNotIn("password_hash", self.read(self.hr_path)[0])

    def test_password_reset_without_login_changes_nothing(self) -> None:
        self.write_employee("itsm_technician", has_login=False)
        self.sign_in("admin")
        self.assertEqual(self.client.post("/hr/employee/emp-1/reset-password").status_code, 404)
        self.assertEqual(self.read(self.auth_path), [])


if __name__ == "__main__":
    unittest.main()
