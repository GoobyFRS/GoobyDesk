#!/usr/bin/env python3
"""Tests for the ticket record page on the console layout."""
import json
import tempfile
import unittest
from pathlib import Path

from app import app
from tests.session_accounts import trust_session_roles


class TicketDetailTests(unittest.TestCase):
    """Open ticket pages through the public route."""

    def setUp(self) -> None:
        trust_session_roles(self)
        temp_dir = tempfile.TemporaryDirectory()
        self.addCleanup(temp_dir.cleanup)
        tickets_path = Path(temp_dir.name) / "tickets.json"
        tickets_path.write_text(json.dumps([
            {"ticket_number": "TKT-1", "ticket_subject": "<b>Printer</b>",
             "ticket_body": "<script>x</script>\nsecond line",
             "ticket_status": "open", "ticket_queue": "Billing",
             "requestor_name": "Pat", "requestor_email": "pat@example.com",
             "ticket_worknotes": [
                 {"author": "<i>al</i>", "timestamp": "2026-01-01", "note": "<u>hi</u>"},
                 "plain <em>note</em>",
             ]},
            {"ticket_number": "TKT-2"},
            {"ticket_number": "TKT-3", "ticket_queue": "mystery"},
        ]), encoding="utf-8")
        app.config["TESTING"] = True
        original = app.config.get("LOADED_CONFIG")
        self.addCleanup(app.config.__setitem__, "LOADED_CONFIG", original)
        app.config["LOADED_CONFIG"] = {"core": {"tickets_file": str(tickets_path)}}
        self.client = app.test_client()
        with self.client.session_transaction() as session:
            session["technician"] = "alice"
            session["roles"] = ["itsm_technician"]

    def _get(self, number: str) -> str:
        response = self.client.get(f"/itsm/ticket/{number}")
        self.assertEqual(response.status_code, 200)
        return response.get_data(as_text=True)

    def test_page_uses_console_and_highlights_queue(self) -> None:
        body = self._get("TKT-1")
        self.assertIn('class="console"', body)
        self.assertEqual(body.count('aria-current="page"'), 1)
        self.assertRegex(body, r'href="/itsm/queue/billing"\s+aria-current="page"')
        self.assertIn('id="noteContent"', body)

    def test_text_is_escaped(self) -> None:
        body = self._get("TKT-1")
        for raw in ("<b>Printer</b>", "<script>x</script>", "<u>hi</u>", "<em>note</em>", "<i>al</i>"):
            self.assertNotIn(raw, body)
        self.assertIn("&lt;script&gt;x&lt;/script&gt;", body)
        self.assertIn("record-text", body)

    def test_legacy_ticket_with_missing_fields_opens(self) -> None:
        body = self._get("TKT-2")
        self.assertIn("(No Subject)", body)
        self.assertIn("No work notes have been added yet.", body)

    def test_unknown_queue_highlights_my_tickets(self) -> None:
        body = self._get("TKT-3")
        self.assertRegex(body, r'href="/itsm/"\s+aria-current="page"')

    def test_missing_ticket_is_404(self) -> None:
        self.assertEqual(self.client.get("/itsm/ticket/NOPE").status_code, 404)


if __name__ == "__main__":
    unittest.main()
