#!/usr/bin/env python3
import tempfile
import unittest
from pathlib import Path

from local_handlers.change_workflow import (
    ChangeActor,
    ChangeAuthorizationError,
    ChangePolicyError,
    ChangeTransitionError,
    ChangeWorkflowError,
    ChangeWorkflowService,
)


class ChangeWorkflowTests(unittest.TestCase):
    def setUp(self) -> None:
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
        self.service = ChangeWorkflowService.from_config(self.config)
        self.requestor = ChangeActor.create(
            "requestor",
            ["itsm_technician"],
        )
        self.manager = ChangeActor.create("manager", ["manager"])
        self.manager_two = ChangeActor.create("manager-two", ["manager"])
        self.implementor = ChangeActor.create(
            "implementor",
            ["itsm_technician"],
        )

    def tearDown(self) -> None:
        self.temp_dir.cleanup()

    def add_change(
        self,
        *,
        status: str = "draft",
        risk: str = "medium",
        emergency: bool = False,
    ) -> str:
        change_number = "CHG-2026-0001"
        self.service.store.changes.append(
            {
                "change_number": change_number,
                "change_short_description": "Update service",
                "implement_plan": "Apply the update.",
                "test_accept_plan": "Run health checks.",
                "rollback_plan": "Restore the prior release.",
                "planned_start_timestamp": "2026-12-10 22:00:00",
                "planned_end_timestamp": "2026-12-10 23:00:00",
                "requestor_id": self.requestor.actor_id,
                "implementor_id": self.implementor.actor_id,
                "change_status": status,
                "change_risk": risk,
                "is_emergency": emergency,
                "material_revision": 0,
                "approval_policy_version": "1",
            }
        )
        return change_number

    def approve_change(self, change_number: str) -> None:
        self.service.submit(change_number, self.requestor)
        self.service.begin_review(change_number, self.manager)
        self.service.approve(change_number, self.manager)

    def test_valid_lifecycle_reaches_close(self) -> None:
        change_number = self.add_change()

        self.approve_change(change_number)
        self.service.schedule(change_number, self.manager)
        self.service.start_implementation(
            change_number,
            self.implementor,
        )
        self.service.complete_implementation(
            change_number,
            self.implementor,
        )
        closed = self.service.close(change_number, self.manager)

        self.assertEqual(closed["change_status"], "closed")
        self.assertTrue(self.service.store.audit.verify_integrity())
        actions = [
            event["action"]
            for event in self.service.store.audit.for_change(change_number)
        ]
        self.assertEqual(
            actions,
            [
                "submit",
                "begin_review",
                "approval_recorded",
                "status_changed",
                "schedule",
                "start_implementation",
                "complete_implementation",
                "close",
            ],
        )

    def test_invalid_transition_is_rejected(self) -> None:
        change_number = self.add_change(status="draft")

        with self.assertRaises(ChangeTransitionError):
            self.service.schedule(change_number, self.manager)

    def test_service_rejects_incomplete_draft(self) -> None:
        change_number = "CHG-2026-0099"
        self.service.store.changes.append(
            {
                "change_number": change_number,
                "change_short_description": "Incomplete",
                "requestor_id": self.requestor.actor_id,
                "change_status": "draft",
            }
        )

        with self.assertRaisesRegex(
            ChangeWorkflowError,
            "required fields are missing",
        ):
            self.service.submit(change_number, self.requestor)

    def test_unapproved_change_cannot_start_implementation(self) -> None:
        change_number = self.add_change(status="scheduled")

        with self.assertRaises(ChangeAuthorizationError):
            self.service.start_implementation(
                change_number,
                self.implementor,
            )

    def test_unassigned_change_cannot_start_implementation(self) -> None:
        change_number = self.add_change()
        self.approve_change(change_number)
        self.service.store.changes.update(
            change_number,
            lambda record: {**record, "implementor_id": None},
        )
        self.service.schedule(change_number, self.manager)

        with self.assertRaises(ChangeAuthorizationError):
            self.service.start_implementation(
                change_number,
                self.implementor,
            )

    def test_wrong_implementor_cannot_start_or_complete(self) -> None:
        change_number = self.add_change()
        self.approve_change(change_number)
        self.service.schedule(change_number, self.manager)
        other_technician = ChangeActor.create(
            "other-technician",
            ["itsm_technician"],
        )

        with self.assertRaises(ChangeAuthorizationError):
            self.service.start_implementation(
                change_number,
                other_technician,
            )

        self.service.start_implementation(change_number, self.implementor)
        with self.assertRaises(ChangeAuthorizationError):
            self.service.complete_implementation(
                change_number,
                other_technician,
            )

    def test_high_risk_change_requires_multiple_approvers(self) -> None:
        change_number = self.add_change(risk="high")
        self.service.submit(change_number, self.requestor)
        self.service.begin_review(change_number, self.manager)

        pending = self.service.approve(change_number, self.manager)
        approved = self.service.approve(change_number, self.manager_two)

        self.assertEqual(pending["change_status"], "in_review")
        self.assertEqual(approved["change_status"], "approved")
        self.assertEqual(
            len(self.service.store.approvals.for_change(change_number)),
            2,
        )

    def test_requestor_cannot_approve_own_change(self) -> None:
        change_number = self.add_change()
        self.service.submit(change_number, self.requestor)
        self.service.begin_review(change_number, self.manager)
        self_requestor = ChangeActor.create(
            self.requestor.actor_id,
            ["manager"],
        )

        with self.assertRaises(ChangeAuthorizationError):
            self.service.approve(change_number, self_requestor)

    def test_requestor_with_different_casing_cannot_self_approve(self) -> None:
        change_number = self.add_change()
        self.service.submit(change_number, self.requestor)
        self.service.begin_review(change_number, self.manager)
        self.service.store.changes.update(
            change_number,
            lambda record: {**record, "requestor_id": "Requestor"},
        )
        self_requestor = ChangeActor.create("requestor", ["manager"])

        with self.assertRaises(ChangeAuthorizationError):
            self.service.approve(change_number, self_requestor)

    def test_case_variants_count_as_one_approver(self) -> None:
        change_number = self.add_change(risk="high")
        self.service.submit(change_number, self.requestor)
        self.service.begin_review(change_number, self.manager)
        upper_manager = ChangeActor.create("MANAGER", ["manager"])
        self.service.approve(change_number, self.manager)

        with self.assertRaises(ChangeTransitionError):
            self.service.approve(change_number, upper_manager)

        change = self.service.store.changes.get_by_change_number(change_number)
        policy = self.service.store.policy.load()
        self.service.store.approvals.append(
            change_number,
            "Manager",
            "approved",
            approver_roles=["manager"],
            reason="",
            policy_version=policy["policy_version"],
            material_revision=change["material_revision"],
        )
        self.assertFalse(self.service.approvals_complete(change))

    def test_service_specific_policy_can_require_additional_role(self) -> None:
        policy = self.service.store.policy.load()
        policy["rules"].append(
            {
                "rule_id": "critical-service-admin",
                "risk": "medium",
                "service_id": "customer-portal",
                "required_approvals": 1,
                "allowed_roles": ["admin"],
            }
        )
        self.service.store.policy.save(policy)
        change_number = self.add_change()
        change = self.service.store.changes.get_by_change_number(change_number)
        change["impacted_service_id"] = "customer-portal"
        self.service.store.changes.save_all([change])
        self.service.submit(change_number, self.requestor)
        self.service.begin_review(change_number, self.manager)

        pending = self.service.approve(change_number, self.manager)
        admin = ChangeActor.create("administrator", ["admin"])
        approved = self.service.approve(change_number, admin)

        self.assertEqual(pending["change_status"], "in_review")
        self.assertEqual(approved["change_status"], "approved")

    def test_material_edit_invalidates_prior_approval_revision(self) -> None:
        change_number = self.add_change(risk="high")
        self.service.submit(change_number, self.requestor)
        self.service.begin_review(change_number, self.manager)
        self.service.approve(change_number, self.manager)
        self.service.request_changes(
            change_number,
            self.manager,
            "Add a more complete rollback validation.",
        )

        revised = self.service.edit_change(
            change_number,
            self.requestor,
            {"rollback_plan": "Restore snapshot and validate health checks."},
        )
        self.assertEqual(revised["material_revision"], 1)
        self.service.resubmit(change_number, self.requestor)
        self.service.begin_review(change_number, self.manager)
        pending = self.service.approve(change_number, self.manager)

        self.assertEqual(pending["change_status"], "in_review")
        completed = self.service.approve(change_number, self.manager_two)
        self.assertEqual(completed["change_status"], "approved")

    def test_rejected_change_is_terminal_for_editing(self) -> None:
        change_number = self.add_change(status="rejected")

        with self.assertRaises(ChangeTransitionError):
            self.service.edit_change(
                change_number,
                self.requestor,
                {"rollback_plan": "Replacement plan."},
            )

    def test_emergency_authorization_requires_reason_and_role(self) -> None:
        change_number = self.add_change(emergency=True)
        self.service.submit(change_number, self.requestor)
        self.service.begin_review(change_number, self.manager)

        with self.assertRaises(ChangeAuthorizationError):
            self.service.authorize_emergency(
                change_number,
                self.implementor,
                "Restore customer access.",
            )
        authorized = self.service.authorize_emergency(
            change_number,
            self.manager,
            "Restore customer access.",
        )

        self.assertEqual(authorized["change_status"], "approved")
        approval = self.service.store.approvals.for_change(change_number)[0]
        self.assertEqual(approval["decision"], "emergency_approved")
        self.assertTrue(approval["is_emergency"])

    def test_policy_change_requires_resubmission(self) -> None:
        change_number = self.add_change()
        self.service.submit(change_number, self.requestor)
        policy = self.service.store.policy.load()
        policy["policy_version"] = "2"
        self.service.store.policy.save(policy)

        with self.assertRaises(ChangePolicyError):
            self.service.begin_review(change_number, self.manager)

        resubmitted = self.service.resubmit(change_number, self.requestor)
        self.assertEqual(resubmitted["approval_policy_version"], "2")
        self.assertEqual(resubmitted["change_status"], "submitted")

    def test_invalid_policy_fails_closed(self) -> None:
        change_number = self.add_change()
        self.service.submit(change_number, self.requestor)
        policy = self.service.store.policy.load()
        policy["rules"][0]["required_approvals"] = 0
        self.service.store.policy.save(policy)

        with self.assertRaises(ChangePolicyError):
            self.service.begin_review(change_number, self.manager)

    def test_invalid_policy_shape_fails_closed(self) -> None:
        change_number = self.add_change()
        self.service.submit(change_number, self.requestor)
        policy = self.service.store.policy.load()
        policy["rules"] = "not-a-list"
        self.service.store.policy.save(policy)

        with self.assertRaises(ChangePolicyError):
            self.service.begin_review(change_number, self.manager)

    def test_corrupt_audit_prevents_change_mutation(self) -> None:
        change_number = self.add_change()
        audit_path = self.service.store.audit.path
        audit_path.write_text(
            '[{"event_id": "tampered"}]',
            encoding="utf-8",
        )

        with self.assertRaisesRegex(
            Exception,
            "audit history is invalid",
        ):
            self.service.submit(change_number, self.requestor)

        change = self.service.store.changes.get_by_change_number(
            change_number
        )
        self.assertEqual(change["change_status"], "draft")

    def test_corrupt_audit_prevents_approval_append(self) -> None:
        change_number = self.add_change()
        self.service.submit(change_number, self.requestor)
        self.service.begin_review(change_number, self.manager)
        self.service.store.audit.path.write_text(
            '[{"event_id": "tampered"}]',
            encoding="utf-8",
        )

        with self.assertRaisesRegex(Exception, "audit history is invalid"):
            self.service.approve(change_number, self.manager)

        self.assertEqual(
            self.service.store.approvals.for_change(change_number),
            [],
        )

    def test_unapproved_implementing_record_cannot_complete(self) -> None:
        change_number = self.add_change(status="implementing")

        with self.assertRaises(ChangeAuthorizationError):
            self.service.complete_implementation(
                change_number,
                self.implementor,
            )


if __name__ == "__main__":
    unittest.main()
