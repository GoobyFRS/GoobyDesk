#!/usr/bin/env python3
"""Tests for the reports dashboard impact summary and rendering."""
import json
import os
import re
import tempfile
import unittest
from unittest.mock import patch

from app import app
from blueprints.reports_module import _summarize_impact_counts
from storage.ticket_store import TicketStore
from tests.session_accounts import trust_session_roles


def _extract_impact_rows(body: str) -> list[tuple[str, str]]:
    """Return (label, count) pairs from the Active Tickets by Impact table.

    Args:
        body: Rendered HTML of the reports dashboard.

    Returns:
        List of (impact label, count text) tuples in page order.
    """
    section_start = body.index("Active Tickets by Impact")
    section_end = body.index("</table>", section_start)
    section = body[section_start:section_end]
    return re.findall(
        r"<td>\s*<span class=\"tag tone-[a-z]+\">([^<]+)</span>\s*</td>\s*<td class=\"num\">(\d+)</td>",
        section,
    )


class SummarizeImpactCountsTests(unittest.TestCase):
    """Validate the impact summary helper."""

    def test_counts_mixed_casing_and_whitespace(self):
        """Impact values are matched case-insensitively with surrounding spaces trimmed."""
        tickets = [
            {"ticket_status": "Open", "ticket_impact": "  HIGH "},
            {"ticket_status": "In-Progress", "ticket_impact": "high"},
            {"ticket_status": "Open", "ticket_impact": "Low"},
        ]

        counts = _summarize_impact_counts(tickets)

        self.assertEqual(counts["high"], 2)
        self.assertEqual(counts["low"], 1)
        self.assertEqual(counts["critical"], 0)
        self.assertEqual(counts["medium"], 0)
        self.assertNotIn("unspecified", counts)

    def test_excludes_closed_tickets(self):
        """Closed tickets, in any casing, are not counted as active."""
        tickets = [
            {"ticket_status": "closed", "ticket_impact": "Critical"},
            {"ticket_status": "CLOSED", "ticket_impact": "Critical"},
            {"ticket_status": "Open", "ticket_impact": "Critical"},
        ]

        counts = _summarize_impact_counts(tickets)

        self.assertEqual(counts["critical"], 1)

    def test_missing_and_unknown_impact_go_to_unspecified(self):
        """Missing or unrecognized impact is counted under unspecified only when present."""
        tickets = [
            {"ticket_status": "Open"},
            {"ticket_status": "Open", "ticket_impact": None},
            {"ticket_status": "Open", "ticket_impact": "   "},
            {"ticket_status": "Open", "ticket_impact": "Severe"},
        ]

        counts = _summarize_impact_counts(tickets)

        self.assertEqual(counts["unspecified"], 4)
        self.assertEqual(
            counts,
            {"critical": 0, "high": 0, "medium": 0, "low": 0, "unspecified": 4},
        )

    def test_empty_input_returns_zeros_without_unspecified(self):
        """No tickets yields the four canonical keys at zero."""
        counts = _summarize_impact_counts([])

        self.assertEqual(counts, {"critical": 0, "high": 0, "medium": 0, "low": 0})


