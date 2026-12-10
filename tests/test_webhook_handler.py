import unittest
from unittest.mock import patch

from flask import Flask

from local_handlers import local_webhook_handler


class WebhookHandlerTests(unittest.TestCase):
    """Test configured chat notification dispatch."""

    def setUp(self):
        self.app = Flask(__name__)
        self.app.config["LOADED_CONFIG"] = {
            "webhooks": {
                "discord": {"enabled": False, "webhook_url": "https://discord.test"},
                "slack": {"enabled": False, "webhook_url": "https://slack.test"},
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
    def test_enabled_teams_webhook_is_dispatched(self, send_webhook):
        with self.app.app_context():
            results = local_webhook_handler.notify_ticket_event(
                "TKT-2026-0042",
                "Teams notification test",
                "Open",
            )

        self.assertEqual(results, {"teams365": True})
        send_webhook.assert_called_once()
        teams_url, payload, service_name = send_webhook.call_args.args
        self.assertEqual(teams_url, "https://teams.test")
        self.assertEqual(service_name, "Teams365")
        self.assertEqual(payload["summary"], "GoobyDesk Ticket TKT-2026-0042")
        self.assertEqual(payload["sections"][0]["facts"][2]["value"], "Open")


if __name__ == "__main__":
    unittest.main()
