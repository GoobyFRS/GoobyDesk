#!/usr/bin/env python3
"""Shared helper for tests that expect a year in generated record numbers."""
import unittest
from datetime import datetime
from unittest.mock import Mock, patch

FIXED_TIME = datetime(2026, 12, 1, 12, 0, 0)


def fix_clock(test_case: unittest.TestCase, module_name: str) -> None:
    """Make ``datetime.now()`` return ``FIXED_TIME`` inside one module.

    Args:
        test_case: Test whose cleanup removes the patch.
        module_name: Dotted name of a module that imports ``datetime`` by name.
    """
    fixed_datetime = Mock(wraps=datetime)
    fixed_datetime.now.return_value = FIXED_TIME
    clock_patch = patch(f"{module_name}.datetime", fixed_datetime)
    clock_patch.start()
    test_case.addCleanup(clock_patch.stop)
