#!/usr/bin/env python3
"""Verify monitoring webhooks authenticate senders and show alert details."""
import hashlib
import hmac
import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from app import app
from tests.session_accounts import trust_session_roles

SECRET = "test-webhook-secret"
MONITORS = {
    "/api/uptime-kuma": (
        "UPTIME_KUMA_WEBHOOK_KEY",
        {"monitor": {"name": "Web"}, "heartbeat": {"status": 0, "msg": "detail-marker"}},
    ),
    "/api/librenms": (
        "LIBRENMS_WEBHOOK_KEY",
        {"hostname": "switch", "title": "detail-marker", "severity": "critical", "state": 1},
    ),
}


class WebhookTests(unittest.TestCase):
    """Post to each webhook against a temporary ticket file."""

    def setUp(self) -> None:
        trust_session_roles(self)
        temp_dir = tempfile.TemporaryDirectory()
        self.addCleanup(temp_dir.cleanup)
        self.ticket_path = Path(temp_dir.name) / "tickets.json"
        self.ticket_path.write_text("[]", encoding="utf-8")
        config_patch = patch.dict(
            app.config,
            {"TESTING": True, "LOADED_CONFIG": {"core": {"tickets_file": str(self.ticket_path)}}},
        )
        config_patch.start()
        self.addCleanup(config_patch.stop)
        self.client = app.test_client()

    def read_tickets(self) -> list[dict]:
        """Return the stored tickets."""
        return json.loads(self.ticket_path.read_text(encoding="utf-8"))

    def get_console(self, ticket_number: str) -> str:
        """Return the console page as a signed-in technician sees it."""
        with self.client.session_transaction() as session:
            session["technician"] = "alice"
            session["roles"] = ["itsm_technician"]
        return self.client.get(f"/itsm/ticket/{ticket_number}").get_data(as_text=True)

    def test_invalid_secret_returns_401_and_creates_no_ticket(self) -> None:
        headers = (
            {},
            {"Authorization": "Bearer wrong"},
            {"Authorization": "Bearer "},
            {"Authorization": "Bearer caf\xe9"},
            {"Authorization": SECRET},
            {"Authorization": f"Basic {SECRET}"},
        )
        for url, (environment_key, payload) in MONITORS.items():
            for header in headers:
                with self.subTest(url=url, header=header), patch.dict(os.environ, {environment_key: SECRET}):
                    response = self.client.post(url, json=payload, headers=header)
                    self.assertEqual(response.status_code, 401)
        self.assertEqual(self.read_tickets(), [])

    def test_unset_or_blank_secret_fails_closed(self) -> None:
        for url, (environment_key, payload) in MONITORS.items():
            for configured in (None, "", "  "):
                with self.subTest(url=url, configured=configured), patch.dict(os.environ):
                    os.environ.pop(environment_key, None)
                    if configured is not None:
                        os.environ[environment_key] = configured
                    for token in ("", "  ", "None", SECRET):
                        response = self.client.post(
                            url, json=payload, headers={"Authorization": f"Bearer {token}"}
                        )
                        self.assertEqual(response.status_code, 401)
        self.assertEqual(self.read_tickets(), [])

    def test_valid_secret_creates_ticket_with_details_in_console(self) -> None:
        for url, (environment_key, payload) in MONITORS.items():
            with self.subTest(url=url), patch.dict(os.environ, {environment_key: SECRET}):
                response = self.client.post(
                    url, json=payload, headers={"Authorization": f"Bearer {SECRET}"}
                )
                self.assertEqual(response.status_code, 200)
                self.assertIn("detail-marker", self.get_console(response.get_json()["ticket"]))

    def test_tailscale_details_show_in_console(self) -> None:
        body = json.dumps([{"message": "detail-marker"}]).encode()
        signature = hmac.new(SECRET.encode(), b"1700000000." + body, hashlib.sha256).hexdigest()
        with patch.dict(os.environ, {"TAILSCALE_WEBHOOK_KEY": SECRET}):
            response = self.client.post(
                "/api/tailscale",
                data=body,
                content_type="application/json",
                headers={"Tailscale-Webhook-Signature": f"t=1700000000,v1={signature}"},
            )
        self.assertEqual(response.status_code, 200)
        self.assertIn("detail-marker", self.get_console(response.get_json()["ticket"]))

    def test_existing_webhook_ticket_shows_details(self) -> None:
        self.ticket_path.write_text(
            json.dumps([{"ticket_number": "TKT-2026-0001", "ticket_message": "old <b>alert</b>"}]),
            encoding="utf-8",
        )
        self.assertIn("old &lt;b&gt;alert&lt;/b&gt;", self.get_console("TKT-2026-0001"))

    def test_uptime_kuma_test_button_is_accepted(self) -> None:
        with patch.dict(os.environ, {"UPTIME_KUMA_WEBHOOK_KEY": SECRET}):
            response = self.client.post(
                "/api/uptime-kuma",
                json={"heartbeat": None, "monitor": None, "msg": "Testing"},
                headers={"Authorization": f"Bearer {SECRET}"},
            )
        self.assertEqual(response.status_code, 200)
        self.assertEqual(self.read_tickets(), [])


if __name__ == "__main__":
    unittest.main()
