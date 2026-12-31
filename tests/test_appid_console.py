#!/usr/bin/env python3
"""Tests for the AppID pages on the console layout."""
import json
import tempfile
import unittest
from pathlib import Path

from app import app
from tests.session_accounts import trust_session_roles


class AppIdConsoleTests(unittest.TestCase):
    """Render the AppID list and a placeholder through their routes."""

    def setUp(self) -> None:
        trust_session_roles(self)
        temp_dir = tempfile.TemporaryDirectory()
        self.addCleanup(temp_dir.cleanup)
        path = Path(temp_dir.name) / "appid.json"
        path.write_text(json.dumps([
            {"uuid": "a-1", "app_id": "APP-1", "app_name": "<i>Wiki</i>", "app_version": "2.0",
             "app_status": "active"},
            {"application_id": "APP-2", "application_name": "Legacy", "status": "retired"},
        ]), encoding="utf-8")
        original = app.config.get("LOADED_CONFIG")
        self.addCleanup(app.config.__setitem__, "LOADED_CONFIG", original)
        app.config["TESTING"] = True
        app.config["LOADED_CONFIG"] = {"core": {"appid_file": str(path)}}
        self.client = app.test_client()
        with self.client.session_transaction() as session:
            session["technician"] = "alice"
            session["roles"] = ["itsm_technician"]

    def assert_console(self, path: str) -> str:
        response = self.client.get(path)
        self.assertEqual(response.status_code, 200)
        body = response.get_data(as_text=True)
        self.assertIn('class="console"', body)
        self.assertRegex(body, r'href="/appid/"\s+aria-current="page"')
        self.assertEqual(body.count('aria-current="page"'), 1)
        return body

    def test_list_hides_retired_unless_all_and_escapes(self) -> None:
        body = self.assert_console("/appid/")
        self.assertIn("&lt;i&gt;Wiki&lt;/i&gt;", body)
        self.assertNotIn("<i>Wiki</i>", body)
        self.assertNotIn("APP-2", body)
        everything = self.assert_console("/appid/?show_all=1")
        self.assertIn("APP-2", everything)
        self.assertEqual(everything.count("/appid/a-1"), 1)

    def test_placeholder_uses_console(self) -> None:
        body = self.assert_console("/appid/APP-1/edit")
        self.assertIn("Under Construction", body)
        self.assertNotIn("challenges.cloudflare.com", body)


if __name__ == "__main__":
    unittest.main()
