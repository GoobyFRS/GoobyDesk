#!/usr/bin/env python3
"""Tests for the actor ids written to logs."""
import os
import unittest
from unittest.mock import patch

from local_handlers.utils import pseudonymize_actor

# Ids produced before the helper was shared. They must not change, so new log
# entries still match old ones.
KNOWN_IDS = {
    "": {"alice": "actor_2bd806c9", "Alice": "actor_3bc51062", "Zoë Łuk": "actor_5768a61c"},
    "pepper": {"alice": "actor_ce463bda", "Alice": "actor_33be72a6", "Zoë Łuk": "actor_d591a01f"},
}


class PseudonymizeActorTests(unittest.TestCase):
    """Validate stable, opaque actor ids."""

    def test_known_ids_are_unchanged(self):
        """Ids match earlier logs, and LOG_SALT is read on each call."""
        for salt, expected_ids in KNOWN_IDS.items():
            for name, expected_id in expected_ids.items():
                with self.subTest(salt=salt, name=name), patch.dict(os.environ, {"LOG_SALT": salt}):
                    self.assertEqual(pseudonymize_actor(name), expected_id)

    def test_missing_salt_matches_empty_salt(self):
        """An unset LOG_SALT behaves like an empty one."""
        with patch.dict(os.environ):
            os.environ.pop("LOG_SALT", None)
            self.assertEqual(pseudonymize_actor("alice"), KNOWN_IDS[""]["alice"])

    def test_surrounding_whitespace_is_ignored(self):
        """A padded name gets the same id as the trimmed name."""
        self.assertEqual(pseudonymize_actor("  alice "), pseudonymize_actor("alice"))

    def test_blank_names_are_unknown(self):
        """Missing, empty and whitespace-only names share one id."""
        for name in (None, "", "   "):
            with self.subTest(name=name):
                self.assertEqual(pseudonymize_actor(name), "actor_unknown")


if __name__ == "__main__":
    unittest.main()
