#!/usr/bin/env python3
import os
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
    def test_employee_alert_reaches_every_enabled_service(self, send_webhook):
        self.app.config["LOADED_CONFIG"]["webhooks"]["ntfy"] = {"enabled": True, "topic": "hr-test"}
        with self.app.app_context():
            results = local_webhook_handler.notify_employee_created("EMP-2026-0002", "Engineer", "")

        self.assertEqual(results, {"discord": True, "slack": True, "teams365": True, "ntfy": True})
        self.assertEqual(
            [call.args[2] for call in send_webhook.call_args_list],
            ["Discord", "Slack", "Teams365", "ntfy"],
        )
        for call in send_webhook.call_args_list:
            self.assertIn("New Employee: EMP-2026-0002", str(call.args[1]))
            self.assertIn("Title: Engineer - Department: Not set", str(call.args[1]))

    @patch.object(local_webhook_handler, "send_webhook", return_value=True)
    def test_change_alerts_reach_every_enabled_service(self, send_webhook):
        self.app.config["LOADED_CONFIG"]["webhooks"]["ntfy"] = {"enabled": True, "topic": "change-test"}
        change = {"change_number": "CHG-2026-0007", "change_short_description": "Patch firewall", "change_risk": "high"}
        cases = (
            ("submitted", False, "Change Submitted for Approval: CHG-2026-0007", "Patch firewall - Risk: high"),
            ("approved", True, "Change Approved: CHG-2026-0007", "EMERGENCY - Patch firewall - Risk: high"),
        )
        for status, is_emergency, title, message in cases:
            with self.subTest(status=status), self.app.app_context():
                send_webhook.reset_mock()
                results = local_webhook_handler.notify_change_event(
                    {**change, "change_status": status, "is_emergency": is_emergency})
                self.assertEqual(results, {"discord": True, "slack": True, "teams365": True, "ntfy": True})
                for call in send_webhook.call_args_list:
                    self.assertIn(f"'{title}'", str(call.args[1]))
                    self.assertIn(f"'{message}'", str(call.args[1]))

    @patch.object(local_webhook_handler, "send_webhook", return_value=True)
    def test_discord_color_matches_event(self, send_webhook):
        ticket_colors = {"Open": 0xFF0000, "In-Progress": 0xFFFF00, "Closed": 0x00FF00}
        change_colors = {"submitted": 0xFFA500, "approved": 0x58B9FF}
        with self.app.app_context():
            for status, color in ticket_colors.items():
                with self.subTest(ticket=status):
                    local_webhook_handler.send_discord_notification("TKT-2026-0042", "Color test", status)
                    self.assertEqual(send_webhook.call_args.args[1]["embeds"][0]["color"], color)
            send_webhook.reset_mock()
            local_webhook_handler.notify_employee_created("EMP-2026-0002", "Engineer", "IT")
            discord_call = next(call for call in send_webhook.call_args_list if call.args[2] == "Discord")
            self.assertEqual(discord_call.args[1]["embeds"][0]["color"], 0xFF0000)
            for status, color in change_colors.items():
                with self.subTest(change=status):
                    send_webhook.reset_mock()
                    local_webhook_handler.notify_change_event(
                        {"change_number": "CHG-2026-0007", "change_status": status})
                    discord_call = next(call for call in send_webhook.call_args_list if call.args[2] == "Discord")
                    self.assertEqual(discord_call.args[1]["embeds"][0]["color"], color)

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


