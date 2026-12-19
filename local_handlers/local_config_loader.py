#!/usr/bin/env python3
"""Load GoobyDesk's YAML configuration."""
import os

import yaml
from flask import current_app

__all__ = ["get_loaded_config", "load_core_config"]

CONFIG_PATH = "./prod_data/configuration.yml"

def load_core_config():
    """Read configuration.yml from disk.

    Raises:
        FileNotFoundError: The configuration file does not exist.
    """
    if not os.path.exists(CONFIG_PATH):
        raise FileNotFoundError(f"configuration.yml missing at {CONFIG_PATH}")

    with open(CONFIG_PATH, "r") as config_file:
        return yaml.safe_load(config_file)

def get_loaded_config() -> dict:
    """Return the running app's configuration, reading it from disk when absent.

    Requires an active Flask app context.
    """
    config = current_app.config.get("LOADED_CONFIG")
    return load_core_config() if config is None else config
