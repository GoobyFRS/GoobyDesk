#!/usr/bin/env python3
"""Tests for the ServiceID pages on the console layout."""
import json
import tempfile
import unittest
from pathlib import Path

from app import app
from local_handlers.record_views import build_service_row, service_status_tone
from tests.session_accounts import trust_session_roles

SERVICE = {
    "uuid": "svc-1", "service_id": "SVC-0001", "service_name": "<b>Minecraft</b>",
    "service_type": "game_server", "service_status": "operational",
    "provisioning_status": "provisioned", "customer_id": "CUST-1",
}
LEGACY = {"service_id": "SVC-0002", "service_status": "outage", "provisioning_status": "weird"}


class ServiceToneTests(unittest.TestCase):
    """Cover each status group and an unknown value."""

    def test_groups(self) -> None:
        expected = {
            "operational": "success", "Provisioned": "success", "active": "success",
            "degraded": "warning", "maintenance": "warning",
            "outage": "danger", "terminated": "danger", "retired": "danger", "failed": "danger",
            "in-progress": "info", "Provision In Progress": "info",
            "mystery": "muted", "": "muted", None: "muted",
        }
        for value, tone in expected.items():
            with self.subTest(value=value):
                self.assertEqual(service_status_tone(value), tone)

    def test_row_tolerates_missing_fields(self) -> None:
        row = build_service_row({})
        self.assertEqual((row.service_id, row.name, row.health_tone), ("N/A", "—", "muted"))
        self.assertEqual(build_service_row(SERVICE).type_label, "Game Server")


class ServiceIdConsoleTests(unittest.TestCase):
    """Render each ServiceID page through its public route."""

    def setUp(self) -> None:
        trust_session_roles(self)
        temp_dir = tempfile.TemporaryDirectory()
        self.addCleanup(temp_dir.cleanup)
        root = Path(temp_dir.name)
        (root / "services.json").write_text(json.dumps([SERVICE, LEGACY]), encoding="utf-8")
        (root / "customers.json").write_text("[]", encoding="utf-8")
        config = {"core": {"serviceid_file": str(root / "services.json"),
                           "customers_file": str(root / "customers.json")}}
        original = app.config.get("LOADED_CONFIG")
        self.addCleanup(app.config.__setitem__, "LOADED_CONFIG", original)
        app.config["TESTING"] = True
        app.config["LOADED_CONFIG"] = config
        self.client = app.test_client()
        with self.client.session_transaction() as session:
            session["technician"] = "alice"
            session["roles"] = ["itsm_technician"]

    def assert_console(self, response, status: int = 200) -> str:
        self.assertEqual(response.status_code, status)
        body = response.get_data(as_text=True)
        self.assertIn('class="console"', body)
        self.assertRegex(body, r'href="/serviceid/"\s+aria-current="page"')
        self.assertEqual(body.count('aria-current="page"'), 1)
        return body

    def test_dashboard_escapes_and_leaves_unlinked_rows_plain(self) -> None:
        body = self.assert_console(self.client.get("/serviceid/"))
        self.assertIn("&lt;b&gt;Minecraft&lt;/b&gt;", body)
        self.assertNotIn("<b>Minecraft</b>", body)
        self.assertIn('href="/serviceid/profile/svc-1"', body)
        self.assertEqual(body.count("/serviceid/profile/"), 1)
        self.assertIn("SVC-0002", body)

    def test_pages_use_console(self) -> None:
        for path in ("/serviceid/profile/svc-1", "/serviceid/edit/svc-1",
                     "/serviceid/submit-new", "/serviceid/import/csv"):
            with self.subTest(path=path):
                self.assert_console(self.client.get(path))

    def test_profile_masks_nothing_it_did_not_before(self) -> None:
        body = self.client.get("/serviceid/profile/svc-1").get_data(as_text=True)
        self.assertIn("preview-facts", body)
        self.assertIn("Game Server", body)

    def test_error_responses_keep_console(self) -> None:
        response = self.client.post("/serviceid/submit-new", data={})
        body = self.assert_console(response, 400)
        self.assertIn('role="alert"', body)
        empty_import = self.client.post("/serviceid/import/csv", data={})
        self.assert_console(empty_import, 400)

    def test_form_keeps_script_hooks(self) -> None:
        body = self.client.get("/serviceid/submit-new").get_data(as_text=True)
        for hook in ('id="app_profile"', 'data-app-profile=', 'id="customer_id"', 'id="customer_uuid"'):
            self.assertIn(hook, body)
        edit = self.client.get("/serviceid/edit/svc-1").get_data(as_text=True)
        self.assertIn("confirm('Delete this service record?", edit)


if __name__ == "__main__":
    unittest.main()
