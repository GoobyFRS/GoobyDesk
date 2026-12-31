#!/usr/bin/env python3
"""Tests for the CRM pages on the console layout."""
import json
import tempfile
import unittest
from pathlib import Path

from app import app
from tests.session_accounts import trust_session_roles

CUSTOMER = {
    "uuid": "cust-1",
    "customer_id": "CUST-0001",
    "first_name": "<i>Ann</i>",
    "last_name": "Smith",
    "email": "ann@example.com",
    "status": "active",
    "vip": True,
    "lifetime_value": 1234.5,
    "crm_worknotes": [{"created_by": "bo", "date": "2026-01-01", "note": "<u>hi</u>"}],
}
INACTIVE = {"uuid": "cust-2", "customer_id": "CUST-0002", "first_name": "Zed",
            "last_name": "Old", "email": "z@example.com", "status": "inactive"}


class CrmConsoleTests(unittest.TestCase):
    """Render each CRM page through its public route."""

    def setUp(self) -> None:
        trust_session_roles(self)
        temp_dir = tempfile.TemporaryDirectory()
        self.addCleanup(temp_dir.cleanup)
        path = Path(temp_dir.name) / "customers.json"
        path.write_text(json.dumps([CUSTOMER, INACTIVE]), encoding="utf-8")
        app.config["TESTING"] = True
        original = app.config.get("LOADED_CONFIG")
        self.addCleanup(app.config.__setitem__, "LOADED_CONFIG", original)
        app.config["LOADED_CONFIG"] = {"core": {"customers_file": str(path)}}
        self.client = app.test_client()
        with self.client.session_transaction() as session:
            session["technician"] = "alice"
            session["roles"] = ["itsm_technician"]

    def _assert_console(self, body: str) -> None:
        self.assertIn('class="console"', body)
        self.assertRegex(body, r'href="/crm/"\s+aria-current="page"')
        self.assertEqual(body.count('aria-current="page"'), 1)

    def test_dashboard_lists_active_by_default_and_all_on_request(self) -> None:
        body = self.client.get("/crm/").get_data(as_text=True)
        self._assert_console(body)
        self.assertIn("&lt;i&gt;Ann&lt;/i&gt;", body)
        self.assertNotIn("<i>Ann</i>", body)
        self.assertNotIn("CUST-0002", body)
        self.assertIn('http-equiv="refresh"', body)
        self.assertIn('data-sort-value="1234.5"', body)
        everything = self.client.get("/crm/?show_all=1").get_data(as_text=True)
        self.assertIn("CUST-0002", everything)
        self.assertIn('<option value="1" selected>All</option>', everything)

    def test_profile_new_and_edit_use_console(self) -> None:
        for path in ("/crm/profile/cust-1", "/crm/submit-new", "/crm/customer/cust-1/edit"):
            with self.subTest(path=path):
                self._assert_console(self.client.get(path).get_data(as_text=True))

    def test_profile_escapes_and_has_note_box(self) -> None:
        body = self.client.get("/crm/profile/cust-1").get_data(as_text=True)
        self.assertNotIn("<u>hi</u>", body)
        self.assertIn("&lt;u&gt;hi&lt;/u&gt;", body)
        self.assertIn('id="customer_note_content"', body)
        self.assertNotIn('http-equiv="refresh"', body.replace(
            '<meta http-equiv="refresh" content="600">', "", 1))

    def test_rejected_form_keeps_console(self) -> None:
        for path in ("/crm/submit-new", "/crm/customer/cust-1/edit"):
            with self.subTest(path=path):
                response = self.client.post(path, data={"first_name": "x"})
                self.assertEqual(response.status_code, 400)
                body = response.get_data(as_text=True)
                self._assert_console(body)
                self.assertIn('role="alert"', body)

    def test_delete_button_only_on_edit(self) -> None:
        create = self.client.get("/crm/submit-new").get_data(as_text=True)
        edit = self.client.get("/crm/customer/cust-1/edit").get_data(as_text=True)
        self.assertNotIn("Delete Record", create)
        self.assertIn("Delete Record", edit)
        self.assertIn("confirm('Delete this customer record?", edit)


if __name__ == "__main__":
    unittest.main()
