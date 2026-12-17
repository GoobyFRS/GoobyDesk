#!/usr/bin/env python3
import json
import tempfile
import unittest
from pathlib import Path

from storage.change_entity_stores import (
    ChangeApprovalStore,
    ChangeAuditStore,
    ChangePolicyStore,
)
from storage.changes_store import ChangeManagementStore, ChangesStore


class ChangeManagementStorageTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temp_dir = tempfile.TemporaryDirectory()
        self.root = Path(self.temp_dir.name)
        self.changes_path = self.root / "changes.json"
        self.changes_path.write_text("[]", encoding="utf-8")

    def tearDown(self) -> None:
        self.temp_dir.cleanup()

    def test_changes_store_normalizes_without_mutating_input(self) -> None:
        legacy_change = {
            "change_number": "CHG-2026-0001",
            "change_status": "pending",
        }
        store = ChangesStore(str(self.changes_path))

        store.append(legacy_change)
        persisted = store.load_all()

        self.assertNotIn("schema_version", legacy_change)
        self.assertEqual(persisted[0]["change_status"], "submitted")
        self.assertEqual(persisted[0]["change_risk"], "medium")
        self.assertEqual(persisted[0]["schema_version"], 1)

    def test_explicit_migration_persists_defaults_and_creates_backup(self) -> None:
        legacy_change = {
            "change_number": "CHG-2026-0001",
            "change_status": "pending",
        }
        self.changes_path.write_text(
            json.dumps([legacy_change]),
            encoding="utf-8",
        )
        store = ChangesStore(str(self.changes_path))

        migrated_count = store.migrate_legacy_records()
        persisted = json.loads(self.changes_path.read_text(encoding="utf-8"))

        self.assertEqual(migrated_count, 1)
        self.assertEqual(persisted[0]["change_status"], "submitted")
        self.assertIn("communication_plan", persisted[0])
        self.assertTrue(list(self.root.glob("changes.*.bak.json")))

    def test_strict_change_load_does_not_replace_invalid_json(self) -> None:
        original_content = "{invalid"
        self.changes_path.write_text(original_content, encoding="utf-8")
        store = ChangesStore(str(self.changes_path))

        with self.assertRaises(ValueError):
            store.load_all_strict()

        self.assertEqual(
            self.changes_path.read_text(encoding="utf-8"),
            original_content,
        )

    def test_append_does_not_replace_invalid_json(self) -> None:
        original_content = "{invalid"
        self.changes_path.write_text(original_content, encoding="utf-8")
        store = ChangesStore(str(self.changes_path))

        with self.assertRaises(ValueError):
            store.append({"change_number": "CHG-2026-0001"})

        self.assertEqual(
            self.changes_path.read_text(encoding="utf-8"),
            original_content,
        )

    def test_composed_store_uses_configured_entity_paths(self) -> None:
        config = {
            "core": {
                "changes_file": str(self.changes_path),
                "change_approvals_file": str(self.root / "approvals.json"),
                "change_policy_file": str(self.root / "policy.json"),
                "change_audit_file": str(self.root / "audit.json"),
            }
        }

        management_store = ChangeManagementStore.from_config(config)

        self.assertEqual(
            management_store.approvals.path,
            self.root / "approvals.json",
        )
        self.assertEqual(
            management_store.policy.path,
            self.root / "policy.json",
        )
        self.assertEqual(
            management_store.audit.path,
            self.root / "audit.json",
        )

    def test_composed_store_derives_entity_paths_when_config_omits_them(self) -> None:
        management_store = ChangeManagementStore.from_config(
            {"core": {"changes_file": str(self.changes_path)}}
        )

        self.assertEqual(
            management_store.approvals.path,
            self.root / "changes_approvals.json",
        )
        self.assertEqual(
            management_store.policy.path,
            self.root / "changes_policy.json",
        )
        self.assertEqual(
            management_store.audit.path,
            self.root / "changes_audit.json",
        )

    def test_approval_history_is_separate_and_append_only(self) -> None:
        approval_store = ChangeApprovalStore(self.root / "approvals.json")
        changes_store = ChangesStore(str(self.changes_path))
        changes_store.append(
            {"change_number": "CHG-2026-0001", "change_status": "submitted"}
        )

        approval_store.append(
            "CHG-2026-0001",
            "manager-one",
            "rejected",
            reason="Rollback test is incomplete.",
        )
        approval_store.append(
            "CHG-2026-0001",
            "manager-two",
            "approved",
            policy_version="2",
            material_revision=3,
        )

        approvals = approval_store.for_change("CHG-2026-0001")
        self.assertEqual(
            [approval["decision"] for approval in approvals],
            ["rejected", "approved"],
        )
        self.assertEqual(approvals[1]["policy_version"], "2")
        self.assertEqual(approvals[1]["material_revision"], 3)
        self.assertNotIn("approval_id", changes_store.load_all()[0])

    def test_policy_loads_defaults_and_persists_custom_rules(self) -> None:
        policy_store = ChangePolicyStore(self.root / "policy.json")

        default_policy = policy_store.load()
        default_policy["policy_version"] = "2026.1"
        default_policy["rules"][0]["required_approvals"] = 2
        policy_store.save(default_policy)

        saved_policy = policy_store.load()
        self.assertEqual(saved_policy["policy_version"], "2026.1")
        self.assertEqual(saved_policy["rules"][0]["required_approvals"], 2)
        self.assertFalse(saved_policy["self_approval_allowed"])

    def test_invalid_policy_fails_closed(self) -> None:
        policy_path = self.root / "policy.json"
        policy_path.write_text("{invalid", encoding="utf-8")
        policy_store = ChangePolicyStore(policy_path)

        with self.assertRaisesRegex(ValueError, "Invalid JSON"):
            policy_store.load()

    def test_audit_events_are_hash_chained_and_tamper_detectable(self) -> None:
        audit_store = ChangeAuditStore(self.root / "audit.json")
        first_event = audit_store.append(
            "CHG-2026-0001",
            "technician",
            "submitted",
        )
        audit_store.append(
            "CHG-2026-0001",
            "manager",
            "approved",
            reason="Reviewed implementation and rollback plans.",
        )

        events = audit_store.load_all()
        self.assertEqual(
            events[1]["previous_event_hash"],
            first_event["event_hash"],
        )
        self.assertTrue(audit_store.verify_integrity())

        events[0]["action"] = "cancelled"
        (self.root / "audit.json").write_text(
            json.dumps(events),
            encoding="utf-8",
        )
        self.assertFalse(audit_store.verify_integrity())
        with self.assertRaisesRegex(ValueError, "invalid change audit history"):
            audit_store.append(
                "CHG-2026-0001",
                "admin",
                "closed",
            )

    def test_invalid_audit_json_is_not_overwritten_by_append(self) -> None:
        audit_path = self.root / "audit.json"
        audit_path.write_text("{invalid", encoding="utf-8")
        audit_store = ChangeAuditStore(audit_path)

        with self.assertRaisesRegex(ValueError, "Invalid JSON"):
            audit_store.append(
                "CHG-2026-0001",
                "technician",
                "submitted",
            )

        self.assertEqual(audit_path.read_text(encoding="utf-8"), "{invalid")


if __name__ == "__main__":
    unittest.main()