class NtfyTests(unittest.TestCase):
    """Test ntfy configuration checks and delivery."""

    def setUp(self):
        self.app = Flask(__name__)
        self.configure()
        post_patch = patch.object(local_webhook_handler.requests, "post")
        self.post = post_patch.start()
        self.addCleanup(post_patch.stop)
        self.post.return_value = Mock(is_redirect=False)
        environment_patch = patch.dict(os.environ)
        environment_patch.start()
        self.addCleanup(environment_patch.stop)
        os.environ.pop("NTFY_ACCESS_TOKEN", None)

    def configure(self, **overrides):
        settings = {"enabled": True, "server_url": "https://ntfy.test", "topic": "private-topic", "priority": 4}
        self.app.config["LOADED_CONFIG"] = {"webhooks": {"ntfy": {**settings, **overrides}}}

    def notify(self, status="Open", subject="Printer \u2713"):
        with self.app.app_context():
            return local_webhook_handler.notify_ticket_event("TKT-2026-0042", subject, status)

    def test_new_ticket_is_published(self):
        self.assertEqual(self.notify(), {"ntfy": True})
        self.assertEqual(self.post.call_args.args, ("https://ntfy.test",))
        self.assertEqual(self.post.call_args.kwargs["json"], {
            "topic": "private-topic",
            "title": "New Ticket: TKT-2026-0042",
            "message": "Subject: Printer \u2713",
            "priority": 4,
        })
        self.assertNotIn("Authorization", self.post.call_args.kwargs["headers"])

    def test_status_update_and_long_subject(self):
        self.notify(status="Resolved")
        self.assertEqual(self.post.call_args.kwargs["json"]["message"], "Status: Resolved")
        self.notify(subject="x" * 5000)
        self.assertEqual(len(self.post.call_args.kwargs["json"]["message"]), 1000)

    def test_access_token_comes_from_environment(self):
        os.environ["NTFY_ACCESS_TOKEN"] = "tk_test"
        self.notify()
        self.assertEqual(self.post.call_args.kwargs["headers"], {"Authorization": "Bearer tk_test"})

    def test_server_and_priority_have_defaults(self):
        self.app.config["LOADED_CONFIG"] = {"webhooks": {"ntfy": {"enabled": True, "topic": "private-topic"}}}
        self.assertEqual(self.notify(), {"ntfy": True})
        self.assertEqual(self.post.call_args.args, ("https://ntfy.sh",))
        self.assertEqual(self.post.call_args.kwargs["json"]["priority"], 3)

    def test_invalid_configuration_is_logged_and_not_sent(self):
        invalid_settings = (
            {"topic": ""}, {"topic": None}, {"topic": "secret/topic"}, {"topic": "x" * 65},
            {"server_url": "ntfy.sh"}, {"server_url": "ftp://ntfy.sh"},
            {"server_url": "https://ntfy.sh/secret-topic"}, {"server_url": "https://user:secret@ntfy.sh"},
            {"server_url": "https://ntfy.sh:secret"},
            {"priority": 0}, {"priority": 6}, {"priority": "high"}, {"priority": True}, {"priority": None},
        )
        for overrides in invalid_settings:
            with self.subTest(overrides=overrides):
                self.configure(**overrides)
                with self.assertLogs(level="ERROR") as captured_logs:
                    self.assertEqual(self.notify(), {"ntfy": False})
                self.assertNotIn("secret", "".join(captured_logs.output))
        self.post.assert_not_called()

    def test_invalid_token_is_not_sent_or_logged(self):
        os.environ["NTFY_ACCESS_TOKEN"] = "secret\nvalue"
        with self.assertLogs(level="ERROR") as captured_logs:
            self.assertEqual(self.notify(), {"ntfy": False})
        self.assertNotIn("secret", "".join(captured_logs.output))
        self.post.assert_not_called()

    def test_delivery_failures_are_logged(self):
        errors = local_webhook_handler.requests.exceptions
        failures = (
            errors.Timeout(), errors.ConnectionError(), errors.RequestException(),
            errors.HTTPError(response=Mock(status_code=403)),
        )
        for failure in failures:
            with self.subTest(failure=type(failure).__name__):
                self.post.return_value.raise_for_status.side_effect = failure
                with self.assertLogs(level="ERROR"):
                    self.assertEqual(self.notify(), {"ntfy": False})

    def test_redirect_is_a_failure(self):
        self.post.return_value.is_redirect = True
        with self.assertLogs(level="ERROR"):
            self.assertEqual(self.notify(), {"ntfy": False})
        self.assertFalse(self.post.call_args.kwargs["allow_redirects"])

    def test_invalid_ntfy_does_not_stop_other_services(self):
        self.configure(topic="")
        self.app.config["LOADED_CONFIG"]["webhooks"]["slack"] = {
            "enabled": True, "webhook_url": "https://slack.test",
        }
        self.assertEqual(self.notify(), {"slack": True, "ntfy": False})


if __name__ == "__main__":
    unittest.main()
