#!/usr/bin/env python3
"""Tests for the change record and New change pages on the console layout."""
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from app import app
from local_handlers.change_workflow import ChangeWorkflowService
from tests.session_accounts import trust_session_roles

CSRF_TOKEN = "test-csrf-token"


class ChangePagesConsoleTests(unittest.TestCase):
    """Render both change pages through their public routes."""

    def setUp(self) -> None:
        trust_session_roles(self)
        temp_dir = tempfile.TemporaryDirectory()
        self.addCleanup(temp_dir.cleanup)
        root = Path(temp_dir.name)
        config = {"core": {
            "changes_file": str(root / "changes.json"),
            "change_approvals_file": str(root / "approvals.json"),
            "change_policy_file": str(root / "policy.json"),
            "change_audit_file": str(root / "audit.json"),
        }}
        app.config["TESTING"] = True
        original = app.config.get("LOADED_CONFIG")
        self.addCleanup(app.config.__setitem__, "LOADED_CONFIG", original)
        app.config["LOADED_CONFIG"] = config
        service = ChangeWorkflowService.from_config(config)
        service.store.changes.append({
            "change_number": "CHG-1",
            "change_short_description": "<b>Patch</b> firewall",
            "change_description": "line one\nline two",
            "implement_plan": "Apply.",
            "test_accept_plan": "Verify.",
            "rollback_plan": "Restore.",
            "requestor_id": "bob",
            "change_status": "draft",
            "change_risk": "high",
        })
        self.client = app.test_client()
        with self.client.session_transaction() as session:
            session["technician"] = "alice"
            session["roles"] = ["itsm_technician"]
            session["change_csrf_token"] = CSRF_TOKEN

    def test_record_page_uses_console_layout(self) -> None:
        body = self.client.get("/changes/CHG-1").get_data(as_text=True)
        self.assertIn('class="console"', body)
        self.assertIn("&lt;b&gt;Patch&lt;/b&gt; firewall", body)
        self.assertNotIn("<b>Patch</b>", body)
        self.assertIn("stage-list", body)

    def test_admin_sees_workflow_actions_with_reason_fields(self) -> None:
        with self.client.session_transaction() as session:
            session["roles"] = ["admin"]
        body = self.client.get("/changes/CHG-1").get_data(as_text=True)
        self.assertIn("Available Actions", body)
        self.assertIn('<textarea id="reason-cancel" name="reason" rows="2" required>', body)
        self.assertIn('action="/changes/CHG-1/actions/submit"', body)

    def test_actions_are_hidden_when_audit_check_fails(self) -> None:
        with patch(
            "storage.change_entity_stores.ChangeAuditStore.verify_integrity",
            return_value=False,
        ):
            body = self.client.get("/changes/CHG-1").get_data(as_text=True)
        self.assertIn("Audit history integrity verification failed", body)
        self.assertNotIn("Available Actions", body)
        self.assertNotIn("Edit Change", body)
        self.assertIn("Integrity failure", body)

    def test_new_change_form_has_menu(self) -> None:
        body = self.client.get("/changes/submit-new").get_data(as_text=True)
        self.assertIn('class="console"', body)
        self.assertIn('class="console-nav"', body)
        self.assertIn('name="change_short_description"', body)

    def test_rejected_form_keeps_menu_and_values(self) -> None:
        response = self.client.post("/changes/submit-new", data={
            "csrf_token": CSRF_TOKEN,
            "change_short_description": "Keep <me>",
            "planned_start_timestamp": "2026-12-11T22:00",
        })
        body = response.get_data(as_text=True)
        self.assertEqual(response.status_code, 400)
        self.assertIn('class="console-nav"', body)
        self.assertIn('value="Keep &lt;me&gt;"', body)
        self.assertIn('value="2026-12-11T22:00"', body)
        self.assertIn('role="alert"', body)


if __name__ == "__main__":
    unittest.main()