class ReportsDashboardImpactRouteTests(unittest.TestCase):
    """Validate the impact table rendered by the reports dashboard route."""

    def setUp(self):
        """Prepare the test client, auth session and temporary changes store."""
        trust_session_roles(self)
        self.app = app
        self.app.config["TESTING"] = True
        self.app.config["SERVER_NAME"] = "localhost.test"
        self.app.secret_key = "test-secret"
        self.client = self.app.test_client()
        self.temp_dir = tempfile.TemporaryDirectory()
        change_file = os.path.join(self.temp_dir.name, "changes.json")
        with open(change_file, "w", encoding="utf-8") as handle:
            json.dump([], handle)
        self.app.config["LOADED_CONFIG"] = {
            "core": {
                "tickets_file": os.path.join(self.temp_dir.name, "tickets.json"),
                "changes_file": change_file,
            }
        }
        with self.client.session_transaction() as session:
            session["technician"] = "alice"
            session["roles"] = ["itsm_technician"]

    def tearDown(self):
        """Remove temporary files."""
        self.temp_dir.cleanup()

    def test_dashboard_renders_known_impact_rows(self):
        """Rendered impact rows reflect the actual active ticket impacts."""
        tickets = [
            {"ticket_status": "Open", "ticket_impact": "Critical"},
            {"ticket_status": "Open", "ticket_impact": "High"},
            {"ticket_status": "Open", "ticket_impact": "high"},
            {"ticket_status": "Closed", "ticket_impact": "Medium"},
            {"ticket_status": "Open", "ticket_impact": "Low"},
            {"ticket_status": "Open"},
        ]

        with patch.object(TicketStore, "load_all", return_value=tickets):
            response = self.client.get("/reports/dashboard")

        body = response.get_data(as_text=True)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(
            _extract_impact_rows(body),
            [
                ("Critical", "1"),
                ("High", "2"),
                ("Medium", "0"),
                ("Low", "1"),
                ("Unspecified", "1"),
            ],
        )

    def test_dashboard_renders_with_no_tickets(self):
        """An empty ticket store renders successfully with zero impact counts."""
        with patch.object(TicketStore, "load_all", return_value=[]):
            response = self.client.get("/reports/dashboard")

        body = response.get_data(as_text=True)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(
            _extract_impact_rows(body),
            [("Critical", "0"), ("High", "0"), ("Medium", "0"), ("Low", "0")],
        )

    def test_csv_export_lists_every_ticket(self):
        """The CSV export has a header row and one row per ticket."""
        tickets = [
            {
                "ticket_number": "TKT-2026-0001",
                "ticket_subject": "Printer, jammed",
                "ticket_status": "Closed",
                "submission_date": "2026-12-01 09:00:00",
                "closed_by": "alice",
                "closure_date": "2026-12-02 10:00:00",
            },
            {"ticket_number": "TKT-2026-0002", "ticket_status": "Open"},
        ]

        with patch.object(TicketStore, "load_all", return_value=tickets):
            response = self.client.get("/reports/export/csv")

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.mimetype, "text/csv")
        self.assertEqual(
            response.get_data(as_text=True).splitlines(),
            [
                "Ticket Number,Subject,Status,Submission Date,Closed By,Closure Date",
                'TKT-2026-0001,"Printer, jammed",Closed,2026-12-01 09:00:00,'
                "alice,2026-12-02 10:00:00",
                "TKT-2026-0002,,Open,,,",
            ],
        )

    def test_reports_read_the_configured_ticket_file(self):
        """Reports load tickets from the configured file."""
        ticket_file = self.app.config["LOADED_CONFIG"]["core"]["tickets_file"]
        with open(ticket_file, "w", encoding="utf-8") as handle:
            json.dump([{"ticket_number": "TKT-2026-0009", "ticket_status": "Open"}], handle)

        response = self.client.get("/reports/export/csv")

        self.assertIn("TKT-2026-0009", response.get_data(as_text=True))

    def test_dashboard_omits_old_sample_labels(self):
        """Former placeholder queue labels are no longer rendered."""
        with patch.object(TicketStore, "load_all", return_value=[]):
            response = self.client.get("/reports/dashboard")

        body = response.get_data(as_text=True)
        self.assertNotIn("General Support", body)
        self.assertNotIn("Technical", body)

    def assert_reports_highlighted(self, body: str) -> None:
        self.assertIn('class="console"', body)
        self.assertRegex(body, r'href="/reports/dashboard"\s+aria-current="page"')
        self.assertEqual(body.count('aria-current="page"'), 1)

    def test_dashboard_highlights_reports_and_refreshes(self):
        """An ITSM user sees the menu with Reports active and the refresh tag."""
        with patch.object(TicketStore, "load_all", return_value=[]):
            body = self.client.get("/reports/dashboard").get_data(as_text=True)

        self.assert_reports_highlighted(body)
        self.assertIn("<h2>Queues</h2>", body)
        self.assertIn('http-equiv="refresh"', body)

    def test_hr_only_user_sees_reports_without_ticket_menu(self):
        """Reports is open to every role; ticket and change links are not."""
        with self.client.session_transaction() as session:
            session["roles"] = ["hr_technician"]

        with patch.object(TicketStore, "load_all", return_value=[]):
            response = self.client.get("/reports/dashboard")

        body = response.get_data(as_text=True)
        self.assertEqual(response.status_code, 200)
        self.assert_reports_highlighted(body)
        self.assertNotIn("<h2>Queues</h2>", body)
        self.assertNotIn("<h2>Changes</h2>", body)
        self.assertNotIn('class="nav-count"', body)


if __name__ == "__main__":
    unittest.main()
