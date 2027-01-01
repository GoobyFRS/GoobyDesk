#!/usr/bin/env python3
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from helper_scripts.migrate_changes import migrate
from tests.fixed_clock import fix_clock


class ChangeMigrationSafetyTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temp_dir = tempfile.TemporaryDirectory()
        self.root = Path(self.temp_dir.name)
        self.tickets_path = self.root / "tickets.json"
        self.changes_path = self.root / "changes.json"
        self.config = {
            "core": {
                "tickets_file": str(self.tickets_path),
                "changes_file": str(self.changes_path),
            }
        }
        self.tickets_path.write_text(
            json.dumps(
                [
                    {
                        "ticket_number": "TKT-2026-0001",
                        "ticket_subject": "Change firewall rules",
                        "implement_plan": "Apply firewall update.",
                        "test_accept_plan": "Verify VPN.",
                        "rollback_plan": "Restore baseline.",
                    }
                ]
            ),
            encoding="utf-8",
        )
        self.changes_path.write_text("[]", encoding="utf-8")

    def tearDown(self) -> None:
        self.temp_dir.cleanup()

    def test_apply_aborts_without_modifying_malformed_destination(self) -> None:
        original_content = "{invalid"
        self.changes_path.write_text(original_content, encoding="utf-8")

        with patch(
            "helper_scripts.migrate_changes.load_core_config",
            return_value=self.config,
        ):
            with self.assertRaises(json.JSONDecodeError):
                migrate(dry_run=False)

        self.assertEqual(
            self.changes_path.read_text(encoding="utf-8"),
            original_content,
        )
        self.assertEqual(list(self.root.glob("changes.*.bak.json")), [])

    def test_apply_aborts_on_non_object_destination_record(self) -> None:
        original_content = '[{"change_number": "CHG-2026-0001"}, 7]'
        self.changes_path.write_text(original_content, encoding="utf-8")

        with patch(
            "helper_scripts.migrate_changes.load_core_config",
            return_value=self.config,
        ):
            with self.assertRaisesRegex(ValueError, "object records"):
                migrate(dry_run=False)

        self.assertEqual(
            self.changes_path.read_text(encoding="utf-8"),
            original_content,
        )
        self.assertEqual(list(self.root.glob("changes.*.bak.json")), [])

    def test_apply_normalizes_and_migrates_in_one_backed_up_write(self) -> None:
        fix_clock(self, "helper_scripts.migrate_changes")
        self.changes_path.write_text(
            json.dumps(
                [
                    {
                        "change_number": "CHG-2026-0001",
                        "change_status": "pending",
                    }
                ]
            ),
            encoding="utf-8",
        )

        with patch(
            "helper_scripts.migrate_changes.load_core_config",
            return_value=self.config,
        ):
            migrated_count = migrate(dry_run=False)

        persisted = json.loads(self.changes_path.read_text(encoding="utf-8"))
        self.assertEqual(migrated_count, 1)
        self.assertEqual(len(persisted), 2)
        self.assertEqual(persisted[0]["change_status"], "submitted")
        self.assertEqual(persisted[1]["change_number"], "CHG-2026-0002")
        self.assertEqual(
            persisted[1]["migration_source_reference"],
            "ticket:TKT-2026-0001",
        )
        self.assertEqual(len(list(self.root.glob("changes.*.bak.json"))), 1)

    def test_apply_is_idempotent_for_source_ticket_number(self) -> None:
        with patch(
            "helper_scripts.migrate_changes.load_core_config",
            return_value=self.config,
        ):
            first_count = migrate(dry_run=False)
            second_count = migrate(dry_run=False)

        persisted = json.loads(self.changes_path.read_text(encoding="utf-8"))
        self.assertEqual(first_count, 1)
        self.assertEqual(second_count, 0)
        self.assertEqual(len(persisted), 1)
        self.assertEqual(len(list(self.root.glob("changes.*.bak.json"))), 1)


if __name__ == "__main__":
    unittest.main()
