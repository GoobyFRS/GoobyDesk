#!/usr/bin/env python3
import os
import unittest
from unittest.mock import Mock, patch

from local_handlers.turnstile import (
    SITEVERIFY_URL,
    turnstile_is_configured,
    verify_turnstile_token,
)


class TurnstileVerificationTests(unittest.TestCase):
    """Check Turnstile configuration and server-side token verification."""

    def setUp(self):
        self.settings = patch.dict(
            os.environ,
            {
                "CF_TURNSTILE_SITE_KEY": "test-site-key",
                "CF_TURNSTILE_SECRET_KEY": "test-secret",
                "CF_TURNSTILE_HOSTNAMES": "support.example.com",
            },
        )
        self.settings.start()
        self.addCleanup(self.settings.stop)

    @patch("local_handlers.turnstile.requests.post")
    def test_accepts_successful_token_for_expected_action_and_hostname(
        self,
        post_request,
    ):
        response = Mock()
        response.json.return_value = {
            "success": True,
            "action": "ticket",
            "hostname": "support.example.com",
        }
        post_request.return_value = response

        verified = verify_turnstile_token("valid-token", "192.0.2.1", "ticket")

        self.assertTrue(verified)
        post_request.assert_called_once_with(
            SITEVERIFY_URL,
            data={
                "secret": "test-secret",
                "response": "valid-token",
                "remoteip": "192.0.2.1",
            },
            timeout=10,
        )

    @patch("local_handlers.turnstile.requests.post")
    def test_rejects_wrong_action_or_unapproved_hostname(self, post_request):
        for action, hostname in (
            ("login", "support.example.com"),
            ("ticket", "attacker.example.com"),
        ):
            with self.subTest(action=action, hostname=hostname):
                response = Mock()
                response.json.return_value = {
                    "success": True,
                    "action": action,
                    "hostname": hostname,
                }
                post_request.return_value = response

                self.assertFalse(
                    verify_turnstile_token("valid-token", None, "ticket")
                )

    @patch("local_handlers.turnstile.requests.post")
    def test_rejects_missing_or_oversized_tokens_without_provider_call(
        self,
        post_request,
    ):
        self.assertFalse(verify_turnstile_token("", None, "ticket"))
        self.assertFalse(verify_turnstile_token("x" * 2049, None, "ticket"))
        post_request.assert_not_called()

    def test_partial_configuration_is_detected_and_fails_closed(self):
        with patch.dict(
            os.environ,
            {"CF_TURNSTILE_HOSTNAMES": ""},
        ):
            self.assertFalse(turnstile_is_configured())
            self.assertFalse(verify_turnstile_token("token", None, "ticket"))

    def test_no_configuration_preserves_optional_turnstile_behavior(self):
        with patch.dict(
            os.environ,
            {
                "CF_TURNSTILE_SITE_KEY": "",
                "CF_TURNSTILE_SECRET_KEY": "",
                "CF_TURNSTILE_HOSTNAMES": "",
            },
        ):
            self.assertTrue(verify_turnstile_token(None, None, "ticket"))
