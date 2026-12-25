#!/usr/bin/env python3
"""Tests that ServiceID and AppID keep separate files and settings."""
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import yaml

from app import app
from helper_scripts import migrate_serviceid
from storage.serviceid_store import ServiceIdStore, resolve_serviceid_file
from tests.session_accounts import trust_session_roles

TEMPLATE_CONFIG = Path(__file__).resolve().parent.parent / "example_data" / "template_configuration.yml"


class ServiceIdFileTests(unittest.TestCase):
    """Validate how the ServiceID file is configured."""

    def test_configured_file_is_used(self):
        """The store and the migration script use the configured path."""
        config = {"core": {"serviceid_file": "services.json"}}

        with patch("storage.serviceid_store.load_core_config", return_value=config):
            self.assertEqual(ServiceIdStore.from_config().store.path, Path("services.json"))
        with patch.object(migrate_serviceid, "load_core_config", return_value=config):
            self.assertEqual(migrate_serviceid._configured_path(), Path("services.json"))

    def test_missing_keys_fail(self):
        """The error names the missing key, including when only the old one is set."""
        cases = (
            {},
            {"serviceid_file": ""},
            {"appid_file": "appid.json"},
            {"serviceid_appid_file": "old.json"},
        )
        for core_config in cases:
            with self.subTest(core_config=core_config), self.assertRaisesRegex(
                ValueError, "core.serviceid_file"
            ):
                resolve_serviceid_file(core_config)

    def test_template_configures_separate_files(self):
        """New installations get one file per module and no old key."""
        core_config = yaml.safe_load(TEMPLATE_CONFIG.read_text(encoding="utf-8"))["core"]

        self.assertEqual(core_config["serviceid_file"], "./prod_data/serviceid.json")
        self.assertEqual(core_config["appid_file"], "./prod_data/appid.json")
        self.assertNotIn("serviceid_appid_file", core_config)


class SeparateDashboardTests(unittest.TestCase):
    """Validate that each dashboard shows only its own records."""

    def setUp(self):
        """Write one record per module and sign in."""
        trust_session_roles(self)
        self.temp_dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp_dir.cleanup)
        data_dir = Path(self.temp_dir.name)
        self.service_file = data_dir / "serviceid.json"
        self.appid_file = data_dir / "appid.json"
        self.service_file.write_text(json.dumps([
            {"uuid": "service-1", "service_id": "SRV-2026-0001", "service_name": "Hosted Wiki"},
            {"uuid": "service-2", "service_id": "SRV-2026-0002", "service_name": "Shared Record",
             "app_id": "APP-2026-0002", "app_name": "Shared Record"},
        ]), encoding="utf-8")
        self.appid_file.write_text(json.dumps([
            {"uuid": "app-1", "app_id": "APP-2026-0001", "app_name": "Licensed Editor"},
        ]), encoding="utf-8")

        app.config["TESTING"] = True
        app.config["SERVER_NAME"] = "localhost.test"
        app.secret_key = "test-secret"
        self.client = app.test_client()
        with self.client.session_transaction() as session:
            session["technician"] = "alice"
            session["roles"] = ["itsm_technician"]

    def _get_body(self, url: str, core_config: dict) -> str:
        """Return a dashboard's HTML for the given core configuration."""
        with patch.dict(app.config, {"LOADED_CONFIG": {"core": core_config}}):
            response = self.client.get(url)
        self.assertEqual(response.status_code, 200)
        return response.get_data(as_text=True)

    def test_each_dashboard_reads_its_own_file(self):
        """ServiceID and AppID records never mix."""
        core_config = {"serviceid_file": str(self.service_file), "appid_file": str(self.appid_file)}

        service_body = self._get_body("/serviceid/", core_config)
        appid_body = self._get_body("/appid/", core_config)

        self.assertIn("Hosted Wiki", service_body)
        self.assertNotIn("Licensed Editor", service_body)
        self.assertIn("Licensed Editor", appid_body)
        self.assertNotIn("Hosted Wiki", appid_body)
        self.assertNotIn("Shared Record", appid_body)

    def test_missing_appid_key_shows_no_appids(self):
        """Without an AppID key, services still load and AppID is empty."""
        core_config = {"serviceid_file": str(self.service_file)}

        self.assertIn("Hosted Wiki", self._get_body("/serviceid/", core_config))
        with self.assertLogs("blueprints.appid_module", level="WARNING"):
            appid_body = self._get_body("/appid/", core_config)
        self.assertNotIn("Shared Record", appid_body)

    def test_old_key_alone_changes_no_data(self):
        """Writes fail without touching the file the old key points to."""
        before = self.service_file.read_bytes()
        config = {"core": {"serviceid_appid_file": str(self.service_file)}}

        with patch.dict(app.config, {"LOADED_CONFIG": config, "PROPAGATE_EXCEPTIONS": False}):
            response = self.client.post("/serviceid/submit-new", data={"service_name": "Mail"})

        self.assertEqual(response.status_code, 500)
        self.assertEqual(self.service_file.read_bytes(), before)

    def test_missing_appid_file_is_empty(self):
        """AppID loads before its data file exists, and does not create it."""
        self.appid_file.unlink()

        body = self._get_body("/appid/", {"appid_file": str(self.appid_file)})

        self.assertNotIn("APP-2026", body)
        self.assertFalse(self.appid_file.exists())


if __name__ == "__main__":
    unittest.main()
