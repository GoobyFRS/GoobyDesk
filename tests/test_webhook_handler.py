#!/usr/bin/env python3
import unittest
from unittest.mock import Mock, patch

from flask import Flask

from local_handlers import local_webhook_handler


class WebhookHandlerTests(unittest.TestCase):
    """Test configured chat notification dispatch."""

    def setUp(self):
        self.app = Flask(__name__)
        self.app.config["LOADED_CONFIG"] = {
            "webhooks": {
                "discord": {"enabled": True, "webhook_url": "https://discord.test"},
                "slack": {"enabled": True, "webhook_url": "https://slack.test"},
                "teams365": {
                    "enabled": True,
                    "webhook_url": "https://teams.test",
                },
            }
        }

    def test_get_webhook_urls_includes_teams_url(self):
        with self.app.app_context():
            webhook_urls = local_webhook_handler.get_webhook_urls()

        self.assertEqual(
            webhook_urls,
            ("https://discord.test", "https://slack.test", "https://teams.test"),
        )

    @patch.object(local_webhook_handler, "send_webhook", return_value=True)
    def test_enabled_discord_webhook_is_dispatched(self, send_webhook):
        with self.app.app_context():
            results = local_webhook_handler.notify_ticket_event(
                "TKT-2026-0042",
                "Discord notification test",
                "Open",
            )

        discord_call = next(
            call for call in send_webhook.call_args_list
            if call.args[2] == "Discord"
        )
        discord_url, payload, service_name = discord_call.args
        self.assertEqual(discord_url, "https://discord.test")
        self.assertEqual(service_name, "Discord")
        self.assertEqual(payload["embeds"][0]["title"], "New Ticket: TKT-2026-0042 - Subject: Discord notification test")
        self.assertEqual(results, {"discord": True, "slack": True, "teams365": True})

    @patch.object(local_webhook_handler, "send_webhook", return_value=True)
    def test_enabled_slack_webhook_is_dispatched(self, send_webhook):
        with self.app.app_context():
            local_webhook_handler.notify_ticket_event(
                "TKT-2026-0042",
                "Slack notification test",
                "Resolved",
            )

        slack_call = next(
            call for call in send_webhook.call_args_list
            if call.args[2] == "Slack"
        )
        slack_url, payload, service_name = slack_call.args
        self.assertEqual(slack_url, "https://slack.test")
        self.assertEqual(service_name, "Slack")
        self.assertEqual(
            payload["attachments"][0]["title"],
            "Ticket: TKT-2026-0042 updated — Status: Resolved",
        )

    @patch.object(local_webhook_handler, "send_webhook", return_value=True)
    def test_discord_status_update_payload_is_dispatched(self, send_webhook):
        with self.app.app_context():
            local_webhook_handler.send_discord_notification(
                "TKT-2026-0042",
                "Discord status test",
                "Resolved",
            )

        discord_url, payload, service_name = send_webhook.call_args.args
        self.assertEqual(discord_url, "https://discord.test")
        self.assertEqual(service_name, "Discord")
        self.assertEqual(
            payload["embeds"][0]["title"],
            "Ticket: TKT-2026-0042 updated — Status: Resolved",
        )

    @patch.object(local_webhook_handler, "send_webhook", return_value=True)
    def test_enabled_teams_webhook_is_dispatched(self, send_webhook):
        with self.app.app_context():
            results = local_webhook_handler.notify_ticket_event(
                "TKT-2026-0042",
                "Teams notification test",
                "Open",
            )

        teams_call = next(
            call for call in send_webhook.call_args_list
            if call.args[2] == "Teams365"
        )
        teams_url, payload, service_name = teams_call.args
        self.assertEqual(teams_url, "https://teams.test")
        self.assertEqual(service_name, "Teams365")
        self.assertEqual(payload["summary"], "GoobyDesk Ticket TKT-2026-0042")
        self.assertEqual(payload["sections"][0]["facts"][2]["value"], "Open")
        self.assertEqual(results, {"discord": True, "slack": True, "teams365": True})

    def test_legacy_top_level_configuration_is_supported(self):
        self.app.config["LOADED_CONFIG"] = {
            "discord": {
                "enabled": True,
                "webhook_url": "https://legacy-discord.test",
            },
            "slack": {"enabled": False, "webhook_url": ""},
            "teams365": {"enabled": False, "webhook_url": ""},
        }

        with self.app.app_context():
            self.assertTrue(local_webhook_handler.is_enabled("discord"))
            self.assertEqual(
                local_webhook_handler.get_webhook_urls(),
                ("https://legacy-discord.test", None, None),
            )

    def test_nested_configuration_takes_precedence_over_legacy(self):
        self.app.config["LOADED_CONFIG"] = {
            "discord": {
                "enabled": True,
                "webhook_url": "https://legacy-discord.test",
            },
            "webhooks": {
                "discord": {
                    "enabled": False,
                    "webhook_url": "https://nested-discord.test",
                }
            },
        }

        with self.app.app_context():
            self.assertFalse(local_webhook_handler.is_enabled("discord"))
            self.assertEqual(
                local_webhook_handler.get_webhook_urls()[0],
                "https://nested-discord.test",
            )

    def test_disabled_services_are_not_dispatched(self):
        self.app.config["LOADED_CONFIG"] = {
            "webhooks": {
                "discord": {"enabled": False, "webhook_url": "https://discord.test"},
                "slack": {"enabled": False, "webhook_url": "https://slack.test"},
                "teams365": {"enabled": False, "webhook_url": "https://teams.test"},
            }
        }

        with patch.object(local_webhook_handler, "send_webhook") as send_webhook:
            with self.app.app_context():
                results = local_webhook_handler.notify_ticket_event(
                    "TKT-2026-0042",
                    "Disabled notification test",
                    "Open",
                )

        send_webhook.assert_not_called()
        self.assertEqual(results, {})

    @patch.object(local_webhook_handler.requests, "post")
    def test_missing_discord_url_returns_failure(self, post):
        self.app.config["LOADED_CONFIG"] = {
            "webhooks": {
                "discord": {"enabled": True, "webhook_url": ""},
            }
        }

        with self.app.app_context():
            result = local_webhook_handler.send_discord_notification(
                "TKT-2026-0042",
                "Missing URL test",
                "Open",
            )

        post.assert_not_called()
        self.assertFalse(result)

    @patch.object(local_webhook_handler.requests, "post")
    def test_discord_request_timeout_returns_failure(self, post):
        post.side_effect = local_webhook_handler.requests.exceptions.Timeout()

        with self.app.app_context():
            result = local_webhook_handler.send_discord_notification(
                "TKT-2026-0042",
                "Timeout test",
                "Open",
            )

        post.assert_called_once()
        self.assertFalse(result)

    def test_notification_result_logger_does_not_claim_success_when_disabled(self):
        with self.app.app_context():
            with self.assertLogs(level="INFO") as captured_logs:
                local_webhook_handler.log_notification_results(
                    "TKT-2026-0042",
                    {},
                )

        output = "\n".join(captured_logs.output)
        self.assertIn("No chat webhook notifications enabled", output)
        self.assertNotIn("sent successfully", output)

    def test_notification_result_logger_reports_failures_and_successes(self):
        with self.app.app_context():
            with self.assertLogs(level="INFO") as captured_logs:
                local_webhook_handler.log_notification_results(
                    "TKT-2026-0042",
                    {"discord": True, "slack": False},
                )

        output = "\n".join(captured_logs.output)
        self.assertIn("Discord", output)
        self.assertIn("Slack", output)
        self.assertIn("failed", output)


if __name__ == "__main__":
    unittest.main()
