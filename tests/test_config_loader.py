#!/usr/bin/env python3
import unittest
from unittest.mock import patch

from flask import Flask

from local_handlers import local_config_loader


class GetLoadedConfigTests(unittest.TestCase):
    """Verify the shared configuration accessor."""

    def test_returns_loaded_config_without_reading_disk(self):
        """A config already loaded into the app is returned as-is."""
        app = Flask(__name__)
        loaded_config = {"core": {"tickets_file": "tickets.json"}}
        app.config["LOADED_CONFIG"] = loaded_config

        with app.app_context(), patch.object(
            local_config_loader, "load_core_config"
        ) as load_core_config:
            result = local_config_loader.get_loaded_config()

        self.assertIs(result, loaded_config)
        load_core_config.assert_not_called()

    def test_falls_back_to_disk_when_config_not_loaded(self):
        """Without a loaded config the file on disk is read."""
        app = Flask(__name__)
        disk_config = {"core": {"tickets_file": "disk.json"}}

        with app.app_context(), patch.object(
            local_config_loader, "load_core_config", return_value=disk_config
        ) as load_core_config:
            result = local_config_loader.get_loaded_config()

        self.assertIs(result, disk_config)
        load_core_config.assert_called_once_with()

    def test_empty_loaded_config_is_not_replaced_by_disk(self):
        """An empty but loaded config is still treated as loaded."""
        app = Flask(__name__)
        app.config["LOADED_CONFIG"] = {}

        with app.app_context(), patch.object(
            local_config_loader, "load_core_config"
        ) as load_core_config:
            result = local_config_loader.get_loaded_config()

        self.assertEqual(result, {})
        load_core_config.assert_not_called()


if __name__ == "__main__":
    unittest.main()
