#!/usr/bin/env python3
"""Shared helper for route tests that are not about account status."""
import unittest
from unittest.mock import patch

from flask import session


def trust_session_roles(test_case: unittest.TestCase) -> None:
    """Accept the roles a test puts in the session without a login record.

    Tests of account status or access levels must use real login records.

    Args:
        test_case: Test whose cleanup removes the patch.
    """
    account_patch = patch(
        "local_handlers.auth_decorators.load_session_account",
        side_effect=lambda: {"roles": session.get("roles", [])},
    )
    account_patch.start()
    test_case.addCleanup(account_patch.stop)
