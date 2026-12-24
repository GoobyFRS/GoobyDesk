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

TEMPLATE_CONFIG = Path(__file__).resolve().parent.parent / "example_data" / "template_configuration.yml"


class ServiceIdFileTests(unittest.TestCase):
    """Validate which configuration key selects the ServiceID file."""

    def test_new_key_wins_over_old_key(self):
        """The old key is only a fallback for existing installations."""
        cases = (
            ({"serviceid_file": "new.json"}, "new.json"),
            ({"serviceid_appid_file": "old.json"}, "old.json"),
            ({"serviceid_file": "new.json", "serviceid_appid_file": "old.json"}, "new.json"),
            ({"serviceid_file": "", "serviceid_appid_file": "old.json"}, "old.json"),
        )
        for core_config, expected_path in cases:
            with self.subTest(core_config=core_config):
                self.assertEqual(resolve_serviceid_file(core_config), expected_path)
                config = {"core": core_config}
                with patch("storage.serviceid_store.load_core_config", return_value=config):
                    self.assertEqual(ServiceIdStore.from_config().store.path, Path(expected_path))
                with patch.object(migrate_serviceid, "load_core_config", return_value=config):
                    self.assertEqual(migrate_serviceid._configured_path(), Path(expected_path))

    def test_missing_keys_fail(self):
        """No default path is guessed, even when AppID is configured."""
        for core_config in ({}, {"serviceid_file": ""}, {"appid_file": "appid.json"}):
            with self.subTest(core_config=core_config), self.assertRaises(ValueError):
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

    def test_existing_installation_keeps_services_and_has_no_appids(self):
        """With only the old key, services still load and AppID is empty."""
        core_config = {"serviceid_appid_file": str(self.service_file)}

        self.assertIn("Hosted Wiki", self._get_body("/serviceid/", core_config))
        with self.assertLogs("blueprints.appid_module", level="WARNING"):
            appid_body = self._get_body("/appid/", core_config)
        self.assertNotIn("Shared Record", appid_body)

    def test_missing_appid_file_is_empty(self):
        """AppID loads before its data file exists, and does not create it."""
        self.appid_file.unlink()

        body = self._get_body("/appid/", {"appid_file": str(self.appid_file)})

        self.assertNotIn("APP-2026", body)
        self.assertFalse(self.appid_file.exists())


if __name__ == "__main__":
    unittest.main()
