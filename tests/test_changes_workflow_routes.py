#!/usr/bin/env python3
import tempfile
import unittest
from datetime import datetime, timedelta
from pathlib import Path
from unittest.mock import patch

from app import app
from local_handlers.change_workflow import ChangeWorkflowService
from tests.fixed_clock import fix_clock
from tests.session_accounts import trust_session_roles


class ChangesWorkflowRouteTests(unittest.TestCase):
    def setUp(self) -> None:
        trust_session_roles(self)
        self.temp_dir = tempfile.TemporaryDirectory()
        root = Path(self.temp_dir.name)
        self.config = {
            "core": {
                "changes_file": str(root / "changes.json"),
                "change_approvals_file": str(root / "approvals.json"),
                "change_policy_file": str(root / "policy.json"),
                "change_audit_file": str(root / "audit.json"),
            }
        }
        self.app = app
        self.app.config["TESTING"] = True
        self.app.config["LOADED_CONFIG"] = self.config
        self.app.secret_key = "phase-three-test-secret"
        self.client = self.app.test_client()
        self.service = ChangeWorkflowService.from_config(self.config)
        self.change_number = "CHG-2026-0001"
        self.service.store.changes.append(
            {
                "change_number": self.change_number,
                "change_short_description": "Patch firewall",
                "implement_plan": "Apply firewall policy.",
                "test_accept_plan": "Verify connectivity.",
                "rollback_plan": "Restore prior firewall policy.",
                "planned_start_timestamp": "2026-12-10 22:00:00",
                "planned_end_timestamp": "2026-12-10 23:00:00",
                "requestor_id": "technician",
                "implementor_id": "implementor",
                "change_status": "draft",
                "change_risk": "medium",
            }
        )

    def tearDown(self) -> None:
        self.temp_dir.cleanup()

    def authenticate(self, username: str, roles: list[str]) -> str:
        with self.client.session_transaction() as session:
            session["technician"] = username
            session["roles"] = roles
            session["change_csrf_token"] = "test-csrf-token"
        return "test-csrf-token"

    def post_action(
        self,
        action: str,
        username: str,
        roles: list[str],
        **form_values,
    ):
        csrf_token = self.authenticate(username, roles)
        form_data = {"csrf_token": csrf_token}
        form_data.update(form_values)
        return self.client.post(
            f"/changes/{self.change_number}/actions/{action}",
            data=form_data,
        )

    def test_workflow_action_uses_session_actor_and_audits(self) -> None:
        response = self.post_action(
            "submit",
            "technician",
            ["itsm_technician"],
        )

        self.assertEqual(response.status_code, 302)
        change = self.service.store.changes.get_by_change_number(
            self.change_number
        )
        self.assertEqual(change["change_status"], "submitted")
        event = self.service.store.audit.for_change(self.change_number)[0]
        self.assertEqual(event["actor_id"], "technician")
        self.assertEqual(event["action"], "submit")

    def test_submit_new_creates_audited_draft_and_submission(self) -> None:
        fix_clock(self, "storage.changes_store")
        csrf_token = self.authenticate("technician", ["itsm_technician"])

        response = self.client.post(
            "/changes/submit-new",
            data={
                "csrf_token": csrf_token,
                "change_short_description": "Rotate service certificate",
                "implement_plan": "Install certificate.",
                "test_accept_plan": "Validate TLS endpoint.",
                "rollback_plan": "Restore previous certificate.",
                "planned_start_timestamp": "2026-12-11T22:00",
                "planned_end_timestamp": "2026-12-11T23:00",
                "change_risk": "medium",
            },
        )

        self.assertEqual(response.status_code, 302)
        created = self.service.store.changes.get_by_change_number(
            "CHG-2026-0002"
        )
        self.assertEqual(created["change_status"], "submitted")
        self.assertEqual(
            [
                event["action"]
                for event in self.service.store.audit.for_change(
                    "CHG-2026-0002"
                )
            ],
            ["created", "submit"],
        )
        self.assertEqual(
            response.headers["Location"].endswith(
                "/changes/CHG-2026-0002"
            ),
            True,
        )
        destination_response = self.client.get(response.headers["Location"])
        destination_body = destination_response.get_data(as_text=True)
        self.assertIn("flash success", destination_body)
        self.assertIn(
            "Change CHG-2026-0002 submitted successfully.",
            destination_body,
        )

    def assert_alerted(self, notify, status: str) -> None:
        """Check that exactly one alert was sent, for the given status."""
        notify.assert_called_once()
        change = notify.call_args.args[0]
        self.assertEqual((change["change_number"], change["change_status"]), (self.change_number, status))
        notify.reset_mock()

    def set_change(self, **fields) -> None:
        """Overwrite fields on the stored change."""
        self.service.store.changes.update(self.change_number, lambda record: {**record, **fields})

    @patch("blueprints.changes_module.send_change_notifications")
    def test_submit_and_final_approval_send_alerts(self, notify) -> None:
        self.set_change(change_risk="high")
        self.post_action("submit", "technician", ["itsm_technician"])
        self.assert_alerted(notify, "submitted")

        self.post_action("begin-review", "manager", ["manager"])
        for approver in ("manager", "second-manager", "third-manager"):
            notify.assert_not_called()
            self.post_action("approve", approver, ["manager", "admin"])
            change = self.service.store.changes.get_by_change_number(self.change_number)
            if change["change_status"] == "approved":
                break
        self.assertNotEqual(approver, "manager", "High risk should need more than one approval.")
        self.assert_alerted(notify, "approved")

        self.post_action("schedule", "manager", ["manager"])
        notify.assert_not_called()

    @patch("blueprints.changes_module.send_change_notifications")
    def test_resubmit_sends_alert(self, notify) -> None:
        self.set_change(change_status="needs_changes")
        self.post_action("resubmit", "technician", ["itsm_technician"])
        self.assert_alerted(notify, "submitted")

    @patch("blueprints.changes_module.send_change_notifications")
    def test_emergency_authorization_sends_alert(self, notify) -> None:
        self.set_change(is_emergency=True)
        self.post_action("submit", "technician", ["itsm_technician"])
        self.post_action("begin-review", "manager", ["manager"])
        notify.reset_mock()
        self.post_action("authorize-emergency", "admin", ["admin"], reason="Outage")
        self.assert_alerted(notify, "approved")

    @patch("blueprints.changes_module.send_change_notifications")
    def test_denied_actions_send_no_alert(self, notify) -> None:
        self.assertEqual(self.post_action("approve", "manager", ["manager"]).status_code, 409)
        self.set_change(implement_plan="")
        self.assertNotEqual(self.post_action("submit", "technician", ["itsm_technician"]).status_code, 302)
        notify.assert_not_called()

    def test_alert_failure_does_not_block_submission(self) -> None:
        with patch("local_handlers.local_webhook_handler.notify_change_event", side_effect=RuntimeError("hook down")):
            response = self.post_action("submit", "technician", ["itsm_technician"])
        self.assertEqual(response.status_code, 302)
        change = self.service.store.changes.get_by_change_number(self.change_number)
        self.assertEqual(change["change_status"], "submitted")

    def test_submit_new_invalid_form_does_not_show_success_flash(self) -> None:
        csrf_token = self.authenticate("technician", ["itsm_technician"])

        response = self.client.post(
            "/changes/submit-new",
            data={
                "csrf_token": csrf_token,
                "change_short_description": "",
                "implement_plan": "",
                "test_accept_plan": "",
                "rollback_plan": "",
                "planned_start_timestamp": "",
                "planned_end_timestamp": "",
            },
        )

        self.assertEqual(response.status_code, 400)
        response_body = response.get_data(as_text=True)
        self.assertNotIn("flash success", response_body)
        self.assertIn("Short description is required.", response_body)

    def test_submit_new_persists_planning_fields(self) -> None:
        fix_clock(self, "storage.changes_store")
        csrf_token = self.authenticate("technician", ["itsm_technician"])
        notify_patch = patch("blueprints.changes_module.send_change_notifications")
        notify = notify_patch.start()
        self.addCleanup(notify_patch.stop)

        response = self.client.post(
            "/changes/submit-new",
            data={
                "csrf_token": csrf_token,
                "change_short_description": "Migrate customer portal",
                "change_description": "Move workload.",
                "change_urgency": "high",
                "business_impact": "Portal interruption.",
                "technical_impact": "DNS and certificates.",
                "impacted_service_id": "customer-portal",
                "implementor_id": "implementor",
                "implement_plan": "Deploy blue environment.",
                "test_accept_plan": "Run smoke tests.",
                "rollback_plan": "Switch DNS back.",
                "communication_plan": "Notify service owners.",
                "escalation_plan": "Page duty manager.",
                "planned_start_timestamp": "2026-12-11T22:00",
                "planned_end_timestamp": "2026-12-11T23:00",
                "change_risk": "high",
                "is_emergency": "true",
            },
        )

        self.assertEqual(response.status_code, 302)
        created = self.service.store.changes.get_by_change_number(
            "CHG-2026-0002"
        )
        notify.assert_called_once_with(created)
        self.assertEqual(created["change_urgency"], "high")
        self.assertEqual(created["impacted_service_id"], "customer-portal")
        self.assertEqual(created["implementor_id"], "implementor")
        self.assertEqual(created["communication_plan"], "Notify service owners.")
        self.assertTrue(created["is_emergency"])

    def test_submit_new_does_not_replace_invalid_storage(self) -> None:
        invalid_content = "{invalid"
        self.service.store.changes.store.path.write_text(
            invalid_content,
            encoding="utf-8",
        )
        csrf_token = self.authenticate("technician", ["itsm_technician"])

        response = self.client.post(
            "/changes/submit-new",
            data={
                "csrf_token": csrf_token,
                "change_short_description": "Rotate service certificate",
                "implement_plan": "Install certificate.",
                "test_accept_plan": "Validate TLS endpoint.",
                "rollback_plan": "Restore previous certificate.",
                "planned_start_timestamp": "2026-12-11T22:00",
                "planned_end_timestamp": "2026-12-11T23:00",
                "change_risk": "medium",
            },
        )

        self.assertEqual(response.status_code, 503)
        self.assertEqual(
            self.service.store.changes.store.path.read_text(
                encoding="utf-8"
            ),
            invalid_content,
        )

    def test_post_action_requires_valid_csrf_token(self) -> None:
        self.authenticate("technician", ["itsm_technician"])

        response = self.client.post(
            f"/changes/{self.change_number}/actions/submit",
            data={"csrf_token": "wrong-token"},
        )

        self.assertEqual(response.status_code, 403)
        change = self.service.store.changes.get_by_change_number(
            self.change_number
        )
        self.assertEqual(change["change_status"], "draft")

    def test_unauthorized_action_does_not_mutate_change(self) -> None:
        response = self.post_action(
            "begin-review",
            "technician",
            ["itsm_technician"],
        )

        self.assertEqual(response.status_code, 409)
        change = self.service.store.changes.get_by_change_number(
            self.change_number
        )
        self.assertEqual(change["change_status"], "draft")

    def test_service_role_denial_returns_forbidden(self) -> None:
        self.post_action("submit", "technician", ["itsm_technician"])

        response = self.post_action(
            "begin-review",
            "technician",
            ["itsm_technician"],
        )

        self.assertEqual(response.status_code, 403)

    def test_invalid_transition_returns_conflict(self) -> None:
        response = self.post_action(
            "schedule",
            "manager",
            ["manager"],
        )

        self.assertEqual(response.status_code, 409)

    def test_unapproved_implementation_is_blocked(self) -> None:
        self.service.store.changes.update(
            self.change_number,
            lambda record: {
                **record,
                "change_status": "scheduled",
                "approval_policy_version": "1",
            },
        )

        response = self.post_action(
            "start-implementation",
            "implementor",
            ["itsm_technician"],
        )

        self.assertEqual(response.status_code, 403)

    def test_edit_route_rejects_protected_fields(self) -> None:
        response = self.post_action(
            "edit",
            "technician",
            ["itsm_technician"],
            change_number="CHG-ATTACK",
            change_status="approved",
            rollback_plan="Restore snapshot.",
        )

        self.assertEqual(response.status_code, 302)
        change = self.service.store.changes.get_by_change_number(
            self.change_number
        )
        self.assertEqual(change["change_number"], self.change_number)
        self.assertEqual(change["change_status"], "draft")
        self.assertEqual(change["rollback_plan"], "Restore snapshot.")

    def test_unknown_action_returns_not_found(self) -> None:
        response = self.post_action(
            "unknown-action",
            "technician",
            ["itsm_technician"],
        )

        self.assertEqual(response.status_code, 404)

    def test_detail_shows_only_authorized_available_actions(self) -> None:
        self.post_action("submit", "technician", ["itsm_technician"])
        self.authenticate("manager", ["manager"])

        response = self.client.get(
            f"/changes/{self.change_number}"
        )

        self.assertEqual(response.status_code, 200)
        self.assertIn(b"Begin Review", response.data)
        self.assertNotIn(b"Start Implementation", response.data)
        self.assertIn(b"Approval History", response.data)
        self.assertIn(b"Audit History", response.data)
        self.assertIn(b"Verified", response.data)

    def test_detail_hides_implementation_outcome_without_approvals(self) -> None:
        self.service.store.changes.update(
            self.change_number,
            lambda record: {
                **record,
                "change_status": "implementing",
                "approval_policy_version": "1",
            },
        )
        self.authenticate("implementor", ["itsm_technician"])

        response = self.client.get(f"/changes/{self.change_number}")

        self.assertNotIn(b"/actions/complete-implementation", response.data)
        self.assertNotIn(b"/actions/rollback", response.data)

    def test_edit_route_cannot_reassign_implementor(self) -> None:
        response = self.post_action(
            "edit",
            "technician",
            ["itsm_technician"],
            implementor_id="different-implementor",
            rollback_plan="Restore snapshot.",
        )

        self.assertEqual(response.status_code, 302)
        change = self.service.store.changes.get_by_change_number(
            self.change_number
        )
        self.assertEqual(change["implementor_id"], "implementor")
        self.assertEqual(change["rollback_plan"], "Restore snapshot.")

    def test_detail_escapes_user_controlled_change_text(self) -> None:
        self.service.store.changes.update(
            self.change_number,
            lambda record: {
                **record,
                "change_short_description": "<script>alert(1)</script>",
            },
        )
        self.authenticate("technician", ["itsm_technician"])

        response = self.client.get(f"/changes/{self.change_number}")

        self.assertNotIn(b"<script>alert(1)</script>", response.data)
        self.assertIn(b"&lt;script&gt;alert(1)&lt;/script&gt;", response.data)

    def test_dashboard_removes_stat_cards_and_preserves_filters_and_table(self) -> None:
        self.authenticate("technician", ["itsm_technician"])

        response = self.client.get("/changes/")

        self.assertEqual(response.status_code, 200)
        self.assertNotIn(b'class="kpi-grid"', response.data)
        self.assertNotIn(b'class="kpi-card"', response.data)
        self.assertIn(b"Change Visibility", response.data)
        self.assertIn(b'name="view"', response.data)
        self.assertIn(b'name="status"', response.data)
        self.assertIn(b"<table", response.data)
        self.assertIn(b"Patch firewall", response.data)

    def test_dashboard_upcoming_filter_only_shows_future_active_changes(self) -> None:
        future_start = datetime.now() + timedelta(days=2)
        past_start = datetime.now() - timedelta(days=2)
        self.service.store.changes.save_all(
            [
                {
                    "change_number": "CHG-2026-0100",
                    "change_short_description": "Future scheduled",
                    "change_status": "scheduled",
                    "planned_start_timestamp": future_start.strftime(
                        "%Y-%m-%d %H:%M:%S"
                    ),
                    "planned_end_timestamp": (
                        future_start + timedelta(hours=1)
                    ).strftime("%Y-%m-%d %H:%M:%S"),
                },
                {
                    "change_number": "CHG-2026-0101",
                    "change_short_description": "Past closed",
                    "change_status": "closed",
                    "planned_start_timestamp": past_start.strftime(
                        "%Y-%m-%d %H:%M:%S"
                    ),
                    "planned_end_timestamp": (
                        past_start + timedelta(hours=1)
                    ).strftime("%Y-%m-%d %H:%M:%S"),
                },
            ]
        )
        self.authenticate("technician", ["itsm_technician"])

        response = self.client.get("/changes/?view=upcoming")

        self.assertIn(b"Future scheduled", response.data)
        self.assertNotIn(b"Past closed", response.data)
        self.assertIn(b"Upcoming", response.data)

    def test_current_view_excludes_terminal_change_inside_window(self) -> None:
        window_start = datetime.now() - timedelta(minutes=30)
        window_end = datetime.now() + timedelta(minutes=30)
        self.service.store.changes.save_all(
            [
                {
                    "change_number": "CHG-2026-0200",
                    "change_short_description": "Active current",
                    "change_status": "implementing",
                    "planned_start_timestamp": window_start.strftime(
                        "%Y-%m-%d %H:%M:%S"
                    ),
                    "planned_end_timestamp": window_end.strftime(
                        "%Y-%m-%d %H:%M:%S"
                    ),
                },
                {
                    "change_number": "CHG-2026-0201",
                    "change_short_description": "Closed current",
                    "change_status": "closed",
                    "planned_start_timestamp": window_start.strftime(
                        "%Y-%m-%d %H:%M:%S"
                    ),
                    "planned_end_timestamp": window_end.strftime(
                        "%Y-%m-%d %H:%M:%S"
                    ),
                },
            ]
        )
        self.authenticate("technician", ["itsm_technician"])

        response = self.client.get("/changes/?view=current")

        self.assertIn(b"Active current", response.data)
        self.assertNotIn(b"Closed current", response.data)

    def test_dashboard_handles_offset_aware_schedule(self) -> None:
        self.service.store.changes.save_all(
            [
                {
                    "change_number": "CHG-2026-0300",
                    "change_short_description": "Offset schedule",
                    "change_status": "scheduled",
                    "planned_start_timestamp": "2999-01-01T00:00:00+02:00",
                    "planned_end_timestamp": "2999-01-01T01:00:00+02:00",
                }
            ]
        )
        self.authenticate("technician", ["itsm_technician"])

        response = self.client.get("/changes/")

        self.assertEqual(response.status_code, 200)
        self.assertIn(b"Offset schedule", response.data)

    def test_csv_export_honors_dashboard_status_filter(self) -> None:
        self.service.store.changes.save_all(
            [
                {
                    "change_number": "CHG-2026-0100",
                    "change_short_description": "Scheduled export",
                    "change_status": "scheduled",
                },
                {
                    "change_number": "CHG-2026-0101",
                    "change_short_description": "Draft excluded",
                    "change_status": "draft",
                },
            ]
        )
        self.authenticate("technician", ["itsm_technician"])

        response = self.client.get(
            "/changes/export/csv?view=all&status=scheduled"
        )

        self.assertEqual(response.status_code, 200)
        self.assertIn(b"Scheduled export", response.data)
        self.assertNotIn(b"Draft excluded", response.data)
        self.assertEqual(
            response.headers["Content-Disposition"],
            "attachment; filename=changes.csv",
        )

    def test_csv_export_neutralizes_spreadsheet_formula_cells(self) -> None:
        self.service.store.changes.save_all(
            [
                {
                    "change_number": "CHG-2026-0400",
                    "change_short_description": "=HYPERLINK(\"https://bad\")",
                    "change_status": "draft",
                },
                {
                    "change_number": "CHG-2026-0401",
                    "change_short_description": "  +1+1",
                    "change_status": "draft",
                },
            ]
        )
        self.authenticate("technician", ["itsm_technician"])

        response = self.client.get(
            "/changes/export/csv?view=all&status=draft"
        )

        self.assertIn(
            b"'=HYPERLINK(\"\"https://bad\"\")",
            response.data,
        )
        self.assertIn(b"'  +1+1", response.data)


if __name__ == "__main__":
    unittest.main()
