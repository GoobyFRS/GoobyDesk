#!/usr/bin/env python3
"""Tests for the HR pages on the console layout."""
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from app import app
from tests.session_accounts import trust_session_roles

EMPLOYEE = {
    "uuid": "emp-1", "employee_id": "EMP-2026-0001",
    "first_name": "<b>Sam</b>", "last_name": "Lee", "email": "sam@example.test",
    "employment": {"status": "active", "title": "Field Engineer"},
    "hr_worknotes": [{"created_by": "hr", "date": "2026-01-01", "note": "<u>n</u>"}],
}
LOGIN = {"uuid": "emp-1", "tech_username": "samlogin", "password_hash": "x",
         "roles": ["itsm_technician"], "role": "itsm_technician"}


class HrConsoleTests(unittest.TestCase):
    """Render each HR page through its public route."""

    def setUp(self) -> None:
        trust_session_roles(self)
        temp_dir = tempfile.TemporaryDirectory()
        self.addCleanup(temp_dir.cleanup)
        root = Path(temp_dir.name)
        (root / "hr.json").write_text(json.dumps([EMPLOYEE]), encoding="utf-8")
        (root / "auth.json").write_text(json.dumps([LOGIN]), encoding="utf-8")
        config = {"core": {"hr_file": str(root / "hr.json"),
                           "employee_auth_file": str(root / "auth.json")}}
        patcher = patch.dict(app.config, {"TESTING": True, "LOADED_CONFIG": config})
        patcher.start()
        self.addCleanup(patcher.stop)
        self.client = app.test_client()

    def sign_in(self, roles: list[str]) -> None:
        with self.client.session_transaction() as session:
            session["technician"] = "actor"
            session["roles"] = roles

    def get(self, path: str) -> str:
        response = self.client.get(path)
        self.assertEqual(response.status_code, 200)
        body = response.get_data(as_text=True)
        self.assertIn('class="console"', body)
        self.assertRegex(body, r'href="/hr/"\s+aria-current="page"')
        self.assertEqual(body.count('aria-current="page"'), 1)
        return body

    def test_pages_highlight_hr_and_escape_names(self) -> None:
        self.sign_in(["hr_technician"])
        for path in ("/hr/", "/hr/employee/emp-1", "/hr/employee/submit-new",
                     "/hr/employee/emp-1/edit"):
            with self.subTest(path=path):
                body = self.get(path)
                self.assertNotIn("<b>Sam</b>", body)

    def test_hr_only_user_sees_no_ticket_or_change_menu(self) -> None:
        self.sign_in(["hr_technician"])
        body = self.get("/hr/")
        self.assertNotIn("<h2>Queues</h2>", body)
        self.assertNotIn("<h2>Changes</h2>", body)
        self.assertNotIn('class="nav-count"', body)

    def test_dashboard_refreshes_but_profile_does_not(self) -> None:
        self.sign_in(["hr_technician"])
        self.assertIn('http-equiv="refresh"', self.get("/hr/"))
        self.assertNotIn('http-equiv="refresh"', self.get("/hr/employee/emp-1"))

    def test_login_details_only_for_admin(self) -> None:
        self.sign_in(["hr_technician"])
        plain = self.get("/hr/employee/emp-1")
        self.assertNotIn("samlogin", plain)
        self.assertIn("Restricted to administrators.", plain)
        self.sign_in(["admin"])
        self.assertIn("samlogin", self.get("/hr/employee/emp-1"))

    def test_notes_need_hr_or_admin_role(self) -> None:
        self.sign_in(["hr_technician"])
        self.assertIn('id="employee_note_content"', self.get("/hr/employee/emp-1"))
        self.sign_in(["manager"])
        body = self.get("/hr/employee/emp-1")
        self.assertIn("HR notes are restricted", body)
        self.assertNotIn("employee_note_content", body)

    def test_rejected_form_keeps_console(self) -> None:
        self.sign_in(["hr_technician"])
        response = self.client.post("/hr/employee/submit-new", data={"first_name": "x"})
        self.assertEqual(response.status_code, 400)
        body = response.get_data(as_text=True)
        self.assertIn('class="console-nav"', body)
        self.assertIn('role="alert"', body)


if __name__ == "__main__":
    unittest.main()
