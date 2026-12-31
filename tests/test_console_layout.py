#!/usr/bin/env python3
"""Tests for the technician console layout, queue table, and change preview."""
import json
import tempfile
import unittest
from datetime import datetime, timedelta
from pathlib import Path

from flask import render_template_string, session as flask_session

from app import app
from local_handlers.console_nav import build_console_nav
from tests.session_accounts import trust_session_roles
from local_handlers.record_views import build_change_stages, build_ticket_row


def _change(number: str, title: str, status: str, days_ahead: int | None) -> dict:
    """Return a change record planned a number of days from now."""
    record = {
        "change_number": number,
        "change_short_description": title,
        "change_status": status,
        "change_risk": "high",
        "requestor_id": "alice",
    }
    if days_ahead is not None:
        start = datetime.now() + timedelta(days=days_ahead)
        record["planned_start_timestamp"] = start.strftime("%Y-%m-%d %H:%M:%S")
        end = start + timedelta(hours=1)
        record["planned_end_timestamp"] = end.strftime("%Y-%m-%d %H:%M:%S")
    return record


class ConsoleLayoutTests(unittest.TestCase):
    """Exercise the console through its public routes."""

    def setUp(self) -> None:
        trust_session_roles(self)
        self.temp_dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp_dir.cleanup)
        self.tickets_path = Path(self.temp_dir.name) / "tickets.json"
        self.changes_path = Path(self.temp_dir.name) / "changes.json"
        self._write(self.tickets_path, [
            {"ticket_number": "TKT-1", "ticket_subject": "<b>Printer</b>", "ticket_status": "open",
             "ticket_queue": "support", "assigned_to": "Alice", "ticket_urgency": "high"},
            {"ticket_number": "TKT-2", "ticket_subject": "Backup", "ticket_status": "In-Progress",
             "ticket_queue": "escalation", "assigned_to": None},
            {"ticket_number": "TKT-3", "ticket_subject": "Done", "ticket_status": "Closed",
             "ticket_queue": "support", "assigned_to": "alice"},
        ])
        self._write(self.changes_path, [
            _change("CHG-1", "Unplanned work", "draft", None),
            _change("CHG-2", "Later work", "scheduled", 5),
            _change("CHG-3", "Sooner work", "in_review", 2),
            _change("CHG-4", "Old work", "closed", -5),
        ])
        app.config["TESTING"] = True
        original_config = app.config.get("LOADED_CONFIG")
        self.addCleanup(app.config.__setitem__, "LOADED_CONFIG", original_config)
        app.config["LOADED_CONFIG"] = {"core": {
            "tickets_file": str(self.tickets_path),
            "changes_file": str(self.changes_path),
        }}
        self.client = app.test_client()
        self._sign_in(["itsm_technician"])

    @staticmethod
    def _write(path: Path, records: list[dict]) -> None:
        path.write_text(json.dumps(records), encoding="utf-8")

    def _sign_in(self, roles: list[str]) -> None:
        with self.client.session_transaction() as session:
            session["technician"] = "alice"
            session["roles"] = roles

    def _get(self, path: str) -> str:
        response = self.client.get(path)
        self.assertEqual(response.status_code, 200)
        return response.get_data(as_text=True)

    def _nav_counts(self, body: str) -> list[int]:
        return [
            int(part.split("<", 1)[0])
            for part in body.split('<span class="nav-count">')[1:]
        ]

    def test_menu_counts_match_on_both_pages(self) -> None:
        expected = [1, 1, 1, 0, 3, 0, 2, 4]
        self.assertEqual(self._nav_counts(self._get("/itsm/queue/support")), expected)
        self.assertEqual(self._nav_counts(self._get("/changes/")), expected)

    def test_queue_renders_without_a_configured_changes_file(self) -> None:
        del app.config["LOADED_CONFIG"]["core"]["changes_file"]
        self.assertEqual(self._nav_counts(self._get("/itsm/")), [1, 1, 1, 0])

    def test_hr_link_requires_an_hr_role(self) -> None:
        self.assertNotIn('href="/hr/"', self._get("/itsm/"))
        self._sign_in(["itsm_technician", "hr_technician"])
        self.assertIn('href="/hr/"', self._get("/itsm/"))

    def test_queue_escapes_ticket_text(self) -> None:
        body = self._get("/itsm/queue/support")
        self.assertIn("&lt;b&gt;Printer&lt;/b&gt;", body)
        self.assertNotIn("<b>Printer</b>", body)

    def test_changes_sort_by_window_with_unplanned_last(self) -> None:
        table = self._get("/changes/").split("<tbody>", 1)[1].split("</tbody>", 1)[0]
        positions = [table.index(title) for title in ("Sooner work", "Later work", "Unplanned work")]
        self.assertEqual(positions, sorted(positions))
        self.assertNotIn("Old work", table)

    def test_preview_follows_selection_and_ignores_unlisted_changes(self) -> None:
        selected = self._get("/changes/?selected=CHG-2").split('id="change-preview"', 1)[1]
        self.assertIn("Later work", selected)
        unlisted = self._get("/changes/?selected=CHG-4").split('id="change-preview"', 1)[1]
        self.assertIn("Sooner work", unlisted)
        self.assertNotIn("Old work", unlisted)

    def test_preview_leaves_approval_to_the_full_record(self) -> None:
        self._sign_in(["admin"])
        body = self._get("/changes/?selected=CHG-3")
        self.assertNotIn("/actions/", body)
        self.assertIn('href="/changes/CHG-3"', body)

    def test_empty_change_list_has_no_preview(self) -> None:
        self._write(self.changes_path, [])
        self.assertNotIn('id="change-preview"', self._get("/changes/"))

    def test_refresh_tag_only_on_list_pages(self) -> None:
        refresh = 'http-equiv="refresh"'
        self.assertIn(refresh, self._get("/itsm/queue/support"))
        self.assertIn(refresh, self._get("/changes/"))

    def test_hr_only_user_sees_no_ticket_or_change_menu(self) -> None:
        nav = self._build_nav("module:hr", ["hr_technician"])
        self.assertEqual((nav.tickets, nav.changes), ([], []))
        self.assertEqual(nav.home_url, "/hr/")
        self.assertEqual([link.label for link in nav.modules], ["HR", "Reports"])

    @staticmethod
    def _build_nav(active: str, roles: list[str]):
        with app.test_request_context("/"):
            flask_session["technician"] = "alice"
            flask_session["roles"] = roles
            return build_console_nav(active)

    def test_active_module_link_is_marked_once(self) -> None:
        nav = self._build_nav("module:crm", ["itsm_technician"])
        active = [link.label for link in nav.modules if link.is_active]
        self.assertEqual(active, ["CRM"])
        self.assertFalse(any(link.is_active for link in nav.tickets + nav.changes))

    def test_profile_key_highlights_nothing(self) -> None:
        nav = self._build_nav("profile", ["itsm_technician"])
        everything = nav.tickets + nav.changes + nav.modules
        self.assertFalse(any(link.is_active for link in everything))

    def test_flash_message_renders_once_on_console_pages(self) -> None:
        with self.client.session_transaction() as session:
            session["_flashes"] = [("success", "Saved it")]
        self.assertEqual(self._get("/itsm/queue/support").count("Saved it"), 1)

    def test_shared_macros_escape_and_fill_blanks(self) -> None:
        with app.test_request_context("/"):
            body = render_template_string(
                '{% from "console/_macros.html" import facts, note_list %}'
                '{{ facts([("A", "<i>x</i>"), ("B", "")]) }}'
                '{{ note_list([{"created_by": "bo", "date": "d", "note": "n"}, "plain"]) }}'
            )
        self.assertIn("&lt;i&gt;x&lt;/i&gt;", body)
        self.assertIn("&mdash;", body)
        self.assertIn("bo &middot; d", body)
        self.assertIn("plain", body)


class RecordViewTests(unittest.TestCase):
    """Cover display rules that do not need a request."""

    def test_ticket_row_tolerates_missing_fields(self) -> None:
        row = build_ticket_row({"ticket_number": "TKT-9"})
        self.assertEqual((row.subject, row.status, row.urgency), ("(No Subject)", "Open", "Not set"))
        self.assertEqual(row.assignee, "")

    def test_stages_place_branch_statuses(self) -> None:
        states = {stage.label: stage.state for stage in build_change_stages("needs_changes")}
        self.assertEqual(states["Submitted"], "done")
        self.assertEqual(states["In review"], "current")
        self.assertEqual({stage.state for stage in build_change_stages("cancelled")}, {"pending"})


if __name__ == "__main__":
    unittest.main()
